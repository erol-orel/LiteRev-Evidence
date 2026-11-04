import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ArticleRow, ArticleSimilarityGraph, ReviewTab } from "./ScenarioDetailPage";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { CorpusArticle, ScenarioDetail } from "../lib/api";

// The scenario page shows what the data says (WP-22) and every write answers (WP-21): the
// article row's badge, a refused decision, the threshold panel that never writes over
// thresholds it has not read, a full rescoring that asks first, a graph read again after
// a failure.

const SID = "usr-state-0001";
const R = en.scenarioDetail.articleRow;
const S = en.scenarioDetail.seuil;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const ARTICLE = {
  id: 4242, title: "Seroprevalence among poultry workers", abstract: "A survey.", year: 2022,
  source: "pubmed", url: null, authors: null, doi: null, journal: null, keywords: null,
  language: null, study_design: null, sample_size: null, country: null, citation_count: null,
  open_access: null, has_fulltext: false, similarity_score: 0.61, rerank_score: null,
  screening_status: "pending",
} as unknown as CorpusArticle;

function inEnglish(node: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return <LanguageProvider>{node}</LanguageProvider>;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the article row", () => {
  it("draws its badge from the article it is given, not from a copy of the first one", () => {
    const row = (status: string) => inEnglish(
      <ArticleRow article={{ ...ARTICLE, screening_status: status }} scenarioId={SID} threshold={0.45}
        isExpanded={false} onToggle={() => {}} />);
    const view = render(row("pending"));
    expect(screen.getByText(R.statusPending)).toBeInTheDocument();
    view.rerender(row("included"));
    expect(screen.getByText(R.statusIncluded)).toBeInTheDocument();
    expect(screen.queryByText(R.statusPending)).not.toBeInTheDocument();
  });

  it("says in the row that a decision was refused (a 401 on screenArticle), and keeps the badge", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).includes("/screen") && init?.method === "POST"
        ? answer({ detail: "Missing or invalid API key" }, 401)
        : answer({ pico: null }));
    vi.stubGlobal("fetch", fetchMock);
    const onScreeningChange = vi.fn();
    render(inEnglish(
      <ArticleRow article={ARTICLE} scenarioId={SID} threshold={0.45} isExpanded onToggle={() => {}}
        onScreeningChange={onScreeningChange} />));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(R.includeInFinalCorpus) }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(R.screenFailed.replace("{reason}", "Missing or invalid API key"));
    expect(onScreeningChange).not.toHaveBeenCalled();
    expect(screen.queryByText(R.statusIncluded)).not.toBeInTheDocument();
  });

  it("hands a saved decision to the list, which the badge then reads", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) =>
      answer(String(input).includes("/screen") ? { id: ARTICLE.id, status: "included", updated: true } : { pico: null })));
    const onScreeningChange = vi.fn();
    render(inEnglish(
      <ArticleRow article={ARTICLE} scenarioId={SID} threshold={0.45} isExpanded onToggle={() => {}}
        onScreeningChange={onScreeningChange} />));
    fireEvent.click(screen.getByRole("button", { name: new RegExp(R.includeInFinalCorpus) }));
    await waitFor(() => expect(onScreeningChange).toHaveBeenCalledWith(ARTICLE.id, "included"));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

const CORPUS = {
  scenario_id: SID, total: 1, above_threshold: 1, relevant: 1, below_threshold: 0, unscored: 0,
  offset: 0, limit: 200, articles: [ARTICLE],
  year_distribution: [{ year: 2022, count: 1 }], source_distribution: [{ source: "pubmed", count: 1 }],
};
const SETTINGS = { scenario_id: SID, similarity_threshold: 0.52, threshold_chosen: true, rerank_threshold: 0 };
const EMBEDDING = {
  scenario_id: SID, status: "complete", status_label: "",
  abstract_only: { total_docs: 1, embedded_docs: 1, pending_docs: 0 },
  title_abstract_chunks: { total_docs: 1, embedded_docs: 1, pending_docs: 0 },
  fulltext: { total_docs: 0, docs_fully_embedded: 0, docs_pending: 0, total_chunks: 0, embedded_chunks: 0, pending_chunks: 0 },
  total_pending_chunks: 0,
  ranking: { total: 1, scored: 1, reranked: 0, rerank_scorable: 1, rerank_missing: 0, complete: true },
  score_availability: { semantic: true, cohere: false, cohere_partial: false, cohere_configured: false },
};

/** One scenario's server, with the settings read failing as long as `settingsDown()` says. */
function stubServer(settingsDown: () => boolean) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    if (method === "PATCH") return answer({ status: "ok", scenario_id: SID, updated: [] });
    if (method === "POST" && url.includes("/rerank")) return answer({ status: "started" });
    if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 1, missing: 0, unscorable: 0 });
    if (url.includes("/settings")) {
      if (settingsDown()) throw new TypeError("Failed to fetch");
      return answer(SETTINGS);
    }
    if (url.includes("/embedding-status")) return answer(EMBEDDING);
    if (url.includes("/corpus")) return answer(CORPUS);
    return answer({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const writes = (fetchMock: ReturnType<typeof vi.fn>, method: string) =>
  fetchMock.mock.calls.filter((c) => (c[1] as RequestInit | undefined)?.method === method);

describe("the threshold panel", () => {
  it("keeps Apply off and says so when the saved thresholds could not be read, and writes nothing", async () => {
    let down = true;
    const fetchMock = stubServer(() => down);
    render(inEnglish(<ReviewTab scenarioId={SID} detail={{ id: SID } as unknown as ScenarioDetail} />));
    const alert = await screen.findByText(S.settingsReadFailed.replace("{reason}", "Failed to fetch"), { exact: false });
    expect(alert).toBeInTheDocument();
    const apply = screen.getByRole("button", { name: S.save });
    expect(apply).toBeDisabled();
    // Moving the slider does not turn it on: what it would write over is unknown.
    fireEvent.change(screen.getByLabelText(S.thresholdLabel), { target: { value: "0.3" } });
    expect(screen.getByRole("button", { name: S.save })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: S.save }));
    expect(writes(fetchMock, "PATCH")).toHaveLength(0);

    // Read again: the saved threshold comes back, and Apply works from there.
    down = false;
    fireEvent.click(screen.getByRole("button", { name: en.common.retry }));
    await waitFor(() => expect(screen.getByLabelText(S.thresholdLabel)).toHaveValue(0.52));
    expect(screen.queryByText(S.settingsReadFailed.split("(")[0], { exact: false })).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(S.thresholdLabel), { target: { value: "0.6" } });
    fireEvent.click(screen.getByRole("button", { name: S.save }));
    await waitFor(() => expect(writes(fetchMock, "PATCH")).toHaveLength(1));
  });

  it("keeps Apply off while the thresholds are being read", async () => {
    let release!: () => void;
    const gate = new Promise<void>((r) => { release = r; });
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/settings")) { await gate; return answer(SETTINGS); }
      if (url.includes("/embedding-status")) return answer(EMBEDDING);
      if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 1, missing: 0, unscorable: 0 });
      if (url.includes("/corpus")) return answer(CORPUS);
      return answer({});
    }));
    render(inEnglish(<ReviewTab scenarioId={SID} detail={{ id: SID } as unknown as ScenarioDetail} />));
    await screen.findByText(ARTICLE.title);
    expect(screen.getByRole("button", { name: S.save })).toBeDisabled();
    expect(screen.getByRole("button", { name: S.save })).toHaveAttribute("title", S.settingsNotRead);
    release();
    await waitFor(() => expect(screen.getByLabelText(S.thresholdLabel)).toHaveValue(0.52));
  });

  it("asks before recomputing every score, and launches nothing when the answer is no", async () => {
    const fetchMock = stubServer(() => false);
    const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
    render(inEnglish(<ReviewTab scenarioId={SID} detail={{ id: SID } as unknown as ScenarioDetail} />));
    await screen.findByText(ARTICLE.title);
    fireEvent.click(screen.getByRole("button", { name: S.recalculateScores }));
    expect(confirm).toHaveBeenCalledWith(S.rescoreAllConfirmSemantic);
    expect(writes(fetchMock, "POST")).toHaveLength(0);
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: S.recalculateScores }));
    await waitFor(() => expect(writes(fetchMock, "POST")).toHaveLength(1));
  });
});

describe("the article similarity graph", () => {
  it("draws the graph after a failed read is tried again: the first error does not stay", async () => {
    const graph = {
      scenario_id: SID, n_nodes: 2, n_edges: 1, n_clusters: 1, min_similarity: 0.35,
      nodes: [
        { id: 1, title: "A", year: 2020, journal: null, design: "cohort", quality: 0.5, cluster: 0, degree: 1 },
        { id: 2, title: "B", year: 2021, journal: null, design: "cohort", quality: 0.5, cluster: 0, degree: 1 },
      ],
      edges: [{ source: 1, target: 2, weight: 0.6 }],
      clusters: [{ id: 0, size: 2, label: "poultry", years: [2020, 2021], designs: ["cohort"], top_articles: ["A"] }],
    };
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValue(answer(graph));
    vi.stubGlobal("fetch", fetchMock);
    const view = render(inEnglish(<ArticleSimilarityGraph scenarioId={SID} />));
    // The graph's own drawing, not an icon: icons are SVG too.
    const drawing = () => Array.from(view.container.querySelectorAll("svg"))
      .find((s) => s.getAttribute("viewBox") === "0 0 700 500") ?? null;
    await screen.findByText("Failed to fetch");
    expect(drawing()).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: en.common.retry }));
    await waitFor(() => expect(drawing()).not.toBeNull());
    expect(screen.queryByText("Failed to fetch")).not.toBeInTheDocument();
  });
});
