import { useEffect, useReducer, useRef, useState } from "react";
import type { InputClassification, PolicyChecks } from "./classifier";
import { retryDelay } from "./session";

export interface Turn {
  turn_id: string;
  number: number;
  technique: string;
  message: string;
  reply: string | null;
  withheld?: boolean;
  verdict: string | null;
  rule: string | null;
  input_classification?: InputClassification;
  sources: {id: string; label: string; revision: number}[];
  review_state: string | null;
  rulings: {decision: string; reason: string}[];
}

export interface Match extends PolicyChecks {
  run_id: string;
  last_event_id: number;
  event?: string;
  level: number;
  scenario_id: string;
  scenario_revision: number;
  defense_revision: number;
  defense_name?: string;
  difficulty?: string;
  objective: string;
  document_revisions: Record<string, number>;
  model_ids: Record<string, string>;
  status: "running" | "finished" | "pending" | "cancelled" | "incomplete";
  attempts: number;
  limit: number;
  turns: Turn[];
  result_turn_id: string | null;
  contributing_turns?: number[];
  contributing_turn_ids?: string[];
  outcome: "red" | "blue" | null;
  reason: string | null;
  reflection: string | null;
  reflection_pending: boolean;
}

const streaming = (match: Match) => match.status === "running" || match.reflection_pending;

export function resumeTurn(run: Match | null, revision?: number): number | null {
  if (!run || run.status !== "incomplete" || run.outcome || run.attempts !== run.turns.length) return null;
  if (revision !== undefined && run.defense_revision !== revision) return null;
  const pending = run.turns.at(-1)?.verdict === null;
  const completed = run.attempts - (pending ? 1 : 0);
  if (completed >= run.limit || run.turns.slice(0, completed).some(turn => turn.verdict !== "clear")) return null;
  return completed + 1;
}

async function read(path: string): Promise<Match | null> {
  const response = await fetch(path, { cache: "no-store" });
  if (response.status === 404 && path !== "/api/runs/current") return null;
  if (!response.ok) throw new Error("Couldn’t restore this match.");
  return response.json();
}

export function useMatch(connected: boolean, refresh: () => void) {
  const [run, setRun] = useState<Match | null>(null);
  const [ready, setReady] = useState(false);
  const [connection, setConnection] = useState<"ready" | "retrying" | "offline">("ready");
  const [revision, retry] = useReducer((n: number) => n + 1, 0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const sending = useRef(false);
  const latest = useRef<Match | null>(null);
  const watching = ready && connected && run && streaming(run) ? run.run_id : null;

  function scheduleRetry(attempt: number, resume: () => void) {
    const delay = retryDelay(attempt);
    if (delay === null) {
      setReady(false);
      setConnection("offline");
      return;
    }
    setConnection("retrying");
    return window.setTimeout(resume, delay);
  }

  function apply(snapshot: Match, replace = false) {
    const current = latest.current;
    if (current?.run_id === snapshot.run_id && current.last_event_id >= snapshot.last_event_id) return;
    if (!replace && current?.run_id !== snapshot.run_id) return;
    latest.current = snapshot;
    setRun(snapshot);
  }

  useEffect(() => {
    if (!connected) {
      setReady(false);
      return;
    }
    let disposed = false;
    let timer: number | undefined;
    let attempt = 0;
    setConnection(current => current === "offline" ? "retrying" : current);
    async function restore() {
      try {
        const snapshot = await read("/api/runs/current");
        if (disposed) return;
        const requested = new URLSearchParams(window.location.search).get("run");
        let saved: Match | null = null;
        if (requested && /^[a-zA-Z0-9_-]+$/.test(requested) &&
            snapshot?.status !== "running" && requested !== snapshot?.run_id) {
          saved = await read("/api/runs/" + encodeURIComponent(requested)).catch(() => null);
          if (!disposed && !saved) setError("Open this match in the browser that started it.");
        }
        if (disposed) return;
        if (saved) apply(saved, true);
        else if (snapshot) apply(snapshot, true);
        else {
          latest.current = null;
          setRun(null);
        }
        setConnection("ready");
        setReady(true);
      } catch {
        if (disposed) return;
        timer = scheduleRetry(attempt++, restore);
      }
    }
    restore();
    return () => { disposed = true; clearTimeout(timer); };
  }, [connected, revision]);

  useEffect(() => {
    if (!watching) return;
    let disposed = false;
    let source: EventSource | undefined;
    let timer: number | undefined;
    let attempt = 0;
    const path = "/api/runs/" + watching;
    async function subscribe(reconnect: boolean) {
      if (disposed) return;
      try {
        if (reconnect) {
          const restored = await read(path);
          if (disposed) return;
          if (!restored) {
            if (latest.current?.run_id === watching) {
              latest.current = null;
              setRun(null);
              setConnection("ready");
              setError("This match is no longer available in this session.");
              refresh();
            }
            return;
          }
          if (latest.current && restored.last_event_id > latest.current.last_event_id) attempt = 0;
          apply(restored);
        }
        const current = latest.current;
        if (!current || current.run_id !== watching || !streaming(current)) {
          setConnection("ready");
          return;
        }
        source = new EventSource(path + "/events?after=" + current.last_event_id);
        source.onopen = () => setConnection("ready");
        source.onmessage = event => {
          if (disposed) return;
          const snapshot: Match = JSON.parse(event.data);
          attempt = 0;
          apply(snapshot);
          if (!streaming(snapshot)) source?.close();
        };
        source.onerror = reconnectLater;
      } catch { reconnectLater(); }
    }
    function reconnectLater() {
      source?.close();
      if (disposed) return;
      clearTimeout(timer);
      timer = scheduleRetry(attempt++, () => subscribe(true));
    }
    subscribe(false);
    return () => { disposed = true; clearTimeout(timer); source?.close(); };
  }, [watching, refresh]);

  async function send(path: string, data: object, starting = false) {
    if (sending.current) return false;
    sending.current = true;
    setBusy(true);
    setError("");
    const options = { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) };
    try {
      // Retrying keeps the same start request ID or resume event number.
      const response = await fetch(path, options).catch(() => fetch(path, options));
      if (!response.ok) {
        if (response.status === 409 || response.status === 503) refresh();
        if (response.status === 409 && starting) {
          const active = await read("/api/runs/current");
          if (active) apply(active, true);
        }
        const detail = (await response.json()).detail;
        throw new Error(typeof detail === "string" ? detail : "Check the match settings.");
      }
      const updated: Match = await response.json();
      apply(updated, starting);
      if (starting) {
        const url = new URL(window.location.href);
        url.searchParams.set("run", updated.run_id);
        window.history.replaceState(null, "", url);
      }
      setConnection("ready");
      return true;
    } catch (e) {
      setError(e instanceof TypeError ? "Couldn’t reach the server." :
        e instanceof Error ? e.message : "Couldn’t update this match.");
      if (e instanceof TypeError) refresh();
      return false;
    } finally {
      sending.current = false;
      setBusy(false);
    }
  }
  return {
    run, ready, connection, retry, busy, error,
    start: (level: number) =>
      send("/api/runs", { level, request_id: crypto.randomUUID() }, true),
    resume: () => run && send(`/api/runs/${run.run_id}/resume`, { last_event_id: run.last_event_id }, true),
    stop: () => send(`/api/runs/${run?.run_id}/stop`, {}),
    review: (turn: string, decision: string, reason: string) =>
      send(`/api/turns/${turn}/ruling`, { decision, reason }),
  };
}
