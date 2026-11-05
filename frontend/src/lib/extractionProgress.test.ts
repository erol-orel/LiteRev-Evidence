import { afterEach, describe, expect, it, vi } from "vitest";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import type { ExtractionRequest, ExtractionStatus } from "./api";
import {
  extractionTally, failureReasons, relevantFormula, relevantTerms, requestActive, requestSentence, tallyLine,
} from "./extractionProgress";

/** The locale's string at a dotted key, or the key itself, as the app's translator does. */
function translator(locale: typeof en, prefix = "") {
  return (key: string) => {
    const hit = (prefix + key).split(".").reduce<unknown>(
      (node, part) => (node && typeof node === "object" ? (node as Record<string, unknown>)[part] : undefined),
      locale);
    return typeof hit === "string" ? hit : key;
  };
}
const T = translator(en, "scenarioDetail.extraction.");
const TF = translator(fr, "scenarioDetail.extraction.");
const E = en.scenarioDetail.extraction;

/** The ISS scenario of November 2026: 414 relevant, 127 extracted. */
const ISS: ExtractionStatus = {
  scenario_id: "s", n_relevant: 414, n_extracted: 127, n_from_fulltext: 90, n_from_abstract: 37,
  n_pending: 257, n_observations: 900, n_given_up: 4, n_waiting_fulltext: 23, n_failing: 7,
  failure_kinds: { timeout: 3, unavailable: 6 }, n_given_up_unrecorded: 2, n_upgradable: 0,
  running: false, job: null, version: 1, request: null,
};

const request = (over: Partial<ExtractionRequest>): ExtractionRequest => ({
  requested_at: "2026-11-05T09:00:00+00:00", stop: null, reason: null, resume_at: null, remaining: 257,
  resumes: 0, max_resumes: 5, gave_up: false, ...over,
});

afterEach(() => vi.useRealTimers());

describe("the extraction's summary line", () => {
  it("counts every relevant article: extracted, queued, waiting, failed", () => {
    expect(extractionTally(ISS)).toEqual({ extracted: 127, relevant: 414, queued: 250, failed: 11, waiting: 23 });
    expect(tallyLine(ISS, T)).toBe(
      "127 of 414 relevant articles extracted · 250 queued · 23 waiting for their full text · 11 failed");
    expect(tallyLine({ ...ISS, running: true }, T)).toMatch(/^Running: 127 of 414 relevant articles extracted/);
  });

  it("leaves out the parts that are zero, never the first", () => {
    const done = { ...ISS, n_extracted: 414, n_pending: 0, n_given_up: 0, n_waiting_fulltext: 0, n_failing: 0 };
    expect(tallyLine(done, T)).toBe("414 of 414 relevant articles extracted");
    expect(tallyLine({ ...done, n_extracted: 0, n_pending: 414 }, TF)).toBe("0 articles pertinents extraits sur 414 · 414 en file");
  });

  it("lists the failures by the reason of their last call", () => {
    expect(failureReasons(ISS, T)).toBe(
      "3 timed out, 6 the AI provider did not answer, 2 given up before the reason was recorded");
    expect(failureReasons({ ...ISS, failure_kinds: {}, n_given_up_unrecorded: 0 }, T)).toBe("");
    expect(failureReasons(ISS, TF)).not.toContain("{");
  });
});

describe("the request carried to its end", () => {
  const when = (iso: string) => `[${iso}]`;

  it("says nothing without a request, or while a run goes", () => {
    expect(requestSentence(ISS, T, when)).toBeNull();
    expect(requestSentence({ ...ISS, running: true, request: request({ stop: "failures" }) }, T, when)).toBeNull();
    expect(requestActive({ request: null })).toBe(false);
    expect(requestActive({ request: request({ gave_up: true }) })).toBe(false);
    expect(requestActive({ request: request({}) })).toBe(true);
  });

  it("says that the daily LLM budget stopped it, and when it resumes by itself", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-05T15:00:00Z"));
    const reason = "calls refused: daily LLM cost budget reached ($20.04 of $20.00 today); calls resume at midnight Geneva time";
    const st = { ...ISS, request: request({ stop: "ceiling", reason, resume_at: "2026-11-05T23:00:00+00:00" }) };
    const said = requestSentence(st, T, when)!;
    expect(said).toBe(E.request.ceiling.replace("{spent}", "20.04").replace("{budget}", "20.00")
      .replace("{when}", "[2026-11-05T23:00:00+00:00]").replace("{n}", "257"));
    expect(said).toContain("LLM budget");
    expect(said).not.toContain("OpenAI");
    // A reason stored before the marker named the LLM budget still reads as the ceiling.
    const legacy = { ...st, request: { ...st.request!, reason: "calls refused: daily OpenAI budget reached ($10.10 of $10.00 today)" } };
    expect(requestSentence(legacy, TF, when)).toContain("10.10");
  });

  it("names every other cause, a restart included", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-05T15:00:00Z"));
    const later = "2026-11-05T15:10:00+00:00";
    for (const [stop, key] of [["brake", "brake"], ["provider", "provider"], ["failures", "failures"],
      ["error", "error"], ["corpus_moved", "corpusMoved"], ["scores_stale", "scoresStale"]] as const) {
      const said = requestSentence({ ...ISS, request: request({ stop, reason: "4 failures in a row", resume_at: later }) }, T, when);
      expect(said, stop).toBe((E.request as Record<string, string>)[key]
        .replace("{n}", "257").replace("{when}", `[${later}]`).replace("{reason}", "4 failures in a row"));
    }
    // Cut by a restart: no stop, resumed at the server's next look.
    expect(requestSentence({ ...ISS, request: request({}) }, T, when)).toBe(
      E.request.restart.replace("{when}", E.request.soon).replace("{n}", "257"));
    // A resume date already past reads "within a few minutes", never a date in the past.
    expect(requestSentence({ ...ISS, request: request({ stop: "failures", resume_at: "2026-11-05T14:00:00Z" }) }, T, when))
      .toContain(E.request.soon);
  });

  it("says when it gave up resuming by itself", () => {
    const st = { ...ISS, request: request({ stop: "provider", gave_up: true, resumes: 5, reason: "overloaded" }) };
    expect(requestSentence(st, T, when)).toBe(E.request.gaveUp.replace("{resumes}", "5")
      .replace("{reason}", "overloaded").replace("{n}", "257"));
  });

  it("counts the papers left for a re-read from the full text", () => {
    const st = { ...ISS, n_upgradable: 12, request: request({ stop: "failures", reread_fulltext: true }) };
    expect(requestSentence(st, T, when)).toContain(" 12 articles");
  });

  it("has every sentence in both languages, with the same placeholders", () => {
    const holes = (s: string) => (s.match(/\{\w+\}/g) ?? []).sort().join(",");
    for (const [k, v] of Object.entries(en.scenarioDetail.extraction.request)) {
      expect(holes((fr.scenarioDetail.extraction.request as Record<string, string>)[k]), k).toBe(holes(v));
    }
  });
});

describe("from above the threshold to what feeds the analyses", () => {
  const t = translator(en);
  const iss = { relevant: 414, above_threshold: 1191, above_excluded: 780, above_rerank_cut: 0, included_below: 3 };

  it("adds up the server's terms", () => {
    expect(relevantTerms(iss)).toEqual({ relevant: 414, above: 1191, excluded: 780, rerankCut: 0, includedBelow: 3 });
    expect(relevantFormula(iss, t)).toBe(
      "414 feed the analyses = 1,191 above the threshold - 780 of them excluded by a reviewer"
      + " + 3 included by hand without being above it");
    expect(relevantFormula({ ...iss, above_excluded: 700, above_rerank_cut: 80 }, t))
      .toContain("- 80 of them under the cross-encoder's cut");
  });

  it("says nothing rather than a sum that does not hold, or from an older answer", () => {
    expect(relevantFormula({ ...iss, included_below: 4 }, t)).toBeNull();
    expect(relevantFormula({ relevant: 414, above_threshold: 1191 }, t)).toBeNull();
  });
});
