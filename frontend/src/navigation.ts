import type { Screen } from "./components/layout/Sidebar";

type Route = {
  page: Screen;
  // The root and utility pages can resume a session. /chat requests a blank chat.
  chatId?: string | null;
};

export function readRoute(pathname: string): Route {
  const [, section, key = ""] = pathname.split("/");
  if (section === "sync-logs") return { page: { kind: "Sync Logs" } };

  let value = "";
  try {
    const decoded = decodeURIComponent(key);
    if (!/[\\/]/.test(decoded) && decoded !== "." && decoded !== "..")
      value = decoded;
  } catch {
    // A malformed link opens the section without selecting an item.
  }
  if (section === "knowledge-base")
    return { page: { kind: "Knowledge Base", slug: value } };
  if (section === "chat")
    return { page: { kind: "Chat" }, chatId: value || null };
  return { page: { kind: "Chat" } };
}

export function pathFor(page: Screen, chatId?: string | null): string {
  switch (page.kind) {
    case "Chat":
      return chatId ? "/chat/" + encodeURIComponent(chatId) : "/chat";
    case "Knowledge Base":
      return page.slug
        ? "/knowledge-base/" + encodeURIComponent(page.slug)
        : "/knowledge-base";
    case "Sync Logs":
      return "/sync-logs";
  }
}
