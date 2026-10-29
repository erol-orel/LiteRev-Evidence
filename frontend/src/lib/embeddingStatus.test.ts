import { describe, expect, it } from "vitest";
import { indexingCoverage, indexingPending, scoresPending, scoresPendingWhile } from "./embeddingStatus";
import type { EmbeddingStatus } from "./api";

function status(over: Partial<EmbeddingStatus>): EmbeddingStatus {
  return {
    scenario_id: "usr-abc", status: "complete", status_label: "",
    abstract_only: { total_docs: 0, embedded_docs: 0, pending_docs: 0 },
    title_abstract_chunks: { total_docs: 0, embedded_docs: 0, pending_docs: 0 },
    fulltext: { total_docs: 0, docs_fully_embedded: 0, docs_pending: 0, total_chunks: 0,
                embedded_chunks: 0, pending_chunks: 0 },
    total_pending_chunks: 0, score_availability: { semantic: true, cohere: false },
    ...over,
  } as EmbeddingStatus;
}

describe("scoresPending", () => {
  it("waits while articles with an abstract have no score yet", () => {
    expect(scoresPending(status({ ranking: { total: 10, scored: 7, reranked: 0, complete: false } }))).toBe(true);
  });

  it("does not wait for the articles the embedding API keeps refusing, nor those without abstract", () => {
    expect(scoresPending(status({ ranking: { total: 10, scored: 7, reranked: 0, complete: false, failed: 3 } })))
      .toBe(false);
    expect(scoresPending(status({
      counts: { total: 12, no_abstract: 2, scored: 10 } as EmbeddingStatus["counts"],
      ranking: { total: 10, scored: 10, reranked: 0, complete: true },
    }))).toBe(false);
  });

  it("waits for nothing without a status", () => {
    expect(scoresPending(null)).toBe(false);
  });
});

describe("scoresPendingWhile", () => {
  // A pass paused by the daily ceiling leaves its articles unscored and not failed: with
  // no pass running, waiting for them read the status every 15 s until midnight.
  const stalled = status({ ranking: { total: 40000, scored: 37000, reranked: 0, complete: false, failed: 0 } });

  it("waits for unscored articles only while a scoring pass runs", () => {
    expect(scoresPendingWhile(true)(stalled)).toBe(true);
    expect(scoresPendingWhile(false)(stalled)).toBe(false);
    expect(scoresPendingWhile(true)(status({ ranking: { total: 10, scored: 10, reranked: 0, complete: true } })))
      .toBe(false);
  });

  it("hands the hook the same function for the same flag, so it restarts only on a change", () => {
    expect(scoresPendingWhile(true)).toBe(scoresPendingWhile(true));
    expect(scoresPendingWhile(false)).toBe(scoresPendingWhile(false));
    expect(scoresPendingWhile(true)).not.toBe(scoresPendingWhile(false));
  });
});

describe("indexingPending", () => {
  it("waits while the worker still has chunks to embed or documents to cut", () => {
    expect(indexingPending(status({ total_pending_chunks: 3 }))).toBe(true);
    expect(indexingPending(status({ chunkless: 1 }))).toBe(true);
  });

  it("does not wait for chunks the worker gave up on", () => {
    expect(indexingPending(status({ total_pending_chunks: 0, given_up_chunks: 4 }))).toBe(false);
  });

  it("does not wait for a document the chunker will never cut", () => {
    // 'Erratum.' with no abstract: under 30 characters, no chunk for good. Counted as
    // pending, it kept the card reading the status every 15 s with no end.
    expect(indexingPending(status({ chunkless: 1, chunkless_pending: 0, chunkless_uncuttable: 1 })))
      .toBe(false);
    expect(indexingPending(status({ chunkless: 3, chunkless_pending: 2, chunkless_uncuttable: 1 })))
      .toBe(true);
  });

  it("waits for every chunkless document in an answer older than the split", () => {
    expect(indexingPending(status({ chunkless: 1 }))).toBe(true);
  });
});

describe("indexingCoverage", () => {
  it("does not count a document the worker gave up on as indexed", () => {
    // tests/test_the_three_calls_of_a_page_open.py: four documents, the summary of one
    // refused three times and nothing else left. Complete, but 3 / 4 indexed, not 4 / 4.
    const c = indexingCoverage(status({
      corpus_total: 4, chunkless: 0, total_pending_chunks: 0, docs_pending: 0,
      given_up_chunks: 2, given_up_docs: 1,
    }));
    expect(c).toMatchObject({ total: 4, indexedDocs: 3, pendingDocs: 0, givenUpDocs: 1, complete: true });
  });

  it("splits the corpus into indexed, in progress and given up", () => {
    const c = indexingCoverage(status({
      corpus_total: 10, chunkless: 1, total_pending_chunks: 3, docs_pending: 2, given_up_docs: 1,
    }));
    expect(c).toMatchObject({ indexedDocs: 6, pendingDocs: 3, givenUpDocs: 1, complete: false });
    expect(c.indexedDocs + c.pendingDocs + c.givenUpDocs).toBe(c.total);
  });

  it("sets apart the documents the chunker will never cut, and completes without them", () => {
    const c = indexingCoverage(status({
      corpus_total: 10, chunkless: 3, chunkless_pending: 1, chunkless_uncuttable: 2,
      total_pending_chunks: 0, docs_pending: 0, given_up_docs: 1,
    }));
    expect(c).toMatchObject({ pendingDocs: 1, uncuttableDocs: 2, givenUpDocs: 1, indexedDocs: 6, complete: false });
    expect(c.indexedDocs + c.pendingDocs + c.givenUpDocs + c.uncuttableDocs).toBe(c.total);

    const done = indexingCoverage(status({
      corpus_total: 10, chunkless: 2, chunkless_pending: 0, chunkless_uncuttable: 2,
      total_pending_chunks: 0, docs_pending: 0,
    }));
    expect(done).toMatchObject({ pendingDocs: 0, uncuttableDocs: 2, indexedDocs: 8, complete: true });
  });

  it("reads a status without the given-up documents as none given up", () => {
    const c = indexingCoverage(status({ corpus_total: 5, total_pending_chunks: 1, docs_pending: 1 }));
    expect(c).toMatchObject({ indexedDocs: 4, givenUpDocs: 0, complete: false });
  });
});
