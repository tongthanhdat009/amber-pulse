import { useEffect, useLayoutEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowLeft,
  CircleHelp,
  Maximize2,
  PanelLeft,
  PanelRightOpen,
  SquarePen,
} from "lucide-react";
import { date, useConfig, useRuns } from "./api";
import { pathFor, readRoute } from "./navigation";
import { Sidebar, type Screen } from "./components/layout/Sidebar";
import { useChats } from "./components/chat/useChats";
import { OptiBotChatView } from "./components/chat/OptiBotChatView";
import { ArticleInspector } from "./components/kb/ArticleInspector";
import { SyncLogs } from "./components/sync/SyncLogs";
import "@fontsource-variable/inter/index.css";
import "@fontsource-variable/jetbrains-mono/index.css";
import "highlight.js/styles/github-dark.css";
import "./styles.css";
import { useGuide } from "./components/guide/Guide";

const narrow = window.matchMedia("(max-width: 880px)");

function currentRoute() {
  const route = readRoute(location.pathname);
  // A reply can finish while the user is viewing another page. The old /chat
  // entry still knows which draft is now saved, even after reloading the page.
  if (!route.chatId && history.state?.chatId)
    route.chatId = history.state.chatId;
  return route;
}

function App() {
  const [initial] = useState(currentRoute);
  const [page, select] = useState(initial.page);
  const chat = useChats(initial.chatId);
  const guide = useGuide(page, chat.current?.history.at(-1));
  const tour = guide.active?.id;
  const screen: Screen =
    tour === "articles"
      ? { kind: "Knowledge Base", slug: "" }
      : tour === "sync"
        ? { kind: "Sync Logs" }
        : tour === "chat"
          ? { kind: "Chat" }
          : page;
  const [collapsed, collapse] = useState(false);
  const [mobileOpen, openMobile] = useState(false);
  const [widget, toggle] = useState(false);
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

  // A first reply or a deletion changes the current URL without adding a step.
  useLayoutEffect(() => {
    const path = pathFor(page, chat.current?.id);
    if (location.pathname !== path || history.state?.chatId !== chat.id)
      history.replaceState(
        { chatId: chat.id },
        "",
        path + location.search + location.hash,
      );
  }, [page, chat.current?.id, chat.id]);

  const { select: selectChat } = chat;
  useEffect(() => {
    function restore() {
      const route = currentRoute();
      selectChat(route.chatId);
      select(route.page);
      openMobile(false);
    }
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, [selectChat]);

  function navigate(
    next: Screen,
    threadId: string | null = chat.current?.id ?? null,
  ) {
    const target = pathFor(next, threadId);
    if (target !== location.pathname) history.pushState(null, "", target);
    select(next);
    openMobile(false);
  }
  function openChat(id?: string) {
    selectChat(id);
    navigate({ kind: "Chat" }, id ?? null);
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
        (collapsed && tour !== "workspace" ? " collapsed" : "") +
        (mobileOpen || tour === "workspace" ? " menu-open" : "")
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
            <span className="model">{model || "OptiBot"}</span>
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
              className="guide-trigger"
              aria-label="User guide"
              aria-haspopup="dialog"
              title="User guide"
              onClick={guide.open}
            >
              <CircleHelp />
              <span>Guide</span>
            </button>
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
        {(page.kind === "Knowledge Base" || tour === "articles") && (
          <div
            className="utility-view"
            hidden={screen.kind !== "Knowledge Base"}
          >
            <ArticleInspector
              selected={page.kind === "Knowledge Base" ? page.slug : ""}
              select={(slug) => navigate({ kind: "Knowledge Base", slug })}
              preview={tour === "articles" ? guide.active?.index : undefined}
            />
          </div>
        )}
        {(page.kind === "Sync Logs" || tour === "sync") && (
          <div className="utility-view" hidden={screen.kind !== "Sync Logs"}>
            <SyncLogs />
          </div>
        )}
      </main>
      {guide.overlay}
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
