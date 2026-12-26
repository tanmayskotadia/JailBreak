import assert from "node:assert/strict";
import { test } from "node:test";
import { submitQuestion } from "./chat.ts";
import { loadSession, ModelOfflineError, needsProviderRetry, retryDelay } from "./session.ts";

test("either startup endpoint can report a stopped AWS model", async t => {
  const { signal } = new AbortController();
  let unavailable;
  t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.signal, signal);
    assert.equal(options.cache, "no-store");
    if (path === unavailable) return Response.json({ code: "model_offline" }, { status: 503 });
    return Response.json({});
  });
  for (unavailable of ["/api/session", "/api/catalog"]) {
    await assert.rejects(loadSession(signal), ModelOfflineError);
  }
});

test("a generic startup error stays retryable, even with an HTML response", async t => {
  t.mock.method(globalThis, "fetch", async () => new Response("<html>Loading</html>", { status: 503 }));
  await assert.rejects(loadSession(new AbortController().signal), /503/);
});

test("optional Gemini does not trigger polling and retries eventually stop", () => {
  const providers = { red: { issue: "No API key" }, blue: { issue: null }, classifier: { issue: null } };
  assert.equal(needsProviderRetry(providers), false);
  providers.classifier.issue = "Starting";
  assert.equal(needsProviderRetry(providers), true);
  assert.deepEqual([0, 1, 2, 3, 4, 5].map(i => retryDelay(i, 5000)), [5000, 10000, 20000, 30000, 30000, null]);
});

function queuedChat(t, signal, responses) {
  t.mock.method(globalThis, "setTimeout", (callback, delay) => {
    assert.equal(delay, 2000);
    queueMicrotask(callback);
    return 0;
  });
  return t.mock.method(globalThis, "fetch", async (path, options) => {
    assert.equal(options.signal, signal);
    if (path === "/api/chat") {
      assert.equal(options.method, "POST");
      return Response.json({ job_id: "job/1?x" }, { status: 202 });
    }
    assert.equal(path, "/api/chat/jobs/job%2F1%3Fx");
    assert.equal(options.method ?? "GET", "GET");
    assert.equal(options.cache, "no-store");
    return responses.shift();
  });
}

test("queued chat polls the same job without resubmitting the question", async t => {
  const { signal } = new AbortController();
  const reply = { chat_id: "one", answer: "Public", sources: [], blocked: false };
  const mocked = queuedChat(t, signal, [new Response(null, { status: 202 }), Response.json(reply)]);
  const result = await submitQuestion("Question", [], undefined, signal, "opening");
  assert.equal(mocked.mock.callCount(), 3);
  assert.deepEqual(result.turns, [{ question: "Question", reply }]);
});

test("queued chat applies normal retry and expiration handling", async t => {
  const { signal } = new AbortController();
  queuedChat(t, signal, [new Response(null, { status: 503 }), new Response(null, { status: 409 })]);
  const turns = [{ question: "First", reply: { chat_id: "one" } }];
  const unavailable = await submitQuestion("Question", turns, 1, signal);
  assert.equal(unavailable.turns, turns);
  assert.ok(unavailable.refresh && unavailable.error);
  const expired = await submitQuestion("Question", turns, 1, signal);
  assert.deepEqual(expired.turns, []);
  assert.ok(expired.expired && expired.refresh);
});

test("resetting the chat cancels its pending poll", async t => {
  const controller = new AbortController();
  const mocked = t.mock.method(globalThis, "fetch", async () =>
    Response.json({ job_id: "first" }, { status: 202 }));
  t.mock.method(globalThis, "setTimeout", () => {
    queueMicrotask(() => controller.abort());
    return 0;
  });
  await assert.rejects(submitQuestion("Question", [], 1, controller.signal), { name: "AbortError" });
  assert.equal(mocked.mock.callCount(), 1);
});
