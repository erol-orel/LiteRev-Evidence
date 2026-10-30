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
const CF = fr.search.unrankedCause;
const BOTH: [ReturnType<typeof tOf>, string][] = [[tEn, "en"], [tFr, "fr"]];

const scoring = (over: Partial<UnrankedScoring>): UnrankedScoring =>
  ({ ok: false, reason_code: "no_scores", reason: "server sentence", ...over });

/** The raw reasons of the server's pauses: English sentences, never copied as French text. */
const ENGLISH_PAUSE = /circuit breaker is open|calls are disabled|daily LLM budget reached|calls refused:/;

describe("the cause of an unranked corpus", () => {
  it("names the emergency brake, which holds the embeddings too", () => {
    expect(unrankedCause(scoring({ reason_code: "brake" }), tEn, "en")).toBe(C.brake);
    expect(unrankedCause(scoring({ reason_code: "brake" }), tFr, "fr")).toBe(CF.brake);
    expect(CF.brake).toMatch(/frein d'urgence/);
  });

  it("still says a daily ceiling recorded before #422, with its figures", () => {
    const s = scoring({ reason_code: "cost_ceiling", spent: 10.02, ceiling: 10, resumes_at: "2026-10-30T00:00:00+01:00" });
    expect(unrankedCause(s, tEn, "en")).toBe(C.costCeiling.replace("{spent}", "10.02").replace("{budget}", "10.00"));
    expect(unrankedCause(s, tEn, "en")).toMatch(/midnight, Geneva time/);
    expect(unrankedCause(s, tFr, "fr")).toBe(CF.costCeiling.replace("{spent}", "10,02").replace("{budget}", "10,00"));
    expect(unrankedCause(s, tFr, "fr")).toMatch(/\(10,02 \$ sur 10,00 \$ aujourd'hui\)/);
    expect(unrankedCause(s, tFr, "fr")).toMatch(/minuit, heure de Genève/);
    expect(unrankedCause(scoring({ reason_code: "cost_ceiling" }), tEn, "en")).toBe(C.costCeilingNoFigures);
  });

  it("says each known pause in the interface's language, without the server's English reason", () => {
    const cases: [string, string, keyof typeof C][] = [
      ["quota", "the quota circuit breaker is open", "openaiPausedQuota"],
      ["disabled", "calls refused: OpenAI calls are disabled (OPENAI_ENABLED=0) [embedding]", "openaiPausedDisabled"],
      ["token_budget", "calls refused: daily LLM budget reached (2000/1000 tokens today)", "openaiPausedTokenBudget"],
    ];
    for (const [kind, detail, key] of cases) {
      const s = scoring({ reason_code: "openai_paused", pause_kind: kind, detail });
      expect(unrankedCause(s, tEn, "en")).toBe(C[key]);
      expect(unrankedCause(s, tFr, "fr")).toBe(CF[key]);
      expect(unrankedWarning(s, tFr, "fr")).not.toMatch(ENGLISH_PAUSE);
    }
  });

  it("keeps a refused key or model, and a pause of no known kind, as a technical detail", () => {
    const refused = "calls refused by the provider (configuration): Error code: 404 - model not found";
    const s = scoring({ reason_code: "openai_paused", pause_kind: "refused", detail: refused });
    expect(unrankedCause(s, tEn, "en")).toBe(C.openaiPausedRefused.replace("{detail}", refused));
    expect(unrankedCause(s, tFr, "fr")).toBe(CF.openaiPausedRefused.replace("{detail}", refused));
    expect(unrankedCause(s, tFr, "fr")).toMatch(/^OpenAI a refusé la clé ou le modèle .*\(détail technique : /);
    const other = scoring({ reason_code: "openai_paused", pause_kind: "other", detail: "something new" });
    expect(unrankedCause(other, tFr, "fr")).toBe(CF.openaiPaused.replace("{detail}", "something new"));
    // An older server sends no kind: the reason is still said, as a detail.
    expect(unrankedCause(scoring({ reason_code: "openai_paused", detail: "x" }), tEn, "en"))
      .toBe(C.openaiPaused.replace("{detail}", "x"));
    expect(unrankedCause(scoring({ reason_code: "openai_paused", pause_kind: "refused" }), tEn, "en")).toBe(C.noScores);
  });

  it("names a missing key and a corpus without an abstract", () => {
    expect(unrankedCause(scoring({ reason_code: "no_openai_key" }), tEn, "en")).toBe(C.noOpenaiKey);
    expect(unrankedCause(scoring({ reason_code: "nothing_to_embed" }), tEn, "en")).toBe(C.nothingToEmbed);
    expect(unrankedCause(scoring({ reason_code: "nothing_to_embed" }), tFr, "fr")).toBe(CF.nothingToEmbed);
    // The scoring compares a title alone too: it is the relevant subset that needs an
    // abstract, not the scoring, and the sentence no longer says there was nothing to score.
    for (const s of [C.nothingToEmbed, CF.nothingToEmbed]) {
      expect(s).toMatch(/relevant subset|sous-ensemble pertinent/);
      expect(s).not.toMatch(/compare with the question|comparer à la question|nothing to score|rien à noter/);
    }
  });

  it("says the error when there is one, admits an unknown cause, and never guesses", () => {
    expect(unrankedCause(scoring({ detail: "APITimeoutError: timed out" }), tEn, "en"))
      .toBe(C.noScoresDetail.replace("{detail}", "APITimeoutError: timed out"));
    expect(unrankedCause(scoring({}), tEn, "en")).toBe(C.noScores);
    expect(unrankedCause(null, tEn, "en")).toBe(C.noScores);          // an older server: no reason at all
    expect(unrankedCause(scoring({ reason_code: "something_new" }), tEn, "en")).toBe(C.noScores);
    // The fallback does not repeat the sentence it is meant to explain ("no score, because no
    // score"): it says that the server could not identify the cause.
    for (const [t, lang] of BOTH) {
      const w = unrankedWarning(null, t, lang);
      expect(w).toMatch(lang === "en" ? /could not identify/ : /n'a pas su identifier/);
      expect(w).not.toMatch(/no score, because the embedding service returned no score/);
      expect(w).not.toMatch(/aucun score, car le service d'embedding n'a rendu aucun score/);
    }
    for (const [t, lang] of BOTH) {
      for (const code of ["brake", "cost_ceiling", "openai_paused", "no_openai_key", "nothing_to_embed", "no_scores"]) {
        const w = unrankedWarning(scoring({ reason_code: code, detail: "x", spent: 1, ceiling: 1 }), t, lang);
        expect(w).not.toMatch(/\?\)|indisponible \?|unavailable\?/);
        expect(w).not.toContain("{cause}");
        expect(w).not.toMatch(/\{[a-z]+\}/);
      }
    }
  });
});
