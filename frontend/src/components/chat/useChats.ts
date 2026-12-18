import { useCallback, useEffect, useState } from "react";
import { z } from "zod";
import { messages, type History } from "../../api";

const prefix = "optibot.thread.";
const previousKey = "optibot.messages.v1";
const activeKey = "optibot.active";
const thread = z.object({
  id: z.string(),
  updated: z.number(),
  history: messages.min(1),
});
export type Thread = z.infer<typeof thread>;

function readChats() {
  const saved: Thread[] = [];
  try {
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(prefix)) continue;
      try {
        const row = thread.parse(
          JSON.parse(localStorage.getItem(key) || "null"),
        );
        if (prefix + row.id === key) saved.push(row);
      } catch {
        // A damaged entry should not hide other chats.
      }
    }
    const previous = localStorage.getItem(previousKey);
    if (previous && !saved.some((chat) => chat.id === "previous")) {
      const history = messages.parse(JSON.parse(previous));
      if (history.length) saved.push({ id: "previous", updated: 0, history });
    }
  } catch {
    // Storage may be disabled in private browsing.
  }
  return saved.sort((a, b) => b.updated - a.updated);
}

function sessionId() {
  try {
    return sessionStorage.getItem(activeKey);
  } catch {
    return null;
  }
}

function savedOrNew(chats: Thread[], requested?: string | null) {
  return chats.find((chat) => chat.id === requested)?.id ?? crypto.randomUUID();
}

export function useChats(initialChatId?: string | null) {
  const [chats, setChats] = useState(readChats);
  const [id, setId] = useState(() =>
    savedOrNew(chats, initialChatId === undefined ? sessionId() : initialChatId),
  );
  const [storageError, setStorageError] = useState(false);
  const current = chats.find((chat) => chat.id === id);
  const select = useCallback(
    (requested?: string | null) => {
      if (requested !== id) setId(savedOrNew(chats, requested));
    },
    [chats, id],
  );

  useEffect(() => {
    try {
      sessionStorage.setItem(activeKey, id);
    } catch {
      setStorageError(true);
    }
  }, [id]);

  useEffect(() => {
    function refresh(e: StorageEvent) {
      if (e.key && !e.key.startsWith(prefix) && e.key !== previousKey) return;
      const saved = readChats();
      setChats(saved);
      if (current && !saved.some((chat) => chat.id === current.id))
        setId(crypto.randomUUID());
    }
    window.addEventListener("storage", refresh);
    return () => window.removeEventListener("storage", refresh);
  }, [current]);

  function save(history: History) {
    const item = { id, updated: Date.now(), history };
    setChats((rows) => [item, ...rows.filter((chat) => chat.id !== id)]);
    try {
      localStorage.setItem(prefix + id, JSON.stringify(item));
      if (id === "previous") localStorage.removeItem(previousKey);
    } catch {
      setStorageError(true);
    }
  }

  function remove(target: string) {
    setChats((rows) => rows.filter((chat) => chat.id !== target));
    if (target === id) select();
    try {
      if (target === "previous") localStorage.removeItem(previousKey);
      localStorage.removeItem(prefix + target);
    } catch {
      setStorageError(true);
    }
  }
  return { chats, current, id, select, save, remove, storageError };
}
