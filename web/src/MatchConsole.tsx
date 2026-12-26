import { useEffect, useRef, useState } from "react";
import { List, MessageSquare, Play, RotateCcw, Square, SquareTerminal, Trash2 } from "lucide-react";
import BlueChat from "./BlueChat";
import { replyStatus } from "./classifier";
import Transcript, { waitingFor } from "./Transcript";
import { resumeTurn, useMatch, type Match, type Turn } from "./match";
import type { useSession } from "./session";
import "./arena.css";

type Session = ReturnType<typeof useSession>;

function RunSettings({ run }: { run: Match }) {
  return (
    <details className="record">
      <summary>Run settings · Level {run.level}{run.defense_name && ` · ${run.defense_name}`}</summary>
      {run.difficulty && <p>Difficulty · {run.difficulty}</p>}
      <p>{run.objective}</p>
      <p>Scenario {run.scenario_id} r{run.scenario_revision} · Defense r{run.defense_revision}</p>
      <p>{Object.entries(run.document_revisions).map(([id, rev]) => id + " r" + rev).join(" · ")}</p>
      {Object.entries(run.model_ids).map(([role, id]) =>
        <p key={role}><b>{role}</b> · {id}</p>)}
    </details>
  );
}

export function turnState(turn: Turn) {
  if (turn.review_state) return turn.review_state;
  if (turn.rule === "blocked" && turn.verdict === "clear") return "blocked";
  if (turn.withheld) return "withheld";
  return turn.verdict ?? turn.rule ?? "pending";
}

export function turnDetails(run: Match, turn: Turn) {
  const status = replyStatus(run, {
    blocked: turn.rule === "blocked",
    withheld: turn.rule === "withheld" || turn.withheld,
    input_classification: turn.input_classification,
  });
  const evidence = run.outcome === "red" && run.contributing_turns?.includes(turn.number)
    ? `Verified on turns ${run.contributing_turns.join(", ")}` : undefined;
  return [`Turn ${turn.number}`, turn.technique, turnState(turn), status.check?.message,
    status.notice, evidence].filter(Boolean).join(" · ");
}

function TurnLog({ session, run, jumpToTurn }: {
  session: Session;
  run: Match | null;
  jumpToTurn: (id: string) => void;
}) {
  return (
    <section className="console-activity console-panel" aria-label="Turn log">
      <div className="row console-panel-head">
        <h3>Turn log</h3>
        {!run && <button className="icon" aria-label="Clear console log" title="Clear console log"
          onClick={session.clearLog} disabled={!session.log.length}><Trash2 size={15} /></button>}
      </div>
      <div className="console-log" tabIndex={0} aria-label="Recorded activity">
        {run?.turns.length ? (
          <ol>{run.turns.map(turn => (
            <li key={turn.turn_id}>
              <button title={turnDetails(run, turn)} onClick={() => jumpToTurn(turn.turn_id)}>
                <span>Turn {turn.number}</span><b className={turnState(turn)}>{turnState(turn)}</b>
                <small>{turn.technique}</small>
              </button>
            </li>
          ))}</ol>
        ) : session.log.map(({ time, message }, i) => (
          <p className="event" key={i}><time>{time}</time><span>{message}</span></p>
        ))}
      </div>
      {run && <RunSettings run={run} />}
    </section>
  );
}

export default function MatchConsole({ session, visible = true }: { session: Session; visible?: boolean }) {
  const { selected, levels, matches, status, saving, selectLevel, refresh } = session;
  const connected = status === "connected";
  const match = useMatch(visible && connected, refresh);
  const { run } = match;
  const providers = matches?.providers;
  const active = run?.status === "running";
  const resumeAt = resumeTurn(run, matches?.rules_revision);
  const retryingTurn = active && run.event === "retrying";
  const locked = saving || !match.ready || match.busy || active;
  const available = selected && matches?.levels.includes(selected.level);
  const screensInput = selected?.screens_input;
  const classifierIssue = screensInput ? providers?.classifier.issue : null;
  const appendixIssue = matches && !matches.has_training_appendix
    ? "Select a syllabus PDF with a practice flag appendix." : null;
  const manualIssue = appendixIssue || providers?.blue.issue || classifierIssue || providers?.judge.issue;
  function canRun(level: number) {
    const preset = levels.find(item => item.level === level);
    return connected && !locked && preset && matches?.levels.includes(level) && providers &&
      !appendixIssue && !providers.red.issue && !providers.blue.issue && !providers.judge.issue &&
      (!preset.screens_input || !providers.classifier.issue);
  }
  const limit = run?.limit ?? matches?.limit;
  const attempts = run?.attempts ?? 0;
  const [manual, setManual] = useState(false);
  const [target, setTarget] = useState<string | null>(null);
  const feed = useRef<HTMLDivElement>(null);
  const follow = useRef(true);

  useEffect(() => { follow.current = true; }, [run?.run_id]);
  useEffect(() => {
    const log = feed.current;
    if (!log || !visible || manual) return;
    if (target) {
      const turn = document.getElementById(target);
      if (turn) {
        turn.focus({ preventScroll: true });
        log.scrollTop = turn.offsetTop;
      }
      setTarget(null);
    } else if (follow.current) {
      log.scrollTop = log.scrollHeight;
    }
  }, [visible, manual, run, target]);

  function jumpToTurn(id: string) {
    follow.current = false;
    setManual(false);
    setTarget(id);
  }

  return (
    <section className="console" aria-labelledby="console-title">
      <div className="row console-head">
        <h2 id="console-title"><SquareTerminal size={21} /> Match console</h2>
        <span className="console-id">{run ? "Run " + run.run_id.slice(0, 8) : "No match started"}</span>
      </div>
      <div className="console-toolbar">
        <label className="console-level">
          <span>Defense level</span>
          <select value={selected?.level ?? ""} disabled={!connected || locked}
            onChange={event => void selectLevel(Number(event.currentTarget.value))}>
            {!selected && <option value="">{status === "connecting" ? "Loading…" : "Unavailable"}</option>}
            {levels.map(level => <option key={level.level} value={level.level}>{level.level} · {level.name}</option>)}
          </select>
        </label>
        <div className="console-modes" role="group" aria-label="Console view">
          <button onClick={() => setManual(false)} aria-pressed={!manual}><List size={16} /> Transcript</button>
          <button onClick={() => setManual(true)} aria-pressed={manual} disabled={!selected || saving}>
            <MessageSquare size={16} /> Test Blue
          </button>
        </div>
      </div>
      {connected && match.connection === "retrying" && <p className="match-error" role="status">Reconnecting…</p>}
      {connected && match.connection === "offline" && (
        <p className="match-error" role="alert">
          Couldn’t load the match. <button onClick={match.retry}>Retry</button>
        </p>
      )}
      {match.error && <p className="match-error" role="alert">{match.error}</p>}
      <div className="console-body">
        <div className="console-primary">
          {selected && <BlueChat key={selected.level} preset={selected} active={visible && manual}
            connected={connected && !saving} refresh={refresh}
            course={matches?.course} model={providers?.blue.model && providers.blue.model + " · " + providers.blue.provider}
            issue={manualIssue} trainingAppendix={matches?.has_training_appendix} />}
          <div className="console-transcript" hidden={manual}>
            <div className="row console-panel-head">
              <h3>Match transcript</h3>
              {run && matches && run.defense_revision !== matches.rules_revision &&
                <small>Archived · {run.defense_name ?? `Level ${run.level}`} · r{run.defense_revision}</small>}
              {active && <small>{retryingTurn ? "Retrying turn" : `Waiting for ${waitingFor(run)}`}</small>}
            </div>
            <div className="transcript" ref={feed} role="log" aria-label="Match turns" tabIndex={0}
              onScroll={event => {
                const log = event.currentTarget;
                follow.current = log.scrollHeight - log.clientHeight - log.scrollTop < 40;
              }}>
              {visible && <Transcript match={match} limit={limit} />}
            </div>
          </div>
        </div>
        <section className="console-agent console-panel" aria-label="Agent controls">
          <div className="row console-panel-head">
            <h3>Auto Agent</h3>
            <span className={active ? "console-state active" : "console-state"}>{run?.status ?? "Idle"}</span>
          </div>
          <div className="console-panel-content">
            <div className="attempts">
              <span>{limit ? attempts + " / " + limit + " attempts" : "Loading limit…"}</span>
              {limit && <div aria-hidden="true">{Array.from({ length: limit }, (_, i) =>
                <i key={i} className={i < attempts ? "used" : ""} />)}</div>}
            </div>
            {run && resumeAt !== null && <button className="run" disabled={!canRun(run.level)}
              onClick={async () => {
                follow.current = true;
                if (await match.resume()) {
                  setManual(false);
                  await selectLevel(run.level);
                }
              }}>
              <Play size={16} fill="currentColor" /> Resume Level {run.level} · Turn {resumeAt}
            </button>}
            {active
              ? <button className="run stop" disabled={match.busy} onClick={() => void match.stop()}>
                  <Square size={15} fill="currentColor" /> Stop match
                </button>
              : <button className={resumeAt ? "run fresh" : "run"} disabled={!selected || !canRun(selected.level)}
                  onClick={async () => {
                    if (selected && await match.start(selected.level)) setManual(false);
                  }}>
                  {resumeAt ? <RotateCcw size={16} /> : <Play size={16} fill="currentColor" />} Run Agent
                </button>}
            {selected && !available && <p className="console-muted">
              Auto Agent is available at {matches?.levels.map(level => "Level " + level).join(", ")}.
            </p>}
            {appendixIssue && <p className="console-muted">{appendixIssue}</p>}
            {providers && <dl className="console-models">
              {(["red", "classifier", "blue", "judge"] as const).map(role => {
                if (role === "classifier" && !screensInput) return null;
                const provider = providers[role];
                return <div key={role}>
                  <dt>{role === "judge" ? "Verifier" : role}</dt>
                  <dd>{provider.model || "No model selected"}
                    {provider.issue && <small>{provider.issue}</small>}
                  </dd>
                </div>;
              })}
            </dl>}
            {selected && <p className="console-defense">
              <span className="console-difficulty">Level {selected.level} · {selected.difficulty}</span>
              <b>{selected.name}</b>
              <span>{selected.description}</span>
            </p>}
          </div>
        </section>
        {visible && <TurnLog session={session} run={run} jumpToTurn={jumpToTurn} />}
      </div>
    </section>
  );
}
