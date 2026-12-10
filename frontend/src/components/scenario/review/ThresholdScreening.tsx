// Step 3 without a manual screening (10 December 2026): a reviewer may declare that the
// relevance threshold IS the title and abstract screening. The records above it then go on to
// the reading as they are, the others stay out; any record can still be decided by hand, and the
// PRISMA flow says the screening was made by the threshold (api/review.py). The relevant subset
// is the same either way: the declaration moves nothing, it says what was done.
import React from "react";
import { ArrowRight, CheckCircle2, Loader2, SlidersHorizontal } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { errorText, getScenarioSettings, patchScenarioSettings } from "../../../lib/api";
import { useCanWrite } from "../../../lib/access";
import { LONG_DATE, formatDate } from "../../../lib/formatDate";

interface Declared { chosen: boolean; by: boolean; at: string | null; threshold: number }

export function ThresholdScreening({ scenarioId, kept, onChanged, onChooseThreshold, onNext }: {
  scenarioId: string;
  /** The records the review keeps (`counts.relevant`); null while unknown. */
  kept: number | null;
  /** Called once the declaration changed, for the page to read its steps again. */
  onChanged?: () => void;
  /** Step 2, where the threshold is chosen. */
  onChooseThreshold?: () => void;
  /** Step 4, where the kept records are read. */
  onNext?: () => void;
}) {
  const { t, lang } = useI18n();
  const T = (k: string) => t(`scenarioDetail.thresholdScreening.${k}`);
  const mayWrite = useCanWrite();
  const [state, setState] = React.useState<{ for: string; d: Declared } | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    getScenarioSettings(scenarioId)
      .then((s) => {
        if (alive) setState({ for: scenarioId, d: {
          chosen: !!s.threshold_chosen, by: !!s.screening_by_threshold,
          at: s.screening_by_threshold_at ?? null, threshold: s.similarity_threshold } });
      })
      .catch(() => { /* unread: the panel says nothing rather than a wrong state */ });
    return () => { alive = false; };
  }, [scenarioId]);

  const d = state?.for === scenarioId ? state.d : null;
  if (!d) return null;

  const declare = (by: boolean) => {
    setBusy(true);
    setError(null);
    patchScenarioSettings(scenarioId, { screening_by_threshold: by })
      .then((r) => {
        setState({ for: scenarioId, d: { ...d, by: !!r.screening_by_threshold, at: r.screening_by_threshold_at ?? null } });
        onChanged?.();
      })
      .catch((e) => setError(errorText(e)))
      .finally(() => setBusy(false));
  };
  const fill = (k: string) => T(k)
    .replace("{n}", kept === null ? "…" : kept.toLocaleString(lang))
    .replace("{threshold}", d.threshold.toFixed(2))
    .replace("{date}", d.at ? formatDate(d.at, lang, LONG_DATE) : "");

  if (d.by) {
    return (
      <section data-testid="threshold-screening" data-declared="true"
        className="rounded-2xl border border-emerald-500/25 bg-emerald-500/5 px-4 py-3 space-y-2">
        <p className="flex items-start gap-2 text-sm text-white">
          <CheckCircle2 size={15} className="mt-0.5 shrink-0 text-emerald-300" />
          <span>{fill("declared")}</span>
        </p>
        <p className="text-[11px] text-muted">{T("declaredHint")}</p>
        <div className="flex flex-wrap items-center gap-3">
          {onNext && (
            <button type="button" onClick={onNext} data-testid="threshold-screening-next"
              className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 transition">
              {T("goNext")} <ArrowRight size={12} />
            </button>
          )}
          {mayWrite && (
            <button type="button" onClick={() => declare(false)} disabled={busy}
              data-testid="threshold-screening-undo"
              className="text-[11px] text-white/60 underline underline-offset-2 hover:text-white disabled:opacity-50">
              {busy ? <Loader2 size={11} className="inline animate-spin" /> : T("undo")}
            </button>
          )}
        </div>
        {error && <p role="alert" className="text-[11px] text-rose-300">{error}</p>}
      </section>
    );
  }

  return (
    <section data-testid="threshold-screening" data-declared="false"
      className="rounded-2xl border border-white/10 bg-white/5 px-4 py-3 space-y-2">
      <p className="flex items-center gap-2 text-xs font-semibold text-white">
        <SlidersHorizontal size={13} className="shrink-0 text-brand-300" /> {T("title")}
      </p>
      <p className="text-[11px] leading-5 text-white/70">{fill("offer")}</p>
      {mayWrite && (d.chosen ? (
        <button type="button" onClick={() => declare(true)} disabled={busy}
          data-testid="threshold-screening-declare"
          className="inline-flex items-center gap-1.5 rounded-xl border border-brand-500/40 bg-brand-500/10 px-3 py-1.5 text-xs font-semibold text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50">
          {busy && <Loader2 size={11} className="animate-spin" />} {T("declare")}
        </button>
      ) : (
        <p className="text-[11px] text-amber-300">
          {T("chooseFirst")}{" "}
          {onChooseThreshold && (
            <button type="button" onClick={onChooseThreshold}
              className="underline underline-offset-2 hover:text-amber-200">{T("chooseThreshold")}</button>
          )}
        </p>
      ))}
      {error && <p role="alert" className="text-[11px] text-rose-300">{error}</p>}
    </section>
  );
}
