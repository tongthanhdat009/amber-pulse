import { useDeferredValue, useState } from "react";
import {
  ArrowLeft,
  ArrowUpRight,
  Code2,
  Eye,
  FileText,
  Search,
} from "lucide-react";
import { date, sourceURL, useArticle, useArticles } from "../../api";
import MarkdownRenderer, { CopyButton } from "../markdown/MarkdownRenderer";

function Document({ slug, back }: { slug: string; back: () => void }) {
  const [raw, setRaw] = useState(false);
  const { data, error } = useArticle(slug);
  if (!slug) return <div className="empty">Select an article</div>;
  if (!data)
    return <div className="empty">{error?.message || "Loading article…"}</div>;
  const url = sourceURL(data.source_url);
  return (
    <div className="document">
      <header>
        <button className="back" onClick={back}>
          <ArrowLeft />
          Articles
        </button>
        <h2>{data.title}</h2>
        <div className="metadata">
          <code>{data.slug}.md</code>
          <code title={data.content_hash}>
            SHA-256 {data.content_hash.slice(0, 8)}
          </code>
          <span>{date(data.updated_at)}</span>
        </div>
        <div className="toolbar">
          <button aria-pressed={!raw} onClick={() => setRaw(false)}>
            <Eye />
            Rendered
          </button>
          <button aria-pressed={raw} onClick={() => setRaw(true)}>
            <Code2 />
            Raw .md
          </button>
          {raw && <CopyButton value={() => data.markdown_content} />}
          {url && (
            <a href={url} target="_blank" rel="noopener noreferrer">
              Open source
              <ArrowUpRight />
            </a>
          )}
        </div>
      </header>
      <div className="reading" key={slug}>
        {raw ? (
          <pre>{data.markdown_content}</pre>
        ) : (
          <MarkdownRenderer
            images
            text={data.markdown_content}
            articleUrl={url}
          />
        )}
      </div>
    </div>
  );
}

export function ArticleInspector({
  initial,
  preview,
}: {
  initial: string;
  preview?: number;
}) {
  const [query, search] = useState("");
  const [status, filter] = useState("");
  const [selected, select] = useState(initial);
  const {
    data: articles = [],
    error,
    isPending,
  } = useArticles(
    useDeferredValue(preview === undefined ? query : ""),
    preview === undefined ? status : "",
  );
  const slug = selected || articles[0]?.slug || "";
  const showArticle =
    preview === undefined ? !!selected : preview === 3 && !!slug;
  return (
    <section className={"panel inspector " + (showArticle ? "selected" : "")}>
      <aside>
        <header>
          <label>
            <Search />
            <input
              type="search"
              placeholder="Search articles..."
              aria-label="Search articles"
              maxLength={180}
              value={preview === undefined ? query : ""}
              onChange={(e) => {
                search(e.target.value);
                select("");
              }}
            />
          </label>
          <div>
            <span>
              {articles.length} articles ·{" "}
              {articles.reduce((sum, a) => sum + a.chunk_count, 0)}{" "}
              {articles.some((a) => a.chunk_count > 0 && !a.chunks_verified)
                ? "est. chunks"
                : "chunks"}
            </span>
            <select
              aria-label="Filter status"
              value={preview === undefined ? status : ""}
              onChange={(e) => {
                filter(e.target.value);
                select("");
              }}
            >
              <option value="">All</option>
              <option value="synced">Synced</option>
              <option value="pending">Pending</option>
              <option value="failed">Failed</option>
            </select>
          </div>
        </header>
        <div className="list">
          {articles.map((a) => (
            <button
              key={a.slug}
              aria-current={slug === a.slug}
              onClick={() => select(a.slug)}
            >
              <FileText />
              <span>
                {a.title}
                <small>
                  <b className={a.sync_status}>{a.sync_status}</b>
                  {a.chunk_count} {a.chunks_verified ? "chunks" : "est. chunks"}
                </small>
              </span>
            </button>
          ))}
          {!articles.length && (
            <p className="empty">
              {error?.message ||
                (isPending ? "Loading articles…" : "No matching articles")}
            </p>
          )}
        </div>
      </aside>
      <Document slug={slug} back={() => select("")} />
    </section>
  );
}
