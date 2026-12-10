// What a review costs, said once (Lot D, 10 December 2026): a price beside each of twenty
// buttons read as twenty bills. The review's paid outputs (api/outputs.py), priced from what
// such calls cost on the model in force (lib/costs.ts): the whole, and what is left to spend.
import type { CallKind, CallPrices, ScenarioOutput } from "./api";
import { estimateUsd } from "./costs";

/** An output read one article at a time: its calls per article. */
const PER_ARTICLE: Readonly<Record<string, { kind: CallKind; per: number }>> = {
  pico: { kind: "pico", per: 1 },
  extraction: { kind: "extraction", per: 1 },
  // Eight articles per call (api/knowledge_graph.py, _CONCEPT_BATCH).
  concepts: { kind: "concepts", per: 1 / 8 },
};

/** An output built once: its calls. The parameters are left out: they are read on demand, never
 *  a step a review must pay to finish. */
const BUILT_ONCE: Readonly<Record<string, { kind: CallKind; calls: number }>> = {
  brief_report: { kind: "brief", calls: 1 },
  // About ten clusters, one summary each (lib/newReview.ts, the same estimate at creation).
  clustering: { kind: "cluster_summary", calls: 10 },
  variables: { kind: "variables", calls: 1 },
  actions: { kind: "actions", calls: 1 },
};

export interface ReviewCost {
  /** Every paid output of the review, built from nothing. */
  total: number;
  /** What is not built yet, or out of date. */
  left: number;
}

/** The review's cost, or null when an output's price is unknown (no figure rather than a wrong
 *  one) or nothing in it is paid. Pure. */
export function reviewCost(outputs: readonly ScenarioOutput[] | null | undefined,
                           prices: CallPrices | null | undefined): ReviewCost | null {
  if (!outputs || !prices) return null;
  let total = 0;
  let left = 0;
  let any = false;
  for (const o of outputs) {
    if (o.state === "not_applicable" || o.state === "unknown") continue;
    const per = PER_ARTICLE[o.key];
    if (per) {
      if (!o.of) continue;
      const one = estimateUsd(prices, per.kind, 1);
      if (one === null) return null;
      const all = Math.ceil(o.of * per.per);
      const done = Math.min(all, Math.ceil((o.n_done ?? o.n ?? 0) * per.per));
      total += one * all;
      left += one * (all - done);
      any = true;
      continue;
    }
    const built = BUILT_ONCE[o.key];
    if (built) {
      const usd = estimateUsd(prices, built.kind, built.calls);
      if (usd === null) return null;
      total += usd;
      if (o.state !== "ready") left += usd;
      any = true;
    }
  }
  return any ? { total, left } : null;
}
