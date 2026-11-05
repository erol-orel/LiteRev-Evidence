import { describe, expect, it } from "vitest";
import { ceilingSentence, costCeilingOf, isAdminPause, pauseReasonText } from "./llmPause";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

/** The server's words, as llm_usage.cost_ceiling_message writes them and a job reports them. */
const REFUSED =
  "calls refused: daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time";

/** The locale's string at a dotted key, or the key itself, as the app's translator does. */
function translator(locale: typeof en) {
  return (key: string) => {
    const hit = key.split(".").reduce<unknown>(
      (node, part) => (node && typeof node === "object" ? (node as Record<string, unknown>)[part] : undefined),
      locale);
    return typeof hit === "string" ? hit : key;
  };
}

describe("the daily cost ceiling's reason", () => {
  it("is recognised with its figures", () => {
    expect(costCeilingOf(REFUSED)).toEqual({ spent: "10.02", budget: "10.00" });
    // The words since the ceiling counts both providers' chat calls: the LLM budget, not OpenAI's.
    expect(costCeilingOf("calls refused: daily LLM cost budget reached ($20.04 of $20.00 today); calls resume at midnight Geneva time"))
      .toEqual({ spent: "20.04", budget: "20.00" });
    expect(costCeilingOf("OpenAI calls are disabled (OPENAI_ENABLED=0)")).toBeNull();
    expect(costCeilingOf(null)).toBeNull();
  });

  it("is said in the interface's language, with the figures and the reset", () => {
    const inEnglish = pauseReasonText(REFUSED, translator(en));
    const inFrench = pauseReasonText(REFUSED, translator(fr));
    for (const text of [inEnglish, inFrench]) {
      expect(text).toContain("10.02");
      expect(text).toContain("10.00");
      expect(text).not.toContain("{");
    }
    expect(inFrench).toContain("Genève");
    expect(inFrench).not.toContain("calls refused");
    expect(inEnglish).toContain("Geneva");
  });

  it("leaves any other reason as the server wrote it", () => {
    const other = "calls refused by the provider (configuration): 401";
    expect(pauseReasonText(other, translator(fr))).toBe(other);
    expect(pauseReasonText(undefined, translator(fr))).toBe("");
  });

  it("has a sentence of its own where a stopped run blamed the provider", () => {
    for (const key of ["scenarioDetail.extraction.pausedCeiling",
                       "scenarioDetail.knowledgeGraph.annotation.lastPausedCeiling"]) {
      const inEnglish = ceilingSentence(REFUSED, translator(en), key);
      const inFrench = ceilingSentence(REFUSED, translator(fr), key);
      for (const text of [inEnglish, inFrench]) {
        expect(text).not.toBeNull();
        expect(text).toContain("10.02");
        expect(text).toContain("10.00");
        expect(text).not.toContain("{");
        expect(text).not.toContain(key);
      }
      // The cause is the budget, and it says when to start again; never the provider.
      expect(inEnglish).toContain("budget");
      expect(inEnglish).toContain("midnight");
      expect(inEnglish).not.toMatch(/provider|unavailable/i);
      expect(inFrench).toContain("budget");
      expect(inFrench).toContain("minuit");
      expect(inFrench).not.toMatch(/fournisseur|indisponible|ne répondait pas/i);
      // Any other reason keeps the caller's own sentence.
      expect(ceilingSentence("calls refused by the provider (configuration): 401", translator(en), key)).toBeNull();
      expect(ceilingSentence(null, translator(en), key)).toBeNull();
    }
  });

  it("says the admin panel's emergency brake in the interface's language", () => {
    // llm_usage.ADMIN_PAUSE_MARKER, as a paused job reports it.
    const braked = "calls refused: OpenAI calls paused from the admin panel [extraction]; calls resume when the brake is released";
    expect(isAdminPause(braked)).toBe(true);
    expect(isAdminPause(REFUSED)).toBe(false);
    expect(pauseReasonText(braked, translator(en))).toBe(en.common.adminPaused);
    expect(pauseReasonText(braked, translator(fr))).toBe(fr.common.adminPaused);
  });
});
