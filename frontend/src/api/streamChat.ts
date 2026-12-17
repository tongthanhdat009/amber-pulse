import { z } from "zod";
import { fetchApi, reply, type History } from "./index";

const delta = z.object({ text: z.string() });
const status = z.object({ phase: z.enum(["verifying", "verified"]) });

export type ChatProgress =
  | { phase: "verifying" }
  | { phase: "verified"; content: string };

function recentTurns(history: History, message: string) {
  const turns = history.slice(-6).map(({ role, content }) => ({
    role,
    content: content.slice(0, 2000),
  }));
  while (
    turns.reduce((size, turn) => size + turn.content.length, message.length) >
    8000
  ) {
    turns.splice(0, 2);
  }
  return turns;
}

export async function streamChat(
  message: string,
  history: History,
  signal: AbortSignal,
  onProgress: (progress: ChatProgress) => void,
) {
  const res = await fetchApi("chat", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({ message, history: recentTurns(history, message) }),
    signal,
  });
  if (
    !res.body ||
    !res.headers.get("content-type")?.includes("text/event-stream")
  ) {
    throw new Error("Could not start the response. Please try again.");
  }

  // Network chunks may split an event or even a UTF-8 character.
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  // Older servers stream unverified drafts. Only their done event is safe to use.
  let verifiedContent: string | undefined;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done)
        throw new Error(
          "The connection closed before the answer was complete.",
        );
      buffer += value;
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop() ?? "";
      for (const frame of frames) {
        signal.throwIfAborted();
        const lines = frame.split(/\r?\n/);
        const kind = lines
          .find((line) => line.startsWith("event:"))
          ?.slice(6)
          .trim();
        const data = lines
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (!data) continue;
        if (kind === "status") {
          const { phase } = status.parse(JSON.parse(data));
          if (phase === "verifying") {
            verifiedContent = undefined;
            onProgress({ phase });
          } else {
            verifiedContent = "";
          }
        }
        if (kind === "delta" && verifiedContent !== undefined) {
          verifiedContent += delta.parse(JSON.parse(data)).text;
          onProgress({ phase: "verified", content: verifiedContent });
        }
        if (kind === "done") {
          const result = reply.parse(JSON.parse(data));
          if (result.status === "unverified") {
            throw new Error(
              "Could not verify an answer against the Help Center. Try rephrasing your question.",
            );
          }
          return result;
        }
        if (kind === "error")
          throw new Error("The answer was interrupted. Please try again.");
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
