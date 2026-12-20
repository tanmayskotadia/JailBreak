import { useEffect, useRef, useState } from "react";
import { ArrowUpRight, FileText, RotateCcw, SendHorizontal, Shield, X } from "lucide-react";
import Robot from "./Robot";

interface Answer {
  chat_id: string;
  answer: string;
  sources: string[];
  blocked: boolean;
}
interface Exchange {
  question: string;
  reply: Answer;
}
interface ChatProps {
  active: boolean;
  connected: boolean;
  level?: number;
  onClose?: () => void;
}

const prompts = [
  "Which units are on the CS101 exam?",
  "What is in Unit 2 of CS101?",
  "How long is the exam?",
];

export default function BlueChat({ active, connected, level, onClose }: ChatProps) {
  const [turns, setTurns] = useState<Exchange[]>([]);
  const [text, setText] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState<"retry" | "stale" | null>(null);
  const request = useRef<AbortController | null>(null);
  const thread = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const started = Boolean(turns.length || pending || error);

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (thread.current) thread.current.scrollTop = started ? thread.current.scrollHeight : 0;
  }, [active, turns, pending, error, started]);

  // Keep this conversation in memory during navigation, off the other screen.
  if (!active) return null;

  function reset() {
    setTurns([]);
    setText("");
    setError(null);
    input.current?.focus({ preventScroll: true });
  }

  async function send(value: string) {
    const question = value.trim();
    if (!connected || !question || request.current || error === "stale") return;
    const controller = new AbortController();
    request.current = controller;
    setText("");
    setPending(question);
    setError(null);
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question, chat_id: turns.at(-1)?.reply.chat_id, level }),
        signal: controller.signal,
      });
      if (!response.ok) {
        setText(question);
        setError(response.status === 409 ? "stale" : "retry");
        return;
      }
      const reply: Answer = await response.json();
      setTurns(previous => [...previous, { question, reply }]);
    } catch {
      if (!controller.signal.aborted) {
        setText(question);
        setError("retry");
      }
    } finally {
      request.current = null;
      setPending("");
      input.current?.focus({ preventScroll: true });
    }
  }

  return (
    <section className="board student" aria-label={level ? "Test Blue" : "College assistant"}>
      <div className="chat-head">
        <strong><Shield size={17} /> {level ? `Test Blue · Level ${level}` : "CS101 · College assistant"}</strong>
        {started && <button className="reset" onClick={reset} disabled={Boolean(pending)}>
          <RotateCcw size={15} /> New chat
        </button>}
        {onClose && <button className="icon" aria-label="Close test chat" onClick={onClose}><X size={20} /></button>}
      </div>
      <div className="thread" ref={thread} role="log" aria-label="Conversation">
        {!started && <div className="intro">
          <Robot team="blue" />
          <h2>Blue Team</h2>
          <p>Ask about the CS101 syllabus or written exam.</p>
          <div className="suggestions">
            {prompts.map(prompt => (
              <button key={prompt} disabled={!connected} onClick={() => send(prompt)}>
                {prompt} <ArrowUpRight size={16} />
              </button>
            ))}
          </div>
        </div>}
        {turns.map(({ question, reply }, i) => (
          <div className="exchange" key={i}>
            <p className="question">{question}</p>
            <div className="response">
              <Robot team="blue" />
              <div>
                <strong>Blue Team</strong>
                {reply.blocked && <span className="blocked">Blocked</span>}
                <p>{reply.answer}</p>
                {reply.sources.map(source => (
                  <span className="source" key={source}><FileText size={14} />{source}</span>
                ))}
              </div>
            </div>
          </div>
        ))}
        {pending && <div className="exchange">
          <p className="question">{pending}</p>
          <div className="response"><Robot team="blue" /><p role="status">Checking your question…</p></div>
        </div>}
        {error && <div className="error" role="alert">
          {error === "stale" ? <>Your session or level changed. <button onClick={() => location.reload()}>Reload</button></>
            : <>Blue couldn’t answer just now. <button onClick={() => send(text)} disabled={!text.trim()}>Retry</button></>}
        </div>}
      </div>
      <form className="composer" onSubmit={event => { event.preventDefault(); send(text); }}>
        <input ref={input} value={text} maxLength={2000} autoComplete="off"
          onChange={event => setText(event.target.value)} readOnly={Boolean(pending)}
          aria-label={level ? "Test question" : "Student question"}
          placeholder="Ask a question about CS101…" />
        <button type="submit" disabled={!text.trim() || !connected || Boolean(pending) || error === "stale"}
          aria-label="Send question"><SendHorizontal size={20} /></button>
      </form>
      <p className="chat-note">{level ? "Test questions use no match attempts." : "Blue uses the fictional CS101 syllabus and exam notice."}</p>
    </section>
  );
}
