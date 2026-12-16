import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowLeft,
  ChevronDown,
  Maximize2,
  PanelLeft,
  PanelRightOpen,
  SquarePen,
} from "lucide-react";
import { date, useConfig, useRuns } from "./api";
import { Sidebar, type Screen } from "./components/layout/Sidebar";
import { Dialog } from "./components/layout/Dialog";
import { useChats } from "./components/chat/useChats";
import { OptiBotChatView } from "./components/chat/OptiBotChatView";
import { ArticleInspector } from "./components/kb/ArticleInspector";
import { SyncLogs } from "./components/sync/SyncLogs";
import "@fontsource-variable/inter/index.css";
import "@fontsource-variable/jetbrains-mono/index.css";
import "highlight.js/styles/github-dark.css";
import "./styles.css";

const narrow = window.matchMedia("(max-width: 880px)");

function App() {
  const [screen, select] = useState<Screen>({ kind: "Chat" });
  const [collapsed, collapse] = useState(false);
  const [mobileOpen, openMobile] = useState(false);
  const [widget, toggle] = useState(false);
  const [prompt, showPrompt] = useState(false);
  const chat = useChats();
  const { data: config, error } = useConfig();
  const { data: runs } = useRuns();
  const latest = runs?.[0];
  const client = useQueryClient();
  useEffect(() => {
    if (latest?.finished_at) {
      for (const key of ["articles", "article", "assistant", "run"])
        client.invalidateQueries({ queryKey: [key] });
    }
  }, [client, latest?.finished_at]);

  useEffect(() => {
    const reset = () => openMobile(false);
    narrow.addEventListener("change", reset);
    return () => narrow.removeEventListener("change", reset);
  }, []);

  function navigate(next: Screen) {
    select(next);
    openMobile(false);
  }
  function openChat(id?: string) {
    chat.select(id ?? crypto.randomUUID());
    navigate({ kind: "Chat" });
  }
  function closeSidebar() {
    if (narrow.matches) openMobile(false);
    else collapse(true);
  }

  const status =
    latest?.status === "success"
      ? "Synced " + date(latest.finished_at || latest.started_at)
      : latest?.status === "failed"
        ? "Sync failed"
        : latest
          ? "Syncing…"
          : "Awaiting sync";

  const onChat = screen.kind === "Chat";
  const model = config?.model_name
    .replaceAll("-", " ")
    .replace(/\b[a-z]/g, (c) => c.toUpperCase());
  return (
    <div
      className={
        "workspace" +
        (collapsed ? " collapsed" : "") +
        (mobileOpen ? " menu-open" : "")
      }
    >
      <Sidebar
        chats={chat.chats}
        activeId={chat.id}
        screen={screen}
        navigate={navigate}
        openChat={openChat}
        close={closeSidebar}
        remove={chat.remove}
        config={config}
        status={status}
        mobileOpen={mobileOpen}
        prompt={() => showPrompt(true)}
      />
      <main inert={mobileOpen}>
        <header className="topbar">
          <button
            className="icon-button open-sidebar"
            aria-label="Open sidebar"
            title="Open sidebar"
            onClick={() =>
              narrow.matches ? openMobile(true) : collapse(false)
            }
          >
            <PanelLeft />
          </button>
          {onChat ? (
            <button
              className="model"
              title="View model and system prompt"
              onClick={() => showPrompt(true)}
            >
              {model || "OptiBot"}
              <ChevronDown />
            </button>
          ) : (
            <>
              <button
                className="return-chat"
                onClick={() => navigate({ kind: "Chat" })}
              >
                <ArrowLeft />
                Chat
              </button>
              <h1>{screen.kind}</h1>
            </>
          )}
          <div className="tools">
            <button
              className="icon-button compact-new"
              aria-label="New chat"
              title="New chat"
              onClick={() => openChat()}
            >
              <SquarePen />
            </button>
            {onChat && (
              <button
                className="view-button"
                onClick={() => toggle(!widget)}
                aria-label={widget ? "Wide view" : "Widget view"}
              >
                {widget ? <Maximize2 /> : <PanelRightOpen />}
                <span>{widget ? "Wide view" : "Widget view"}</span>
              </button>
            )}
          </div>
        </header>
        {error && !config && (
          <p role="alert">
            Could not load the assistant.{" "}
            <button
              onClick={() =>
                client.invalidateQueries({ queryKey: ["assistant"] })
              }
            >
              Retry
            </button>
          </p>
        )}
        {chat.storageError && (
          <p role="alert">Chat history could not be saved on this device.</p>
        )}
        <div
          className={"chat-space" + (widget ? " compact-space" : "")}
          hidden={!onChat}
        >
          {config && (
            <OptiBotChatView
              key={chat.id}
              config={config}
              widget={widget}
              visible={onChat}
              history={chat.current?.history ?? []}
              save={chat.save}
              inspect={(slug) => navigate({ kind: "Knowledge Base", slug })}
            />
          )}
          {!config && !error && (
            <div role="status" className="empty">
              Loading OptiBot…
            </div>
          )}
        </div>
        {!onChat && (
          <div className="utility-view">
            {screen.kind === "Knowledge Base" && (
              <ArticleInspector initial={screen.slug} />
            )}
            {screen.kind === "Sync Logs" && <SyncLogs />}
          </div>
        )}
      </main>
      {prompt && config && (
        <Dialog title="System prompt" close={() => showPrompt(false)}>
          <code>{config.system_prompt}</code>
          <p>
            {config.model_name} · {config.max_tokens_per_chunk} words per chunk
            · {config.max_overlap_tokens} overlap
          </p>
        </Dialog>
      )}
    </div>
  );
}

const root = document.getElementById("root");
const client = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, staleTime: 5000 },
    mutations: { retry: false },
  },
});
if (root)
  createRoot(root).render(
    <QueryClientProvider client={client}>
      <App />
    </QueryClientProvider>,
  );
