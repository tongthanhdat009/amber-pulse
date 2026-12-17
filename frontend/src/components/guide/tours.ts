export const tourIds = ["workspace", "chat", "articles", "sync"] as const;
export type TourId = (typeof tourIds)[number];

export type Step = {
  target: string;
  title: string;
  text: string;
  fallback?: string;
};

export type Tour = { title: string; description: string; steps: Step[] };

type ChatContext = {
  reply: "empty" | "plain" | "cited";
  phone: boolean;
};

const latestAnswer = ".answer:nth-last-child(1 of .answer:not([aria-busy]))";

export function toursFor({ reply, phone }: ChatContext): Record<TourId, Tour> {
  const steps: Step[] = [
    {
      target: ".composer",
      title: "Ask a support question",
      text: "Type up to 1,000 characters. Enter sends your question and Shift + Enter adds a line. In a new chat, choosing a suggested question sends it immediately.",
    },
    {
      target: ".submit",
      title: "Control the answer",
      text: "Once you send a question, the arrow becomes a stop button while the reply arrives. Use Retry after a stopped or interrupted reply.",
    },
  ];
  if (reply === "cited") {
    steps.push({
      target: latestAnswer + " .citation",
      title: "Check the source",
      text: "Select a citation to inspect its Markdown, or open OptiSigns Help Center to browse articles.",
    });
  } else {
    steps.push({
      target: ".source",
      title: "Browse help articles",
      text: "Open OptiSigns Help Center to search the Knowledge Base. When a reply includes a citation, select it to inspect the article.",
    });
  }
  if (reply !== "empty") {
    steps.push({
      target: latestAnswer + " .answer-actions button",
      title: "Copy an answer",
      text: "Select Copy answer to copy the reply and any sources. To copy just the code, use the copy button on that code block.",
    });
  }
  if (!phone) {
    steps.push({
      target: ".view-button",
      title: "Switch the chat layout",
      text: "Widget view previews a compact chat. Choose Wide view to expand it again.",
    });
  }
  return {
    ...otherTours,
    chat: {
      title: "Ask OptiBot",
      description: "Send questions, control replies and find help articles.",
      steps,
    },
  };
}

const otherTours = {
  workspace: {
    title: "Get around OptiBot",
    description: "Find chats, manage your history and reach support.",
    steps: [
      {
        target: ".sidebar-heading",
        title: "Make room for your work",
        text: "Use the panel button to hide or reopen the sidebar. Select OptiBot to return to your current conversation.",
      },
      {
        target: ".new-chat",
        title: "Start a conversation",
        text: "Choose New chat to start with a clean slate. Completed exchanges stay in this browser on this device.",
      },
      {
        target: ".search-chats",
        title: "Find a past answer",
        text: "Press Ctrl K or ⌘ K and enter words from a question or reply. Select a match to reopen that conversation.",
      },
      {
        target: ".recents h2",
        title: "Manage recent chats",
        text: "Select a title to continue a chat. To remove one, use its trash icon and confirm Delete chat.",
      },
      {
        target: ".nav-links",
        title: "Explore the help articles",
        text: "Open Knowledge Base to read the documents OptiBot uses. Sync Logs shows when they were last checked and what changed.",
      },
      {
        target: ".nav-bottom",
        title: "Get help or check sync status",
        text: "Contact support lists email and phone options. Select the sync status to open the latest run.",
      },
    ],
  },
  articles: {
    title: "Knowledge Base",
    description: "Find an article and compare it with the original.",
    steps: [
      {
        target: ".inspector aside label",
        title: "Find a guide",
        text: "Search by article title or section. Clear the search field to bring back the full list.",
      },
      {
        target: ".inspector select",
        title: "Filter by sync status",
        text: "Choose Synced, Pending or Failed. The totals show matching articles and their chunk counts. Estimates appear when indexing is incomplete. Select All to clear this filter.",
      },
      {
        target: ".inspector .list button[aria-current=true]",
        fallback: ".inspector aside header",
        title: "Open an article",
        text: "Select a result to read it. The header shows the file name, a short content hash and the last update in UTC. On smaller screens, Articles returns to the list.",
      },
      {
        target: ".document .toolbar",
        fallback: ".inspector aside header",
        title: "Compare the source",
        text: "With an article open, switch between Rendered and Raw .md. Copy the raw Markdown or choose Open source to visit the original help article in a new tab.",
      },
    ],
  },
  sync: {
    title: "Sync Logs",
    description: "Review updates, share logs and run a manual sync.",
    steps: [
      {
        target: ".metrics",
        title: "Read the totals",
        text: "Compare articles checked, uploaded and skipped. Chunks embedded counts newly indexed pieces of those articles. Older runs show estimates.",
      },
      {
        target: ".log-layout aside h2",
        title: "Choose a run",
        text: "Select a run to see its status and timestamp. Cron runs automatically at 02:00 UTC each day. CLI and manual runs are started on demand.",
      },
      {
        target: ".run h2",
        fallback: ".log-layout aside h2",
        title: "Inspect changes",
        text: "Read the log, then scroll through Delta items to see each article’s action and short hash. Skipped articles did not need another upload.",
      },
      {
        target: ".sync .actions button",
        title: "Share the latest log",
        text: "Copy the log URL to share the latest completed sync. This link always follows the newest result, even when you select an older run.",
      },
      {
        target: ".sync .actions .primary",
        title: "Run a delta sync",
        text: "Admins can choose Run delta sync, enter the admin key and select Start sync. Wait for the current run to finish before starting another.",
      },
    ],
  },
};
