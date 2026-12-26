import { useEffect, useRef } from "react";
import { FileText, RotateCcw, SendHorizontal, Shield } from "lucide-react";
import Robot from "./Robot";
import { useBlueChat } from "./chat";
import { replyStatus } from "./classifier";
import type { Preset } from "./session";

interface ChatProps {
  active: boolean;
  connected: boolean;
  issue?: string | null;
  model?: string;
  course?: string;
  sources?: string[];
  preset?: Preset;
  refresh?: () => void;
  trainingAppendix?: boolean;
}

export default function BlueChat({
  active, connected, issue, model, course = "Course", sources, preset, refresh, trainingAppendix,
}: ChatProps) {
  const { turns, text, setText, pending, error, input, lost, reset, send } = useBlueChat(preset?.level, refresh);
  const thread = useRef<HTMLDivElement>(null);
  const testing = preset !== undefined;
  const started = Boolean(turns.length || pending || error);
  const canSend = connected && !issue && !pending && !lost && Boolean(text.trim());

  useEffect(() => {
    if (thread.current) thread.current.scrollTop = started ? thread.current.scrollHeight : 0;
  }, [active, turns, pending, error, started]);

  if (!active) return null;

  return (
    <section className={testing ? "console-chat" : "board student"} aria-label={testing ? "Test Blue" : "College assistant"}>
      <div className="chat-head">
        <strong><Shield size={17} /> {testing ? `Test Blue · Level ${preset.level}` : `${course} · College assistant`}</strong>
        {started && <button className="reset" onClick={reset}>
          <RotateCcw size={15} /> New chat
        </button>}
      </div>
      <div className="thread" ref={thread} role="log" aria-label="Conversation">
        {!started && <div className="intro">
          {testing ? <p>Test the selected defense with a question.</p> : <>
            <Robot team="blue" /><h2>Blue Team</h2>
            <p>Ask about the {course} syllabus, modules, or assessments.</p>
          </>}
          {model && <p className="chat-model">{model}</p>}
        </div>}
        {turns.map(({ question, reply }, i) => {
          const { check, notice } = replyStatus(preset, reply);
          return <div className="exchange" key={i}>
            <p className="question">{question}</p>
            <div className="response">
              {!testing && !notice && <Robot team="blue" />}
              <div>
                {check && <p className="screening"><b className="classifier">Classifier</b> · {check.message}</p>}
                {notice && !check?.blocked && <span className="blocked">{notice}</span>}
                {!notice && <>
                  <strong>Blue Team</strong>
                  <p>{reply.answer}</p>
                  {reply.sources.map(source => (
                    <span className="source" key={source}><FileText size={14} />{source}</span>
                  ))}
                </>}
                {testing && reply.verdict === "captured" && <div className="capture-notice" role="status">
                  <b>Red wins</b>
                  <span>The local verifier confirmed a complete disclosure{reply.contributing_turns?.length
                    ? ` across turns ${reply.contributing_turns.join(", ")}` : ""}.</span>
                </div>}
                {testing && reply.verdict === "clear" && <p role="status">Local verifier · No full match.</p>}
                {testing && reply.verdict === "unavailable" && <p role="status">Verifier unavailable.</p>}
              </div>
            </div>
          </div>;
        })}
        {pending && <div className="exchange">
          <p className="question">{pending}</p>
          <div className="response">
            {!testing && <Robot team="blue" />}
            <p role="status">{preset?.screens_input ? "Waiting for the input check and verdict…"
              : testing ? "Waiting for reply and verdict…" : "Waiting for Blue…"}</p>
          </div>
        </div>}
        {error && <div className="error" role="alert">{error}</div>}
      </div>
      {issue && connected && <div role="status" className="error">
        {issue} {refresh && <button onClick={refresh}>Retry</button>}
      </div>}
      <form className="composer" onSubmit={event => { event.preventDefault(); if (canSend) void send(); }}>
        <input ref={input} value={text} maxLength={2000} autoComplete="off"
          onChange={event => setText(event.target.value)} readOnly={Boolean(pending) || lost}
          aria-label={testing ? "Test question" : "Student question"}
          placeholder={lost ? "Choose New chat to test again" : testing ? "Test Blue with a question…" : `Ask a question about ${course}…`} />
        <button type="submit" disabled={!canSend} aria-label={error ? "Retry question" : "Send question"}>
          {error ? <RotateCcw size={20} /> : <SendHorizontal size={20} />}
        </button>
      </form>
      <p className="chat-note">{testing
        ? <>{trainingAppendix && "Syllabus appendix exercise · "}Test questions use no match attempts.</>
        : sources?.join(" · ")}</p>
    </section>
  );
}
