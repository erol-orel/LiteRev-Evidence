import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { pollJob, type PollOptions, type PollOutcome } from "../lib/poll";
import type { CorpusArticle } from "../lib/api";
import { NeighboursSection } from "./scenario/viz/NeighboursSection";
import { ArticleNeighboursDrawer } from "./scenario/NeighbourList";
import { ArticleRow } from "./scenario/review/ArticleRow";

// The Neighbours tool (api/neighbours.py): pairwise similarity read per article, as lists
// that say what they count, link each paper to its DOI and PubMed record, and screen it with
// the corpus tab's own route. Every list waits for the server's computation by polling.

vi.mock("../lib/poll", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/poll")>();
  return { ...actual, pollJob: vi.fn() };
});

const SID = "usr-neighbours-0001";
const S = en.scenarioDetail.neighbours;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(), blob: async () => new Blob([]),
  } as unknown as Response;
}

const art = (id: number, over: Record<string, unknown> = {}) => ({
  id, title: `Paper ${id}`, year: 2020, journal: "BMJ", doi: `10.5555/${id}`, pmid: String(30000 + id),
  url: null, status: "pending", reason: null, similarity_score: 0.5, relevant: true, ...over,
});
const GRAPH = { scope: "corpus", k: 12, cap: 10000, n_total: 40, n_without_embedding: 3, n_articles: 37, n_beyond_cap: 0 };
const DUPLICATES = {
  status: "ready", graph: GRAPH, min_similarity: 0.95, n_pairs: 1, n_undecided: 1, n_decisions: 0, limit: 500,
  pairs: [{ a: art(1), b: art(2, { status: "included" }), similarity: 0.991, decision: null, kept_id: null, decided_at: null }],
};

type Route = (url: string, init?: RequestInit) => Response | undefined;
let calls: { url: string; init?: RequestInit }[] = [];
let polls: { o: PollOptions<unknown>; end: (v: PollOutcome<unknown>) => void }[] = [];

function serve(route: Route) {
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    calls.push({ url, init });
    return route(url, init) ?? answer({ detail: "not found" }, 404);
  }));
}

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  polls = [];
  vi.mocked(pollJob).mockImplementation(((o: PollOptions<unknown>) => {
    let end!: (v: PollOutcome<unknown>) => void;
    const promise = new Promise<PollOutcome<unknown>>((r) => { end = r; });
    polls.push({ o, end });
    return { promise, cancel: vi.fn(() => end({ kind: "cancelled" })) };
  }) as typeof pollJob);
});
afterEach(() => { vi.unstubAllGlobals(); });

const view = () => render(<LanguageProvider><NeighboursSection scenarioId={SID} /></LanguageProvider>);

describe("the near-duplicates", () => {
  it("say how many pairs, show both records with their links, and record the reviewer's word", async () => {
    serve((url, init) => {
      if (url.includes("/neighbours/duplicates/decision")) {
        expect(init?.method).toBe("POST");
        expect(JSON.parse(String(init?.body))).toEqual({ document_id: 1, other_id: 2, decision: "same_record", keep_id: 2 });
        return answer({ decision: "same_record", kept_id: 2, statuses: { 1: "excluded", 2: "included" } });
      }
      if (url.includes("/neighbours/duplicates?min_similarity=0.95")) return answer(DUPLICATES);
      return undefined;
    });
    view();
    expect(await screen.findByText(S.pairsCount.replace("{n}", "1").replace("{min}", "0.95").replace("{undecided}", "1")))
      .toBeInTheDocument();
    expect(screen.getByText(/Computed over 37 of the 40 articles/)).toHaveTextContent("3 without an embedding are left out");
    expect(screen.getByRole("link", { name: /DOI 10\.5555\/1/ })).toHaveAttribute("href", "https://doi.org/10.5555/1");
    expect(screen.getByRole("link", { name: /PubMed 30002/ })).toHaveAttribute("href", "https://pubmed.ncbi.nlm.nih.gov/30002/");
    const group = screen.getByRole("group", { name: S.pairActions.replace("{a}", "LR1").replace("{b}", "LR2") });
    const keep2 = within(group).getByRole("button", { name: S.sameRecordKeep.replace("{id}", "LR2") });
    expect(keep2).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(keep2);
    await waitFor(() => expect(keep2).toHaveAttribute("aria-pressed", "true"));
    expect(screen.getByText(S.decided.same_record.replace("{id}", "LR2"))).toBeInTheDocument();
    expect(screen.getAllByText(en.scenarioDetail.articleRow.statusExcluded)).toHaveLength(1);
    expect(screen.getByRole("button", { name: S.exportDecisions.replace("{n}", "1") })).toBeEnabled();
  });

  it("wait for the server's computation, and say how far it is", async () => {
    serve((url) => (url.includes("/neighbours/duplicates")
      ? answer({ status: "computing", graph: GRAPH, progress: { done: 400, total: 3000 } }) : undefined));
    view();
    expect(await screen.findByRole("status")).toHaveTextContent(S.computing.replace("{done}", "400").replace("{total}", "3,000"));
    expect(polls).toHaveLength(1);
    act(() => polls[0].o.onStatus?.(DUPLICATES));
    expect(await screen.findByText(/1 pairs above 0\.95/)).toBeInTheDocument();
  });
});

describe("the possibly missed papers", () => {
  it("say when the relevant set stands in for the included one, and screen with the corpus route", async () => {
    serve((url, init) => {
      if (url.includes("/articles/5/screen")) {
        expect(init?.method).toBe("POST");
        expect(url).toContain("status=excluded");
        expect(url).toContain("reason=wrong-population");
        return answer({ id: 5, status: "excluded", updated: true });
      }
      if (url.includes("/neighbours/duplicates")) return answer(DUPLICATES);
      if (url.includes("/neighbours/missed")) {
        return answer({
          status: "ready", graph: GRAPH, limit: 100, n_candidates: 4, n_linked: 1,
          targets: { mode: "relevant", n: 9, n_included: 0, reason: "none_included" },
          candidates: [{ ...art(5, { relevant: false }), similarity: 0.88, nearest: { id: 1, title: "Paper 1", status: "pending" } }],
        });
      }
      return undefined;
    });
    view();
    fireEvent.click(await screen.findByRole("tab", { name: S.tabMissed }));
    expect(await screen.findByRole("note")).toHaveTextContent(S.missedFallbackNone.replace("{targets}", "9"));
    expect(screen.getByText(S.closeTo.replace("{s}", "0.880").replace("{id}", "LR1"))).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${S.exclude}$`) }));
    const reasons = screen.getByRole("group", { name: S.excludeWhy.replace("{title}", "Paper 5") });
    fireEvent.click(within(reasons).getByRole("button", { name: en.scenarioDetail.articleRow.reasonWrongPopulation }));
    await waitFor(() => expect(screen.getByRole("button", { name: new RegExp(`^${S.exclude}$`) }))
      .toHaveAttribute("aria-pressed", "true"));
  });
});

describe("the neighbours of one article", () => {
  it("open from a corpus row, list the nearest with their similarity, and close on Escape", async () => {
    const onShow = vi.fn();
    serve(() => answer({ pico: null }));
    const article = { id: 7, title: "Seroprevalence in poultry keepers", source: "pubmed", year: 2021,
                      screening_status: "pending", similarity_score: 0.5 } as unknown as CorpusArticle;
    render(<LanguageProvider><ArticleRow article={article} scenarioId={SID} threshold={0.45} isExpanded={false}
      onToggle={() => {}} onShowNeighbours={onShow} /></LanguageProvider>);
    fireEvent.click(screen.getByRole("button", { name: S.showNeighboursOf.replace("{title}", article.title) }));
    expect(onShow).toHaveBeenCalledWith(7);

    serve((url) => (url.includes("/neighbours/article/7") ? answer({
      status: "ready", k: 12, article: art(7), no_embedding: false, n_compared: 36, n_without_embedding: 3,
      neighbours: [{ ...art(8, { status: "excluded" }), similarity: 0.934, rank: 1 }],
    }) : undefined));
    const onClose = vi.fn();
    render(<LanguageProvider><ArticleNeighboursDrawer scenarioId={SID} articleId={7} onClose={onClose} /></LanguageProvider>);
    const dialog = await screen.findByRole("dialog", { name: S.drawerTitle.replace("{id}", "LR7") });
    expect(await within(dialog).findByText(S.similarity.replace("{s}", "0.934"))).toBeInTheDocument();
    expect(within(dialog).getByText(/Compared with 36 articles/)).toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: S.close })).toHaveFocus();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});
