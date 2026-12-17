import { z } from "zod";
import { useQuery } from "@tanstack/react-query";

const settings = z.object({
  model_name: z.string(),
  starter_prompts: z.array(z.string()),
  article_count: z.number(),
  chat_ready: z.boolean(),
});
export type Config = z.infer<typeof settings>;
const citation = z.object({
  url: z.string(),
  slug: z.string(),
  title: z.string(),
});
export const reply = z.discriminatedUnion("status", [
  z.object({
    status: z.undefined().optional(),
    content_markdown: z.string(),
    citations: z.array(citation).max(3),
  }),
  z.object({
    status: z.literal("unverified"),
    content_markdown: z.literal(""),
    citations: z.tuple([]),
  }),
]);
export const messages = z.array(
  z.discriminatedUnion("role", [
    z.object({ role: z.literal("user"), content: z.string() }),
    z.object({
      role: z.literal("model"),
      content: z.string(),
      citations: z.array(citation),
    }),
  ]),
);
export type History = z.infer<typeof messages>;
const article = z.object({
  slug: z.string(),
  title: z.string(),
  section_name: z.string().nullable(),
  chunk_count: z.number(),
  chunks_verified: z.boolean().optional(),
  updated_at: z.string(),
  sync_status: z.enum(["pending", "synced", "failed"]),
});
const detail = article.extend({
  source_url: z.string(),
  content_hash: z.string(),
  markdown_content: z.string(),
});
const run = z.object({
  id: z.number(),
  trigger_type: z.string(),
  status: z.enum(["running", "success", "failed"]),
  articles_fetched: z.number(),
  added_count: z.number(),
  updated_count: z.number(),
  skipped_count: z.number(),
  uploaded_count: z.number(),
  chunks_embedded: z.number(),
  started_at: z.string(),
  finished_at: z.string().nullable(),
  log_output: z.string(),
  error_message: z.string(),
});
const item = z.object({
  id: z.number(),
  detail: z.string(),
  action: z.string(),
  content_hash: z.string(),
  chunks_count: z.number(),
});
const runDetails = run.extend({ sync_run_items: z.array(item) });
export type Run = z.infer<typeof run>;
export const accepted = z.object({ run_id: z.number() });

export async function fetchApi(
  path: string,
  options?: RequestInit,
): Promise<Response> {
  const res = await fetch("/api/" + path, options);
  if (!res.ok) {
    const issue = z
      .object({ detail: z.string() })
      .safeParse(await res.json().catch(() => null));
    throw new Error(
      issue.success
        ? issue.data.detail
        : "Request failed (" + res.status + ").",
    );
  }
  return res;
}

export async function request<T>(
  path: string,
  schema: z.ZodType<T>,
  options?: RequestInit,
): Promise<T> {
  const response = await fetchApi(path, options);
  return schema.parse(await response.json());
}

export const useConfig = () =>
  useQuery({
    queryKey: ["assistant"],
    queryFn: () => request("config/assistant", settings),
    refetchInterval: 30000,
  });
export const useRuns = () =>
  useQuery({
    queryKey: ["runs"],
    queryFn: () => request("sync/runs", z.array(run)),
    refetchInterval: (q) =>
      q.state.data?.[0]?.status === "running" ? 2000 : 30000,
  });
export const useRun = (id?: number) =>
  useQuery({
    queryKey: ["run", id],
    queryFn: () => request("sync/runs/" + id, runDetails),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
  });
export const useArticles = (q: string, status: string) =>
  useQuery({
    queryKey: ["articles", q, status],
    queryFn: () =>
      request(
        "articles?" + new URLSearchParams(status ? { q, status } : { q }),
        z.array(article),
      ),
  });
export const useArticle = (slug: string) =>
  useQuery({
    queryKey: ["article", slug],
    queryFn: () => request("articles/" + encodeURIComponent(slug), detail),
    enabled: !!slug,
  });
export function sourceURL(href?: string, articleUrl?: string) {
  try {
    if (!href || /[\\\s]/.test(href) || href.startsWith("//")) return;
    const base = href.startsWith("/")
      ? "https://support.optisigns.com"
      : articleUrl;
    const url = new URL(href, base);
    if (
      url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      ["support.optisigns.com", "optisigns.com"].includes(url.host)
    )
      return url.href;
  } catch {
    return;
  }
}
export function date(value: string) {
  return (
    new Date(value).toLocaleString("en-GB", {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "UTC",
    }) + " UTC"
  );
}
