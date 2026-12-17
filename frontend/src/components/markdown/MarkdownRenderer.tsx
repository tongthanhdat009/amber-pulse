import Markdown from "react-markdown";
import gfm from "remark-gfm";
import sanitize from "rehype-sanitize";
import highlight from "rehype-highlight";
import { useRef, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { sourceURL } from "../../api";

export function CopyButton({
  value,
  label = "Copy",
}: {
  value: () => string;
  label?: string;
}) {
  const [state, set] = useState("");
  async function copy() {
    try {
      await navigator.clipboard.writeText(value());
      set("Copied");
    } catch {
      set("Copy failed");
    }
    setTimeout(() => set(""), 2000);
  }
  return (
    <button onClick={copy}>
      {state === "Copied" ? <Check /> : <Copy />}
      {state || label}
    </button>
  );
}

function CodeBlock({ children }: { children: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null);
  const lang = useRef<HTMLSpanElement>(null);
  return (
    <div className="code">
      <header>
        <span ref={lang}>Code</span>
        <CopyButton value={() => ref.current?.innerText || ""} />
      </header>
      <pre
        ref={(node) => {
          ref.current = node;
          if (lang.current)
            lang.current.textContent =
              node
                ?.querySelector("code")
                ?.className.match(/language-([\w+-]+)/)?.[1] || "Code";
        }}
      >
        {children}
      </pre>
    </div>
  );
}

export default function MarkdownRenderer({
  text,
  articleUrl,
  images = false,
  links = true,
}: {
  text: string;
  articleUrl?: string;
  images?: boolean;
  links?: boolean;
}) {
  return (
    <div className="prose prose-sm max-w-none prose-slate markdown">
      <Markdown
        remarkPlugins={[gfm]}
        rehypePlugins={[sanitize, highlight]}
        skipHtml
        components={{
          pre: ({ children }) => <CodeBlock>{children}</CodeBlock>,
          a: ({ href, children }) => {
            const url = links && sourceURL(href, articleUrl);
            return url ? (
              <a href={url} target="_blank" rel="noopener noreferrer">
                {children}
              </a>
            ) : (
              <span>{children}</span>
            );
          },
          img: ({ src, alt }) => {
            const url = typeof src === "string" && sourceURL(src, articleUrl);
            return images && url ? (
              <img
                src={url}
                alt={alt || ""}
                loading="lazy"
                referrerPolicy="no-referrer"
              />
            ) : null;
          },
        }}
      >
        {text}
      </Markdown>
    </div>
  );
}
