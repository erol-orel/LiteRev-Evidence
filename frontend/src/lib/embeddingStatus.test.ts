import { describe, expect, it } from "vitest";
import { indexingCoverage, indexingPending, scoresPending } from "./embeddingStatus";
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

describe("indexingPending", () => {
  it("waits while the worker still has chunks to embed or documents to cut", () => {
    expect(indexingPending(status({ total_pending_chunks: 3 }))).toBe(true);
    expect(indexingPending(status({ chunkless: 1 }))).toBe(true);
  });

  it("does not wait for chunks the worker gave up on", () => {
    expect(indexingPending(status({ total_pending_chunks: 0, given_up_chunks: 4 }))).toBe(false);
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

  it("reads a status without the given-up documents as none given up", () => {
    const c = indexingCoverage(status({ corpus_total: 5, total_pending_chunks: 1, docs_pending: 1 }));
    expect(c).toMatchObject({ indexedDocs: 4, givenUpDocs: 0, complete: false });
  });
});
