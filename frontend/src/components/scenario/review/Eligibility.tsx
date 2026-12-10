// The eligibility pre-screen (10 December 2026): each record against the criteria the creation
// wizard asked (a period, languages, study designs), with no model and no cost
// (api/eligibility.py). It suggests, the reviewer decides: the queue shows the verdict beside
// the record, and the Records step counts the records still to decide that fail a criterion.
// A click lists them; the bulk exclusion below the list then takes them out in one gesture,
// with the criterion recorded for PRISMA, and undoes it in one. A year, a language or a design
// nobody stated is never a failure: that record stays for the reviewer.
import { useEffect, useState } from "react";
import { Filter, Loader2 } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  ELIGIBILITY_CHECKS, fetchEligibilityPrescreen, type CorpusArticle, type EligibilityCheck,
  type EligibilityPrescreen,
} from "../../../lib/api";
import type { Eligibility } from "../../../lib/eligibility";

/** A language's name as the wizard writes it, else its code. */
function useLanguageName(): (code: string) => string {
  const { t } = useI18n();
  return (code) => {
    const name = t(`newReview.languages.${code}`);
    return name === `newReview.languages.${code}` ? code.toUpperCase() : name;
  };
}

/** The review's criteria in one line: "period 2015-2024 · English · cohort study, ...". */
function useCriteriaLine(): (c: Eligibility) => string {
  const { t } = useI18n();
  const E = (k: string) => t(`scenarioDetail.eligibility.${k}`);
  const langName = useLanguageName();
  return (c) => [
    c.year_min != null && c.year_max != null
      ? E("period").replace("{range}", `${c.year_min}-${c.year_max}`)
      : c.year_min != null ? E("periodFrom").replace("{year}", String(c.year_min))
      : c.year_max != null ? E("periodUntil").replace("{year}", String(c.year_max)) : null,
    c.languages.length ? c.languages.map(langName).join(", ") : null,
    c.study_designs.length ? c.study_designs.map((d) => t(`newReview.designs.${d}`)).join(", ") : null,
  ].filter(Boolean).join(" · ");
}

/** Beside a record of the queue: meets the review's criteria, outside them (and which), or to
 *  check (and what nobody stated). Nothing for a review created without criteria. */
export function EligibilityBadge({ article }: { article: CorpusArticle }) {
  const { t } = useI18n();
  const E = (k: string) => t(`scenarioDetail.eligibility.${k}`);
  const langName = useLanguageName();
  const el = article.eligibility;
  if (!el?.verdict) return null;
  const what = (answer: "fail" | "unknown") => ELIGIBILITY_CHECKS
    .filter((c) => el.checks[c] === answer)
    .map((c) => {
      if (answer === "unknown") return E(`unknown_${c}`);
      if (c === "period") return E("whatPeriod").replace("{year}", String(article.year ?? ""));
      if (c === "language") return langName(article.language_iso ?? "?");
      return el.design ? t(`newReview.designs.${el.design}`) : E("unknown_design");
    })
    .join(", ");
  const tone = el.verdict === "meets" ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300"
    : el.verdict === "fails" ? "border-rose-500/30 bg-rose-500/10 text-rose-300"
    : "border-gold-400/30 bg-gold-500/10 text-gold-300";
  const label = el.verdict === "meets" ? E("badgeMeets")
    : el.verdict === "fails" ? E("badgeFails").replace("{what}", what("fail"))
    : E("badgeUncertain").replace("{what}", what("unknown"));
  return (
    <p className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] ${tone}`}
      title={E("badgeHint")} data-testid="queue-eligibility">
      {label}
    </p>
  );
}

/** The pre-screen of the review, over its records still to decide: how many meet the criteria,
 *  fail one, or cannot be checked; one chip per criterion failed, which lists those records
 *  (and the bulk exclusion below then offers to exclude them). Nothing for a review created
 *  without criteria. */
export function PrescreenPanel({ scenarioId, value, onPick, refreshNonce, canExclude = true }: {
  scenarioId: string;
  /** The criterion whose failing records the list shows, if any. */
  value: EligibilityCheck | null;
  onPick: (check: EligibilityCheck | null) => void;
  /** Changes after a decision or a bulk exclusion: the counts are read again. */
  refreshNonce?: number;
  /** Whether this list offers the bulk exclusion (not step 2 of the seven, where nothing is
   *  decided): the hint says where to exclude them otherwise. */
  canExclude?: boolean;
}) {
  const { t } = useI18n();
  const E = (k: string) => t(`scenarioDetail.eligibility.${k}`);
  const criteriaLine = useCriteriaLine();
  const [data, setData] = useState<EligibilityPrescreen | null>(null);
  useEffect(() => {
    const ctrl = new AbortController();
    fetchEligibilityPrescreen(scenarioId, ctrl.signal)
      .then((d) => { if (!ctrl.signal.aborted) setData(d); })
      .catch(() => {});
    return () => ctrl.abort();
  }, [scenarioId, refreshNonce]);
  if (!data?.criteria || !data.undecided || data.checks.length === 0) return null;
  const u = data.undecided;
  const n = (x: number) => x.toLocaleString();
  const failing = data.checks.filter((c) => (u.by_check[c]?.fail ?? 0) > 0 || value === c);
  return (
    <section aria-label={E("title")} data-testid="eligibility-prescreen"
      className="space-y-1.5 rounded-xl border border-white/10 bg-white/[0.03] p-3">
      <p className="flex items-center gap-1.5 text-xs font-medium text-white/80">
        <Filter size={11} className="text-brand-400" /> {E("title")}
        <span className="font-normal text-muted">{criteriaLine(data.criteria)}</span>
      </p>
      <p className="text-[11px] text-white/70" data-testid="eligibility-summary">
        {u.total === 0 ? E("nothingLeft")
          : E("summary").replace("{total}", n(u.total)).replace("{meets}", n(u.meets))
              .replace("{fails}", n(u.fails)).replace("{uncertain}", n(u.uncertain))}
      </p>
      {failing.length > 0 && (
        <div role="group" aria-label={E("chipsLabel")} className="flex flex-wrap items-center gap-1.5">
          {failing.map((c) => (
            <button key={c} type="button" aria-pressed={value === c} onClick={() => onPick(value === c ? null : c)}
              className={`rounded-full border px-2.5 py-1 text-[10px] transition ${value === c
                ? "bg-rose-500/15 border-rose-400/40 text-rose-300"
                : "bg-white/5 border-white/15 text-white/70 hover:text-white/90"}`}>
              {E(`fail_${c}`).replace("{n}", n(u.by_check[c]?.fail ?? 0))}
            </button>
          ))}
        </div>
      )}
      {failing.length > 0 && <p className="text-[10px] text-muted">{E(canExclude ? "pickHint" : "pickHintRecords")}</p>}
      <p className="text-[10px] text-muted">{E("unknownNote")}</p>
      {(data.languages_pending ?? 0) > 0 && (
        <p className="flex items-center gap-1 text-[10px] text-gold-300">
          {data.languages_classifying && <Loader2 size={9} className="animate-spin" />}
          {E("languagesPending").replace("{n}", n(data.languages_pending ?? 0))}
        </p>
      )}
    </section>
  );
}
