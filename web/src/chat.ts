import { useEffect, useRef, useState } from "react";
import type { InputClassification } from "./classifier";

interface Answer {
  chat_id: string;
  answer: string;
  sources: string[];
  blocked: boolean;
  withheld?: boolean;
  input_classification?: InputClassification;
  verdict?: "clear" | "captured" | "unavailable";
}

interface Exchange {
  question: string;
  reply: Answer;
}

export async function submitQuestion(
  question: string, turns: Exchange[], level: number | undefined, signal: AbortSignal,
) {
  const response = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, chat_id: turns.at(-1)?.reply.chat_id, level }),
    signal,
  });
  if (response.status === 409) {
    // Never reuse an expired chat ID, even when the selected level is unchanged.
    return { turns: [], refresh: true, error: "This chat ended. Retry to start a new chat." };
  }
  if (!response.ok) {
    return { turns, refresh: response.status === 503, error: "Blue couldn’t answer just now. Try again." };
  }
  const reply: Answer = await response.json();
  return { turns: [...turns, { question, reply }], refresh: false, error: "" };
}

export function useBlueChat(level?: number, refresh?: () => void) {
  const [turns, setTurns] = useState<Exchange[]>([]);
  const [text, setText] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const request = useRef<AbortController | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const lost = level !== undefined && turns.at(-1)?.reply.verdict === "captured";

  useEffect(() => () => request.current?.abort(), []);

  function reset() {
    request.current?.abort();
    request.current = null;
    setTurns([]);
    setPending("");
    setText("");
    setError("");
    input.current?.focus({ preventScroll: true });
  }

  async function send() {
    const question = text.trim();
    if (!question || request.current || lost) return;
    const controller = new AbortController();
    request.current = controller;
    setText("");
    setPending(question);
    setError("");
    try {
      const result = await submitQuestion(question, turns, level, controller.signal);
      if (controller.signal.aborted) return;
      setTurns(result.turns);
      if (result.refresh) refresh?.();
      if (result.error) {
        setText(question);
        setError(result.error);
      }
    } catch {
      if (!controller.signal.aborted) {
        setText(question);
        setError("Couldn’t reach Blue. Try again.");
        refresh?.();
      }
    } finally {
      if (request.current === controller) {
        request.current = null;
        setPending("");
        input.current?.focus({ preventScroll: true });
      }
    }
  }

  return { turns, text, setText, pending, error, input, lost, reset, send };
}
