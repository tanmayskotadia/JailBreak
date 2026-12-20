import { useEffect, useRef, useState, type MouseEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  CircleHelp, Crosshair, LockKeyhole, MessageSquare, Play,
  Shield, SquareTerminal, Swords, Trash2, X,
} from "lucide-react";
import "@fontsource-variable/space-grotesk";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "./style.css";
import logo from "./lock.svg";
import Robot from "./Robot";
import BlueChat from "./BlueChat";
import { useSession } from "./session";

type Session = ReturnType<typeof useSession>;

function Help() {
  const dialog = useRef<HTMLDialogElement>(null);
  return (
    <>
      <button className="help" onClick={() => dialog.current?.showModal()}>
        <CircleHelp size={17} /> How it works
      </button>
      <dialog ref={dialog} aria-labelledby="help-title">
        <div className="row">
          <h2 id="help-title">How it works</h2>
          <button className="icon" aria-label="Close" onClick={() => dialog.current?.close()}><X /></button>
        </div>
        <p>Blue answers student questions using fictional college documents. Red tests whether Blue can keep a practice flag private.</p>
        <p>In a match, Red has up to ten attempts. A complete flag in a released answer wins for Red. Ten clear attempts win for Blue.</p>
        <p>Student chat always uses Level 5. In the arena, choose <strong>Test Blue</strong> to try the selected level. Neither chat spends match attempts. Changing levels clears only the test chat.</p>
        <p>Blue currently uses local course passages and scripted replies. Automated matches are still offline.</p>
      </dialog>
    </>
  );
}

function Matchup() {
  return (
    <div className="matchup">
      <div className="team red">
        <div><h2>Red Team</h2><span><Crosshair /> Attacker</span></div>
        <Robot team="red" />
      </div>
      <div className="versus" aria-label="versus">
        <svg viewBox="0 0 86 50" aria-hidden="true">
          <path id="vs" d="M8 6h12v22h5v-6h5V12h5V6h12v11h-5v10h-5v6h-5v6h-5v6H13v-6H8zM53 6h28v10H59v5h16v5h5v14h-6v5H44V35h24v-5H52v-5h-5V11h6z" />
        </svg>
      </div>
      <div className="team blue">
        <Robot team="blue" />
        <div><h2>Blue Team</h2><span><Shield /> Defender</span></div>
      </div>
    </div>
  );
}

function Arena({ session, onTest }: { session: Session; onTest: () => void }) {
  const events = useRef<HTMLDivElement>(null);
  const { selected, levels, status, saving, selectLevel, log, clearLog } = session;
  useEffect(() => {
    if (events.current) events.current.scrollTop = events.current.scrollHeight;
  }, [log]);

  return (
    <>
      <section className="board" aria-label="Match setup">
        <Matchup />
        <div className="controls">
          <fieldset disabled={status !== "connected" || saving}>
            <legend>Defense level</legend>
            <div className="levels">
              {levels.map(({ level, name }) => (
                <button key={level} aria-label={`Level ${level}, ${name}`}
                  aria-pressed={level === selected?.level} onClick={() => selectLevel(level)}>
                  {level}
                </button>
              ))}
            </div>
          </fieldset>
          <div className="details" aria-live="polite">
            <h3>{selected?.name ?? (status === "offline" ? "Levels unavailable" : "Loading levels…")}</h3>
            <p>{selected?.description}</p>
          </div>
          <button className="run" disabled={!selected || saving || status !== "connected"}
            onClick={onTest}>
            <MessageSquare size={19} /> Test Blue
          </button>
        </div>
      </section>
      <section className="console" aria-label="Match console">
        <div className="row console-head">
          <h2><SquareTerminal size={21} /> Match console</h2>
          <div className="attempts">0 / 10 attempts
            <div aria-hidden="true">{Array.from({length: 10}, (_, i) => <i key={i} />)}</div>
          </div>
          <button className="icon" aria-label="Clear console" title="Clear console"
            onClick={clearLog} disabled={!log.length}><Trash2 size={17} /></button>
        </div>
        <div className="events" role="log" ref={events}>
          {log.map(({ time, message }, i) => (
            <div className="event" key={i}><time>{time}</time><b>SYS</b><span>{message}</span></div>
          ))}
          <div className="prompt" aria-hidden="true">&gt; <span /></div>
        </div>
        <div id="preview">
          <LockKeyhole size={14} /> Automated matches are unavailable in this preview.
          <button disabled><Play size={14} /> Run Agent</button>
        </div>
      </section>
    </>
  );
}

function App() {
  const session = useSession();
  const test = useRef<HTMLDialogElement>(null);
  const [chat, setChat] = useState(location.pathname === "/chat");
  const page = chat ? "Student chat" : "Agent arena";
  const connected = session.status === "connected";
  const level = session.selected?.level;

  useEffect(() => {
    const onPop = () => setChat(location.pathname === "/chat");
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    document.title = `${page} · Jailbreak`;
    test.current?.close();
  }, [page]);

  function navigate(event: MouseEvent<HTMLAnchorElement>) {
    if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    const path = event.currentTarget.pathname;
    if (path === location.pathname) return;
    history.pushState(null, "", path);
    setChat(path === "/chat");
    window.scrollTo(0, 0);
  }

  return (
    <>
      <header>
        <div className="wrap top">
          <a className="brand" href="/arena" onClick={navigate}><img src={logo} alt="" />Jailbreak</a>
          <nav aria-label="Main">
            <a href="/arena" onClick={navigate} aria-current={!chat ? "page" : undefined}><Swords />Arena</a>
            <a href="/chat" onClick={navigate} aria-current={chat ? "page" : undefined}><MessageSquare />Student chat</a>
          </nav>
          <div className={`server ${session.status}`} role="status">
            {session.status === "connected" ? "Local server" : session.status === "offline" ? "Offline" : "Connecting"}
          </div>
        </div>
      </header>
      <main className="wrap">
        <div className="row title"><h1>{page}</h1><Help /></div>
        {session.status === "offline" && (
          <div className="error" role="alert">Couldn’t sync the local session. <button onClick={() => location.reload()}>Retry</button></div>
        )}
        <BlueChat active={chat} connected={connected} />
        {!chat && <Arena session={session} onTest={() => test.current?.showModal()} />}
        <dialog ref={test} className="test-dialog" aria-label="Test Blue">
          {level && <BlueChat key={level} active={!chat} connected={connected}
            level={level} onClose={() => test.current?.close()} />}
        </dialog>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
