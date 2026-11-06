import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ConceptBrowser } from "./scenario/viz/ConceptBrowser";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { clearApiKey, setApiKey, type ConceptCooccurrence, type ScenarioConcepts } from "../lib/api";
import { forgetKeyAccess } from "../lib/access";
import { CorpusNavContext, type CorpusNav } from "../lib/corpusConcepts";

// The concept browser (api/concept_table.py, api/concept_gaps.py): every concept with its count
// and its papers per year, the concepts picked sent to the Corpus tab's filter, the company of
// one concept by lift, and the synonyms a reviewer merges for this review, undoable.

const SID = "usr-browser-0001";
const B = en.scenarioDetail.knowledgeGraph.browser;
const BED = { type: "intervention", key: "bed net", label: { en: "bed nets", fr: "moustiquaires" }, n: 5,
              years: { "2021": 2, "2023": 3 } };
const ITN = { type: "intervention", key: "itn", label: { en: "ITN", fr: "ITN" }, n: 2, years: { "2022": 2 } };
const DEATH = { type: "outcome", key: "mortality", label: { en: "mortality", fr: "mortalité" }, n: 4, years: { "2023": 4 } };

const LIST: ScenarioConcepts = {
  scenario_id: SID, threshold: 0.45, n_relevant: 12, total: 3, offset: 0, pending: 0, pending_relevant: 0,
  concepts: [BED, DEATH, ITN], relevant_by_year: { "2021": 3, "2022": 4, "2023": 5 },
};
const MERGED: ScenarioConcepts = {
  ...LIST, total: 2, concepts: [{ ...BED, n: 6, merged: ["itn"] }, DEATH],
};
const COMPANY: ConceptCooccurrence = {
  n_relevant: 12, concept: { type: "intervention", key: "itn", n: 2, label: ITN.label }, min_support: 3,
  n_neighbours: 1, below_support: 2,
  neighbours: [{ type: "design", key: "cohort study", label: { en: "cohort study", fr: "étude de cohorte" },
                 n: 4, n_ab: 3, lift: 1.8 }],
};

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
           clone() { return this; }, headers: new Headers() } as unknown as Response;
}

function wrap(ui: React.ReactNode, nav?: Partial<CorpusNav>) {
  localStorage.setItem("literev-lang", "en");
  const value: CorpusNav = { request: null, filterCorpus: null, consume: () => {}, ...nav };
  return render(<LanguageProvider><CorpusNavContext.Provider value={value}>{ui}</CorpusNavContext.Provider></LanguageProvider>);
}

const fill = (s: string, v: Record<string, string>) =>
  Object.entries(v).reduce((out, [k, x]) => out.split(`{${k}}`).join(x), s);

beforeEach(() => { forgetKeyAccess(); });
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  clearApiKey();
  forgetKeyAccess();
});

describe("the concept browser", () => {
  it("lists every concept with its count and trend, and sends the picked ones to the Corpus tab", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(String(url));
      return answer(String(url).includes("/access/me") ? { read_only: false } : LIST);
    }));
    const filterCorpus = vi.fn();
    wrap(<ConceptBrowser scenarioId={SID} />, { filterCorpus });
    expect(await screen.findByText(fill(B.subtitle, { total: "3", n: "12" }))).toBeInTheDocument();
    expect(urls.some(u => u.includes(`/user-scenarios/${SID}/concepts?`) && u.includes("years=true"))).toBe(true);
    expect(screen.getByRole("img", { name: fill(B.trendOf, { name: "bed nets", from: "2021", to: "2023" }) }))
      .toBeInTheDocument();
    expect(screen.getAllByText(fill(B.count, { n: "5" })).length).toBeGreaterThan(0);
    fireEvent.click(screen.getByRole("checkbox", { name: fill(B.select, { name: "bed nets" }) }));
    fireEvent.click(screen.getByRole("checkbox", { name: fill(B.select, { name: "mortality" }) }));
    fireEvent.click(screen.getByRole("radio", { name: B.filterAll }));
    fireEvent.click(screen.getByRole("button", { name: fill(B.filterSelected, { n: "2" }) }));
    expect(filterCorpus).toHaveBeenCalledWith(
      [{ type: "intervention", label: BED.label }, { type: "outcome", label: DEATH.label }], "all");
  });

  it("merges a concept into another of its type, for this review, and offers the undo", async () => {
    setApiKey("secret");
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    let merged = false;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      calls.push({ url: u, init });
      if (u.includes("/access/me")) return answer({ read_only: false });
      if (u.includes("/concepts/cooccurring")) return answer(COMPANY);
      if (u.includes("/concept-synonyms")) {
        merged = init?.method === "POST";
        return answer({ scenario_id: SID, synonyms: merged ? [{ type: "intervention", from_key: "itn",
          to_key: "bed net", from_label: "ITN", to_label: "bed nets", created_at: null, created_by: "master" }] : [] });
      }
      if (u.includes("type=intervention")) return answer({ ...LIST, total: 2, concepts: [BED, ITN] });
      return answer(merged ? MERGED : LIST);
    }));
    vi.spyOn(window, "confirm").mockReturnValue(true);
    wrap(<ConceptBrowser scenarioId={SID} />);
    fireEvent.click(await screen.findByRole("button", { name: "ITN" }));
    const focus = await screen.findByTestId("concept-focus");
    // Its company, by lift, with the floor said.
    expect(await within(focus).findByText(fill(B.lift, { lift: "1.80" }))).toBeInTheDocument();
    expect(within(focus).getByText(fill(B.belowSupport, { n: "2", min: "3" }))).toBeInTheDocument();
    fireEvent.click(await within(focus).findByRole("button", { name: fill(B.mergeInto, { type: "Intervention" }) }));
    const target = await within(focus).findByRole("button", { name: fill(B.mergeOption, { source: "ITN", target: "bed nets" }) });
    fireEvent.click(target);
    await waitFor(() => expect(calls.some(c => c.init?.method === "POST")).toBe(true));
    const post = calls.find(c => c.init?.method === "POST")!;
    expect(post.url).toContain(`/user-scenarios/${SID}/concept-synonyms`);
    expect(JSON.parse(String(post.init!.body))).toEqual({ type: "intervention", source: "itn", target: "bed net" });
    expect((post.init!.headers as Record<string, string>)["X-API-Key"]).toBe("secret");
    expect(window.confirm).toHaveBeenCalledWith(fill(B.mergeConfirm, { source: "ITN", target: "bed nets" }));
    expect(await screen.findByText(fill(B.mergeDone, { source: "ITN", target: "bed nets" }))).toBeInTheDocument();
    // The list read again: one concept, the merged key under it, and its undo.
    expect(await screen.findByText(fill(B.mergedShort, { n: "1" }))).toBeInTheDocument();
    const after = await screen.findByTestId("concept-focus");
    fireEvent.click(within(after).getByRole("button", { name: fill(B.undoMerge, { name: "itn" }) }));
    await waitFor(() => expect(calls.some(c => c.init?.method === "DELETE")).toBe(true));
    const del = calls.find(c => c.init?.method === "DELETE")!;
    expect(del.url).toContain(`/concept-synonyms?type=intervention&source=itn`);
  });

  it("offers no merge to a read-only key", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => answer(
      String(url).includes("/access/me") ? { role: "read_only", kind: "user", read_only: true, name: "Tour" }
        : String(url).includes("/cooccurring") ? COMPANY : LIST)));
    wrap(<ConceptBrowser scenarioId={SID} />);
    fireEvent.click(await screen.findByRole("button", { name: "ITN" }));
    const focus = await screen.findByTestId("concept-focus");
    expect(within(focus).getByText(B.needsKey)).toBeInTheDocument();
    expect(within(focus).queryByRole("button", { name: fill(B.mergeInto, { type: "Intervention" }) })).toBeNull();
  });
});
