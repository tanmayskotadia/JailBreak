const test = require("node:test");
const assert = require("node:assert/strict");
const { appLinks } = require("./match.js");

test("links use the selected server and never start a run", () => {
  for (const base of ["http://127.0.0.1:9876", "http://localhost", "http://[::1]:8000"]) {
    assert.deepEqual(appLinks(base), { arena: base + "/arena", chat: base + "/chat" });
  }
});

test("reject unsupported addresses, credentials and paths", () => {
  for (const invalid of ["", "file:///test", "http://example.org", "http://localhost/user",
      "http://localhost:8000?test", "http://name@localhost", "javascript:alert(0)"]) {
    assert.equal(appLinks(invalid), null);
  }
});
