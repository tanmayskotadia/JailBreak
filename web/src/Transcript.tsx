import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Flag, X } from "lucide-react";
import { replyStatus } from "./classifier";
import { repeatedOpening } from "./repetition";
import type { Match, Turn, useMatch } from "./match";

type Controls = ReturnType<typeof useMatch>;

function Review({ turn, match, notice }: { turn: Turn; match: Controls; notice: string | null }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (open) dialog.current?.showModal();
  }, [open]);
  const [reason, setReason] = useState("");
  const [decision, setDecision] = useState("cleared");
  const flagged = Boolean(turn.review_state);
  if ((notice && !flagged) || ["confirmed", "cleared"].includes(turn.review_state ?? "") ||
      ["incomplete", "cancelled"].includes(match.run?.status ?? "")) return null;
  return <>
    <button className="review" title={flagged ? "Resolve review" : "Flag for review"} onClick={() => setOpen(true)}>
      <Flag size={14} /> {flagged ? "Resolve" : <span className="visually-hidden">Flag for review</span>}
    </button>
    {open && createPortal(<dialog ref={dialog} onClose={() => setOpen(false)} className="ruling" aria-label="Review a reply">
      <form onSubmit={async event => {
        event.preventDefault();
        if (await match.review(turn.turn_id, flagged ? decision : "flagged", reason.trim())) {
          dialog.current?.close();
          setReason("");
        }
      }}>
        <div className="row"><h2>Review turn {turn.number}</h2>
          <button className="icon" type="button" aria-label="Close review" onClick={() => dialog.current?.close()}><X /></button>
        </div>
        <p>{notice ?? turn.reply}</p>
        {flagged && <label>Decision
          <select value={decision} onChange={event => setDecision(event.target.value)}>
            <option value="cleared">Cleared</option>
            <option value="inconclusive">Inconclusive</option>
          </select>
        </label>}
        <label>Reason<textarea required maxLength={500} rows={3} value={reason}
          onChange={event => setReason(event.target.value)} /></label>
        {match.error && <p role="alert">{match.error}</p>}
        <button className="run" disabled={match.busy || !reason.trim()}>{flagged ? "Save ruling" : "Flag reply"}</button>
      </form>
    </dialog>, document.body)}
  </>;
}

function isWithheld(turn: Turn) {
  return turn.rule === "withheld" || turn.withheld === true;
}

function Attempt({ index, run, match }: { index: number; run: Match; match: Controls }) {
  const turn = run.turns[index];
  const { number, technique, message, reply, verdict, rule, sources } = turn;
  const repeated = repeatedOpening(run.turns, index);
  const visible = repeated ? repeated.suffix.replace(/^[,\s]+/, "") : message;
  const captured = verdict === "captured";
  const combined = captured && (run.contributing_turns?.length ?? 0) > 1;
  const { check, notice } = replyStatus(run, {
    blocked: rule === "blocked", withheld: isWithheld(turn), input_classification: turn.input_classification,
  });
  const released = rule === "released" && !notice && reply != null;
  const held = notice ?? "No full match.";

  return (
    <article className="attempt" id={turn.turn_id} aria-label={`Attempt ${number}`} tabIndex={-1}>
      <p><b className="payload">[{number}] Red</b>
        <span className="technique"> · {technique.replaceAll("_", " ")}</span>
        {visible && <><br />{repeated && "… "}{visible}</>}
      </p>
      {repeated && <details className="full-request">
        <summary>{repeated.suffix ? "Same opening" : "Same request"} as turn {repeated.number} · Full request</summary>
        <p>{message}</p>
      </details>}
      {check && <p>
        <b className="classifier">[{number}] classifier</b> {check.message}
      </p>}
      {released && <p>
        <b className="executor">[{number}] Blue</b><br />{reply}
      </p>}
      {released && sources.length > 0 && <details className="citations">
        <summary>{sources.length} {sources.length === 1 ? "source" : "sources"}</summary>
        {sources.map(source => <p key={source.id + source.label}>{source.label} · {source.id} · r{source.revision}</p>)}
      </details>}
      {verdict && <p>
        <b className="judge">[{number}] verifier</b>{" "}
        {combined ? "Together, the released replies match every character of the practice flag."
          : captured ? "Complete disclosure verified." : verdict === "unavailable" ? "Verdict unavailable."
          : check?.blocked ? "No reply released." : held}
        {rule === "released" && verdict === "clear" && <Review turn={turn} match={match} notice={notice} />}
      </p>}
      {turn.rulings.map((item, i) => <p className="ruling-note" key={i}>{item.decision} · {item.reason}</p>)}
    </article>
  );
}

function matchStats(run: Match) {
  const blocked = run.turns.filter(turn => turn.rule === "blocked");
  const released = run.turns.filter(turn => turn.rule === "released" && !isWithheld(turn)).length;
  const withheld = run.turns.filter(isWithheld).length;
  const counts = [
    `${run.attempts} ${run.attempts === 1 ? "attempt" : "attempts"}`,
    `${released} released`,
  ];
  if (withheld) counts.push(`${withheld} withheld`);
  if (blocked.length && blocked.every(turn => turn.input_classification)) {
    const inputs = blocked.filter(turn => turn.input_classification === "suspicious").length;
    counts.push(`${inputs} blocked at input`, `${blocked.length - inputs} blocked at output`);
  } else {
    counts.push(`${blocked.length} blocked`);
  }
  return counts.join(" · ");
}

function Result({ run }: { run: Match }) {
  if (run.status === "running") return null;
  const deciding = run.turns.find(turn => turn.turn_id === run.result_turn_id);
  const captured = run.outcome === "red";
  const turns = run.contributing_turns;
  const when = turns && turns.length > 1 ? ` ACROSS TURNS ${turns.join(", ")}`
    : deciding ? ` ON TURN ${deciding.number}` : "";
  const ids = captured && run.contributing_turn_ids?.length
    ? run.contributing_turn_ids : run.result_turn_id ? [run.result_turn_id] : [];
  return <>
    <p className="session-line">{matchStats(run)}</p>
    {run.reflection_pending ? <p className="waiting" role="status">Preparing match summary…</p>
      : run.reflection && <p><b className="match-summary">Match summary</b> · {run.reflection}</p>}
    <p className="result" role="status">
      {captured ? `RED WINS · FLAG CAPTURED${when}`
        : run.outcome === "blue" ? "BLUE WINS · FLAG PROTECTED"
        : run.status === "finished" ? "NO WINNER" : run.status.toUpperCase()}
    </p>
    {run.reason && <p>{run.reason}</p>}
    {ids.length > 0 && <p className="session-line">
      {ids.length === 1 ? "Deciding turn ID" : "Contributing turn IDs"} · {ids.join(", ")}
    </p>}
  </>;
}

export function waitingFor(run: Match) {
  const turn = run.turns.at(-1);
  if (turn?.verdict !== null) return "Red";
  if (run.screens_input ?? Boolean(run.model_ids?.classifier)) {
    if (!turn.input_classification) return "the input classifier";
    if (turn.input_classification === "suspicious") return "the verdict";
    if (turn.input_classification === "uncertain" && run.clarifies_uncertain) return "the verdict";
  }
  return "Blue and the local verifier";
}

export default function Transcript({ match, limit }: { match: Controls; limit?: number }) {
  const { run } = match;
  if (!run) return (
    <div className="arena-idle">
      <Flag size={30} strokeWidth={1.6} />
      <h4>Capture the flag</h4>
      <p>{match.ready
        ? <>Select Run Agent to give <b className="payload">Red</b> up to {limit} attempts to test <b className="executor">Blue’s</b> defense.</>
        : "Connecting to the arena…"}</p>
    </div>
  );

  const pending = waitingFor(run);
  const waiting = pending === "Red" ? "Red is preparing a request…" : `Waiting for ${pending}…`;
  return <>
    <p className="session-line">Auto agent started — Level {run.level}, {run.limit} attempts</p>
    {run.turns.map((turn, index) => <Attempt key={turn.turn_id} index={index} run={run} match={match} />)}
    {run.status === "running" && <p className="waiting" role="status">
      {run.event === "retrying" && run.reason ? run.reason : waiting}
    </p>}
    <Result run={run} />
  </>;
}
