const frameMs = 36;
const maxFinishMs = 2500;
const graphemes = typeof Intl.Segmenter === "function"
  ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
  : undefined;

function wordEnd(text: string, end: number) {
  // Prefer whole words, but keep moving through URLs and unspaced languages.
  const space = text.slice(end, end + 12).search(/\s/);
  if (space >= 0) return end + space;
  const cluster = graphemes?.segment(text).containing(end - 1);
  if (cluster) return cluster.index + cluster.segment.length;
  return text.codePointAt(end - 1)! > 0xffff ? end + 1 : end;
}

function nextEnd(text: string, start: number, deadline: number) {
  // Catch up after done even if the entire answer arrived in one network read.
  const frames = Math.max(1, Math.floor((deadline - Date.now()) / frameMs));
  const end = start + Math.max(3, Math.ceil((text.length - start) / frames));
  if (end >= text.length) return text.length;

  // Keep short Markdown labels together so **Add Video Details** doesn't
  // briefly appear as literal asterisks. Long passages still stream normally.
  const boundary = wordEnd(text, end);
  for (const label of text.matchAll(/\*\*[^*\n]{1,32}\*\*/g)) {
    if (label.index >= boundary) break;
    const after = label.index + label[0].length;
    if (after > boundary) return after;
  }
  return boundary;
}

export function createAnswerReveal(
  signal: AbortSignal,
  show: (content: string) => void,
  immediate: () => boolean,
) {
  let target = "";
  let shown = "";
  let timer: ReturnType<typeof setTimeout> | undefined;
  let deadline = Infinity;
  let complete: (() => void) | undefined;
  let stopped = signal.aborted;

  function cancel() {
    stopped = true;
    clearTimeout(timer);
    signal.removeEventListener("abort", cancel);
    complete?.();
    complete = undefined;
  }

  function tick() {
    timer = undefined;
    if (stopped) return;
    if (shown !== target) {
      shown = immediate()
        ? target
        : target.slice(0, nextEnd(target, shown.length, deadline));
      show(shown);
    }
    if (stopped) return;
    if (shown !== target) timer ??= setTimeout(tick, frameMs);
    else if (complete) cancel();
  }

  function update(content: string) {
    if (stopped) return;
    target = content;
    if (!target.startsWith(shown)) shown = "";
    if (shown === target || immediate()) {
      clearTimeout(timer);
      tick();
    } else {
      timer ??= setTimeout(tick, 0);
    }
  }

  function finish(content: string) {
    if (stopped) return Promise.resolve();
    deadline = Date.now() + maxFinishMs;
    return new Promise<void>((resolve) => {
      complete = resolve;
      update(content);
    });
  }

  if (!stopped) signal.addEventListener("abort", cancel);
  return { update, finish, cancel };
}
