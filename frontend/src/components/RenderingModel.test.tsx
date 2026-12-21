import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ScenarioDetailPage } from "./ScenarioDetailPage";
import { ReviewTab } from "./scenario/review/ReviewTab";
import { LanguageProvider, useI18n } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { useAction } from "../lib/useAction";
import { useCrossEncoderOn } from "../lib/crossEncoder";
import { ResourceCache, ScenarioResourceContext } from "../lib/scenarioResource";
import { ScenarioCountsContext, createCountsStore } from "../lib/scenarioCounts";
import type { ScenarioCounts } from "../lib/api";

// The page's rendering model (WP-26). Each finding of the audit has its test here:
//   A8-12  a keystroke in the corpus search, or a new count, drew the 200 rows again;
//   A8-13  every tab visit read everything again, sibling sub-tabs on their own;
//   A8-15  the double-blind panel gave way to a spinner after every vote;
//   A8-11  a change of language unmounted the whole page and read everything again.
// (A9-17 and A9-20, the application's tabs and the scenario list, are in App.test.tsx.)

// Watched, not replaced: within the review tab only the article row calls `useAction`, and
// `useCrossEncoderOn` is called by the corpus section, the threshold panel and every row. A
// count of their calls is a count of renders.
vi.mock("../lib/useAction", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/useAction")>();
  return { ...actual, useAction: vi.fn(actual.useAction) };
});
vi.mock("../lib/crossEncoder", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../lib/crossEncoder")>();
  return { ...actual, useCrossEncoderOn: vi.fn(actual.useCrossEncoderOn) };
});
const rowRenders = () => vi.mocked(useAction).mock.calls.length;
const reviewRenders = () => vi.mocked(useCrossEncoderOn).mock.calls.length;

const SID = "usr-render-0001";

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const article = (id: number, title: string) => ({
  id, title, abstract: "A survey.", year: 2022, source: "pubmed", url: null, authors: null,
  doi: null, journal: null, keywords: null, language: null, study_design: null, sample_size: null,
  country: null, citation_count: null, open_access: null, has_fulltext: false,
  similarity_score: 0.61, rerank_score: null, screening_status: "pending",
});
const ARTICLES = [
  article(1, "Seroprevalence among poultry workers"),
  article(2, "Wastewater surveillance of influenza"),
  article(3, "Backyard flocks and spillover"),
];
const CORPUS = {
  scenario_id: SID, total: 3, above_threshold: 3, relevant: 3, below_threshold: 0, unscored: 0,
  offset: 0, limit: 200, articles: ARTICLES,
  year_distribution: [{ year: 2022, count: 3 }], source_distribution: [{ source: "pubmed", count: 3 }],
};
const SETTINGS = { scenario_id: SID, similarity_threshold: 0.45, threshold_chosen: true, rerank_threshold: 0 };
const EMBEDDING = {
  scenario_id: SID, status: "complete", status_label: "",
  abstract_only: { total_docs: 3, embedded_docs: 3, pending_docs: 0 },
  title_abstract_chunks: { total_docs: 3, embedded_docs: 3, pending_docs: 0 },
  fulltext: { total_docs: 0, docs_fully_embedded: 0, docs_pending: 0, total_chunks: 0, embedded_chunks: 0, pending_chunks: 0 },
  total_pending_chunks: 0,
  ranking: { total: 3, scored: 3, reranked: 0, rerank_scorable: 3, rerank_missing: 0, complete: true },
  score_availability: { semantic: true, cohere: false, cohere_partial: false, cohere_configured: false },
};
const corpusCounts = (total: number) => ({
  threshold: 0.45, total, above_threshold: total, below_threshold: 0, unscored: 0, scored: total,
  reranked: 0, relevant: total, included: 0, excluded: 0, pending: total, with_fulltext: 0,
  chunkless: 0, newly_fetched: 0, from_local: total, years_covered: 1, journals_count: 0,
  year_min: 2022, year_max: 2022,
});
const COUNTS = (total: number): ScenarioCounts => ({
  scenario_id: SID, in_progress: false, threshold: 0.45, article_count: total, corpus_links: total,
  prisma_screened: total, above_threshold: total, below_threshold: 0, embedded: total,
  counts: corpusCounts(total), consistent: true, mismatches: [], checked_at: "2026-11-04T00:00:00Z",
});
const DETAIL = (lang: "en" | "fr") => ({
  id: SID, title: lang === "fr" ? "Grippe aviaire chez les éleveurs" : "Avian flu in poultry workers",
  kind: "review", description: "", cluster: "user", query: "avian flu", recommended_actions: [],
  boolean_queries: [], nl_queries: [], evidence_extraction_prompt: "", keywords: [],
  corpus_stats: { total: 3, with_fulltext: 0, years_covered: 1, journals_count: 0, year_min: 2022, year_max: 2022 },
});
const SPEC = { status: "empty", features: [], provenance_index: {} };

type Route = (url: string, init?: RequestInit) => Response | undefined | Promise<Response | undefined>;

/** One scenario's server; `route` answers first when it has something to say. */
function stubServer(route: Route = () => undefined) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const own = await route(url, init);
    if (own) return own;
    if (url.includes("/detail")) return answer(DETAIL(url.includes("lang=fr") ? "fr" : "en"));
    if (url.includes("/counts")) return answer(COUNTS(3));
    if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 3, missing: 0, unscorable: 0 });
    if (url.includes("/settings")) return answer(SETTINGS);
    if (url.includes("/embedding-status")) return answer(EMBEDDING);
    if (url.includes("/corpus")) return answer(CORPUS);
    if (url.includes("/model/spec?")) return answer(SPEC);
    if (url.includes("/model/connectors")) return answer({ connectors: [] });
    return answer({ detail: "not here" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const reads = (fetchMock: ReturnType<typeof vi.fn>, part: string) =>
  fetchMock.mock.calls.filter((c) =>
    ((c[1] as RequestInit | undefined)?.method ?? "GET") === "GET" && String(c[0]).includes(part)).length;

const corpusReads = (fetchMock: ReturnType<typeof vi.fn>) =>
  fetchMock.mock.calls.filter((c) => /\/corpus\?/.test(String(c[0]))).length;

const C = en.scenarioDetail.corpus;
const title = (total: number) => `${C.corpusTitlePrefix} (${total} ${C.corpusTitleArticles})`;

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  localStorage.setItem("api_key", "a-key-for-the-tests");
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("the corpus list renders what changed, and nothing else (A8-12)", () => {
  it("draws only the search row on a keystroke, and reads the list once typing pauses", async () => {
    const fetchMock = stubServer();
    render(<LanguageProvider><ReviewTab scenarioId={SID} /></LanguageProvider>);
    await screen.findByText(ARTICLES[2].title);
    await waitFor(() => expect(screen.getByLabelText(en.scenarioDetail.seuil.thresholdLabel)).toHaveValue(0.45));
    const search = screen.getByLabelText(C.searchPlaceholder);
    const [rows, review, lists] = [rowRenders(), reviewRenders(), corpusReads(fetchMock)];

    fireEvent.change(search, { target: { value: "w" } });
    fireEvent.change(search, { target: { value: "wa" } });
    expect(search).toHaveValue("wa");
    // Neither the rows, nor the corpus section, nor the threshold panel rendered again.
    expect(rowRenders()).toBe(rows);
    expect(reviewRenders()).toBe(review);
    expect(corpusReads(fetchMock)).toBe(lists);

    // Once typing pauses, one read, with the text typed.
    await waitFor(() => expect(corpusReads(fetchMock)).toBe(lists + 1));
    expect(String(fetchMock.mock.calls.at(-1)?.[0])).toContain("q=wa");
  });

  it("draws the counts again on a new count, and not the rows", async () => {
    stubServer();
    const store = createCountsStore(async () => COUNTS(3));
    render(
      <LanguageProvider>
        <ScenarioCountsContext.Provider value={store}>
          <ReviewTab scenarioId={SID} />
        </ScenarioCountsContext.Provider>
      </LanguageProvider>);
    await screen.findByText(ARTICLES[2].title);
    act(() => store.set(COUNTS(3)));
    await screen.findByText(title(3));
    const rows = rowRenders();

    act(() => store.set(COUNTS(41)));
    expect(screen.getByText(title(41))).toBeInTheDocument();
    expect(rowRenders()).toBe(rows);

    // The same counts again change nothing at all.
    const review = reviewRenders();
    act(() => store.set(COUNTS(41)));
    expect(reviewRenders()).toBe(review);
  });

  it("draws one row again when it is opened, not the list", async () => {
    stubServer((url) => (url.includes("/pico") ? answer({ pico: null }) : undefined));
    render(<LanguageProvider><ReviewTab scenarioId={SID} /></LanguageProvider>);
    await screen.findByText(ARTICLES[2].title);
    const rows = rowRenders();
    fireEvent.click(screen.getByRole("button", {
      name: en.a11y.expandArticle.replace("{title}", ARTICLES[1].title) }));
    expect(screen.getByRole("button", {
      name: en.a11y.collapseArticle.replace("{title}", ARTICLES[1].title) })).toBeInTheDocument();
    // The row opened draws itself (and once more as its PICO starts loading); the two
    // others do not draw at all.
    expect(rowRenders() - rows).toBeGreaterThan(0);
    expect(rowRenders() - rows).toBeLessThan(ARTICLES.length);
  });
});

describe("a tab round trip reads nothing again (A8-13)", () => {
  it("shows the corpus kept by the page on the way back from PRISMA, without a read or a spinner", async () => {
    const fetchMock = stubServer((url) => (url.includes("/prisma") ? answer({ detail: "no flow" }, 404) : undefined));
    render(
      <LanguageProvider>
        <ScenarioResourceContext.Provider value={new ResourceCache(SID)}>
          <ReviewTab scenarioId={SID} />
        </ScenarioResourceContext.Provider>
      </LanguageProvider>);
    await screen.findByText(ARTICLES[0].title);
    expect(corpusReads(fetchMock)).toBe(1);

    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.review.subPrisma }));
    await waitFor(() => expect(screen.queryByText(ARTICLES[0].title)).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.review.subCorpus }));
    expect(screen.getByText(ARTICLES[0].title)).toBeInTheDocument();
    expect(screen.queryByText(C.loadingCorpus)).not.toBeInTheDocument();
    expect(corpusReads(fetchMock)).toBe(1);
  });

  it("reads the model spec once for the three sub-tabs that show it, and the connectors once", async () => {
    vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    const fetchMock = stubServer();
    render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} initialTab="model" /></LanguageProvider>);
    const VM = en.scenarioDetail.variablesModelTab;
    await screen.findByRole("tab", { name: VM.subSeir });
    await waitFor(() => expect(reads(fetchMock, "/model/spec?")).toBe(1));
    fireEvent.click(screen.getByRole("tab", { name: VM.subSeir }));
    await waitFor(() => expect(reads(fetchMock, "/model/connectors")).toBe(1));
    fireEvent.click(screen.getByRole("tab", { name: VM.subData }));
    fireEvent.click(screen.getByRole("tab", { name: VM.subSeir }));
    fireEvent.click(screen.getByRole("tab", { name: VM.subModel }));
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(reads(fetchMock, "/model/spec?")).toBe(1);
    expect(reads(fetchMock, "/model/connectors")).toBe(1);
  });

  it("keeps the review tab mounted while another tab is open: back on it, nothing is read", async () => {
    vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    const fetchMock = stubServer();
    render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} /></LanguageProvider>);
    await screen.findByText(ARTICLES[0].title);
    fireEvent.change(screen.getByLabelText(C.searchPlaceholder), { target: { value: "flocks" } });
    const lists = corpusReads(fetchMock);
    const settings = reads(fetchMock, "/settings");

    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.page.sections.alerts }));
    expect(screen.queryByText(ARTICLES[0].title)).not.toBeVisible();
    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.page.sections.review }));
    expect(screen.getByText(ARTICLES[0].title)).toBeVisible();
    // What was typed is still there, and nothing was read for the way back.
    expect(screen.getByLabelText(C.searchPlaceholder)).toHaveValue("flocks");
    expect(reads(fetchMock, "/settings")).toBe(settings);
    expect(corpusReads(fetchMock)).toBeLessThanOrEqual(lists + 1);   // the search typed, at most
  });
});

describe("the double-blind panel after a vote (A8-15)", () => {
  const QA = { id: 11, title: "Poultry workers cohort", abstract: "A cohort.", year: 2021, journal: null,
               similarity_score: 0.7, rerank_score: null, learned_score: null, audit_sample: false, below_threshold: false };
  const QB = { ...QA, id: 12, title: "Live bird markets survey" };
  const queue = (articles: typeof QA[]) => ({
    scenario_id: SID, reviewer: 1, reviewer_code: "R-1234", remaining: articles.length,
    returned: articles.length, articles,
  });
  const KAPPA = { scenario_id: SID, n_evaluated: 0, kappa: null, po_observed: 0, pe_expected: 0,
                  interpretation: "", conflicts: 0, agreements: {}, matrix: {} };
  const D = en.scenarioDetail.doubleBlind;

  function openPanel(vote: (init?: RequestInit) => Promise<Response>) {
    localStorage.setItem(`literev_reviewer_code:${SID}`, "R-1234");
    localStorage.setItem(`literev_reviewer_role:${SID}`, "1");
    let voted = false;
    const fetchMock = stubServer(async (url, init) => {
      if (url.includes("/double-blind/decision") && init?.method === "POST") {
        const r = await vote(init);
        voted = r.ok;
        return r;
      }
      if (url.includes("/double-blind/queue")) return answer(queue(voted ? [QB] : [QA, QB]));
      if (url.includes("/double-blind/kappa")) return answer(KAPPA);
      if (url.includes("/double-blind/conflicts")) return answer([]);
      if (url.includes("/double-blind/decisions")) return answer({ total: 0, included: 0, excluded: 0, decisions: [] });
      return undefined;
    });
    render(<LanguageProvider><ReviewTab scenarioId={SID} /></LanguageProvider>);
    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.review.subScreening }));
    return fetchMock;
  }

  const card = (name: string) => screen.getByText(name).parentElement as HTMLElement;

  it("takes the article out of the queue at once, keeps the rest on screen, and reads the kappa behind", async () => {
    let release!: () => void;
    const fetchMock = openPanel(() => new Promise((r) => { release = () => r(answer({ id: 1, agreement: null, final_status: null })); }));
    await screen.findByText(QA.title);
    const other = card(QB.title);
    const kappaReads = reads(fetchMock, "/double-blind/kappa");

    fireEvent.click(within(card(QA.title)).getByRole("button", { name: D.voteInclude }));
    expect(screen.queryByText(QA.title)).not.toBeInTheDocument();
    expect(other).toBeInTheDocument();
    expect(screen.getByText(D.toScreen.replace("{remaining}", "1"))).toBeInTheDocument();
    expect(screen.queryByText(D.loading)).not.toBeInTheDocument();

    release();
    await waitFor(() => expect(reads(fetchMock, "/double-blind/kappa")).toBe(kappaReads + 1));
    await waitFor(() => expect(reads(fetchMock, "/double-blind/queue")).toBeGreaterThan(1));
    expect(screen.queryByText(D.loading)).not.toBeInTheDocument();
    expect(other).toBeInTheDocument();                   // the same element: never unmounted
    expect(screen.queryByText(QA.title)).not.toBeInTheDocument();
  });

  it("puts the article back where it was when the vote is refused, and says why", async () => {
    openPanel(async () => answer({ detail: "Missing or invalid API key" }, 401));
    await screen.findByText(QA.title);
    fireEvent.click(within(card(QA.title)).getByRole("button", { name: D.voteInclude }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Missing or invalid API key");
    const titles = screen.getAllByText(/Poultry workers cohort|Live bird markets survey/).map((e) => e.textContent);
    expect(titles).toEqual([QA.title, QB.title]);
    expect(screen.getByText(D.toScreen.replace("{remaining}", "2"))).toBeInTheDocument();
  });
});

describe("a change of language on the scenario page (A8-11)", () => {
  function LanguageButton() {
    const { setLang } = useI18n();
    return <button type="button" onClick={() => setLang("fr")}>fr</button>;
  }

  it("reads the page again behind it: no spinner, nothing unmounted, no jump to the top", async () => {
    const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    const fetchMock = stubServer(async (url) => {
      if (url.includes("/detail") && url.includes("lang=fr")) { await gate; return answer(DETAIL("fr")); }
      return undefined;
    });
    render(
      <LanguageProvider>
        <LanguageButton />
        <ScenarioDetailPage scenarioId={SID} onBack={() => {}} />
      </LanguageProvider>);
    const heading = await screen.findByRole("heading", { level: 2, name: DETAIL("en").title });
    const row = await screen.findByText(ARTICLES[0].title);
    const lists = corpusReads(fetchMock);
    const scrolls = scrollTo.mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: "fr" }));
    await waitFor(() => expect(reads(fetchMock, "lang=fr")).toBeGreaterThan(0));
    expect(screen.queryByText(fr.scenarioDetail.page.loading)).not.toBeInTheDocument();
    expect(heading).toBeInTheDocument();
    expect(row).toBeInTheDocument();
    expect(heading.closest("[aria-busy]")).toHaveAttribute("aria-busy", "true");

    release();
    await waitFor(() => expect(heading).toHaveTextContent(DETAIL("fr").title));
    expect(row).toBeInTheDocument();                     // the corpus list stayed mounted
    expect(corpusReads(fetchMock)).toBe(lists);          // and read nothing again
    expect(scrollTo.mock.calls.length).toBe(scrolls);
    expect(heading.closest("[aria-busy]")).toBeNull();
  });

  it("leaves a hidden kept tab in its language until it is shown: the clusters are not paid for unseen", async () => {
    vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    const CLUSTERING = { scenario_id: SID, status: "done", clusters: [], n_articles: 0 };
    const fetchMock = stubServer((url) => (url.includes("/clustering") ? answer(CLUSTERING) : undefined));
    const clusterings = (lang: string) => fetchMock.mock.calls
      .filter((c) => String(c[0]).includes("/clustering?") && String(c[0]).includes(`lang=${lang}`)).length;
    render(
      <LanguageProvider>
        <LanguageButton />
        <ScenarioDetailPage scenarioId={SID} onBack={() => {}} />
      </LanguageProvider>);
    await screen.findByText(ARTICLES[0].title);
    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.page.sections.viz }));
    await waitFor(() => expect(clusterings("en")).toBe(1));
    fireEvent.click(screen.getByRole("tab", { name: en.scenarioDetail.page.sections.review }));

    fireEvent.click(screen.getByRole("button", { name: "fr" }));
    await screen.findByRole("heading", { level: 2, name: DETAIL("fr").title });
    expect(clusterings("fr")).toBe(0);

    fireEvent.click(screen.getByRole("tab", { name: fr.scenarioDetail.page.sections.viz }));
    await waitFor(() => expect(clusterings("fr")).toBe(1));
    expect(clusterings("en")).toBe(1);
  });
});
