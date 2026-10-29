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
 *  those the embedding API keeps refusing set apart (a pass more will not save them).
 *  Waiting is not progressing: a pass paused by a quota, a key or the daily ceiling
 *  leaves its articles unscored and not failed, until midnight or a relaunch. The card
 *  polls through `scoresPendingWhile`, which also asks for a running pass. */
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

function nothingPending(): boolean {
  return false;
}

/** What the scores card waits for, given whether a scoring pass is running
 *  (`rerank_running` of the corpus answer, read on the job's sign of life). Unscored
 *  articles are worth a read every 15 s only while a pass is scoring them: with none
 *  running (paused by the daily ceiling, or a budget-paused scenario), the card polled
 *  the status, 0.4 to 2 s of database time a read, all day for figures that did not
 *  move. Two stable functions, so the hook restarts only when the flag changes. */
export function scoresPendingWhile(running: boolean): (s: EmbeddingStatus | null | undefined) => boolean {
  return running ? scoresPending : nothingPending;
}

/** The documents without a chunk that the chunker will still cut. A document it never
 *  will ('Erratum.' with no abstract: under 30 characters of title and abstract) is not
 *  pending, and waiting for it kept the card reading the status every 15 s for good. An
 *  answer older than the split counts every chunkless document, as it did. */
export function chunklessPending(s: EmbeddingStatus): number {
  return s.chunkless_pending ?? s.chunkless ?? 0;
}

/** The indexing card of the Assistant tab: chunks the worker will still embed, or
 *  documents the chunker will still cut. A chunk the worker gave up on, and a document
 *  the chunker cannot cut, are not pending. */
export function indexingPending(s: EmbeddingStatus | null | undefined): boolean {
  if (!s) return false;
  return (s.total_pending_chunks ?? 0) > 0 || chunklessPending(s) > 0;
}

export interface IndexingCoverage {
  total: number;
  /** Documents with at least one chunk still to embed, plus those still to cut. */
  pendingDocs: number;
  /** Documents without a chunk that the chunker never cuts: no vector, nothing pending. */
  uncuttableDocs: number;
  pendingChunks: number;
  /** Documents with no vector and nothing pending: the embedding API refused their
   *  chunks three times, or their text is too short to carry a vector. */
  givenUpDocs: number;
  /** What the Assistant's search can reach: total = indexed + pending + given up +
   *  uncuttable. */
  indexedDocs: number;
  /** Nothing left for the worker nor the chunker. Given-up and uncuttable documents do
   *  not hold the card "in progress", and they are not counted as indexed either. */
  complete: boolean;
}

/** The figures of the indexing card, reconciled at the document level. Before the
 *  worker's rule was applied, a refused document showed "in progress" forever (audit
 *  A4-23); counted out of "pending" alone, it then landed in "indexed" without a vector,
 *  and a corpus whose only leftovers were refused read "N / N documents indexed". */
export function indexingCoverage(s: EmbeddingStatus): IndexingCoverage {
  const total = s.corpus_total ?? s.ranking?.total ?? 0;
  const toCut = chunklessPending(s);
  const uncuttableDocs = s.chunkless_uncuttable ?? Math.max(0, (s.chunkless ?? 0) - toCut);
  const pendingChunks = s.total_pending_chunks ?? 0;
  const pendingDocs = (s.docs_pending
    ?? ((s.title_abstract_chunks?.pending_docs ?? 0) + (s.fulltext?.docs_pending ?? 0))) + toCut;
  const givenUpDocs = s.given_up_docs ?? 0;
  return {
    total, pendingDocs, uncuttableDocs, pendingChunks, givenUpDocs,
    indexedDocs: Math.max(0, total - pendingDocs - givenUpDocs - uncuttableDocs),
    complete: pendingChunks === 0 && toCut === 0,
  };
}
