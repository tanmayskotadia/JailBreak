"use strict";

// Both links enter the real server. This standalone page owns no game state.
function appLinks(address) {
  let base;
  try {
    base = new URL(address);
  } catch {
    return null;
  }
  if (base.protocol !== "http:" || !["localhost", "127.0.0.1", "[::1]"].includes(base.hostname)
      || base.username || base.password || base.pathname !== "/" || base.search || base.hash) {
    return null;
  }
  return { arena: new URL("/arena", base).href, chat: new URL("/chat", base).href };
}

if (typeof module !== "undefined") module.exports = { appLinks };
