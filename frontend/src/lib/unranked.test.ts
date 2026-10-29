import { describe, expect, it } from "vitest";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { unrankedCause, unrankedWarning } from "./unranked";
import type { UnrankedScoring } from "./api";

// A search whose semantic scoring produced no score says WHY, from the cause the server names
// (api/relevance.empty_scoring_reason), in both languages. It used to say "OpenAI key
// unavailable?" whatever had happened; on 28 October 2026 it was the daily cost ceiling.

const tOf = (loc: unknown) => (key: string) =>
  key.split(".").reduce<unknown>((o, k) => (o as Record<string, unknown>)?.[k], loc) as string;
const tEn = tOf(en);
const tFr = tOf(fr);
const C = en.search.unrankedCause;

const scoring = (over: Partial<UnrankedScoring>): UnrankedScoring =>
  ({ ok: false, reason_code: "no_scores", reason: "server sentence", ...over });

describe("the cause of an unranked corpus", () => {
  it("names the daily cost ceiling with its figures and its midnight in Geneva", () => {
    const s = scoring({ reason_code: "cost_ceiling", spent: 10.02, ceiling: 10, resumes_at: "2026-10-30T00:00:00+01:00" });
    expect(unrankedCause(s, tEn)).toBe(C.costCeiling.replace("{spent}", "10.02").replace("{budget}", "10.00"));
    expect(unrankedCause(s, tEn)).toMatch(/midnight, Geneva time/);
    expect(unrankedCause(s, tFr)).toMatch(/minuit, heure de Genève/);
    expect(unrankedCause(scoring({ reason_code: "cost_ceiling" }), tEn)).toBe(C.costCeilingNoFigures);
  });

  it("names a pause with its reason, a missing key, and a corpus with nothing to score", () => {
    expect(unrankedCause(scoring({ reason_code: "openai_paused", detail: "calls refused by the provider (configuration): 401" }), tEn))
      .toBe(C.openaiPaused.replace("{detail}", "calls refused by the provider (configuration): 401"));
    expect(unrankedCause(scoring({ reason_code: "no_openai_key" }), tEn)).toBe(C.noOpenaiKey);
    expect(unrankedCause(scoring({ reason_code: "nothing_to_embed" }), tEn)).toBe(C.nothingToEmbed);
  });

  it("says no score, with the error when there is one, and never guesses a cause", () => {
    expect(unrankedCause(scoring({ detail: "APITimeoutError: timed out" }), tEn))
      .toBe(C.noScoresDetail.replace("{detail}", "APITimeoutError: timed out"));
    expect(unrankedCause(scoring({}), tEn)).toBe(C.noScores);
    expect(unrankedCause(null, tEn)).toBe(C.noScores);          // an older server: no reason at all
    expect(unrankedCause(scoring({ reason_code: "something_new" }), tEn)).toBe(C.noScores);
    for (const t of [tEn, tFr]) {
      for (const code of ["cost_ceiling", "openai_paused", "no_openai_key", "nothing_to_embed", "no_scores"]) {
        const w = unrankedWarning(scoring({ reason_code: code, detail: "x", spent: 1, ceiling: 1 }), t);
        expect(w).not.toMatch(/\?\)|indisponible \?|unavailable\?/);
        expect(w).not.toContain("{cause}");
        expect(w).not.toMatch(/\{[a-z]+\}/);
      }
    }
  });
});
