import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CorpusSection } from "./CorpusSection";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";

// The corpus is read a page of 25 at a time, with a pager (Lot C). It grew by 200 rows at each
// "load more", a page of 22,000 px where the decision to take was lost.

const SID = "usr-pages-0001";
const C = en.scenarioDetail.corpus;
const TOTAL = 60;

const article = (i: number) => ({
  id: 1000 + i, title: `Paper number ${i + 1}`, abstract: "An abstract long enough to be read.", year: 2024,
  source: "pubmed", url: null, authors: null, doi: null, journal: null, keywords: null, language: "en",
  screening_status: null, similarity_score: 0.9 - i / 100, rerank_score: null, above_threshold: true,
  has_abstract: true, is_new: false, has_fulltext: false,
});

const EMBEDDING = {
  scenario_id: SID, status: "complete", status_label: "",
  abstract_only: { total_docs: TOTAL, embedded_docs: TOTAL, pending_docs: 0 },
  title_abstract_chunks: { total_docs: TOTAL, embedded_docs: TOTAL, pending_docs: 0 },
  fulltext: { total_docs: 0, docs_fully_embedded: 0, docs_pending: 0, total_chunks: 0, embedded_chunks: 0, pending_chunks: 0 },
  total_pending_chunks: 0,
  ranking: { total: TOTAL, scored: TOTAL, reranked: 0, rerank_scorable: 0, rerank_missing: 0, complete: true },
  score_availability: { semantic: true, cohere: false, cohere_partial: false, cohere_configured: false },
};

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body, headers: new Headers() } as unknown as Response;
}

function stubServer(hold?: (url: URL) => Promise<void> | undefined) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://x");
    await hold?.(url);
    if (url.pathname.endsWith("/corpus")) {
      const offset = Number(url.searchParams.get("offset") ?? 0);
      const limit = Number(url.searchParams.get("limit") ?? 25);
      const rows = Array.from({ length: Math.max(0, Math.min(limit, TOTAL - offset)) }, (_, k) => article(offset + k));
      const pageOnly = url.searchParams.get("page_only") === "true";
      return answer({
        scenario_id: SID, offset, limit, articles: rows, threshold: 0.45, threshold_chosen: true,
        rerank_running: false, page_only: pageOnly,
        ...(pageOnly ? {} : {
          total: TOTAL, filtered_total: null, above_threshold: TOTAL, below_threshold: 0, unscored: 0, relevant: TOTAL,
          no_abstract: 0, year_distribution: [], source_distribution: [],
        }),
      });
    }
    if (url.pathname.endsWith("/embedding-status")) return answer(EMBEDDING);
    return answer({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the pages of the corpus", () => {
  it("shows 25 records, then another page in their place, with the counts of the first", async () => {
    localStorage.setItem("literev-lang", "en");
    const fetchMock = stubServer();
    render(<LanguageProvider><CorpusSection scenarioId={SID} /></LanguageProvider>);

    await screen.findByText("Paper number 1");
    expect(screen.getByTestId("corpus-range")).toHaveTextContent(
      C.showingRange.replace("{from}", "1").replace("{to}", "25").replace("{total}", "60"));
    expect(screen.getByRole("button", { name: C.pageN.replace("{n}", "1") })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("button", { name: C.prevPage })).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: C.pageN.replace("{n}", "2") }));
    await screen.findByText("Paper number 26");
    expect(screen.queryByText("Paper number 1")).not.toBeInTheDocument();
    expect(screen.getByTestId("corpus-range")).toHaveTextContent(
      C.showingRange.replace("{from}", "26").replace("{to}", "50").replace("{total}", "60"));
    const asked = fetchMock.mock.calls.map((c) => new URL(String(c[0]), "http://x"))
      .filter((u) => u.pathname.endsWith("/corpus") && u.searchParams.get("offset") === "25");
    expect(asked).toHaveLength(1);
    expect(asked[0].searchParams.get("page_only")).toBe("true");
    expect(asked[0].searchParams.get("limit")).toBe("25");

    fireEvent.click(screen.getByRole("button", { name: C.nextPage }));
    await screen.findByText("Paper number 51");
    await waitFor(() => expect(screen.getByTestId("corpus-range")).toHaveTextContent(
      C.showingRange.replace("{from}", "51").replace("{to}", "60").replace("{total}", "60")));
    expect(screen.getByRole("button", { name: C.nextPage })).toBeDisabled();
    expect(screen.getByRole("button", { name: C.pageN.replace("{n}", "3") })).toHaveAttribute("aria-current", "page");
  });

  it("drops a page of the old filter that answers after the new filter's first page", async () => {
    localStorage.setItem("literev-lang", "en");
    let release!: () => void;
    const held = new Promise<void>((r) => { release = r; });
    // The read of page 2 under the old filter is slow.
    stubServer((url) => (url.pathname.endsWith("/corpus") && url.searchParams.get("offset") === "25"
      && url.searchParams.get("relevant_only") !== "true" ? held : undefined));
    render(<LanguageProvider><CorpusSection scenarioId={SID} /></LanguageProvider>);
    await screen.findByText("Paper number 1");
    fireEvent.click(screen.getByRole("button", { name: C.pageN.replace("{n}", "2") }));
    // The filter changes while page 2 is read: its first page arrives and is shown.
    fireEvent.click(screen.getByRole("button", { name: C.searchRelevantOnly }));
    await waitFor(() => expect(screen.getByRole("button", { name: C.searchRelevantOnly }))
      .toHaveAttribute("aria-pressed", "true"));
    await waitFor(() => expect(screen.getByRole("button", { name: C.pageN.replace("{n}", "1") }))
      .toHaveAttribute("aria-current", "page"));
    release();
    await new Promise((r) => setTimeout(r, 20));
    // The old filter's page 2 is dropped: the list stays on the new filter's first page.
    expect(screen.queryByText("Paper number 26")).not.toBeInTheDocument();
    expect(screen.getByText("Paper number 1")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: C.pageN.replace("{n}", "1") })).toHaveAttribute("aria-current", "page");
  });
});
