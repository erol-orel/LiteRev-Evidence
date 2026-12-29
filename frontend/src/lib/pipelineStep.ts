// The name of what the server is doing, in the interface language: the pipeline's steps
// (api/scenario_store.py, STEP_ORDER), numbered, and the phases of a search. The screens showed
// the server's own words ("semantic_scoring").
import { tOr } from "../i18n/tOr";

/** STEP_ORDER of the server; `tests/test_the_review_page_says_the_human_work.py` pins the copy. */
export const PIPELINE_STEPS = [
  "ingest", "embed", "semantic_scoring", "cross_encoder", "fulltext", "pico", "metadata",
  "extraction", "clustering", "knowledge_graph", "evidence", "variables", "actions",
] as const;

export function pipelineStepLabel(t: (k: string) => string, step: string | null | undefined): string {
  if (!step) return t("pipelineStep.unknown");
  const name = tOr(t, `pipelineStep.names.${step}`, step);
  const i = (PIPELINE_STEPS as readonly string[]).indexOf(step);
  return i < 0 ? name
    : t("pipelineStep.numbered").replace("{step}", name).replace("{k}", String(i + 1)).replace("{n}", String(PIPELINE_STEPS.length));
}
