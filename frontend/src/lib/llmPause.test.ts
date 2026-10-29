import { describe, expect, it } from "vitest";
import { costCeilingOf, pauseReasonText } from "./llmPause";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

/** The server's words, as llm_usage.cost_ceiling_message writes them and a job reports them. */
const REFUSED =
  "calls refused: daily OpenAI budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time";

function translator(locale: typeof en) {
  return (key: string) => (key === "common.dailyCostCeiling" ? locale.common.dailyCostCeiling : key);
}

describe("the daily cost ceiling's reason", () => {
  it("is recognised with its figures", () => {
    expect(costCeilingOf(REFUSED)).toEqual({ spent: "10.02", budget: "10.00" });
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
});
