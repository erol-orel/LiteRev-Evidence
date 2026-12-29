import type { CorpusCounts, HumanWork } from "./api";
import { screeningState, type PlaceState } from "./stepStates";

// What a reviewer has to do next on a review, in plain words (Lot C, 10 December 2026). The
// review page of a user key opens on it: the first thing to do with its button, then at most
// two more. It replaces, for whoever is not in expert mode, the strip that listed every output
// of the review with its state and its price (ReadinessStrip), which a new reviewer read as
// "everything is broken".
//
// Read from what the page already has (lib/stepStates.ts: the outputs and the counts) and from
// whether a person set the threshold (`threshold_chosen`, GET /user-scenarios/{id}/settings).
// Nothing is asked of the server for it alone. Pure.
//
// The order is the order of a review: the search, the ranking of the records, the threshold,
// the screening (titles and abstracts, then full texts), the reading of the papers, the analysis (the parameters), the brief, written
// last over them. What only a person can do is said beside what the machine produces: the
// disagreements to settle, the full texts to assess, the extracted values to check. Not a to-do:
//   - a step done, or whose state could not be measured;
//   - the parameters never asked for: an extraction on demand, not a step every review takes;
//   - the living updates while they run, or while they cannot run for a reason the reviewer
//     cannot change (no owner, no query); a failed last run is said;
//   - the tools (the maps, the concepts): they are not steps of the review.

/** The places a to-do leads to (scenario/steps/places.tsx). */
export type TodoPlace = "search" | "records" | "screening" | "extraction" | "analysis" | "synthesis" | "updates";

export interface ReviewTodo {
  /** What to say: `scenarioDetail.next.todo.<key>`, with its values. */
  key: string;
  vars?: Record<string, number>;
  /** Where its button leads, and what the button says: `scenarioDetail.next.go.<go>`. */
  place: TodoPlace;
  go: string;
  /** Under way on the server: said, without a call to act. */
  waiting?: boolean;
}

/** The most a page shows: the next action and two more. */
export const MAX_TODOS = 3;

export function reviewTodos(input: {
  states: Record<string, PlaceState>;
  counts?: CorpusCounts | null;
  /** A search or a pipeline runs on the scenario (`ScenarioCounts.in_progress`). */
  inProgress?: boolean;
  /** Whether a person set the threshold; null while it is not known. */
  thresholdChosen?: boolean | null;
  /** The threshold in force, said while nobody chose it. */
  threshold?: number | null;
  /** A reviewer declared that the threshold IS the screening: nothing is left to screen. */
  screeningByThreshold?: boolean;
  /** The records retained at title and abstract still without a full-text decision. */
  fullTextLeft?: number | null;
  /** The reviewer's own tasks (`human`, GET /user-scenarios/{id}/outputs). */
  human?: HumanWork | null;
  /** Whether this key arbitrates the double blind: the owner's. */
  arbitrates?: boolean;
}): ReviewTodo[] {
  const { states, counts, inProgress = false, thresholdChosen = null, threshold = null, screeningByThreshold = false,
          fullTextLeft = null, human = null, arbitrates = false } = input;
  const out: ReviewTodo[] = [];
  const st = (k: string) => states[k];

  // 1. The search. Nothing else can be done before it has found something.
  if (counts && (counts.total ?? 0) <= 0) {
    out.push(inProgress
      ? { key: "searching", place: "search", go: "search", waiting: true }
      : { key: "searchEmpty", place: "search", go: "search" });
    return out;
  }

  // 2. The ranking of the records: done by the server, said while it runs.
  const rec = st("records");
  if (rec && (rec.state === "todo" || rec.state === "partial")) {
    out.push(rec.of
      ? { key: "ranking", vars: { n: rec.n ?? 0, of: rec.of }, place: "records", go: "records", waiting: true }
      : { key: "rankingStart", place: "records", go: "records", waiting: true });
  }

  // 3. The threshold, the decision that makes the candidates. Once the screening has begun,
  //    the reviewer has chosen to work with it as it is: it is no longer asked first.
  const scr = counts ? screeningState(counts, screeningByThreshold) : null;
  const decided = scr?.n ?? 0;
  if (thresholdChosen === false && decided === 0) {
    // The work has begun over the starting threshold: said so, and it can be kept as it is.
    out.push(threshold == null ? { key: "threshold", place: "records", go: "threshold" }
      : { key: "thresholdStart", vars: { threshold }, place: "records", go: "threshold" });
  }

  // 3 bis. The disagreements of the double blind: the votes are cast, one decision is missing.
  const conflicts = arbitrates ? human?.open_conflicts ?? 0 : 0;
  if (conflicts > 0) {
    out.push({ key: conflicts === 1 ? "conflictOne" : "conflicts", vars: { n: conflicts }, place: "screening", go: "doubleBlind" });
  }

  // 4. The screening of the records above the threshold, unless the threshold was declared
  //    the screening (then `scr` is done).
  if (scr && (scr.state === "todo" || scr.state === "partial")) {
    const left = Math.max(0, (scr.of ?? 0) - decided);
    if (left > 0) out.push({ key: left === 1 ? "screenOne" : "screen", vars: { n: left }, place: "screening", go: "screening" });
  }

  // 4 bis. The full text of the records retained, once their titles and abstracts are screened.
  if (scr?.state === "done" && (fullTextLeft ?? 0) > 0) {
    const n = fullTextLeft ?? 0;
    out.push({ key: n === 1 ? "fullTextOne" : "fullText", vars: { n }, place: "screening", go: "fullText" });
  }

  // 5. The reading of the relevant papers (full texts, reading cards, extraction).
  const ext = st("extraction");
  const toCheck = Math.max(0, (human?.observations ?? 0) - (human?.checked ?? 0));
  if (ext) {
    if (ext.words?.key === "readByAiChecked") {
      // 5 bis. Read by the AI: the values it took are the reviewer's to accept or correct.
      if (toCheck > 0) {
        out.push({ key: toCheck === 1 ? "checkOne" : "check", vars: { n: toCheck }, place: "extraction", go: "check" });
      }
    } else if (ext.state === "partial" && ext.of) {
      out.push({ key: "read", vars: { n: ext.n ?? 0, of: ext.of }, place: "extraction", go: "extraction",
                 waiting: inProgress });
    } else if (ext.state === "todo") {
      out.push({ key: "readStart", place: "extraction", go: "extraction" });
    } else if (ext.state === "stale") {
      out.push({ key: "readStale", place: "extraction", go: "extraction" });
    }
  }

  // 6. The analysis: the parameters, once asked for.
  const par = st("analysis");
  if (par) {
    if (par.state === "partial" && par.of) {
      out.push({ key: "params", vars: { n: par.n ?? 0, of: par.of }, place: "analysis", go: "analysis" });
    } else if (par.state === "stale") {
      out.push({ key: "paramsStale", place: "analysis", go: "analysis" });
    }
  }

  // 7. The brief, written last, over the reading and the analysis.
  //    Not while records are left to screen: they count as relevant until they are decided,
  //    and the brief would be written on them.
  const syn = st("synthesis");
  if (syn && (!scr || scr.state === "done")) {
    if (syn.state === "todo") out.push({ key: "brief", place: "synthesis", go: "synthesis" });
    else if (syn.state === "stale" || syn.state === "partial") {
      out.push({ key: "briefStale", place: "synthesis", go: "synthesis" });
    }
  }

  // 8. The living updates, when their last run failed.
  const upd = st("updates");
  if (upd && upd.words?.key === "updatesFailed") {
    out.push({ key: "updatesFailed", place: "updates", go: "updates" });
  }

  return out.slice(0, MAX_TODOS);
}
