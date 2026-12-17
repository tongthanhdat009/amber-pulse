import {
  Activity,
  ArrowRight,
  BookOpen,
  CircleCheck,
  LayoutDashboard,
  MessageSquare,
  RotateCcw,
  type LucideIcon,
} from "lucide-react";
import { Dialog } from "../layout/Dialog";
import { tourIds, type Tour, type TourId } from "./tours";
import "./GuideCenter.css";

type Props = {
  tours: Record<TourId, Tour>;
  current: TourId;
  completed: TourId[];
  start: (id: TourId) => void;
  reset: () => void;
  close: () => void;
};

const icons: Record<TourId, LucideIcon> = {
  workspace: LayoutDashboard,
  chat: MessageSquare,
  articles: BookOpen,
  sync: Activity,
};

export function GuideCenter({
  tours,
  current,
  completed,
  start,
  reset,
  close,
}: Props) {
  const ordered = [current, ...tourIds.filter((id) => id !== current)];
  const count = completed.length;

  return (
    <Dialog title="OptiBot guide center" close={close}>
      <div className="guide-center">
        <div className="guide-progress">
          <span role="status">
            {count} of {tourIds.length} tours complete
          </span>
          <button onClick={reset} disabled={!count}>
            <RotateCcw aria-hidden="true" /> Reset progress
          </button>
        </div>
        <div className="guide-meter" aria-hidden="true">
          {tourIds.map((id, index) => (
            <span key={id} className={index < count ? "filled" : undefined} />
          ))}
        </div>
        {ordered.map((id) => {
          const tour = tours[id];
          const Icon = icons[id];
          const done = completed.includes(id);
          return (
            <button
              key={id}
              className="guide-tour"
              aria-current={id === current ? "page" : undefined}
              onClick={() => start(id)}
            >
              <span className="guide-symbol">
                <Icon aria-hidden="true" />
              </span>
              <span className="guide-info">
                <strong>{tour.title}</strong>
                <span>{tour.description}</span>
                <span className="guide-meta">
                  {id === current && <span>Current page · </span>}
                  {tour.steps.length}{" "}
                  {tour.steps.length === 1 ? "step" : "steps"}
                </span>
              </span>
              <span className="guide-launch">
                {done ? (
                  <CircleCheck aria-hidden="true" />
                ) : (
                  <ArrowRight aria-hidden="true" />
                )}
                {done ? "Replay" : "Start"}
              </span>
            </button>
          );
        })}
        <details>
          <summary>Keyboard shortcuts</summary>
          <dl>
            <dt>Search chats</dt>
            <dd>
              <kbd>Ctrl K</kbd> or <kbd>⌘ K</kbd>
            </dd>
            <dt>Send message</dt>
            <dd>
              <kbd>Enter</kbd>
            </dd>
            <dt>New line</dt>
            <dd>
              <kbd>Shift Enter</kbd>
            </dd>
            <dt>Close dialog</dt>
            <dd>
              <kbd>Esc</kbd>
            </dd>
          </dl>
        </details>
      </div>
    </Dialog>
  );
}
