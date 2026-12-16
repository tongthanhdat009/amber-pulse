import { z } from "zod";
import { fetchApi, reply, type History } from "./index";

const delta = z.object({ text: z.string() });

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
  onDelta: (text: string) => void,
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
        if (kind === "delta") onDelta(delta.parse(JSON.parse(data)).text);
        if (kind === "done") return reply.parse(JSON.parse(data));
        if (kind === "error")
          throw new Error("The answer was interrupted. Please try again.");
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}
