import assert from "node:assert/strict";
import test from "node:test";
import { pathFor, readRoute } from "../src/navigation.ts";

test("the home page may resume a chat while New chat opens a blank one", () => {
  assert.deepEqual(readRoute("/"), { page: { kind: "Chat" } });
  assert.deepEqual(readRoute("/chat"), { page: { kind: "Chat" }, chatId: null });
  assert.equal(pathFor({ kind: "Chat" }), "/chat");
});

test("saved threads including legacy history round-trip as a single URL segment", () => {
  for (const id of ["previous", "thread-123", "test ?#%"]) {
    const page = { kind: "Chat" };
    const path = pathFor(page, id);
    assert.equal(path, "/chat/" + encodeURIComponent(id));
    assert.deepEqual(readRoute(path), { page, chatId: id });
  }
});

test("utility URLs restore the selected article and omit the active chat ID", () => {
  for (const [path, page] of [
    ["/knowledge-base", { kind: "Knowledge Base", slug: "" }],
    ["/knowledge-base/123-player", { kind: "Knowledge Base", slug: "123-player" }],
    ["/sync-logs", { kind: "Sync Logs" }],
  ]) {
    assert.equal(pathFor(page, "previous"), path);
    assert.deepEqual(readRoute(path), { page });
  }
});

test("malformed path segments do not select a thread or an article", () => {
  for (const key of ["%E0%A4", "bad%2Fid", "%5C", "%2E%2E"]) {
    assert.equal(readRoute("/chat/" + key).chatId, null);
    assert.equal(readRoute("/knowledge-base/" + key).page.slug, "");
  }
});
