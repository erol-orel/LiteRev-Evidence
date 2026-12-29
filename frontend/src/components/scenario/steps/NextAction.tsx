// The head of the seven-step review (Lot C, 10 December 2026): the next thing to do, with its
// button, and at most two more after it, in plain words (lib/nextActions.ts). What the server
// is doing on its own (the search, the ranking) is said beside them, without a button to act.
import { ArrowDown, ArrowRight, Check, Loader2 } from "lucide-react";
import { useState } from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { errorText } from "../../../lib/api";
import { CONFIRM_ABOVE_USD, formatUsdEstimate } from "../../../lib/costs";
import type { ReviewTodo } from "../../../lib/nextActions";
import type { ReviewCost } from "../../../lib/reviewCost";
import type { PlaceKey } from "./places";

/** The to-dos whose button has words of its own on the step it names (`next.goHere.<go>`). */
const HERE_WORDS: ReadonlySet<string> = new Set(["threshold", "screening", "fullText", "doubleBlind", "check"]);

function said(t: (k: string) => string, todo: ReviewTodo, lang: string): string {
  return Object.entries(todo.vars ?? {}).reduce(
    (text, [k, v]) => text.replace(`{${k}}`, v.toLocaleString(lang)),
    t(`scenarioDetail.next.todo.${todo.key}`));
}

/** The review's cost, said once (Lot D): what all of it costs, and what is left to spend. */
function CostLine({ cost }: { cost: ReviewCost }) {
  const { t } = useI18n();
  const total = formatUsdEstimate(cost.total);
  // Under a cent left, or nothing spent yet: one figure says it all.
  const key = cost.left < 0.005 ? "spent" : cost.left >= cost.total * 0.98 ? "total" : "left";
  return (
    <p className="text-[11px] text-muted" data-testid="review-cost"
      title={t("scenarioDetail.next.cost.hint").replace("{limit}", formatUsdEstimate(CONFIRM_ABOVE_USD))}>
      {t(`scenarioDetail.next.cost.${key}`).replace("{total}", total).replace("{left}", formatUsdEstimate(cost.left))}
    </p>
  );
}

export function NextAction({ todos, onPlace, here = null, cost = null, onKeepThreshold }: {
  /** Null while what the review holds is still being read: nothing is said yet. */
  todos: ReviewTodo[] | null;
  /** `go` says what to open there: the full texts are a part of the screening step. */
  onPlace: (place: PlaceKey, go?: string) => void;
  /** The place open under it: a to-do there is done below, and its button says so. */
  here?: PlaceKey | null;
  /** The review's cost (lib/reviewCost.ts); null when a price is unknown. */
  cost?: ReviewCost | null;
  /** Keeps the starting threshold as the review's choice; absent for a key that only reads. */
  onKeepThreshold?: (threshold: number) => Promise<void>;
}) {
  const { t, lang } = useI18n();
  const [keeping, setKeeping] = useState(false);
  const [keepError, setKeepError] = useState<string | null>(null);
  const keep = async (threshold: number) => {
    setKeeping(true);
    setKeepError(null);
    try {
      await onKeepThreshold?.(threshold);
    } catch (e) {
      setKeepError(errorText(e));
    } finally {
      setKeeping(false);
    }
  };
  if (todos === null) return null;
  const waiting = todos.filter((x) => x.waiting);
  const acts = todos.filter((x) => !x.waiting);
  const [first, ...then] = acts;
  return (
    <section aria-label={t("scenarioDetail.next.title")} data-testid="next-action"
      className="rounded-2xl border border-brand-500/25 bg-brand-500/5 px-4 py-3 space-y-2">
      {first ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p className="min-w-0 flex-1 text-sm text-white">
            <span className="mr-2 text-[10.5px] font-semibold uppercase tracking-wider text-brand-300">
              {t("scenarioDetail.next.title")}
            </span>
            <span className="font-semibold" data-testid="next-action-text">{said(t, first, lang)}</span>
          </p>
          {first.key === "thresholdStart" && onKeepThreshold && (
            <button type="button" disabled={keeping} onClick={() => void keep(first.vars?.threshold ?? 0)}
              className="rounded-xl border border-brand-500/40 bg-white/5 px-3 py-1.5 text-xs font-semibold text-brand-300 hover:bg-white/10 disabled:opacity-50">
              {t("scenarioDetail.next.keepThreshold").replace("{threshold}", (first.vars?.threshold ?? 0).toLocaleString(lang))}
            </button>
          )}
          <button type="button" onClick={() => onPlace(first.place, first.go)} data-testid="next-action-go"
            data-here={first.place === here ? "true" : undefined}
            className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 transition">
            {first.place === here
              ? <>{t(`scenarioDetail.next.goHere.${HERE_WORDS.has(first.go) ? first.go : "default"}`)} <ArrowDown size={12} /></>
              : <>{t(`scenarioDetail.next.go.${first.go}`)} <ArrowRight size={12} /></>}
          </button>
        </div>
      ) : waiting.length === 0 ? (
        <p className="flex items-center gap-2 text-sm text-white/80" data-testid="next-action-done">
          <Check size={14} className="text-emerald-300" /> {t("scenarioDetail.next.upToDate")}
        </p>
      ) : null}
      {keepError && <p role="alert" className="text-xs text-rose-300">{keepError}</p>}
      {waiting.map((w) => (
        <p key={w.key} className="flex items-center gap-2 text-xs text-white/70" role="status">
          <Loader2 size={12} className="animate-spin text-gold-300" /> {said(t, w, lang)}
          <button type="button" onClick={() => onPlace(w.place, w.go)}
            className="text-[11px] text-white/60 underline underline-offset-2 hover:text-white">
            {t(`scenarioDetail.next.go.${w.go}`)}
          </button>
        </p>
      ))}
      {then.length > 0 && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-white/70">
          <span className="text-muted">{t("scenarioDetail.next.then")}</span>
          {then.map((x) => (
            <button key={x.key} type="button" onClick={() => onPlace(x.place, x.go)}
              className="rounded-full border border-white/10 px-2.5 py-0.5 text-[11px] text-white/75 hover:bg-white/8 hover:text-white">
              {said(t, x, lang)}
            </button>
          ))}
        </div>
      )}
      {cost && <CostLine cost={cost} />}
    </section>
  );
}
