import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ReviewTab } from "./scenario/review/ReviewTab";
import { ReadinessStrip } from "./ReadinessStrip";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { CrossEncoderContext } from "../lib/crossEncoder";
import type { ScenarioOutput, ScenarioOutputs } from "../lib/api";

// The relevance section of a scenario (the "Relevance scores" card, the threshold section and
// its curve, the article rows) while the cross-encoder is switched off on the server. The
// owner, 29 October 2026: "In the relevance scores section, we still see info on the Cohere
// rerank. This should be removed as we have muted everything related to it." Off, nothing of
// it shows: no line, no column, no slider, no tooltip, no "off" badge either. On, the section
// is as it was.

const SID = "usr-relevance-0001";
const RERANK = /rerank|cohere|cross-encoder/i;
const C = en.scenarioDetail.corpus;
const S = en.scenarioDetail.seuil;

const EMBEDDING = {
  scenario_id: SID, status: "complete", status_label: "",
  abstract_only: { total_docs: 10, embedded_docs: 10, pending_docs: 0 },
  title_abstract_chunks: { total_docs: 10, embedded_docs: 10, pending_docs: 0 },
  fulltext: { total_docs: 0, docs_fully_embedded: 0, docs_pending: 0, total_chunks: 0, embedded_chunks: 0, pending_chunks: 0 },
  total_pending_chunks: 0,
  ranking: { total: 10, scored: 10, reranked: 6, rerank_scorable: 10, rerank_missing: 4, complete: true },
  // Scores of rerank stored before the switch was turned off: they stay in the database.
  score_availability: { semantic: true, cohere: false, cohere_partial: true, cohere_configured: true },
};

const ARTICLE = {
  id: 9001, title: "Avian influenza among poultry workers", abstract: "A cohort of poultry workers.",
  year: 2021, source: "pubmed", url: null, authors: null, doi: null, journal: null, keywords: null,
  language: null, study_design: null, sample_size: null, country: null, citation_count: null,
  open_access: null, has_fulltext: false, similarity_score: 0.61, rerank_score: 0.812,
  screening_status: "pending",
};

const CORPUS = {
  scenario_id: SID, total: 1, above_threshold: 1, relevant: 1, below_threshold: 0, unscored: 0,
  offset: 0, limit: 200, articles: [ARTICLE],
  year_distribution: [{ year: 2021, count: 1 }], source_distribution: [{ source: "pubmed", count: 1 }],
};

const CURVE = {
  scenario_id: SID, score: "similarity", current_threshold: 0.45, candidates: 1, included: 0,
  unscored: 0, unscored_are_kept: false, always_kept: 0, corpus: 1, reachable: null,
  with_parameter_total: 0, decided: { included: 0, excluded: 0, total: 0 },
  scoring_in_progress: false, scope: null, curve: [], suggestion: null,
};

const EDGE = {
  scenario_id: SID, threshold: 0.45, saved: 0.45, saved_chosen: true, to_screen: 1, to_screen_saved: 1,
  entering: 0, leaving: 0, decided_in_band: 0, just_above: [], just_below: [],
};

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body, headers: new Headers() } as unknown as Response;
}

/** The server of one scenario. `on` is the switch: the settings and the rerank status answer
 *  as the API does on each side of it (the rerank threshold IN FORCE reads 0 while off, the
 *  stored one sleeps). */
function stubServer(on: boolean) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "PATCH") return answer({ status: "ok", scenario_id: SID, updated: [] });
    if (url.includes("/embedding-status")) return answer(EMBEDDING);
    if (url.includes("/rerank/status")) {
      return answer({ status: "idle", scorable: 10, missing: on ? 4 : 0, unscorable: 1, disabled: !on });
    }
    if (url.includes("/threshold-curve")) return answer(CURVE);
    if (url.includes("/threshold-edge")) return answer(EDGE);
    if (url.includes("/settings")) {
      return answer({ scenario_id: SID, similarity_threshold: 0.45, threshold_chosen: true,
        rerank_threshold: on ? 0.6412 : 0, rerank_threshold_stored: 0.6412, rerank_threshold_dormant: !on });
    }
    if (url.includes("/corpus")) return answer(CORPUS);
    return answer({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function show(on: boolean) {
  localStorage.setItem("literev-lang", "en");
  const fetchMock = stubServer(on);
  const view = render(
    <LanguageProvider>
      <CrossEncoderContext.Provider value={on}>
        <ReviewTab scenarioId={SID} />
      </CrossEncoderContext.Provider>
    </LanguageProvider>,
  );
  // Everything the section reads has answered: the card, the list, the settings, the status.
  await screen.findByText(C.relevanceScores);
  await screen.findByText(ARTICLE.title);
  await waitFor(() => {
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes("/settings"))).toBe(true);
    expect(urls.some((u) => u.includes("/rerank/status"))).toBe(true);
  });
  await screen.findByText(C.semanticLine.replace("{scored}", "10").replace("{total}", "10"));
  return { view, fetchMock };
}

/** Every text and every attribute of the rendered tree that names the rerank. */
function rerankMentions(root: HTMLElement): string[] {
  const hits: string[] = [];
  if (RERANK.test(root.textContent ?? "")) hits.push(`text: ${root.textContent}`);
  for (const el of Array.from(root.querySelectorAll("*"))) {
    for (const attr of Array.from(el.attributes)) {
      if (RERANK.test(attr.value)) hits.push(`<${el.tagName.toLowerCase()} ${attr.name}="${attr.value}">`);
    }
  }
  return hits;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the relevance section with the cross-encoder off", () => {
  it("says nothing of a rerank, anywhere, and speaks of the semantic score alone", async () => {
    const { view } = await show(false);
    // The curve too: its choice of score is a rerank control.
    fireEvent.click(screen.getByRole("button", { name: S.curve.toggle }));
    await screen.findByText(S.curve.empty);
    expect(rerankMentions(view.container)).toEqual([]);
    // What remains is the semantic score and its threshold.
    expect(screen.getByText(S.thresholdLabel)).toBeInTheDocument();
    expect(screen.getByText(C.semantic)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: S.recalculateScores }))
      .toHaveAttribute("title", S.rescoreAllHintSemantic);
    // Not even the "off" badge, nor a dormant threshold.
    expect(view.container.textContent).not.toMatch(/0\.6412/);
  });

  it("keeps the stored rerank threshold: applying the semantic one never sends it", async () => {
    const { fetchMock } = await show(false);
    fireEvent.change(screen.getByLabelText(S.thresholdLabel), { target: { value: "0.5" } });
    fireEvent.click(screen.getByRole("button", { name: S.save }));
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => (c[1] as RequestInit | undefined)?.method === "PATCH")).toBe(true));
    const patch = fetchMock.mock.calls.find((c) => (c[1] as RequestInit | undefined)?.method === "PATCH")!;
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({ similarity_threshold: 0.5 });
  });
});

describe("the relevance section with the cross-encoder on", () => {
  it("is as it was: the rerank line, the Cohere light, the slider, the coverage, the article's score", async () => {
    const { view } = await show(true);
    expect(screen.getByText(C.rerankLine.replace("{reranked}", "6").replace("{scorable}", "10"))).toBeInTheDocument();
    expect(screen.getByText(C.cohere + C.coherePartial)).toBeInTheDocument();
    expect(screen.getByText(S.rerankLabel)).toBeInTheDocument();
    expect(screen.getByText(S.rerankFooter)).toBeInTheDocument();
    expect(screen.getByText(S.coverageLine.replace("{scored}", "6").replace("{scorable}", "10"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: S.scoreMissing.replace("{n}", "4") })).toBeInTheDocument();
    expect(screen.getByText("⊕ 0.812")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: S.recalculateScores }))
      .toHaveAttribute("title", S.rescoreAllHint);
    fireEvent.click(screen.getByRole("button", { name: S.curve.toggle }));
    expect(await screen.findByRole("button", { name: S.curve.scoreRerank })).toBeInTheDocument();
    expect(rerankMentions(view.container).length).toBeGreaterThan(0);
  });

  it("sends the rerank threshold with the semantic one, as before", async () => {
    const { fetchMock } = await show(true);
    fireEvent.change(screen.getByLabelText(S.thresholdLabel), { target: { value: "0.5" } });
    fireEvent.click(screen.getByRole("button", { name: S.save }));
    await waitFor(() => expect(fetchMock.mock.calls.some((c) => (c[1] as RequestInit | undefined)?.method === "PATCH")).toBe(true));
    const patch = fetchMock.mock.calls.find((c) => (c[1] as RequestInit | undefined)?.method === "PATCH")!;
    expect(JSON.parse(String((patch[1] as RequestInit).body))).toEqual({ similarity_threshold: 0.5, rerank_threshold: 0.6412 });
  });
});

// The readiness strip sits above the tabs of the same page. The server still lists the
// cross-encoder's coverage row while the switch is off, as `not_applicable` (api/outputs.py,
// tests/test_a_scenario_says_what_it_is_missing.py), and the strip's detail table showed it:
// "Cross-encoder scores, not for this review", the "off" badge the page must not carry.

const R = en.scenarioDetail.readiness;

/** The outputs answer of the server on each side of the switch (api/outputs.scenario_outputs). */
function outputsAnswer(on: boolean): ScenarioOutputs {
  const row = (o: Partial<ScenarioOutput>): ScenarioOutput => ({
    key: "", name: "", shape: "coverage", state: "ready", n: null, of: null, n_done: null,
    over: "corpus", generated_at: null, why: null, cost: "free", stage: "", tab: "review",
    needs: null, rebuild: null, ...o,
  });
  const scores = row({ key: "scores", name: "Relevance scores", n: 10, of: 10, n_done: 10,
    stage: "semantic_scoring", rebuild: "POST /scenarios/{id}/rerank?missing_only=true" });
  const crossEncoder = on
    ? row({ key: "rerank", name: "Cross-encoder scores", state: "partial", n: 6, of: 10, n_done: 6,
        cost: "one_pass", stage: "cross_encoder", rebuild: "POST /scenarios/{id}/rerank?missing_only=true" })
    : row({ key: "rerank", name: "Cross-encoder scores", state: "not_applicable", cost: "one_pass",
        stage: "cross_encoder" });
  return {
    scenario_id: SID, kind: "review", n_corpus: 10, n_relevant: 6, corpus_touched_at: null,
    outputs: [scores, crossEncoder], tally: {}, todo: on ? ["rerank"] : [], complete: !on,
    errors: {}, cost_of_todo: { free: 0, one_call: 0, one_pass: on ? 1 : 0 },
  };
}

async function showStrip(on: boolean) {
  localStorage.setItem("literev-lang", "en");
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) =>
    answer(String(input).includes("/outputs") ? outputsAnswer(on) : {})));
  const view = render(
    <LanguageProvider>
      <CrossEncoderContext.Provider value={on}>
        <ReadinessStrip scenarioId={SID} onGoTo={() => {}} />
      </CrossEncoderContext.Provider>
    </LanguageProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: new RegExp(R.title) }));
  await screen.findByRole("button", { name: "Relevance scores" });
  return view;
}

describe("the readiness strip of the same page", () => {
  it("lists no cross-encoder row while the switch is off, neither as a dot nor in its table", async () => {
    const view = await showStrip(false);
    expect(rerankMentions(view.container)).toEqual([]);
    // The rest of the strip is as it was: the semantic scores are there.
    expect(screen.getByText("10 / 10")).toBeInTheDocument();
    // One row: the cross-encoder's is gone, not shown as "not for this review".
    expect(view.container.querySelectorAll("tbody tr")).toHaveLength(1);
  });

  it("lists it as before while the switch is on", async () => {
    const view = await showStrip(true);
    expect(screen.getByText("Cross-encoder scores")).toBeInTheDocument();
    expect(screen.getByText("6 / 10")).toBeInTheDocument();
    expect(view.container.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(rerankMentions(view.container).length).toBeGreaterThan(0);
  });
});
