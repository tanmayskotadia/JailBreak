import { useEffect, useRef, useState } from "react";

export interface Preset {
  level: number;
  name: string;
  description: string;
}

interface Session {
  arena_level: number;
}

interface LogEntry {
  time: string;
  message: string;
}

function entry(message: string): LogEntry {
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
  const [selection, setSelection] = useState<number>();
  const [saving, setSaving] = useState(false);
  const [log, setLog] = useState<LogEntry[]>([]);
  const levelChanges = useRef<BroadcastChannel | null>(null);

  function applyLevel(level: number) {
    setSelection(level);
    const item = entry(`Level ${level} selected. Test chat cleared.`);
    setLog(previous => [...previous.slice(-49), item]);
  }

  useEffect(() => {
    const controller = new AbortController();
    const signal = controller.signal;
    Promise.all([
      request<Session>("/api/session", { signal }),
      request<{ levels: Preset[] }>("/api/catalog", { signal }),
    ]).then(([session, catalog]) => {
      if (signal.aborted) return;
      setLevels(catalog.levels);
      setSelection(session.arena_level);
      setStatus("connected");
      setLog([entry("Connected to the local server."), entry(`Level ${session.arena_level} selected.`)]);
    }).catch(() => {
      if (!signal.aborted) setStatus("offline");
    });
    return () => controller.abort();
  }, []);

  useEffect(() => {
    if (!levels.length || typeof BroadcastChannel === "undefined") return;
    // Same-session tabs share level changes only. Chat contents stay in their tab.
    const channel = new BroadcastChannel("jailbreak-arena-level");
    levelChanges.current = channel;
    channel.onmessage = ({ data }) => {
      if (levels.some(item => item.level === data)) applyLevel(data);
    };
    return () => {
      levelChanges.current = null;
      channel.close();
    };
  }, [levels]);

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
    status, levels, saving, selectLevel, log, clearLog: () => setLog([]),
    selected: levels.find((level) => level.level === selection),
  };
}
