import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  BookOpen,
  CloudUpload,
  Layers,
  RefreshCw,
  SkipForward,
  SquareTerminal,
} from "lucide-react";
import { accepted, date, request, useRun, useRuns, type Run } from "../../api";
import { Dialog } from "../layout/Dialog";
import { CopyButton } from "../markdown/MarkdownRenderer";

function AdminKeyModal({
  close,
  onStart,
}: {
  close: () => void;
  onStart: (id: number) => void;
}) {
  const [key, set] = useState("");
  const sync = useMutation({
    mutationFn: () =>
      request("sync/trigger", accepted, {
        method: "POST",
        headers: { "X-Admin-Key": key },
      }),
    onSuccess: (result) => onStart(result.run_id),
    onSettled: () => set(""),
  });
  return (
    <Dialog title="Run delta sync" close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          sync.mutate();
        }}
      >
        <label>
          Admin key
          <input
            autoFocus
            type="password"
            autoComplete="off"
            value={key}
            onChange={(e) => set(e.target.value)}
          />
        </label>
        {sync.isError && <p role="alert">{sync.error.message}</p>}
        <button className="primary" disabled={!key || sync.isPending}>
          Start sync
        </button>
      </form>
    </Dialog>
  );
}

function Metrics({ run }: { run?: Run }) {
  const stats = [
    { name: "Articles fetched", Icon: BookOpen, value: run?.articles_fetched },
    { name: "Delta uploaded", Icon: CloudUpload, value: run?.uploaded_count },
    { name: "Skipped", Icon: SkipForward, value: run?.skipped_count },
    {
      name: run?.log_output.includes("Estimated chunks embedded:")
        ? "Est. chunks embedded"
        : "Chunks embedded",
      Icon: Layers,
      value: run?.chunks_embedded,
    },
  ];
  return (
    <div className="metrics">
      {stats.map(({ Icon, name, value }) => (
        <div className="panel" key={name}>
          <Icon />
          {name}
          <strong>{value ?? "—"}</strong>
        </div>
      ))}
    </div>
  );
}

export function SyncLogs() {
  const [selected, select] = useState<number>();
  const [modal, open] = useState(false);
  const client = useQueryClient();
  const { data: runs = [], error, isPending } = useRuns();
  const id = selected ?? runs[0]?.id;
  const { data: run, error: detailError } = useRun(id);
  return (
    <section className="sync">
      <Metrics run={run} />
      <div className="actions">
        <span>Daily sync · 02:00 UTC</span>
        <CopyButton
          label={
            ["localhost", "127.0.0.1"].includes(location.hostname)
              ? "Copy local log URL"
              : "Copy public log URL"
          }
          value={() => location.origin + "/api/sync/runs/latest/log"}
        />
        <button
          disabled={runs[0]?.status === "running"}
          className="primary"
          onClick={() => open(true)}
        >
          <RefreshCw />
          Run delta sync
        </button>
      </div>
      <div className="panel log-layout">
        <aside>
          <h2>Run history</h2>
          <div className="list">
            {!runs.length && (
              <p className="empty">
                {error?.message || (isPending ? "Loading…" : "No runs yet")}
              </p>
            )}
            {runs.map((r) => (
              <button
                key={r.id}
                aria-current={id === r.id}
                onClick={() => select(r.id)}
              >
                <span>
                  #{r.id} · {r.trigger_type.toUpperCase()}{" "}
                  <b className={r.status}>{r.status}</b>
                  <small>{date(r.started_at)}</small>
                  <small>
                    +{r.added_count} added · {r.updated_count} updated ·{" "}
                    {r.skipped_count} skipped
                  </small>
                </span>
              </button>
            ))}
          </div>
        </aside>
        <article className="run">
          {run ? (
            <>
              <h2>
                Run #{run.id} <b className={run.status}>{run.status}</b>
              </h2>
              <pre>
                {run.log_output || run.error_message || "Sync in progress…"}
              </pre>
              <h3>Delta items</h3>
              {run.sync_run_items.map((item) => (
                <div key={item.id} className="item">
                  <b className={item.action}>{item.action}</b>
                  <code>{item.detail}</code>
                  <code>{item.content_hash.slice(0, 8)}</code>
                </div>
              ))}
            </>
          ) : (
            <div className="empty">
              <SquareTerminal />
              {detailError?.message ||
                (id ? "Loading run…" : "Sync output will appear here")}
            </div>
          )}
        </article>
      </div>
      {modal && (
        <AdminKeyModal
          close={() => open(false)}
          onStart={(runId) => {
            open(false);
            select(runId);
            client.invalidateQueries({ queryKey: ["runs"] });
          }}
        />
      )}
    </section>
  );
}
