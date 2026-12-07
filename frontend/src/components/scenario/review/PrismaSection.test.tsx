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
