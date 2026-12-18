import { memo, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  CirclePlay,
  Columns2,
  Database,
  FileText,
  Monitor,
  RotateCcw,
  Square,
} from "lucide-react";
import { sourceURL, type Config, type History } from "../../api";
import { streamChat, type ChatProgress } from "../../api/streamChat";
import { Mark } from "../layout/Sidebar";
import MarkdownRenderer, { CopyButton } from "../markdown/MarkdownRenderer";
import { createAnswerReveal } from "./answerReveal";

const icons = [CirclePlay, Monitor, Columns2, Database];

type Props = {
  config: Config;
  widget: boolean;
  visible: boolean;
  history: History;
  save: (history: History) => void;
  inspect: (slug: string) => void;
};

type Pending = { question: string } & (
  | { phase: "searching" }
  | ChatProgress
  | { phase: "interrupted"; message: string }
);

function answerText(content: string) {
  return content.replace(/^Article URL: .*$/gm, "").trimEnd();
}

const Answer = memo(function Answer({
  turn,
  inspect,
}: {
  turn: Extract<History[number], { role: "model" }>;
  inspect: Props["inspect"];
}) {
  return (
    <article className="answer">
      <h3>
        <Mark />
        OptiBot
      </h3>
      <MarkdownRenderer text={answerText(turn.content)} links={false} />
      {turn.citations.map(
        (citation) =>
          sourceURL(citation.url) && (
            <button
              key={citation.url}
              className="citation"
              onClick={() => inspect(citation.slug)}
            >
              <FileText />
              <span>
                <b>{citation.title}</b>
                <small>Article URL: {citation.url}</small>
              </span>
              <strong>Inspect .md</strong>
              <ArrowUpRight />
            </button>
          ),
      )}
      <div className="answer-actions">
        <CopyButton value={() => turn.content} label="Copy answer" />
      </div>
    </article>
  );
});

export function OptiBotChatView({
  config,
  widget,
  visible,
  history,
  save,
  inspect,
}: Props) {
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const active = useRef<AbortController | null>(null);
  const thread = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const follow = useRef(true);
  const chatVisible = useRef(visible);
  const busy = !!pending && pending.phase !== "interrupted";
  const empty = !history.length && !pending;

  useLayoutEffect(() => () => active.current?.abort(), []);
  useLayoutEffect(() => {
    chatVisible.current = visible;
    const area = input.current;
    if (area && visible) {
      area.style.height = "auto";
      area.style.height = area.scrollHeight + "px";
    }
  }, [draft, visible, widget]);
  useLayoutEffect(() => {
    const container = thread.current;
    if (container && visible && follow.current)
      container.scrollTop = container.scrollHeight;
  }, [pending, history, widget, visible, draft]);

  async function send(message: string, retry = false) {
    const question = message.trim();
    if (!question || active.current || !config.chat_ready) return;
    const controller = new AbortController();
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const reveal = createAnswerReveal(
      controller.signal,
      (content) => setPending({ question, phase: "verified", content }),
      () => !chatVisible.current || document.hidden || reducedMotion.matches,
    );
    active.current = controller;
    follow.current = true;
    if (!retry) setDraft("");
    setPending({ question, phase: "searching" });
    input.current?.focus({ preventScroll: true });
    try {
      const result = await streamChat(
        question,
        history,
        controller.signal,
        (progress) => {
          if (progress.phase === "verifying") {
            reveal.update("");
            setPending({ question, phase: "verifying" });
          } else {
            reveal.update(answerText(progress.content));
          }
        },
      );
      await reveal.finish(answerText(result.content_markdown));
      if (controller.signal.aborted) return;
      save([
        ...history.slice(-48),
        { role: "user", content: question },
        {
          role: "model",
          content: result.content_markdown,
          citations: result.citations,
        },
      ]);
      setPending(null);
    } catch (error) {
      if (controller.signal.aborted) return;
      const interruption =
        error instanceof Error && error.name === "Error"
          ? error.message
          : "The connection was interrupted.";
      setPending({ question, phase: "interrupted", message: interruption });
    } finally {
      reveal.cancel();
      if (active.current === controller) active.current = null;
    }
  }

  function stop() {
    if (!active.current || !pending) return;
    active.current.abort();
    active.current = null;
    setPending({
      question: pending.question,
      phase: "interrupted",
      message: "Response stopped.",
    });
    input.current?.focus();
  }

  return (
    <section
      className={"chat" + (empty ? " fresh" : "") + (widget ? " widget" : "")}
      aria-label="Chat"
    >
      {empty ? (
        <div className="welcome">
          <Mark />
          <h1>How can I help you today?</h1>
        </div>
      ) : (
        <div
          className="thread"
          ref={thread}
          onScroll={(event) => {
            const el = event.currentTarget;
            follow.current =
              el.scrollHeight - el.clientHeight - el.scrollTop < 60;
          }}
        >
          <div className="messages" role="log" aria-label="Conversation">
            {history.map((turn, index) =>
              turn.role === "user" ? (
                <p key={index} className="user-msg">
                  {turn.content}
                </p>
              ) : (
                <Answer key={index} turn={turn} inspect={inspect} />
              ),
            )}
            {pending && (
              <>
                <p className="user-msg">{pending.question}</p>
                <article className="answer" aria-busy={busy}>
                  <h3>
                    <Mark />
                    OptiBot
                  </h3>
                  {pending.phase === "verified" && (
                    <MarkdownRenderer text={pending.content} links={false} />
                  )}
                  {busy && (
                    <div className="generating" role="status">
                      {pending.phase === "searching" &&
                        "Searching support articles"}
                      {pending.phase === "verifying" && "Verifying answer"}
                      {pending.phase === "verified" && (
                        <span className="sr-only">Generating answer</span>
                      )}
                      <i />
                      <i />
                      <i />
                    </div>
                  )}
                  {pending.phase === "interrupted" && (
                    <div className="interruption" role="status">
                      {pending.message}
                      <button
                        onClick={() => send(pending.question, true)}
                        disabled={!config.chat_ready}
                      >
                        <RotateCcw />
                        Retry
                      </button>
                    </div>
                  )}
                </article>
              </>
            )}
          </div>
        </div>
      )}
      <div className="compose-area">
        <form
          className="composer"
          onSubmit={(event) => {
            event.preventDefault();
            send(draft);
          }}
        >
          <textarea
            ref={input}
            rows={1}
            maxLength={1000}
            aria-label="Message"
            placeholder="Ask anything about OptiSigns…"
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing
              ) {
                event.preventDefault();
                if (!busy) send(draft);
              }
            }}
          />
          <div className="compose-tools">
            <button
              className="source"
              type="button"
              onClick={() => inspect("")}
            >
              <BookOpen />
              OptiSigns Help Center
            </button>
            {draft.length >= 800 && <small>{draft.length}/1000</small>}
            {busy ? (
              <button
                key="stop"
                type="button"
                aria-label="Stop generating"
                title="Stop generating"
                className="submit stop"
                onClick={stop}
              >
                <Square fill="currentColor" />
              </button>
            ) : (
              <button
                key="send"
                type="submit"
                aria-label="Send message"
                title="Send message"
                className="submit"
                disabled={!draft.trim() || !config.chat_ready}
              >
                <ArrowUp />
              </button>
            )}
          </div>
        </form>
        {!config.chat_ready && (
          <p role="status">Chat available after the first Gemini sync.</p>
        )}
        {empty && (
          <div className="suggestions">
            {config.starter_prompts.map((question, index) => {
              const Icon = icons[index] || FileText;
              return (
                <button
                  key={question}
                  onClick={() => send(question)}
                  disabled={!config.chat_ready}
                >
                  <span>
                    <Icon />
                    <ArrowUpRight />
                  </span>
                  {question}
                </button>
              );
            })}
          </div>
        )}
      </div>
      <p className="disclaimer">
        OptiBot can make mistakes. Check important details in the source
        articles.
      </p>
    </section>
  );
}
