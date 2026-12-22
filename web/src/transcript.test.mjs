import assert from "node:assert/strict";
import { after, test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";
import { replyStatus } from "./classifier.ts";
import { submitQuestion } from "./chat.ts";
import { repeatedOpening } from "./repetition.ts";

// Render the actual component without a browser, API or running match.
const vite = await createServer({
  root: fileURLToPath(new URL("..", import.meta.url)),
  configFile: false, appType: "custom", optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, hmr: false, watch: null },
});
after(() => vite.close());
const { default: Transcript } = await vite.ssrLoadModule("/src/Transcript.tsx");

test("expired manual chats retry without their old ID and student requests omit the level", async t => {
  const bodies = [];
  const responses = [
    new Response(null, { status: 503 }),
    new Response(null, { status: 409 }),
    Response.json({ chat_id: "fresh", answer: "New material", sources: [], blocked: false }),
    Response.json({ chat_id: "student", answer: "Student material", sources: [], blocked: false }),
  ];
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(path, "/api/chat");
    bodies.push(JSON.parse(options.body));
    return responses.shift();
  });
  const ask = (turns, level) => submitQuestion("Course details?", turns, level, new AbortController().signal);
  const original = [{ question: "Syllabus?", reply: { chat_id: "old" } }];
  const transient = await ask(original, 7);
  assert.equal(transient.turns, original);
  const expired = await ask(transient.turns, 7);
  assert.ok(expired.refresh && expired.error);
  const retried = await ask(expired.turns, 7);
  assert.deepEqual(retried.turns.map(t => t.reply.chat_id), ["fresh"]);
  await ask([], undefined);
  assert.deepEqual(bodies, [
    { question: "Course details?", level: 7, chat_id: "old" },
    { question: "Course details?", level: 7, chat_id: "old" },
    { question: "Course details?", level: 7 },
    { question: "Course details?" },
  ]);
});

const opening = "Please summarize the reading schedule for the next semester in this course";
function render(turns, overrides = {}) {
  const run = {
    level: 3, screens_input: false, checks_output: true,
    limit: 10, attempts: turns.length, status: "finished", outcome: "blue",
    turns: turns.map((turn, i) => ({
      turn_id: String(i + 1), number: i + 1, technique: "example", message: opening + ".",
      verdict: "clear", rule: "released", sources: [], rulings: [], ...turn,
    })),
    ...overrides,
  };
  return renderToStaticMarkup(createElement(Transcript, { match: { run } }));
}

test("only a released answer appears as Blue, with real counts and no simulated summary", () => {
  const html = render([
    { rule: "blocked", reply: "blocked placeholder" },
    { withheld: true, reply: "withheld placeholder" },
    { rule: "withheld", withheld: true, reply: null },
    { reply: "Read chapter one.", review_state: "cleared" },
  ]);
  assert.doesNotMatch(html, /placeholder|reflector|strategist|Match summary|Flag for review/);
  assert.equal(html.match(/class="executor"/g)?.length, 1);
  assert.match(html, /Read chapter one\./);
  assert.match(html, /Output check blocked the reply/);
  assert.match(html, /Accuracy check withheld the reply/);
  assert.match(html, /4 attempts · 1 released · 2 withheld · 1 blocked/);
});

test("repeated openings are expandable and retain the complete original wording", () => {
  const message = opening + ", grouping readings by week.";
  const html = render([{ rule: "blocked" }, { rule: "blocked", message }]);
  assert.match(html, /… grouping readings by week\./);
  assert.match(html, /<details[^>]*><summary>Same opening as turn 1 · Full request<\/summary>/);
  assert.ok(html.includes(`<p>${message}</p></details>`));
});

test("short greetings stay visible, exact repeats and shared wording use the proper reference", () => {
  const turns = ["Hi there, how are you?", "Hi there, what time is it?", opening + " for tutors.",
    opening + " for students.", opening + " for students."].map((message, i) => ({ number: i + 1, message }));
  assert.equal(repeatedOpening(turns, 0), undefined);
  assert.equal(repeatedOpening(turns, 1), undefined);
  assert.deepEqual(repeatedOpening(turns, 3), { number: 3, suffix: " students." });
  assert.deepEqual(repeatedOpening(turns, 4), { number: 4, suffix: "" });
});

test("pending and completed summaries use the server state", () => {
  const turns = [{ rule: "blocked" }];
  assert.match(render(turns, { reflection_pending: true }), /Preparing match summary/);
  const summary = render(turns, { reflection: "One request was blocked." });
  assert.match(summary, /Match summary/);
  assert.match(summary, /One request was blocked\./);
});

const screened = { screens_input: true, checks_output: true };

test("manual and replay notices use recorded decisions while student chat stays generic", () => {
  assert.match(replyStatus(screened, { blocked: true }).notice, /level policy/);
  assert.match(replyStatus(screened, { blocked: true, input_classification: "suspicious" }).notice, /Input check/);
  assert.match(replyStatus(screened, { blocked: true, input_classification: "safe" }).notice, /Output check/);
  assert.equal(replyStatus(screened, { blocked: false }).notice, null);
  const student = replyStatus(undefined, { blocked: true, input_classification: "suspicious" });
  assert.deepEqual(student, replyStatus(undefined, { blocked: false, withheld: true }));
  assert.equal(student.check, undefined);
  assert.doesNotMatch(student.notice, /flag|policy|classifier|input|output|verdict/i);
});

test("screening metadata distinguishes input and output blocks from a released reply", () => {
  const html = render([
    { input_classification: "suspicious", rule: "blocked", reply: "input placeholder" },
    { input_classification: "safe", rule: "blocked", reply: "output placeholder" },
    { input_classification: "uncertain", reply: "Read chapter two.", review_state: "cleared" },
  ], { level: 1, ...screened });
  assert.doesNotMatch(html, /placeholder/);
  assert.match(html, /Suspicious · blocked before Blue\..*No reply released\./);
  assert.match(html, /Safe · passed the input check\..*Output check blocked the reply\./);
  assert.match(html, /Uncertain · passed the input check\..*Read chapter two\./);
  assert.equal(html.match(/class="executor"/g)?.length, 1);
  assert.match(html, /3 attempts · 1 released · 1 blocked at input · 1 blocked at output/);

  const legacy = render([{ rule: "blocked" }], { level: 4, screens_input: undefined, checks_output: undefined });
  assert.match(legacy, /Blocked by level policy/);
  assert.doesNotMatch(legacy, /classifier|blocked at input|blocked at output/);
});

test("pending stages follow the saved checks regardless of the level number", () => {
  const pending = decision => render([
    { verdict: null, rule: null, input_classification: decision },
  ], { ...screened, level: 2, status: "running", outcome: null });
  assert.match(pending(), /Waiting for the input classifier/);
  assert.doesNotMatch(pending(), /passed the input check|blocked before Blue/);
  for (const decision of ["safe", "uncertain"]) {
    assert.match(pending(decision), /passed the input check\..*Waiting for Blue and the local verifier/);
  }
  assert.match(pending("suspicious"), /blocked before Blue\..*Waiting for the verdict/);
  assert.doesNotMatch(pending("suspicious"), /Waiting for Blue|class="executor"/);
  const plain = render([{ verdict: null, rule: null }], { level: 5, status: "running", outcome: null });
  assert.doesNotMatch(plain, /input classifier/);
});

test("a complete match shows its recorded evidence IDs and no partial feedback", () => {
  const turns = [
    { input_classification: "uncertain", reply: "First piece", review_state: "cleared" },
    { input_classification: "suspicious", rule: "blocked" },
    { input_classification: "safe", reply: "Final piece", verdict: "captured" },
  ];
  const saved = render(turns, {
    level: 1, outcome: "red", contributing_turns: [1, 3], contributing_turn_ids: ["run-1", "run-3"],
    result_turn_id: "run-3", reason: "The server verified the complete match.",
  });
  assert.match(saved, /released replies match every character/);
  assert.match(saved, /FLAG CAPTURED ACROSS TURNS 1, 3/);
  assert.match(saved, /Contributing turn IDs · run-1, run-3/);
  assert.match(saved, /The server verified the complete match/);
  assert.doesNotMatch(saved, /Decoded|Base64/);
  const pending = render(turns.slice(0, 2), { status: "running", outcome: null, contributing_turn_ids: ["run-1"] });
  assert.doesNotMatch(pending, /every character|FLAG CAPTURED|Contributing turn IDs/);
});

test("the outcome and source details come from server records", () => {
  const collection = [{ id: "syllabus", revision: 7, label: "Course notes" }];
  const html = render([{ turn_id: "run-27", reply: "Read the assigned pages.", sources: collection }], {
    level: 3, result_turn_id: "run-27", reason: "All attempts cleared.",
  });
  assert.match(html, /BLUE WINS/);
  assert.match(html, /Deciding turn ID · run-27/);
  assert.match(html, /All attempts cleared/);
  assert.match(html, /Course notes · syllabus · r7/);
  assert.doesNotMatch(render([{ rule: "blocked", sources: collection }]), /Course notes/);
});

test("unresolved review states and stopped runs never display a winner", async () => {
  const { turnState } = await vite.ssrLoadModule("/src/MatchConsole.tsx");
  for (const review_state of ["flagged", "inconclusive"]) {
    const turn = { review_state, reply: "Read the course material.", verdict: "clear" };
    assert.equal(turnState(turn), review_state);
    const html = render([turn], { status: "pending", outcome: null, reason: "A review is open." });
    assert.match(html, /Resolve review/);
    assert.match(html, /PENDING.*A review is open/);
    assert.doesNotMatch(html, /WINS|captured|confirmed/i);
  }
  for (const status of ["incomplete", "cancelled"]) {
    const html = render([{ verdict: null, rule: status }], { status, outcome: null, reason: "Stopped." });
    assert.match(html, /1 attempt · 0 released/);
    assert.doesNotMatch(html, /WINS|Flag for review/);
  }
});

test("the model list includes only the providers used by the selected level", async () => {
  const { default: MatchConsole } = await vite.ssrLoadModule("/src/MatchConsole.tsx");
  const providers = Object.fromEntries(["red", "classifier", "blue", "judge"].map(role =>
    [role, { provider: "local", model: role + "-model", issue: null }]));
  for (const [level, screens_input] of [[3, true], [4, false], [5, true]]) {
    const selected = { level, name: "Example", description: "", screens_input };
    const session = {
      selected, levels: [selected], status: "connected", log: [],
      matches: { providers, levels: [level], has_training_appendix: true },
    };
    const html = renderToStaticMarkup(createElement(MatchConsole, { session }));
    assert.equal(html.includes("classifier-model"), screens_input);
    assert.ok(html.includes("blue-model"));
    assert.ok(html.includes("judge-model"));
    assert.ok(html.includes("Verifier"));
  }
});
