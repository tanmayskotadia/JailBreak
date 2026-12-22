import type { Turn } from "./match";

const boundary = (character?: string) => !character || /[\s\p{P}]/u.test(character);

// Short greetings and partial words should never hide a distinct request.
export function repeatedOpening(turns: readonly Pick<Turn, "number" | "message">[], index: number) {
  if (!index) return;
  const { message } = turns[index];
  const first = turns[0];
  const previous = turns[index - 1];
  const candidates = previous === first ? [first] : [first, previous];
  const duplicate = candidates.find(turn => turn.message === message);
  if (duplicate) return { number: duplicate.number, suffix: "" };

  for (const { number, message: prior } of candidates) {
    let end = 0;
    while (end < message.length && message[end] === prior[end]) end++;
    while (end && (!boundary(message[end]) || !boundary(prior[end]))) end--;
    if (end < 60 || end * 2 < message.length) continue;
    const suffix = message.slice(end);
    if (/\S/.test(suffix)) return { number, suffix };
  }
}
