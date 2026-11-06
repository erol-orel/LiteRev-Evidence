import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConceptFilterBar } from "./scenario/review/ConceptFilter";
import { BulkExclusionBar } from "./scenario/review/CorpusFilters";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import {
  NO_CORPUS_FILTER, type BulkExclusionPreview, type CorpusConceptFilter, type CorpusFacets,
  type ScenarioConcepts,
} from "../lib/api";
import {
  NO_CONCEPT_FILTER, addConcept, conceptDisplayLabel, conceptFilterQuery, removeConcept,
} from "../lib/corpusConcepts";

// The concept filter of the Corpus tab (api/concept_table.py): the reviewer picks concepts of
// the relevant papers, each with the number of relevant papers carrying it, the list keeps the
// papers carrying any or all of them, and the bulk exclusion acts on exactly those papers.

const SID = "usr-concepts-0001";
const C = en.scenarioDetail.corpus;
const F = C.conceptFilter;
const DENGUE = { type: "pathogen", label: { en: "dengue virus", fr: "virus de la dengue" } };
const ALBOPICTUS = { type: "vector", label: { en: "Aedes albopictus", fr: "Aedes albopictus" } };

const CONCEPTS: ScenarioConcepts = {
  scenario_id: SID, threshold: 0.45, n_relevant: 410, total: 2, pending: 0, pending_relevant: 0,
  concepts: [{ ...DENGUE, key: "dengue virus", n: 120 }, { ...ALBOPICTUS, key: "aedes albopictus", n: 45 }],
};

const FACETS: CorpusFacets = {
  scenario_id: SID, threshold: 0.45, total: 1200,
  abstract: { yes: 1000, no: 200 },
  language: { en: 900, other: 250, unknown: 50, unclassified: 0, classifying: false, detected: 120 },
  fulltext: { yes: 300, no: 900 },
  relevant: { total: 410, by_hand: 10, by_threshold: 400, fulltext: 110, abstract_only: 297, title_only: 3 },
  excluded: 20, excluded_by_rule: 0, double_blind: false,
};

const PREVIEW: BulkExclusionPreview = {
  criteria: ["concept"], reason: "Concept: dengue virus (pathogen)", matching: 130, excludable: 118,
  kept_included: 12, already_excluded: 0, kept_votes: 0, relevant_now: 100, language_detected: 0,
  double_blind: false, languages_pending: 0, ready: true, blocked: null, concept_labels: ["dengue virus"],
};

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
           clone() { return this; }, headers: new Headers() } as unknown as Response;
}

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

const fill = (s: string, v: Record<string, string>) =>
  Object.entries(v).reduce((out, [k, x]) => out.split(`{${k}}`).join(x), s);

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the concept filter values", () => {
  it("add a concept once, combine them, and send the map's key", () => {
    let f: CorpusConceptFilter = addConcept(NO_CONCEPT_FILTER, DENGUE);
    expect(addConcept(f, { type: "pathogen", label: { en: "Dengue Virus", fr: "" } })).toBe(f);
    expect(conceptFilterQuery(f)).toEqual({ concepts: ["pathogen:dengue virus"] });
    f = { ...addConcept(f, ALBOPICTUS), mode: "all" };
    expect(conceptFilterQuery(f)).toEqual({
      concepts: ["pathogen:dengue virus", "vector:Aedes albopictus"], conceptMode: "all" });
    // One concept left: AND and OR are the same list, and the filter says "any" again.
    expect(removeConcept(f, DENGUE)).toEqual({ concepts: [ALBOPICTUS], mode: "any" });
    expect(conceptFilterQuery(NO_CONCEPT_FILTER)).toEqual({});
    expect(conceptDisplayLabel(DENGUE, "fr")).toBe("virus de la dengue");
  });
});

describe("the concept filter bar", () => {
  it("lists the concepts of the relevant papers with their counts, and picks one", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { urls.push(String(url)); return answer(CONCEPTS); }));
    const onChange = vi.fn();
    wrap(<ConceptFilterBar scenarioId={SID} threshold={0.6} value={NO_CONCEPT_FILTER} onChange={onChange} />);
    fireEvent.change(screen.getByRole("combobox", { name: F.placeholder }), { target: { value: "deng" } });
    const option = await screen.findByRole("option", {
      name: fill(F.option, { name: "dengue virus", type: "Pathogen", n: "120" }) });
    expect(screen.getByText(fill(F.countsOver, { n: "410" }))).toBeInTheDocument();
    await waitFor(() => expect(urls.some((u) => u.includes(`/user-scenarios/${SID}/concepts?q=deng`)
                                               && u.includes("threshold=0.6"))).toBe(true));
    fireEvent.click(option);
    expect(onChange).toHaveBeenLastCalledWith({ concepts: [DENGUE], mode: "any" });
  });

  it("shows the concepts picked, removes one, and toggles AND and OR", () => {
    const onChange = vi.fn();
    wrap(<ConceptFilterBar scenarioId={SID} value={{ concepts: [DENGUE, ALBOPICTUS], mode: "any" }}
      onChange={onChange} pending={25} />);
    const all = screen.getByRole("radio", { name: F.all });
    expect(screen.getByRole("radio", { name: F.any })).toHaveAttribute("aria-checked", "true");
    fireEvent.click(all);
    expect(onChange).toHaveBeenLastCalledWith({ concepts: [DENGUE, ALBOPICTUS], mode: "all" });
    fireEvent.click(screen.getByRole("button", { name: fill(F.remove, { name: "dengue virus" }) }));
    expect(onChange).toHaveBeenLastCalledWith({ concepts: [ALBOPICTUS], mode: "any" });
    expect(screen.getByText(F.note)).toBeInTheDocument();
    expect(screen.getByText(fill(F.pending, { n: "25" }))).toBeInTheDocument();
  });

  it("offers no AND and OR for a single concept", () => {
    wrap(<ConceptFilterBar scenarioId={SID} value={{ concepts: [DENGUE], mode: "any" }} onChange={() => {}} />);
    expect(screen.queryByRole("radiogroup")).toBeNull();
  });
});

describe("a bulk exclusion with a concept filter on", () => {
  it("offers only the papers listed, and sends the concepts with the count it stated", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).includes("/preview")) return answer(PREVIEW);
      return answer({ batch_id: 9, excluded: 118, was_relevant: 100, reason: PREVIEW.reason,
                      criteria: ["concept"], double_blind: false });
    }));
    const onChanged = vi.fn();
    const concepts: CorpusConceptFilter = { concepts: [DENGUE], mode: "any" };
    wrap(<BulkExclusionBar scenarioId={SID} facets={FACETS} filters={NO_CORPUS_FILTER} concepts={concepts}
      onChanged={onChanged} last={null} />);
    // "All without an abstract" would reach beyond the papers on screen: not offered.
    expect(screen.queryByRole("button", { name: C.bulkExcludeNoAbstract })).toBeNull();
    expect(screen.queryByRole("button", { name: C.bulkExcludeNotEnglish })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: C.bulkExcludeListed }));
    expect(await screen.findByText(C.bulkDialogReason.replace(
      "{reason}", `${C.bulkCriterion.concept}: dengue virus`))).toBeInTheDocument();
    expect(calls[0].url).toContain(`/bulk-exclusions/preview?concepts=pathogen%3Adengue+virus`);
    fireEvent.click(screen.getByRole("button", { name: C.bulkDialogConfirm.replace("{n}", "118") }));
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
    const post = calls.find((c) => c.init?.method === "POST")!;
    expect(JSON.parse(String(post.init!.body))).toEqual({
      abstract: null, language: null, fulltext: null, expected: 118,
      concepts: ["pathogen:dengue virus"], concept_mode: "any" });
  });

  it("names the concepts a criterion is narrowed to", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ ...PREVIEW, criteria: ["no_abstract"], reason: "No abstract" })));
    wrap(<BulkExclusionBar scenarioId={SID} facets={FACETS} filters={{ abstract: false, language: null, fulltext: null }}
      concepts={{ concepts: [DENGUE, ALBOPICTUS], mode: "all" }} onChanged={() => {}} last={null} />);
    fireEvent.click(screen.getByRole("button", { name: C.bulkExcludeListed }));
    expect(await screen.findByText(fill(C.bulkDialogConcepts, {
      concepts: `dengue virus${F.joinAll}Aedes albopictus` }))).toBeInTheDocument();
    expect(screen.getByText(C.bulkDialogReason.replace("{reason}", C.bulkCriterion.no_abstract))).toBeInTheDocument();
  });
});
