// The arithmetic of the creation wizard (components/NewReviewWizard.tsx): what makes a
// question usable, a year, and the volume, duration and cost shown before « Lancer ». Pure.
import type { SearchEstimate } from "./api";
import { estimateUsd } from "./costs";

/** Above this many PubMed records, the summary suggests narrowing the question. */
export const LARGE_VOLUME = 10_000;
/** Above this many records in one database, the summary names the terms that widen the
 *  strategy the most. */
export const WIDE_FROM = 5_000;

/** The largest total a database announced for this strategy. Pure. */
export function largestCount(e: SearchEstimate | null): number {
  if (!e) return 0;
  return Math.max(e.pubmed ?? 0, ...(e.others ?? []).map((o) => o.count ?? 0));
}

/** The clusters a review's map is cut into, for the estimate of their summaries. */
const CLUSTERS_ESTIMATE = 10;
/** Articles per call of the concepts step (api/knowledge_graph.py, _CONCEPT_BATCH). */
const CONCEPT_BATCH = 8;
export const YEAR_FLOOR = 1800;

/** A question worth sending: a sentence of a few words, not a keyword. Pure. */
export function questionIsUsable(q: string): boolean {
  const words = q.trim().split(/\s+/).filter(Boolean);
  return q.trim().length >= 12 && words.length >= 3;
}

/** A year typed in a box, or null when the box is empty or holds no plausible year. Pure. */
export function parseYear(raw: string): number | null {
  const s = raw.trim();
  if (!/^\d{4}$/.test(s)) return null;
  const y = Number(s);
  return y >= YEAR_FLOOR && y <= new Date().getFullYear() + 1 ? y : null;
}

/** What the pipeline would read by itself: between `low` and `high` articles, `high` held to
 *  what it reads without asking. `capped`: more may be relevant, and those reviews wait for a
 *  threshold; `waits`: this one surely does, nothing is read before. Null when there is nothing
 *  to go by. Pure. */
export interface ReadingPlan { low: number; high: number; capped: boolean; waits: boolean }
export function readingPlan(e: SearchEstimate | null): ReadingPlan | null {
  if (!e?.relevant) return null;
  const { low, high } = e.relevant;
  const max = e.auto_read_max;
  return { low, high: Math.min(high, max), capped: high > max, waits: low > max || max <= 0 };
}

/** A duration as one reads it: "40 min", then "2.5 h" from an hour and a half on. Pure. */
export function durationText(minutes: number, lang: string): string {
  if (minutes < 90) return `${Math.max(1, Math.round(minutes))} min`;
  return `${(Math.round(minutes / 30) / 2).toLocaleString(lang)} h`;
}

/** What the paid steps of the pipeline would cost for `n` relevant articles, in dollars:
 *  one reading per article, the concepts in batches, the cluster summaries, the brief, the
 *  variables and the actions. Null when a price is unknown. Pure. */
export function reviewCostUsd(prices: Parameters<typeof estimateUsd>[0], n: number): number | null {
  if (!(n > 0)) return null;
  const parts = [
    estimateUsd(prices, "pico", n),
    estimateUsd(prices, "concepts", Math.ceil(n / CONCEPT_BATCH)),
    estimateUsd(prices, "cluster_summary", CLUSTERS_ESTIMATE),
    estimateUsd(prices, "brief", 1),
    estimateUsd(prices, "variables", 1),
    estimateUsd(prices, "actions", 1),
  ];
  if (parts[0] === null) return null;
  return parts.reduce<number>((sum, p) => sum + (p ?? 0), 0);
}
