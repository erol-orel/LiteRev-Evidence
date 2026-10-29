import React from "react";
import { fetchUserScenarioEmbeddingStatus, type EmbeddingStatus } from "../lib/api";
import { EMBEDDING_STATUS_POLL_MS, scoresPendingWhile } from "../lib/embeddingStatus";
import { pollJob } from "../lib/poll";

/** Whether the browser tab is shown: false while it sits in the background (another tab,
 *  a minimised window), where no panel is seen. True where the document cannot say. */
function pageShown(): boolean {
  return typeof document === "undefined" || document.visibilityState !== "hidden";
}

/** The embedding status of a scenario, read by the panel that shows it, and only while
 *  that panel is on screen (audit A0-05: the call was made on every scenario page open,
 *  5 to 10 s each). `anchorRef` goes on an element that is always rendered where the
 *  panel sits: it says when the panel enters the screen. Without an IntersectionObserver
 *  (an old browser) the panel is taken to be on screen, as before. On screen also means
 *  the tab is shown: an observer sends nothing when the tab goes to the background, so
 *  the page's visibility is read too, and a tab left open for hours on a corpus being
 *  indexed no longer reads the status every 15 s for nobody.
 *
 *  While `pending(status)` holds, the status is read again every EMBEDDING_STATUS_POLL_MS
 *  (`pollJob`, the polling rules of the whole application); then it is not read again
 *  until the panel comes back into view, or the tab back to the front, with work still
 *  pending (at the pace kept from the last read), or `refreshKey` changes (a
 *  recomputation of the scores has just finished, say). */
export function useEmbeddingStatus(
  scenarioId: string,
  /** A stable function (`indexingPending`, `scoresPendingWhile(...)`): a new one restarts the reads. */
  pending: (s: EmbeddingStatus) => boolean,
  refreshKey: string | number = 0,
): { status: EmbeddingStatus | null; anchorRef: (el: HTMLElement | null) => void } {
  const [anchor, setAnchor] = React.useState<HTMLElement | null>(null);
  const [inView, setInView] = React.useState<boolean>(() => typeof IntersectionObserver === "undefined");
  const [shown, setShown] = React.useState<boolean>(pageShown);
  const [status, setStatus] = React.useState<EmbeddingStatus | null>(null);
  // The last read: when, for which scenario and refresh, and whether it left work pending.
  const lastRead = React.useRef<{ at: number; key: string; pending: boolean } | null>(null);

  React.useEffect(() => {
    if (typeof IntersectionObserver === "undefined" || !anchor) return;
    const obs = new IntersectionObserver((entries) => {
      setInView(entries.some((e) => e.isIntersecting));
    }, { rootMargin: "200px 0px" });
    obs.observe(anchor);
    return () => obs.disconnect();
  }, [anchor]);

  React.useEffect(() => {
    if (typeof document === "undefined") return;
    const onChange = () => setShown(pageShown());
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  const key = `${scenarioId}\u0000${refreshKey}`;
  React.useEffect(() => {
    if (!inView || !shown) return;
    const last = lastRead.current;
    const known = last !== null && last.key === key;
    if (known && !last.pending) return;                  // nothing left to wait for
    if (!known && last !== null && !last.key.startsWith(`${scenarioId}\u0000`)) setStatus(null);
    const job = pollJob({
      intervalMs: EMBEDDING_STATUS_POLL_MS,
      // Back in view, or back to the front, with work pending: the next read keeps the
      // pace, it is not hurried.
      firstDelayMs: known ? Math.max(0, EMBEDDING_STATUS_POLL_MS - (Date.now() - last.at)) : 0,
      read: () => fetchUserScenarioEmbeddingStatus(scenarioId),
      running: pending,
      onStatus: (s) => {
        lastRead.current = { at: Date.now(), key, pending: pending(s) };
        setStatus(s);
      },
    });
    return () => job.cancel();
  }, [inView, shown, key, scenarioId, pending]);

  return { status, anchorRef: setAnchor };
}

/** The relevance scores card of the corpus tab. It reads the status once on view, and
 *  again every EMBEDDING_STATUS_POLL_MS only while a scoring pass runs (`scoringRunning`,
 *  the corpus answer's `rerank_running`) and articles still wait for a score. When the
 *  pass starts or ends, the status is read once more at once, so the card shows the
 *  final figures without waiting for the next tick. A pipeline's own scoring phase is
 *  not a pass of this kind: the page remounts the section when the pipeline ends. */
export function useScoresStatus(
  scenarioId: string,
  scoringRunning: boolean,
  refreshKey: string | number = 0,
): { status: EmbeddingStatus | null; anchorRef: (el: HTMLElement | null) => void } {
  return useEmbeddingStatus(scenarioId, scoresPendingWhile(scoringRunning),
                            `${refreshKey}.${scoringRunning ? "running" : "idle"}`);
}
