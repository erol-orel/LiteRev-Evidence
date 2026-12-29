import type { CorpusCounts, HumanWork, LivingReviewStatus, ScenarioOutput } from "./api";

// The state of each step of the seven-step review (scenario/steps/ReviewSteps.tsx), read from
// what the page already has: the scenario's outputs (`GET /user-scenarios/{id}/outputs`, two
// SQL queries, no model call) and the corpus counts the page polls. Nothing here is asked of
// the server on its own.
//
//   done     every output of the step is there and up to date
//   stale    built before the corpus last moved: still shown, worth rebuilding
//   partial  a per-article fact held by n of the N papers that should carry it
//   todo     not built yet, or nothing decided yet
//   unknown  the server could not measure it: never read as done, never as missing
//
// A step with nothing to measure (an output not applicable to this scenario, an empty corpus)
// has no state, and shows none.

export type StepState = "done" | "stale" | "partial" | "todo" | "unknown";
export interface PlaceState {
  state: StepState;
  n?: number | null;
  of?: number | null;
  /** What to say instead of the state's own words (`scenarioDetail.steps.state.<key>`), with its
   *  values; a value named `when` is a date, shown in the reader's language. */
  words?: { key: string; vars?: Record<string, string> };
}

/** The outputs each step and tool holds (api/outputs.py, `OUTPUTS`). */
export const OUTPUTS_OF: Readonly<Record<string, readonly string[]>> = {
  records: ["scores", "rerank"],
  extraction: ["fulltext", "pico", "extraction", "place"],
  analysis: ["epi_params"],
  synthesis: ["brief_portrait", "brief_report"],
  map: ["clustering", "knowledge_graph", "concept_graph", "concepts"],
  forecast: ["actions", "variables", "seir"],
};

/** The steps a "next" can point to, in the order a review is done. */
export const STEP_ORDER = ["search", "records", "screening", "extraction", "analysis", "synthesis", "updates"] as const;

const WORST: Record<StepState, number> = { todo: 4, partial: 3, stale: 2, unknown: 1, done: 0 };

function stateOf(o: ScenarioOutput): StepState | null {
  switch (o.state) {
    case "ready": return "done";
    case "stale": return "stale";
    case "partial": return "partial";
    case "missing": return "todo";
    case "unknown": return "unknown";
    default: return null;                       // empty, not_applicable: nothing to say
  }
}

/** Screening: the records above the threshold are the ones a reviewer decides on; those
 *  decided among them (excluded, or included) over all of them. Done, in words of its own,
 *  once a reviewer declared that the threshold IS the screening (`screening_by_threshold`):
 *  the records it keeps go on to the reading without a manual decision. The same rule as the
 *  server's `screening_complete_rule` (api/review.py), which PRISMA reads: once done, the
 *  records below the threshold count there as excluded by the automation tool. */
export function screeningState(c: CorpusCounts, byThreshold = false): PlaceState | null {
  const candidates = c.above_threshold ?? 0;
  if (candidates <= 0) return null;
  if (byThreshold) return { state: "done", words: { key: "screenedByThreshold" } };
  const includedAbove = Math.max(0, (c.included ?? 0) - (c.included_below ?? 0));
  const decided = Math.min(candidates, (c.above_excluded ?? 0) + includedAbove);
  return { state: decided >= candidates ? "done" : decided > 0 ? "partial" : "todo", n: decided, of: candidates };
}

/** Extraction, once the AI has read every relevant paper: its observations checked by a person. */
export function extractionState(human: HumanWork | null | undefined): PlaceState {
  const of = human?.observations ?? 0;
  if (of <= 0) return { state: "done", words: { key: "readByAi" } };
  const n = Math.min(of, human?.checked ?? 0);
  return n >= of ? { state: "done", words: { key: "checked" } }
    : { state: "partial", n, of, words: { key: "readByAiChecked", vars: { n: String(n), of: String(of) } } };
}

/** Living updates: watched every day (done, with its next run), watched but its last run
 *  failed, or not watched and why (`GET /user-scenarios/{id}/living-review/status`). */
export function updatesState(s: LivingReviewStatus | null | undefined): PlaceState | null {
  if (!s) return null;
  if (!s.covered) return { state: "todo", words: { key: "updatesOff", vars: { why: s.reason_text ?? "" } } };
  const last = s.last_run;
  if (last && (last.state === "error" || last.state === "interrupted")) {
    return { state: "todo", words: { key: "updatesFailed" } };
  }
  return s.next_run_at
    ? { state: "done", words: { key: "updatesOn", vars: { when: s.next_run_at } } }
    : { state: "done", words: { key: "updatesOnNoDate" } };
}

/** The state of each step and tool that has one. Pure. */
export function placeStates(outputs: readonly ScenarioOutput[] | null | undefined,
                            counts: CorpusCounts | null | undefined,
                            updates?: LivingReviewStatus | null,
                            screeningByThreshold = false,
                            human?: HumanWork | null,
                            fullTexts?: { awaiting: number; included: number; excluded: number } | null): Record<string, PlaceState> {
  const states: Record<string, PlaceState> = {};
  const u = updatesState(updates);
  if (u) states.updates = u;
  if (counts) {
    states.search = { state: (counts.total ?? 0) > 0 ? "done" : "todo" };
    let s = screeningState(counts, screeningByThreshold);
    // The full texts are a part of this step: it is not done while some wait for a decision.
    if (s?.state === "done" && fullTexts && fullTexts.awaiting > 0) {
      const decided = fullTexts.included + fullTexts.excluded;
      s = { state: "partial", n: decided, of: decided + fullTexts.awaiting,
            words: { key: "fullTextLeft", vars: { n: String(fullTexts.awaiting) } } };
    }
    if (s) states.screening = s;
  }
  if (outputs) {
    const byKey = new Map(outputs.map((o) => [o.key, o]));
    // Outside a One Health review (whose extraction applies), the epidemiological parameters are
    // read on demand: a question that has none is not asked for them at every visit.
    const optional = (o: ScenarioOutput) => o.key === "epi_params" && !o.n
      && byKey.get("extraction")?.state === "not_applicable";
    for (const [place, keys] of Object.entries(OUTPUTS_OF)) {
      let worst: { state: StepState; o: ScenarioOutput } | null = null;
      for (const key of keys) {
        const o = byKey.get(key);
        if (!o || optional(o)) continue;
        const st = stateOf(o);
        if (st && (!worst || WORST[st] > WORST[worst.state])) worst = { state: st, o };
      }
      if (!worst) continue;
      const cov = worst.o.shape === "coverage" && worst.state === "partial";
      states[place] = cov
        ? { state: worst.state, n: worst.o.n_done ?? worst.o.n, of: worst.o.of }
        : { state: worst.state };
    }
    // Written by the AI is not checked by a person: the step says how many observations a
    // reviewer checked, and is done once they all are. The reading cards have no such check:
    // a review with nothing else says who read its papers.
    if (states.extraction?.state === "done") states.extraction = extractionState(human);
  }
  return states;
}

/** The one next step: the first, in the order of the review, that is to do, under way or out
 *  of date. Null when every step that has a state is done. */
export function nextPlace(states: Record<string, PlaceState>): string | null {
  for (const key of STEP_ORDER) {
    const s = states[key]?.state;
    if (s === "todo" || s === "partial" || s === "stale") return key;
  }
  return null;
}
