import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import type { ScenarioPrisma } from "../../../lib/api";
import { PrismaSection } from "./PrismaSection";

// Every test serves the section its own PRISMA answer through fetchScenarioPrisma.
const { fetchScenarioPrisma, downloadUrl } = vi.hoisted(() => ({
  fetchScenarioPrisma: vi.fn(), downloadUrl: vi.fn(async () => undefined),
}));
vi.mock("../../../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../lib/api")>()), fetchScenarioPrisma, downloadUrl,
}));

/** A natural-language scenario as production showed it: Europe PMC failed (503), PubMed
 *  was searched with the general strategy after the model's variant found nothing, and
 *  OpenAIRE received the reduced form its four-operator cap allows. */
const PRISMA = {
  identification: {
    total_records: 5100,
    by_source: { europepmc: 0, pubmed: 7835, openaire: 1 },
    source_outcomes: { europepmc: "error", pubmed: "ok", openaire: "ok" },
    sources_failed: ["europepmc"],
    source_error_reasons: { europepmc: "Europe PMC n'a pas fini 1 requête(s) : 503 Server Error" },
    keyword_fallback_sources: ["openaire"],
    keyword_fallback_queries: { openaire: "influenza AND geneva AND incidence" },
    query_fallbacks: {
      pubmed: { why: "no_results", detail: "outputmessages: Unmatched double quote ignored.",
                first_found: 0, sent: "(influenza OR rsv) AND geneva", found: 7835 },
    },
  },
} as unknown as ScenarioPrisma;

function show(lang: "en" | "fr" = "en") {
  localStorage.setItem("literev-lang", lang);
  fetchScenarioPrisma.mockResolvedValue(PRISMA);
  render(<LanguageProvider><PrismaSection scenarioId="s" /></LanguageProvider>);
}

describe("each source says what its count answers", () => {
  it("a failed source shows its zero as a failure, with the reason in reach", async () => {
    show();
    const chip = await screen.findByText(/EuropePMC 0/);
    expect(chip.textContent).toContain("failed");
    expect(chip.getAttribute("title")).toContain("503");
    expect(document.body.textContent).toContain("EuropePMC : Europe PMC n'a pas fini");
  });

  it("a reduced query is named beside its count", async () => {
    show();
    const chip = await screen.findByText(/OpenAIRE 1/);
    expect(chip.textContent).toContain("reduced query");
  });

  it("PubMed searched with the general strategy says so, beside the count and in a note", async () => {
    show();
    const chip = await screen.findByText(/PubMed 7,835/);
    expect(chip.textContent).toContain("general strategy");
    expect(chip.getAttribute("title")).toContain("Unmatched double quote");
    const note = await screen.findByTestId("query-fallback");
    expect(note.textContent).toContain("found 0 records");
    expect(note.textContent).toContain("(outputmessages: Unmatched double quote ignored.)");
    expect(note.textContent).toContain("7,835 records");
    expect(note.textContent).toContain('"(influenza OR rsv) AND geneva"');
  });

  it("in French too", async () => {
    show("fr");
    const note = await screen.findByTestId("query-fallback");
    expect(note.textContent).toContain("stratégie générale");
    expect(note.textContent).not.toContain("{");
  });
});

describe("the diagram can be exported", () => {
  it("offers SVG, PNG and Word, each from the PRISMA route of the scenario, in the reader's language", async () => {
    show("fr");
    const bar = await screen.findByTestId("prisma-export");
    const buttons = Array.from(bar.querySelectorAll("button"));
    expect(buttons.map((b) => b.textContent)).toEqual(["SVG", "PNG", "Word"]);
    buttons[2].click();
    await vi.waitFor(() => expect(downloadUrl).toHaveBeenCalled());
    const url = String((downloadUrl.mock.calls.at(-1) as unknown[] | undefined)?.[0] ?? "");
    expect(url).toMatch(/\/user-scenarios\/s\/prisma\/export\?format=docx&lang=fr$/);
  });
});

/** A review whose queue above the threshold is finished: the records below it are excluded by
 *  the automation tool, the last box is the records retained at title and abstract (the number
 *  the exported diagram shows), and no eligibility figure is drawn. */
const DONE = {
  identification: {
    total_records: 30, by_source: { pubmed: 20, clinicaltrials: 10 }, source_outcomes: { pubmed: "ok", clinicaltrials: "ok" },
    records_from_databases: 20, records_from_registers: 10, register_sources: ["clinicaltrials"],
    figures_from: "search_run", records_screened: 30, duplicates_removed: 0, removed_not_matching: 0,
    period: { year_min: 2015, year_max: 2024 },
  },
  semantic_screening: { threshold: 0.5, above_threshold: 8, below_threshold: 22, no_abstract: 0 },
  manual_curation: { included: 5, excluded: 3, pending: 22, screening_complete: true, screened: 8, to_screen: 30,
                     manually_rescued: 0, manually_vetoed: 3 },
  title_abstract: {
    complete: true, basis: "queue_finished", records_entering: 30, removed_by_rule: 0,
    removed_by_automation_rules: 0, removed_by_other_rules: 0, removed_by_rule_reasons: [],
    records_screened: 30, above_threshold: 8, below_threshold: 22, no_abstract: 0, retained: 5,
    included_by_reviewer: 5, kept_by_threshold: 0, excluded: 25, excluded_by_reviewer: 3,
    excluded_by_automation_tool: 22, excluded_below_rerank: 0, no_abstract_not_screened: 0,
    not_yet_screened: 0, awaiting_in_queue: 0, below_threshold_not_yet_screened: 0,
    no_abstract_not_yet_screened: 0, not_scored: 0,
    automation: { method: "cosine similarity of embeddings (m)", model: "m", threshold: 0.5, rerank_threshold: 0,
                  threshold_chosen: true, threshold_set_at: "2026-12-20T10:00:00", threshold_set_by: "master",
                  declared_at: null, declared_by: null },
  },
  evidence: { total: 5, ai_auto_selected: 0, manually_rescued: 5, with_fulltext: 2, screening_complete: true },
  eligibility: { fulltext_stage: false, eligibility_assessed: false },
  included: { total_included: 5, stage: "title_abstract", awaiting_assessment: 0, screening_complete: true, note: "" },
} as unknown as ScenarioPrisma;

describe("the PRISMA card says what happened, as the exported diagram does", () => {
  it("counts the records below the threshold as excluded by the tool, named with who set it", async () => {
    localStorage.setItem("literev-lang", "en");
    fetchScenarioPrisma.mockResolvedValue(DONE);
    render(<LanguageProvider><PrismaSection scenarioId="s" /></LanguageProvider>);
    const box = await screen.findByTestId("prisma-ta-excluded");
    expect(box.textContent).toContain("Excluded by an automation tool: similarity below 50% (threshold set by the master key on");
    expect(box.textContent).not.toContain("Pending");
    // The last box: the records retained at title and abstract, the export's number, and no
    // eligibility assessed.
    expect(document.body.textContent).toContain("Stage 4: Records retained at title and abstract");
    expect(screen.getByTestId("prisma-not-assessed").textContent).toContain("Full-text eligibility not yet assessed");
    expect(document.body.textContent).not.toContain("Studies included");
    // A register apart from the databases.
    expect(screen.getByTestId("prisma-registers").textContent).toContain("Identified from registers (ClinicalTrials.gov)");
  });

  it("in French too, with no placeholder left", async () => {
    localStorage.setItem("literev-lang", "fr");
    fetchScenarioPrisma.mockResolvedValue(DONE);
    render(<LanguageProvider><PrismaSection scenarioId="s" /></LanguageProvider>);
    const box = await screen.findByTestId("prisma-ta-excluded");
    expect(box.textContent).toContain("Exclus par un outil automatique : similarité sous 50% (seuil réglé par la clé maîtresse le");
    expect(document.body.textContent).not.toMatch(/\{[a-z]+\}/);
  });
});
