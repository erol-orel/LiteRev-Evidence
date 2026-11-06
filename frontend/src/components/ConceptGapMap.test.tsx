import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConceptGapMap } from "./scenario/viz/ConceptGapMap";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { GapCellPapers, GapMapData } from "../lib/api";
import { CorpusNavContext, type CorpusNav } from "../lib/corpusConcepts";
import { designHue, gapCells, moreOnAxis, trendYears } from "../lib/gapMap";

// The evidence gap map (api/concept_gaps.py): intervention x outcome by default, each cell the
// relevant papers carrying both concepts with their study designs, a click opening its papers
// and the Corpus tab filtered by both concepts; the gaps by the one rule, and what the axes do
// not draw said on screen.

const SID = "usr-gapmap-0001";
const G = en.scenarioDetail.knowledgeGraph.gapMap;
const BED = { key: "bed net", label: { en: "bed nets", fr: "moustiquaires" }, n: 5 };
const LARV = { key: "larviciding", label: { en: "larviciding", fr: "larvicides" }, n: 3 };
const MALARIA = { key: "malaria incidence", label: { en: "malaria incidence", fr: "incidence du paludisme" }, n: 4 };
const DEATH = { key: "mortality", label: { en: "mortality", fr: "mortalité" }, n: 4 };

const MAP: GapMapData = {
  scenario_id: SID, threshold: 0.45, n_relevant: 12, row_type: "intervention", col_type: "outcome",
  types: [{ type: "intervention", concepts: 14, papers: 9 }, { type: "outcome", concepts: 3, papers: 10 },
          { type: "exposure", concepts: 2, papers: 2 }],
  rule: { min_support: 3, max_shared: 0 },
  rows: [BED, LARV], cols: [MALARIA, DEATH], rows_total: 14, cols_total: 2, rows_supported: 2, cols_supported: 2,
  cells: [
    { r: 0, c: 0, n: 2, designs: [{ key: "randomised trial", n: 1 }, { key: "cohort study", n: 1 }] },
    { r: 0, c: 1, n: 1, designs: [{ key: "", n: 1 }] },
    { r: 1, c: 0, n: 2, designs: [{ key: "randomised trial", n: 2 }] },
  ],
  gaps: [{ r: 1, c: 1, expected: 1 }], index_artefacts: [], gaps_beyond: 4, text_checked: true,
  designs: [{ key: "randomised trial", label: { en: "randomised trial", fr: "essai randomisé" }, n: 4 },
            { key: "cohort study", label: { en: "cohort study", fr: "étude de cohorte" }, n: 4 },
            { key: "", label: { en: "", fr: "" }, n: 0 }],
  pending: 0, pending_relevant: 0,
};

const PAPERS: GapCellPapers = {
  n: 2, offset: 0, papers: [
    { id: 98801, title: "Bed nets and malaria in Kenya", year: 2021, doi: "10.1/bn1", pmid: null,
      design: { en: "randomised trial", fr: "essai randomisé" } },
    { id: 98802, title: "A cohort under nets", year: 2022, doi: null, pmid: "123", design: null },
  ],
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

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the gap map's helpers", () => {
  it("read every cell of the grid, and the next step of an axis", () => {
    const cell = gapCells(MAP);
    expect(cell(0, 0)).toMatchObject({ kind: "papers", n: 2 });
    expect(cell(1, 1)).toMatchObject({ kind: "gap", expected: 1 });
    expect(cell(5, 5).kind).toBe("empty");
    expect(gapCells({ ...MAP, gaps: [], index_artefacts: [{ r: 1, c: 1, mentioned: 2 }] })(1, 1))
      .toMatchObject({ kind: "artefact", mentioned: 2 });
    expect(moreOnAxis(12, 14)).toBe(14);
    expect(moreOnAxis(12, 100)).toBe(24);
    expect(moreOnAxis(55, 100)).toBe(60);
    expect(designHue("")).toBe("slate");
    expect(designHue("randomised trial")).toBe("blue");
    expect(trendYears({ "2001": 1, "2024": 3 })).toEqual(Array.from({ length: 15 }, (_, i) => 2010 + i));
    expect(trendYears({})).toEqual([]);
  });
});

describe("the evidence gap map", () => {
  it("lists the papers of a clicked cell and filters the corpus by both concepts", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      urls.push(String(url));
      return answer(String(url).includes("/gap-map/papers") ? PAPERS : MAP);
    }));
    const filterCorpus = vi.fn();
    wrap(<ConceptGapMap scenarioId={SID} />, { filterCorpus });
    const cell = await screen.findByRole("button", {
      name: fill(G.cellCount, { row: "bed nets", col: "malaria incidence", n: "2" }) });
    expect(urls[0]).toContain(`/user-scenarios/${SID}/gap-map?`);
    fireEvent.click(cell);
    const panel = await screen.findByTestId("gap-cell-panel");
    expect(await within(panel).findByText("Bed nets and malaria in Kenya")).toBeInTheDocument();
    expect(within(panel).getByText("A cohort under nets")).toBeInTheDocument();
    expect(within(panel).getByText(fill(G.papersCount, { n: "2" }))).toBeInTheDocument();
    expect(within(panel).getByText("2021")).toBeInTheDocument();
    const links = within(panel).getAllByRole("link");
    expect(links.map(a => a.getAttribute("href"))).toEqual([
      "https://doi.org/10.1/bn1", "https://pubmed.ncbi.nlm.nih.gov/123/"]);
    expect(urls.some(u => u.includes("/gap-map/papers?row=intervention%3Abed+nets&col=outcome%3Amalaria+incidence")))
      .toBe(true);
    // The study designs of the cell's papers.
    expect(within(panel).getByText("randomised trial")).toBeInTheDocument();
    fireEvent.click(within(panel).getByRole("button", { name: G.filterBoth }));
    expect(filterCorpus).toHaveBeenCalledWith(
      [{ type: "intervention", label: BED.label }, { type: "outcome", label: MALARIA.label }], "all");
  });

  it("says a gap is a gap, and fetches no paper for it", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { urls.push(String(url)); return answer(MAP); }));
    wrap(<ConceptGapMap scenarioId={SID} />, { filterCorpus: vi.fn() });
    const gap = await screen.findByRole("button", {
      name: fill(G.cellGap, { row: "larviciding", col: "mortality", expected: "1" }) });
    fireEvent.click(gap);
    expect(await screen.findByText(fill(G.gapExplain, { expected: "1" }))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: G.filterBoth })).toBeNull();
    expect(urls.some(u => u.includes("/gap-map/papers"))).toBe(false);
    expect(screen.getByText(fill(G.rule, { min: "3" }))).toBeInTheDocument();
  });

  it("says what the axes do not draw, and draws more on demand", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { urls.push(String(url)); return answer(MAP); }));
    wrap(<ConceptGapMap scenarioId={SID} />);
    expect(await screen.findByText(fill(G.shown, { shown: "2", total: "14", type: "Intervention" }))).toBeInTheDocument();
    expect(screen.getByText(new RegExp(fill(G.gapsBeyond, { n: "4" }).replace(/[()]/g, "\\$&")))).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: fill(G.showMore, { n: "12" }) }));
    await waitFor(() => expect(urls.some(u => u.includes("rows_limit=14"))).toBe(true));
    // Another axis is asked for by type.
    fireEvent.change(screen.getByRole("combobox", { name: G.rowAxis }), { target: { value: "exposure" } });
    await waitFor(() => expect(urls.some(u => u.includes("rows=exposure") && u.includes("cols=outcome"))).toBe(true));
  });
});
