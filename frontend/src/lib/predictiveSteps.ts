import type { PredictiveSteps } from "./api";

const SENTENCES: Record<PredictiveSteps["status"], string> = {
  started: "started",
  present: "present",
  in_pipeline: "inPipeline",
  waiting: "waiting",
  empty: "empty",
  not_started: "notStarted",
  error: "notStarted",
};

/** The sentence the scenario header shows once a review was made predictive: what became of
 *  its variables and model spec and its recommended actions, the two steps its pipeline
 *  skipped. Null when the patch was no such switch. Every status the server answers has its
 *  sentence, an unknown one included: the switch is never followed by silence. Pure. */
export function predictiveStepsNote(
  steps: PredictiveSteps | null | undefined,
  t: (key: string) => string,
): string | null {
  if (!steps) return null;
  const key = SENTENCES[steps.status] ?? "notStarted";
  return t(`scenarioDetail.page.predictiveSteps.${key}`).replace("{reason}", steps.reason ?? "").trim();
}
