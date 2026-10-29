// What the two panels that read `GET /user-scenarios/{id}/embedding-status` wait for.
// The status took 5 to 10 s on every scenario page and the Assistant tab re-read it every
// 4 s (audit A0-05, A4-23). It is now read only while its panel is on screen, and again
// every EMBEDDING_STATUS_POLL_MS while the panel still waits for something; once nothing
// is pending, it is not read again until something changes. Pure, so that it is tested
// without a screen.
import type { EmbeddingStatus } from "./api";

/** How often a panel re-reads the status while work is pending (ms). */
export const EMBEDDING_STATUS_POLL_MS = 15_000;

/** The relevance scores card of the corpus tab: articles still waiting for a score,
 *  those the embedding API keeps refusing set apart (a pass more will not save them). */
export function scoresPending(s: EmbeddingStatus | null | undefined): boolean {
  if (!s) return false;
  const noAbstract = s.counts?.no_abstract ?? s.ranking?.no_abstract ?? 0;
  const total = s.counts?.total != null
    ? Math.max(0, s.counts.total - noAbstract)
    : s.ranking?.total ?? 0;
  const scored = s.counts?.scored ?? s.ranking?.scored ?? 0;
  const failed = s.ranking?.failed ?? 0;
  return total - scored - failed > 0;
}

/** The indexing card of the Assistant tab: chunks the worker will still embed, or
 *  documents not yet cut into chunks. A chunk the worker gave up on is not pending. */
export function indexingPending(s: EmbeddingStatus | null | undefined): boolean {
  if (!s) return false;
  return (s.total_pending_chunks ?? 0) > 0 || (s.chunkless ?? 0) > 0;
}
