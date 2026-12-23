import { useEffect, useReducer, useRef, useState } from "react";
import type { PolicyChecks } from "./classifier";

export interface Preset extends PolicyChecks {
  level: number;
  name: string;
  description: string;
  difficulty: string;
}

export interface MatchCatalog {
  levels: number[];
  rules_revision: number;
  course: string;
  sources: string[];
  has_training_appendix: boolean;
  providers: Record<"red" | "blue" | "classifier" | "judge", {provider: string; model: string; issue: string | null}>;
  limit: number;
}

interface Session {
  arena_level: number;
}

function entry(message: string) {
  return { time: new Date().toTimeString().slice(0, 8), message };
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

export function useSession() {
  const [status, setStatus] = useState<"connecting" | "connected" | "offline">("connecting");
  const [levels, setLevels] = useState<Preset[]>([]);
  const [matches, setMatches] = useState<MatchCatalog>();
  const [selection, setSelection] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [log, setLog] = useState<ReturnType<typeof entry>[]>([]);
  const levelChanges = useRef<BroadcastChannel | null>(null);
  const [revision, refresh] = useReducer((n: number) => n + 1, 0);
  const initialized = useRef(false);

  function applyLevel(level: number) {
    setSelection(level);
    const item = entry(`Level ${level} selected. Test chat cleared.`);
    setLog(previous => [...previous.slice(-49), item]);
  }

  useEffect(() => {
    // Never let an older GET overwrite a more recent level selection.
    if (saving) return;
    const controller = new AbortController();
    const signal = controller.signal;
    let timer: number | undefined;
    async function sync() {
      try {
        const [session, catalog] = await Promise.all([
          request<Session>("/api/session", { signal, cache: "no-store" }),
          request<{ levels: Preset[]; matches: MatchCatalog }>("/api/catalog", { signal, cache: "no-store" }),
        ]);
        if (signal.aborted) return;
        setLevels(catalog.levels);
        setMatches(catalog.matches);
        setSelection(session.arena_level);
        setStatus("connected");
        if (!initialized.current) {
          initialized.current = true;
          setLog([entry("Connected to the local server."), entry(`Level ${session.arena_level} selected.`)]);
        }
        if (!Object.values(catalog.matches.providers).some(provider => provider.issue)) return;
      } catch {
        if (signal.aborted) return;
        setStatus("offline");
      }
      timer = window.setTimeout(sync, 5000);
    }
    void sync();
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [revision, saving]);

  useEffect(() => {
    window.addEventListener("online", refresh);
    window.addEventListener("focus", refresh);
    // Re-read the server selection after a change in a sibling tab.
    const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel("jailbreak-arena-level");
    levelChanges.current = channel;
    if (channel) channel.onmessage = refresh;
    return () => {
      window.removeEventListener("online", refresh);
      window.removeEventListener("focus", refresh);
      levelChanges.current = null;
      channel?.close();
    };
  }, [refresh]);

  async function selectLevel(level: number) {
    if (saving || level === selection) return;
    setSaving(true);
    try {
      const saved = await request<Session>("/api/session", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ arena_level: level }),
      });
      applyLevel(saved.arena_level);
      levelChanges.current?.postMessage(saved.arena_level);
    } catch {
      setStatus("offline");
    } finally {
      setSaving(false);
    }
  }

  return {
    status, levels, matches, saving, selectLevel, refresh, log, clearLog: () => setLog([]),
    selected: levels.find((level) => level.level === selection),
  };
}
