import { useEffect, useState } from "react";
import {
  Activity,
  BookOpen,
  Check,
  ChevronRight,
  Headphones,
  Mail,
  MessageSquare,
  PanelLeftClose,
  Phone,
  Search,
  SquarePen,
  Trash2,
  X,
} from "lucide-react";
import type { Thread } from "../chat/useChats";
import type { Config } from "../../api";
import { Dialog } from "./Dialog";

export function Mark() {
  return (
    <span className="mark" aria-hidden="true">
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <i key={i} style={{ transform: "rotate(" + i * 60 + "deg)" }} />
      ))}
    </span>
  );
}

export type Screen =
  | { kind: "Chat" }
  | { kind: "Knowledge Base"; slug: string }
  | { kind: "Sync Logs" };

type Props = {
  chats: Thread[];
  activeId: string;
  config?: Config;
  status: string;
  screen: Screen;
  navigate: (screen: Screen) => void;
  openChat: (id?: string) => void;
  close: () => void;
  remove: (id: string) => void;
  mobileOpen: boolean;
};

type Modal = "search" | "support" | Thread | null;

export function Sidebar({
  chats,
  activeId,
  config,
  status,
  screen,
  navigate,
  openChat,
  close,
  remove,
  mobileOpen,
}: Props) {
  const [modal, show] = useState<Modal>(null);
  const [query, setQuery] = useState("");

  function search() {
    setQuery("");
    show("search");
  }

  useEffect(() => {
    const dismiss = () => show(null);
    window.addEventListener("popstate", dismiss);
    return () => window.removeEventListener("popstate", dismiss);
  }, []);

  useEffect(() => {
    function handleKey(event: KeyboardEvent) {
      if (document.querySelector("dialog[open]")) return;
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        search();
      }
      if (mobileOpen && event.key === "Escape") close();
    }
    window.addEventListener("keydown", handleKey);
    return () => window.removeEventListener("keydown", handleKey);
  }, [mobileOpen, close]);

  const matches = chats.filter((chat) =>
    chat.history.some((turn) =>
      turn.content.toLowerCase().includes(query.trim().toLowerCase()),
    ),
  );
  return (
    <>
      {mobileOpen && (
        <button
          className="scrim"
          aria-label="Dismiss navigation"
          onClick={close}
        />
      )}
      <nav className="sidebar" aria-label="Workspace">
        <div className="sidebar-heading">
          <button className="brand" onClick={() => navigate({ kind: "Chat" })}>
            <Mark />
            OptiBot
          </button>
          <button
            className="icon-button"
            onClick={close}
            title="Close sidebar"
            aria-label="Close sidebar"
          >
            {mobileOpen ? <X /> : <PanelLeftClose />}
          </button>
        </div>
        <div className="nav-links">
          <button className="new-chat" onClick={() => openChat()}>
            <SquarePen />
            New chat
          </button>
          <button className="search-chats" onClick={search}>
            <Search />
            Search chats<kbd>Ctrl K</kbd>
          </button>
          <button
            aria-current={screen.kind === "Knowledge Base" ? "page" : undefined}
            onClick={() => navigate({ kind: "Knowledge Base", slug: "" })}
          >
            <BookOpen />
            Knowledge Base
            {config && (
              <span className="article-count">{config.article_count}</span>
            )}
          </button>
          <button
            aria-current={screen.kind === "Sync Logs" ? "page" : undefined}
            onClick={() => navigate({ kind: "Sync Logs" })}
          >
            <Activity />
            Sync Logs
          </button>
        </div>
        <section className="recents">
          <h2>Recent chats</h2>
          {chats.length === 0 && <p>Your chats will appear here.</p>}
          {chats.map((chat) => (
            <div className="recent" key={chat.id}>
              <button
                aria-current={
                  chat.id === activeId && screen.kind === "Chat"
                    ? "page"
                    : undefined
                }
                onClick={() => openChat(chat.id)}
              >
                <MessageSquare />
                <span>{chat.history[0].content}</span>
              </button>
              <button
                className="icon-button delete"
                title="Delete chat"
                aria-label={"Delete chat: " + chat.history[0].content}
                onClick={() => show(chat)}
              >
                <Trash2 />
              </button>
            </div>
          ))}
        </section>
        <div className="nav-bottom">
          <button onClick={() => show("support")}>
            <Headphones />
            Contact support
            <ChevronRight />
          </button>
          <button
            className="sync-status"
            onClick={() => navigate({ kind: "Sync Logs" })}
          >
            {status.startsWith("Synced") ? <Check /> : <Activity />}
            {status}
          </button>
        </div>
      </nav>
      {modal === "support" && (
        <Dialog title="Contact OptiSigns support" close={() => show(null)}>
          <div className="contact-links">
            <a href="mailto:support@optisigns.com">
              <Mail />
              support@optisigns.com
            </a>
            <a href="tel:+18324108132">
              <Phone />
              (832) 410-8132
            </a>
          </div>
        </Dialog>
      )}
      {modal === "search" && (
        <Dialog title="Search chats" close={() => show(null)}>
          <input
            autoFocus
            type="search"
            placeholder="Search messages…"
            aria-label="Search messages"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          <div className="search-results">
            {matches.map((chat) => (
              <button
                key={chat.id}
                onClick={() => {
                  show(null);
                  openChat(chat.id);
                }}
              >
                <MessageSquare />
                <span>{chat.history[0].content}</span>
              </button>
            ))}
            {!matches.length && (
              <p>
                {chats.length ? "No matching chats." : "No saved chats yet."}
              </p>
            )}
          </div>
        </Dialog>
      )}
      {modal && typeof modal === "object" && (
        <Dialog title="Delete this chat?" close={() => show(null)}>
          <p className="delete-title">{modal.history[0].content}</p>
          <div className="confirm-actions">
            <button onClick={() => show(null)}>Cancel</button>
            <button
              onClick={() => {
                remove(modal.id);
                show(null);
              }}
            >
              Delete chat
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}
