import { describe, expect, it } from "vitest";
import type { CorpusCounts, ScenarioOutput } from "./api";
import { nextPlace, placeStates, screeningState, updatesState } from "./stepStates";
import type { LivingReviewStatus } from "./api";

// Where each step of the seven-step review stands, read from the scenario's outputs and the
// corpus counts the page already has (delivery 2).

function out(key: string, state: ScenarioOutput["state"], extra: Partial<ScenarioOutput> = {}): ScenarioOutput {
  return {
    key, name: key, shape: "artefact", state, n: null, of: null, n_done: null, generated_at: null,
    why: null, cost: "free", stage: "x", tab: "x", needs: null, rebuild: null, ...extra,
  };
}

const COUNTS = {
  threshold: 0.45, total: 1200, above_threshold: 400, below_threshold: 700, unscored: 100, scored: 1100,
  reranked: 0, relevant: 380, above_excluded: 20, above_rerank_cut: 0, included_below: 5, included: 105,
  excluded: 30, pending: 1065, with_fulltext: 40, chunkless: 0,
} as CorpusCounts;

describe("the state of each step", () => {
  it("is the worst of its outputs, a coverage under way with its share", () => {
    const states = placeStates([
      out("scores", "ready", { shape: "coverage", n: 1100, of: 1200, n_done: 1200 }),
      out("fulltext", "ready", { shape: "coverage" }),
      out("pico", "partial", { shape: "coverage", n: 120, of: 380, n_done: 150 }),
      out("brief_portrait", "ready"),
      out("brief_report", "stale"),
      out("epi_params", "missing", { shape: "coverage" }),
      out("clustering", "unknown"),
      out("actions", "not_applicable"),
      out("variables", "not_applicable"),
    ], COUNTS);
    expect(states.records).toEqual({ state: "done" });
    expect(states.extraction).toEqual({ state: "partial", n: 150, of: 380 });
    expect(states.synthesis).toEqual({ state: "stale" });
    expect(states.analysis).toEqual({ state: "todo" });
    expect(states.map).toEqual({ state: "unknown" });
    // Not applicable to a literature review: no state at all.
    expect(states.forecast).toBeUndefined();
  });

  it("does not call done what no person has done", () => {
    const read = [out("pico", "ready", { shape: "coverage" })];
    const screened = { ...COUNTS, above_excluded: 300, included: 100, included_below: 0 };
    const human = { open_conflicts: 0, observations: 41, checked: 12 };
    const at = (h: typeof human | null, awaiting = 0) => placeStates(read, screened, null, false, h, { awaiting, included: 2, excluded: 1 });
    expect(at(human).extraction).toMatchObject({ state: "partial", n: 12, of: 41, words: { key: "readByAiChecked" } });
    expect(at({ ...human, checked: 41 }).extraction).toEqual({ state: "done", words: { key: "checked" } });
    expect(at(null).extraction).toEqual({ state: "done", words: { key: "readByAi" } });
    // The full texts are a part of the screening.
    expect(at(null).screening.state).toBe("done");
    expect(at(null, 7).screening).toEqual({ state: "partial", n: 3, of: 10, words: { key: "fullTextLeft", vars: { n: "7" } } });
  });

  it("does not ask a review of another question for epidemiological parameters", () => {
    const analysis = (extraction: ScenarioOutput["state"], n: number) => placeStates([
      out("extraction", extraction, { shape: "coverage" }),
      out("epi_params", "partial", { shape: "coverage", n, of: 17, n_done: n }),
    ], COUNTS).analysis;
    expect(analysis("not_applicable", 0)).toBeUndefined();
    expect(analysis("not_applicable", 3)).toEqual({ state: "partial", n: 3, of: 17 });
    expect(analysis("ready", 0)).toEqual({ state: "partial", n: 0, of: 17 });
  });

  it("counts the screening decided among the records above the threshold", () => {
    // 20 excluded above, 105 included of which 5 below: 120 of the 400 above are decided.
    expect(screeningState(COUNTS)).toEqual({ state: "partial", n: 120, of: 400 });
    expect(screeningState({ ...COUNTS, above_excluded: 0, included: 0, included_below: 0 }))
      .toEqual({ state: "todo", n: 0, of: 400 });
    expect(screeningState({ ...COUNTS, above_excluded: 300, included: 100, included_below: 0 }))
      .toEqual({ state: "done", n: 400, of: 400 });
    expect(screeningState({ ...COUNTS, above_threshold: 0 })).toBeNull();
    // The threshold declared the screening: done, in its own words, whatever was decided.
    expect(screeningState(COUNTS, true)).toEqual({ state: "done", words: { key: "screenedByThreshold" } });
    expect(screeningState({ ...COUNTS, above_threshold: 0 }, true)).toBeNull();
  });

  it("says the search is done once it holds records", () => {
    expect(placeStates(null, COUNTS).search).toEqual({ state: "done" });
    expect(placeStates(null, { ...COUNTS, total: 0 }).search).toEqual({ state: "todo" });
    expect(placeStates(null, null)).toEqual({});
  });

  it("says whether the review is watched, its next run, or why not", () => {
    const base = { scenario_id: "s", covered: true, reason: null, reason_text: null,
      schedule: { enabled: true, at: "00:00", days: 1 }, next_run_at: "2026-11-14T23:00:00Z", last_run: null,
      runs: [], alerts: { schedule: { enabled: true, at: "07:10" }, last_run: null, next_run_at: null } } as unknown as LivingReviewStatus;
    expect(updatesState(base)).toEqual({ state: "done", words: { key: "updatesOn", vars: { when: "2026-11-14T23:00:00Z" } } });
    expect(updatesState({ ...base, covered: false, reason: "no_owner", reason_text: "no address subscribed" }))
      .toEqual({ state: "todo", words: { key: "updatesOff", vars: { why: "no address subscribed" } } });
    expect(updatesState({ ...base, last_run: { state: "error" } as LivingReviewStatus["last_run"] }))
      .toEqual({ state: "todo", words: { key: "updatesFailed" } });
    expect(updatesState(null)).toBeNull();
    // A review not watched while everything else is done: watching it is the next step.
    expect(nextPlace(placeStates(null, null, { ...base, covered: false }))).toBe("updates");
  });

  it("points at the first step to do, under way or out of date, in the order of the review", () => {
    expect(nextPlace({ search: { state: "done" }, records: { state: "done" }, screening: { state: "partial" },
                       extraction: { state: "todo" } })).toBe("screening");
    expect(nextPlace({ search: { state: "done" }, synthesis: { state: "stale" } })).toBe("synthesis");
    // A tool is never the next step, and a measure that failed is not work to do.
    expect(nextPlace({ search: { state: "done" }, map: { state: "todo" }, analysis: { state: "unknown" } })).toBeNull();
  });
});
