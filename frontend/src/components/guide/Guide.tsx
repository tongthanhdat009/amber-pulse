import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, Check, X } from "lucide-react";
import { GuideCenter } from "./GuideCenter";
import { sourceURL, type History } from "../../api";
import { tourIds, toursFor, type Step, type Tour, type TourId } from "./tours";
import type { Screen } from "../layout/Sidebar";
import "./Guide.css";

const progressKey = "optibot.guide.v1";
const phoneLayout = window.matchMedia("(max-width: 480px)");

function readProgress(): TourId[] {
  try {
    const saved = JSON.parse(localStorage.getItem(progressKey) || "[]");
    return tourIds.filter(
      (id) => Array.isArray(saved) && saved.includes(id),
    );
  } catch {
    return [];
  }
}

type GuideState = "center" | { id: TourId; index: number } | null;

export function useGuide(page: Screen, last: History[number] | undefined) {
  const [state, set] = useState<GuideState>(null);
  const [completed, update] = useState(readProgress);
  const [phone, setPhone] = useState(phoneLayout.matches);
  useEffect(() => {
    const dismiss = () => set(null);
    window.addEventListener("popstate", dismiss);
    return () => window.removeEventListener("popstate", dismiss);
  }, []);
  useEffect(() => {
    const resize = () => setPhone(phoneLayout.matches);
    phoneLayout.addEventListener("change", resize);
    return () => phoneLayout.removeEventListener("change", resize);
  }, []);

  const reply =
    last?.role !== "model"
      ? "empty"
      : last.citations.some(({ url }) => sourceURL(url))
        ? "cited"
        : "plain";
  const tours = toursFor({ reply, phone });
  const active = state && state !== "center"
    ? {
        id: state.id,
        index: Math.min(state.index, tours[state.id].steps.length - 1),
      }
    : null;
  const current =
    page.kind === "Chat"
      ? "chat"
      : page.kind === "Knowledge Base"
        ? "articles"
        : "sync";

  function save(ids: TourId[]) {
    update(ids);
    try {
      localStorage.setItem(progressKey, JSON.stringify(ids));
    } catch {
      return;
    }
  }

  function go(index: number) {
    if (!active) return;
    if (index === tours[active.id].steps.length) {
      if (!completed.includes(active.id)) save([...completed, active.id]);
      set("center");
    } else if (index >= 0) {
      set({ ...active, index });
    }
  }

  return {
    active,
    open: () => set("center"),
    overlay:
      state === "center" ? (
        <GuideCenter
          tours={tours}
          current={current}
          completed={completed}
          start={(id) => set({ id, index: 0 })}
          reset={() => save([])}
          close={() => set(null)}
        />
      ) : (
        active && (
          <Spotlight
            tour={tours[active.id]}
            index={active.index}
            go={go}
            close={() => set(null)}
          />
        )
      ),
  };
}

function position(dialog: HTMLDialogElement, step: Step) {
  const ring = dialog.querySelector<HTMLElement>(".tour-ring")!;
  const card = dialog.querySelector<HTMLElement>(".tour-card")!;
  const target = [step.target, step.fallback, ".topbar"]
    .map(
      (selector) => selector && document.querySelector<HTMLElement>(selector),
    )
    .find((node): node is HTMLElement => !!node && node.offsetWidth > 0);
  if (!target) return;
  target.scrollIntoView({ block: "nearest", inline: "nearest" });
  const rect = target.getBoundingClientRect();
  const width = dialog.clientWidth;
  const height = dialog.clientHeight;
  const left = Math.max(3, rect.left - 5);
  const top = Math.max(3, rect.top - 5);
  const right = Math.min(width - 3, rect.right + 5);
  const bottom = Math.min(height - 3, rect.bottom + 5);
  Object.assign(ring.style, {
    left: left + "px",
    top: top + "px",
    width: right - left + "px",
    height: bottom - top + "px",
  });

  const w = card.offsetWidth;
  const h = card.offsetHeight;
  const gap = 16;
  let x = (left + right - w) / 2;
  let y = (top + bottom - h) / 2;
  if (width - right >= w + 28) x = right + gap;
  else if (left >= w + 28) x = left - gap - w;
  else if (height - bottom >= h + 28 || height - bottom > top) y = bottom + gap;
  else y = top - gap - h;
  card.style.left = Math.max(12, Math.min(x, width - w - 12)) + "px";
  card.style.top = Math.max(12, Math.min(y, height - h - 12)) + "px";
}

function Spotlight({
  tour,
  index,
  go,
  close,
}: {
  tour: Tour;
  index: number;
  go: (next: number) => void;
  close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const step = tour.steps[index];
  const last = index === tour.steps.length - 1;

  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  useLayoutEffect(() => {
    const dialog = ref.current!;
    const place = () => position(dialog, step);
    const resize = new ResizeObserver(place);
    resize.observe(dialog);
    resize.observe(dialog.querySelector(".tour-card")!);
    const changes = new MutationObserver(place);
    changes.observe(document.querySelector(".workspace")!, {
      childList: true,
      subtree: true,
    });
    place();
    return () => {
      changes.disconnect();
      resize.disconnect();
    };
  }, [step]);

  return (
    <dialog
      className="tour-overlay"
      ref={ref}
      aria-labelledby="tour-title"
      aria-describedby="tour-text"
      onCancel={close}
      onKeyDown={(e) => {
        if (e.key === "ArrowLeft") go(index - 1);
        if (e.key === "ArrowRight") go(index + 1);
      }}
    >
      <div className="tour-ring" />
      <div className="tour-card">
        <header>
          <span>{tour.title}</span>
          <button
            aria-label="Exit tour"
            title="Exit tour (Esc)"
            onClick={close}
          >
            <X />
          </button>
        </header>
        <div aria-live="polite" aria-atomic="true">
          <h2 id="tour-title">{step.title}</h2>
          <p id="tour-text">{step.text}</p>
        </div>
        <div className="tour-progress">
          {tour.steps.map((item, i) => (
            <button
              key={item.title}
              aria-label={`Step ${i + 1}: ${item.title}`}
              aria-current={index === i ? "step" : undefined}
              title={item.title}
              onClick={() => go(i)}
            />
          ))}
          <span>
            {index + 1} / {tour.steps.length}
          </span>
        </div>
        <footer>
          <button onClick={close}>Skip tour</button>
          {index > 0 && (
            <button onClick={() => go(index - 1)}>
              <ArrowLeft /> Back
            </button>
          )}
          <button autoFocus className="tour-next" onClick={() => go(index + 1)}>
            {last ? (
              <>
                Finish <Check />
              </>
            ) : (
              <>
                Next <ArrowRight />
              </>
            )}
          </button>
        </footer>
      </div>
    </dialog>
  );
}
