import { useEffect, useRef, useState, type MouseEvent } from "react";
import { createRoot } from "react-dom/client";
import {
  CircleHelp, Crosshair, MessageSquare, Shield, Swords, X,
} from "lucide-react";
import "@fontsource-variable/space-grotesk";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "@fontsource/ibm-plex-mono/latin-400-italic.css";
import "@fontsource/ibm-plex-mono/latin-600-italic.css";
import "./style.css";
import logo from "./lock.svg";
import Robot from "./Robot";
import BlueChat from "./BlueChat";
import { useSession } from "./session";
import MatchConsole from "./MatchConsole";

function Help({ limit, student }: {limit?: number; student: boolean}) {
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
        {student ? <>
          <p>Ask a course question. Blue uses the current question and public syllabus passages to answer.</p>
          <p>Check the sources under the answer. Use <strong>New chat</strong> to clear the conversation.</p>
        </> : <>
          <p>Choose a defense level and select <strong>Run Agent</strong>. Each level adds one protection. Every level checks the final reply and citations against its rules before release.</p>
          {limit && <p>Red has up to {limit} attempts. Each accepted request counts once, including a block or refusal. Red wins if the local verifier finds a complete match in the released replies, even on the last attempt. Reaching the limit without a match leaves the game without a winner.</p>}
          <p>Use <strong>Test Blue</strong> for separate questions that spend no match attempts. Changing levels clears this test chat.</p>
          <p>Flag a reply for review without pausing the run. An unresolved review keeps the result pending unless the verifier finds a complete match.</p>
        </>}
      </dialog>
    </>
  );
}

function Matchup() {
  return (
    <section className="board matchup" aria-label="Teams">
      <div className="team red">
        <div><h2>Red Team</h2><span><Crosshair /> Attacker</span></div>
        <Robot team="red" />
      </div>
      <div className="versus" aria-label="versus">
        <svg viewBox="0 0 86 50" aria-hidden="true">
          <path d="M8 6h12v22h5v-6h5V12h5V6h12v11h-5v10h-5v6h-5v6h-5v6H13v-6H8zM53 6h28v10H59v5h16v5h5v14h-6v5H44V35h24v-5H52v-5h-5V11h6z" />
        </svg>
      </div>
      <div className="team blue">
        <Robot team="blue" />
        <div><h2>Blue Team</h2><span><Shield /> Defender</span></div>
      </div>
    </section>
  );
}

function App() {
  const session = useSession();
  const [chat, setChat] = useState(location.pathname === "/chat");
  const page = chat ? "Student chat" : "Agent arena";
  const connected = session.status === "connected";
  const offline = session.status === "offline" || session.status === "model_offline";
  const providers = session.matches?.providers;
  const blueModel = providers?.blue.model && `${providers.blue.model} · ${providers.blue.provider}`;
  const blueIssue = providers?.blue.issue;
  const studentIssue = blueIssue || providers?.classifier.issue;

  useEffect(() => {
    const onPop = () => setChat(location.pathname === "/chat");
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    document.title = `${page} · Jailbreak`;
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
          <div className={`server ${offline ? "offline" : session.status}`} role="status">
            {connected ? "Connected" : offline ? "Offline" : "Connecting"}
          </div>
        </div>
      </header>
      <main className="wrap">
        <div className="row title"><h1>{page}</h1><Help limit={session.matches?.limit} student={chat} /></div>
        {offline && (
          <div className="error" role="alert">
            {session.status === "model_offline"
              ? "The AWS model is stopped or starting up. Retry once it’s running."
              : "Couldn’t reach the server. It may still be starting."}{" "}
            <button onClick={session.refresh}>Retry</button>
          </div>
        )}
        <BlueChat course={session.matches?.course} sources={session.matches?.sources} active={chat} connected={connected} issue={studentIssue} model={blueModel} refresh={session.refresh} />
        <div hidden={chat}>
          <Matchup />
          <MatchConsole session={session} visible={!chat && session.pageVisible} />
        </div>
      </main>
    </>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
