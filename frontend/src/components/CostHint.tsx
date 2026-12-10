import { useI18n } from "../i18n/LanguageProvider";
import type { CallKind } from "../lib/api";
import { estimateUsd, formatUsdEstimate, useCallPrices } from "../lib/costs";
import { useExpertMode } from "../lib/expertMode";
import { useIsMaster } from "../lib/access";
import { useReviewSteps } from "../lib/preview";

/** Calls of one kind a paid action makes. */
export interface CostPart { kind: CallKind; calls: number }

/** The estimated cost of a paid action, shown beside its button before it is clicked: `calls`
 *  calls of `kind` (or the sum of `parts`, for an action that makes calls of several kinds),
 *  priced from what such calls cost over 30 days on the model in force (lib/costs.ts). Nothing
 *  when nothing would be called or a price is unknown. For a key that has the seven-step
 *  review (lib/preview.ts, `useReviewSteps`), in the expert mode: outside it, the review says
 *  its cost once, under its next action, and an action from CONFIRM_ABOVE_USD up says its own
 *  in its confirmation (Lot D). The master key's only: LiteRev is free for a user key, which is
 *  never shown a cost. */
export function CostHint({ kind, calls = 0, parts, className = "" }: {
  kind?: CallKind; calls?: number; parts?: readonly CostPart[]; className?: string;
}) {
  const { t } = useI18n();
  const master = useIsMaster();
  const offered = useReviewSteps().offered;
  const expert = useExpertMode().on;
  const prices = useCallPrices(master && offered && expert);
  if (!master || !offered || !expert) return null;
  const all = (parts ?? (kind ? [{ kind, calls }] : [])).filter((p) => p.calls > 0);
  if (all.length === 0) return null;
  let usd = 0;
  for (const p of all) {
    const one = estimateUsd(prices, p.kind, p.calls);
    if (one === null) return null;
    usd += one;
  }
  const n = all.reduce((a, p) => a + p.calls, 0);
  const first = prices?.kinds?.[all[0].kind];
  const measured = all.every((p) => prices?.kinds?.[p.kind]?.basis === "measured");
  const title = t(measured ? "costs.titleMeasured" : "costs.titleTypical")
    .replace("{calls}", String(n))
    .replace("{each}", formatUsdEstimate(usd / n))
    .replace("{model}", first?.model ?? "")
    .replace("{days}", String(prices?.window_days ?? 30));
  return (
    <span data-testid="cost-hint" data-kind={all.map((p) => p.kind).join(" ")} title={title}
      className={`whitespace-nowrap text-[10px] text-muted ${className}`}>
      {t("costs.about").replace("{usd}", formatUsdEstimate(usd))}
    </span>
  );
}
