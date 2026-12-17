import assert from "node:assert/strict";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { runnerImport } from "vite";

const path = fileURLToPath(new URL("../src/api/streamChat.ts", import.meta.url));
const { module } = await runnerImport(path, { configFile: false });
const { streamChat } = module;

test("article fragments need a trusted source and keep the original section ID", async () => {
  const { sourceURL } = await import("../src/api/index.ts");
  const article = "https://support.optisigns.com/hc/en-us/articles/360051014713";
  const section = "#CreatingAYouTubeApp";
  assert.equal(sourceURL(section, article), article + section);
  assert.equal(sourceURL("#Use%20Cases", article), article + "#Use%20Cases");
  assert.equal(
    sourceURL("./42#Setup", article),
    "https://support.optisigns.com/hc/en-us/articles/42#Setup",
  );
  assert.equal(
    sourceURL("../help", article),
    "https://support.optisigns.com/hc/en-us/help",
  );
  assert.equal(sourceURL("https://evil.com/link", article), undefined);
  assert.equal(sourceURL(section), undefined);
  assert.equal(sourceURL(section, "https://evil.com"), undefined);
  assert.equal(sourceURL(section, "http://support.optisigns.com"), undefined);
  assert.equal(sourceURL("//evil.com", article), undefined);
  assert.equal(sourceURL("javascript:alert(1)", article), undefined);
  assert.equal(sourceURL("/hc/a", article), "https://support.optisigns.com/hc/a");
});

function event(kind, data) {
  return `event: ${kind}\r\ndata: ${JSON.stringify(data)}\r\n\r\n`;
}

const verifying = event("status", { phase: "verifying" });
const verified = event("status", { phase: "verified" });
const draft = event("delta", { text: "Unverified claim" });
const final = {
  content_markdown: "Final answer",
  citations: [{ slug: "display", title: "Display", url: "/display" }],
};

function serve(t, frames, { splitBytes = false } = {}) {
  const bytes = new TextEncoder().encode(frames.join(""));
  const body = new ReadableStream({
    start(controller) {
      // Split both an SSE frame and a UTF-8 character across network reads.
      if (splitBytes) {
        for (const byte of bytes) controller.enqueue(Uint8Array.of(byte));
      } else {
        controller.enqueue(bytes);
      }
      controller.close();
    },
  });
  t.mock.method(
    globalThis,
    "fetch",
    async () =>
      new Response(body, { headers: { "Content-Type": "text/event-stream" } }),
  );
}

test("only verified text reaches the preview and done supplies the saved answer", async (t) => {
  serve(
    t,
    [
      ": connected\n\n",
      draft,
      verifying,
      draft,
      verified,
      event("delta", { text: "Xin " }),
      event("delta", { text: "chào" }),
      event("done", final),
    ],
    { splitBytes: true },
  );
  const previews = [];
  const signal = new AbortController().signal;
  const result = await streamChat("Hi", [], signal, (progress) =>
    previews.push(progress),
  );
  assert.deepEqual(previews, [
    { phase: "verifying" },
    { phase: "verified", content: "Xin " },
    { phase: "verified", content: "Xin chào" },
  ]);
  assert.deepEqual(result, final);
});

test("a retry after a dropped stream waits for done on a legacy server", async (t) => {
  serve(t, [verified, event("delta", { text: "Partial answer" })]);
  const previews = [];
  const signal = new AbortController().signal;
  await assert.rejects(
    streamChat("Hi", [], signal, (progress) => previews.push(progress)),
    Error,
  );
  assert.deepEqual(previews, [{ phase: "verified", content: "Partial answer" }]);

  serve(t, [draft, event("done", final)]);
  const retry = new AbortController().signal;
  const result = await streamChat("Hi", [], retry, assert.fail);
  assert.deepEqual(result, final);
});

test("an unverified reply cannot become a model turn", async (t) => {
  serve(t, [
    draft,
    event("done", { status: "unverified", content_markdown: "", citations: [] }),
  ]);
  await assert.rejects(streamChat("How?", [], new AbortController().signal, assert.fail));
});

test("a conversational reply needs no citation or verified preview", async (t) => {
  const reply = { content_markdown: "Bạn muốn hỏi gì về OptiSigns?", citations: [] };
  serve(t, [event("done", reply)]);
  const result = await streamChat("lolo", [], new AbortController().signal, assert.fail);
  assert.deepEqual(result, reply);
});

test("an interrupted legacy reply never reaches the preview", async (t) => {
  serve(t, [draft, event("error", { detail: "Failed" })]);
  const previews = [];
  const signal = new AbortController().signal;
  await assert.rejects(
    streamChat("Hi", [], signal, (progress) => previews.push(progress)),
    Error,
  );
  assert.deepEqual(previews, []);
});

test("Stop discards queued events even in the same network read", async (t) => {
  serve(t, [verifying, draft, verified, draft, event("done", final)]);
  const controller = new AbortController();
  const previews = [];
  await assert.rejects(
    streamChat("Hi", [], controller.signal, (progress) => {
      previews.push(progress);
      controller.abort();
    }),
    { name: "AbortError" },
  );
  assert.deepEqual(previews, [{ phase: "verifying" }]);
});
