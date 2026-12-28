// The creation of a review, in three screens: the question (and the search strategy LiteRev
// proposes for it, editable), the eligibility criteria, then a summary with the expected
// volume, duration and cost before « Lancer ». Everything else (sources, scoring, reading)
// is the server's default: a review is created pinned, and its full pipeline starts there.
import { useEffect, useId, useMemo, useState } from "react";
import { ArrowLeft, ArrowRight, Loader2, Plus, Rocket, Sparkles, X } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import {
  errorText, estimateSearch, fetchSearchStrategy, fetchWidestTerms,
  type SearchEstimate, type SearchStrategy, type WidestTerms,
} from "../lib/api";
import { useIsMaster } from "../lib/access";
import { formatUsdEstimate, useCallPrices } from "../lib/costs";
import {
  ELIGIBILITY_DESIGNS, ELIGIBILITY_LANGUAGES, type Eligibility,
  type EligibilityDesign, type EligibilityLanguage,
} from "../lib/eligibility";
import {
  durationText, LARGE_VOLUME, largestCount, parseYear, questionIsUsable, readingPlan, reviewCostUsd, WIDE_FROM, YEAR_FLOOR,
} from "../lib/newReview";
import { acceptProposal, keepEnteredQuery } from "../lib/queryProposal";
import { useAction } from "../lib/useAction";
import { useEscape } from "../lib/useEscape";
import { ActionError } from "./ActionError";
import { Backdrop } from "./Backdrop";

/** What the wizard hands over at « Lancer ». `strategy` is null when no strategy could be
 *  written: the search then runs on the question as typed. */
export interface NewReviewDraft {
  question: string;
  strategy: SearchStrategy | null;
  eligibility: Eligibility;
  excludePreprints: boolean;
  /** The articles LiteRev already holds that match the strategy join the review too. */
  includeLibrary: boolean;
  /** Europe PMC reads the full texts, not titles and abstracts alone. */
  epmcFullText: boolean;
}

function toggled<T>(list: readonly T[], value: T): T[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

export function NewReviewWizard({ onClose, onLaunch }: {
  onClose: () => void;
  onLaunch: (draft: NewReviewDraft) => Promise<unknown>;
}) {
  const { t, lang } = useI18n();
  const titleId = useId();
  const questionId = useId();
  const strategyId = useId();
  const libraryHintId = useId();
  const fullTextHintId = useId();
  const [step, setStep] = useState<1 | 2 | 3>(1);

  // Screen 1: the question and its strategy.
  const [question, setQuestion] = useState("");
  const [tooShort, setTooShort] = useState(false);
  const [strategy, setStrategy] = useState<SearchStrategy | null>(null);
  const [strategyText, setStrategyText] = useState("");
  const [strategyError, setStrategyError] = useState<string | null>(null);
  const [proposedFor, setProposedFor] = useState<string | null>(null);
  const [proposing, setProposing] = useState(false);
  const [checking, setChecking] = useState(false);
  const [proposal, setProposal] = useState<SearchStrategy | null>(null);

  // Screen 2: the criteria.
  const [yearFrom, setYearFrom] = useState("");
  const [yearTo, setYearTo] = useState("");
  const [languages, setLanguages] = useState<EligibilityLanguage[]>([]);
  const [designs, setDesigns] = useState<EligibilityDesign[]>([]);
  const [excludePreprints, setExcludePreprints] = useState(false);
  const [includeLibrary, setIncludeLibrary] = useState(false);
  const [epmcFullText, setEpmcFullText] = useState(false);

  // Screen 3: the estimate.
  const [estimate, setEstimate] = useState<SearchEstimate | null>(null);
  const [estimateError, setEstimateError] = useState<string | null>(null);
  const [widest, setWidest] = useState<WidestTerms | null>(null);
  // The cost is the owner's: a user key, for whom LiteRev is free, is never shown one.
  const seesCost = useIsMaster();
  const prices = useCallPrices(seesCost && step === 3);

  const launch = useAction((draft: NewReviewDraft) => onLaunch(draft));
  const busy = proposing || checking || launch.busy;
  const close = () => { if (!launch.busy) onClose(); };
  useEscape(true, close);

  const yearMin = parseYear(yearFrom);
  const yearMax = parseYear(yearTo);
  const eligibility: Eligibility = useMemo(() => ({
    year_min: yearMin !== null && yearMax !== null ? Math.min(yearMin, yearMax) : yearMin,
    year_max: yearMin !== null && yearMax !== null ? Math.max(yearMin, yearMax) : yearMax,
    languages: ELIGIBILITY_LANGUAGES.filter((l) => languages.includes(l)),
    study_designs: ELIGIBILITY_DESIGNS.filter((d) => designs.includes(d)),
  }), [yearMin, yearMax, languages, designs]);

  const propose = async () => {
    const q = question.trim();
    if (!questionIsUsable(q)) { setTooShort(true); return; }
    setProposing(true);
    setStrategyError(null);
    setProposal(null);
    try {
      const s = await fetchSearchStrategy(q);
      setStrategy(s);
      setStrategyText(s.degraded ? q : s.general);
    } catch (e) {
      setStrategy(null);
      setStrategyText(q);
      setStrategyError(errorText(e));
    } finally {
      setProposedFor(q);
      setProposing(false);
    }
  };

  // The strategy the search will run: the one proposed, or the text as the user edited it,
  // checked by the same route as the search screen (a correction is proposed, never applied).
  const toCriteria = async () => {
    const edited = strategyText.trim();
    if (!edited) return;
    if (strategy && !strategy.degraded && edited === strategy.general.trim()) {
      setStep(2);
      return;
    }
    if ((!strategy || strategy.degraded) && edited === question.trim()) {
      setStrategy(null);
      setStep(2);
      return;
    }
    setChecking(true);
    try {
      const s = await fetchSearchStrategy(edited);
      if (s.proposed_query) {
        setProposal(s);
        return;
      }
      if (s.input_kind === "natural" && !s.degraded && s.general.trim() !== edited) {
        // A sentence was typed in place of the strategy: its translation is shown, to read
        // before going on.
        setStrategy(s);
        setStrategyText(s.general);
        return;
      }
      setStrategy(s.degraded ? null : s);
      setStep(2);
    } catch {
      // The check could not run: the text is used as typed, as the search screen does.
      setStrategy({ general: edited, pubmed: edited, explanation: "", synonyms: [], input_kind: "boolean", entered_query: edited });
      setStep(2);
    } finally {
      setChecking(false);
    }
  };

  const choose = (accept: boolean) => {
    if (!proposal) return;
    const s = accept ? acceptProposal(proposal) : keepEnteredQuery(proposal);
    setStrategy(s);
    setStrategyText(s.general);
    setProposal(null);
    setStep(2);
  };

  // The volume, asked again whenever the summary opens on other terms.
  const general = strategy?.general ?? question.trim();
  useEffect(() => {
    if (step !== 3) return;
    const ctrl = new AbortController();
    setEstimate(null);
    setEstimateError(null);
    estimateSearch({
      general,
      pubmed: strategy?.pubmed ?? null,
      input_kind: strategy?.input_kind ?? null,
      year_min: eligibility.year_min,
      year_max: eligibility.year_max,
      exclude_preprints: excludePreprints,
      europepmc_full_text: epmcFullText,
    }, ctrl.signal)
      .then((e) => { if (!ctrl.signal.aborted) setEstimate(e); })
      .catch((e) => { if (!ctrl.signal.aborted) setEstimateError(errorText(e)); });
    return () => ctrl.abort();
  }, [step, general, strategy?.pubmed, strategy?.input_kind, eligibility.year_min, eligibility.year_max, excludePreprints, epmcFullText]);

  // What widens the strategy, asked only when a database announces a lot. Never blocking: the
  // counts above stand without it.
  const wide = largestCount(estimate) > WIDE_FROM;
  useEffect(() => {
    setWidest(null);
    if (step !== 3 || !wide) return;
    const ctrl = new AbortController();
    fetchWidestTerms({ general, year_min: eligibility.year_min, year_max: eligibility.year_max }, ctrl.signal)
      .then((w) => { if (!ctrl.signal.aborted) setWidest(w); })
      .catch(() => { /* a hint, not a step: the summary stays as it is */ });
    return () => ctrl.abort();
  }, [step, wide, general, eligibility.year_min, eligibility.year_max]);

  const plan = readingPlan(estimate);
  const fmt = (x: number) => x.toLocaleString(lang);
  const max = estimate?.auto_read_max ?? 0;
  const pace = Math.max(1, estimate?.read_per_minute ?? 1);
  const usd = (n: number) => reviewCostUsd(prices, n);
  const costLine = (): string => {
    const [lo, hi] = plan ? (plan.waits ? [null, usd(max)] : [usd(plan.low), usd(plan.high)]) : [null, null];
    if (hi === null) return t("newReview.costUnknown");
    if (lo === null) return t("newReview.costWaits").replace("{usd}", formatUsdEstimate(hi)).replace("{max}", fmt(max));
    return t("newReview.costLine").replace("{low}", formatUsdEstimate(lo)).replace("{high}", formatUsdEstimate(hi));
  };

  const periodText = eligibility.year_min !== null && eligibility.year_max !== null
    ? t("newReview.periodBetween").replace("{from}", String(eligibility.year_min)).replace("{to}", String(eligibility.year_max))
    : eligibility.year_min !== null ? t("newReview.periodFrom").replace("{from}", String(eligibility.year_min))
      : eligibility.year_max !== null ? t("newReview.periodTo").replace("{to}", String(eligibility.year_max))
        : t("newReview.anyPeriod");
  const languagesText = eligibility.languages.length
    ? eligibility.languages.map((l) => t(`newReview.languages.${l}`)).join(", ") : t("newReview.anyLanguage");
  const designsText = eligibility.study_designs.length
    ? eligibility.study_designs.map((d) => t(`newReview.designs.${d}`)).join(", ") : t("newReview.anyDesign");

  const stepNames = [t("newReview.steps.question"), t("newReview.steps.criteria"), t("newReview.steps.summary")];
  const questionChanged = proposedFor !== null && proposedFor !== question.trim();
  const canGoOn = proposedFor !== null && !questionChanged && strategyText.trim() !== "" && !proposal;

  const box = "w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-400 disabled:opacity-60";
  const secondary = "inline-flex items-center gap-1 rounded-lg border border-white/15 px-3 py-1.5 text-xs text-white/70 hover:bg-white/10 disabled:opacity-50";
  const primary = "inline-flex items-center gap-1 rounded-lg bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50";

  return (
    <Backdrop onClose={close} className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-2xl border border-white/10 bg-[rgb(var(--surface))] shadow-2xl">
        <header className="flex items-start justify-between gap-3 border-b border-white/10 px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="flex items-center gap-2 text-base font-semibold text-white">
              <Plus size={16} className="shrink-0 text-brand-400" />
              {t("newReview.title")}
            </h2>
            <p className="mt-1 text-[11px] text-white/60">
              {t("newReview.stepOf").replace("{n}", String(step))} · {stepNames[step - 1]}
            </p>
          </div>
          <button type="button" onClick={close} disabled={launch.busy} aria-label={t("newReview.close")}
            className="rounded-lg p-1 text-white/60 hover:bg-white/10 hover:text-white disabled:opacity-50">
            <X size={16} />
          </button>
        </header>
        <ol className="flex gap-2 px-5 pt-3" aria-hidden="true">
          {stepNames.map((name, i) => (
            <li key={name} className={`h-1 flex-1 rounded-full ${i < step ? "bg-brand-500" : "bg-white/10"}`} />
          ))}
        </ol>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {step === 1 && (
            <>
              <label htmlFor={questionId} className="block text-xs font-medium text-white/80">{t("newReview.questionLabel")}</label>
              {/* eslint-disable-next-line jsx-a11y/no-autofocus -- the dialog opens to type the question */}
              <textarea id={questionId} value={question} rows={3} autoFocus disabled={busy}
                placeholder={t("newReview.questionPlaceholder")} aria-invalid={tooShort || undefined}
                onChange={(e) => { setQuestion(e.target.value); setTooShort(false); }}
                className={box} />
              {tooShort && <p role="alert" className="text-[11px] text-rose-300">{t("newReview.questionTooShort")}</p>}
              <button type="button" onClick={() => void propose()} disabled={busy || !question.trim()}
                className={proposedFor === null || questionChanged ? primary : secondary}>
                {proposing ? <Loader2 size={13} className="animate-spin" /> : <Sparkles size={13} />}
                {proposing ? t("newReview.proposing") : proposedFor === null ? t("newReview.propose") : t("newReview.proposeAgain")}
              </button>

              {proposedFor !== null && !proposing && (
                <div className="space-y-2">
                  {strategyError && (
                    <p role="alert" className="text-[11px] text-amber-300">
                      {t("newReview.strategyFailed").replace("{reason}", strategyError)}
                    </p>
                  )}
                  {strategy?.degraded && <p className="text-[11px] text-amber-300">{t("newReview.strategyDegraded")}</p>}
                  {strategy?.broadened && (
                    <p className="text-[11px] text-amber-300">
                      {t("newReview.broadened").replace("{before}", fmt(strategy.broadened.before)).replace("{after}", fmt(strategy.broadened.after))}
                    </p>
                  )}
                  <label htmlFor={strategyId} className="block text-xs font-medium text-white/80">{t("newReview.strategyLabel")}</label>
                  <p className="text-[11px] text-white/60">{t("newReview.strategyHint")}</p>
                  <textarea id={strategyId} value={strategyText} rows={5} disabled={busy}
                    onChange={(e) => { setStrategyText(e.target.value); setProposal(null); }}
                    className={`${box} font-mono`} />
                  {strategy?.explanation && !strategy.degraded && (
                    <details className="text-[11px] text-white/60">
                      <summary className="cursor-pointer text-white/70">{t("newReview.strategyExplanation")}</summary>
                      <p className="mt-1 whitespace-pre-line">{strategy.explanation}</p>
                    </details>
                  )}
                  {checking && (
                    <p className="flex items-center gap-1 text-[11px] text-white/60">
                      <Loader2 size={12} className="animate-spin" /> {t("newReview.checking")}
                    </p>
                  )}
                  {proposal && (
                    <div role="alert" className="space-y-2 rounded-lg border border-amber-400/30 bg-amber-500/5 p-3">
                      <p className="text-[11px] text-amber-200">
                        {t("newReview.proposalTitle").replace("{reason}", proposal.proposal_reason ?? "")}
                      </p>
                      <pre className="whitespace-pre-wrap break-words font-mono text-[11px] text-white/80">{proposal.proposed_query}</pre>
                      <div className="flex flex-wrap gap-2">
                        <button type="button" onClick={() => choose(true)} className={primary}>{t("newReview.proposalAccept")}</button>
                        <button type="button" onClick={() => choose(false)} className={secondary}>{t("newReview.proposalKeep")}</button>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </>
          )}

          {step === 2 && (
            <>
              <fieldset className="space-y-2">
                <legend className="text-xs font-medium text-white/80">{t("newReview.periodLabel")}</legend>
                <div className="flex flex-wrap gap-3">
                  <label className="space-y-1 text-[11px] text-white/60">
                    <span className="block">{t("newReview.yearFrom")}</span>
                    <input type="number" inputMode="numeric" min={YEAR_FLOOR} max={new Date().getFullYear() + 1}
                      value={yearFrom} onChange={(e) => setYearFrom(e.target.value)} className={`${box} w-28`} />
                  </label>
                  <label className="space-y-1 text-[11px] text-white/60">
                    <span className="block">{t("newReview.yearTo")}</span>
                    <input type="number" inputMode="numeric" min={YEAR_FLOOR} max={new Date().getFullYear() + 1}
                      value={yearTo} onChange={(e) => setYearTo(e.target.value)} className={`${box} w-28`} />
                  </label>
                </div>
                <p className="text-[11px] text-white/60">{t("newReview.periodHint")}</p>
              </fieldset>

              <fieldset className="space-y-2">
                <legend className="text-xs font-medium text-white/80">{t("newReview.languagesLabel")}</legend>
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  {ELIGIBILITY_LANGUAGES.map((l) => (
                    <label key={l} className="flex items-center gap-1.5 text-xs text-white/80">
                      <input type="checkbox" checked={languages.includes(l)} className="accent-brand-500"
                        onChange={() => setLanguages((v) => toggled(v, l))} />
                      {t(`newReview.languages.${l}`)}
                    </label>
                  ))}
                </div>
                <p className="text-[11px] text-white/60">{t("newReview.languagesHint")}</p>
              </fieldset>

              <fieldset className="space-y-2">
                <legend className="text-xs font-medium text-white/80">{t("newReview.designsLabel")}</legend>
                <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
                  {ELIGIBILITY_DESIGNS.map((d) => (
                    <label key={d} className="flex items-start gap-1.5 text-xs text-white/80">
                      <input type="checkbox" checked={designs.includes(d)} className="mt-0.5 accent-brand-500"
                        onChange={() => setDesigns((v) => toggled(v, d))} />
                      {t(`newReview.designs.${d}`)}
                    </label>
                  ))}
                </div>
                <p className="text-[11px] text-white/60">{t("newReview.designsHint")}</p>
              </fieldset>

              <p className="rounded-lg border border-white/10 bg-white/[0.03] p-3 text-[11px] leading-4 text-white/70">
                {t("newReview.criteriaNote")}
              </p>

              <details className="text-xs text-white/70">
                <summary className="cursor-pointer">{t("newReview.advanced")}</summary>
                <div className="mt-2 space-y-2 pl-1">
                  <p className="text-[11px] text-white/60">{t("newReview.sourcesAll")}</p>
                  <label className="flex items-center gap-1.5 text-xs text-white/80">
                    <input type="checkbox" checked={excludePreprints} className="accent-brand-500"
                      onChange={(e) => setExcludePreprints(e.target.checked)} />
                    {t("newReview.excludePreprints")}
                  </label>
                  <label className="flex items-start gap-1.5 text-xs text-white/80">
                    <input type="checkbox" checked={includeLibrary} className="mt-0.5 accent-brand-500"
                      aria-describedby={libraryHintId} onChange={(e) => setIncludeLibrary(e.target.checked)} />
                    {t("newReview.includeLibrary")}
                  </label>
                  <p id={libraryHintId} className="pl-5 text-[11px] text-white/60">{t("newReview.includeLibraryHint")}</p>
                  <label className="flex items-start gap-1.5 text-xs text-white/80">
                    <input type="checkbox" checked={epmcFullText} className="mt-0.5 accent-brand-500"
                      aria-describedby={fullTextHintId} onChange={(e) => setEpmcFullText(e.target.checked)} />
                    {t("newReview.epmcFullText")}
                  </label>
                  <p id={fullTextHintId} className="pl-5 text-[11px] text-white/60">{t("newReview.epmcFullTextHint")}</p>
                </div>
              </details>
            </>
          )}

          {step === 3 && (
            <>
              <dl className="space-y-2 text-xs">
                <div>
                  <dt className="text-[11px] text-white/60">{t("newReview.summaryQuestion")}</dt>
                  <dd className="text-white">{question.trim()}</dd>
                </div>
                <div>
                  <dt className="text-[11px] text-white/60">{t("newReview.summaryStrategy")}</dt>
                  <dd className="max-h-24 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] text-white/80">{general}</dd>
                </div>
                <div>
                  <dt className="text-[11px] text-white/60">{t("newReview.summaryCriteria")}</dt>
                  <dd className="text-white/80">{[periodText, languagesText, designsText].join(" · ")}</dd>
                </div>
              </dl>

              <section aria-live="polite" className={`grid gap-3 ${seesCost ? "sm:grid-cols-3" : "sm:grid-cols-2"}`}>
                <div className="rounded-lg border border-white/10 bg-white/5 p-3">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wide text-white/60">{t("newReview.volumeTitle")}</h3>
                  {!estimate && !estimateError && (
                    <p className="mt-1 flex items-center gap-1 text-xs text-white/70">
                      <Loader2 size={12} className="animate-spin" /> {t("newReview.volumeCounting")}
                    </p>
                  )}
                  {estimateError && <p className="mt-1 text-xs text-amber-300">{estimateError}</p>}
                  {estimate && estimate.pubmed === null && (
                    <p className="mt-1 text-xs text-amber-300">{estimate.pubmed_error}</p>
                  )}
                  {estimate && estimate.pubmed !== null && (
                    <div className="mt-1 space-y-1 text-xs text-white/80">
                      <p>{t("newReview.volumePubmed").replace("{n}", fmt(estimate.pubmed))}</p>
                      {estimate.pubmed === 0
                        ? <p className="text-amber-300">{t("newReview.volumeNone")}</p>
                        : !estimate.relevant && <p className="text-[11px] text-white/60">{t("newReview.volumeOthers")}</p>}
                      {largestCount(estimate) > LARGE_VOLUME && <p className="text-amber-300">{t("newReview.volumeLarge")}</p>}
                    </div>
                  )}
                  {(estimate?.others?.length ?? 0) > 0 && (
                    <ul className="mt-2 space-y-0.5 text-[11px] text-white/70" aria-label={t("newReview.volumeBySource")}>
                      {estimate!.others!.map((o) => (
                        <li key={o.source}>
                          {t(`newReview.sourceNames.${o.source}`)}{" · "}
                          {o.count !== null ? fmt(o.count)
                            : t(o.reason === "failed" ? "newReview.volumeNoAnswer" : "newReview.volumeInParts")}
                        </li>
                      ))}
                    </ul>
                  )}
                  {estimate?.relevant && (
                    <div className="mt-2 space-y-1 text-xs text-white/80" data-testid="new-review-relevant">
                      <p>
                        {t("newReview.volumeRelevant")
                          .replace("{low}", fmt(estimate.relevant.low)).replace("{high}", fmt(estimate.relevant.high))}
                      </p>
                      <p className="text-[11px] text-white/60">
                        {t(estimate.relevant.complete ? "newReview.volumeRelevantBasis" : "newReview.volumeRelevantPartial")}
                      </p>
                    </div>
                  )}
                </div>
                <div className="rounded-lg border border-white/10 bg-white/5 p-3">
                  <h3 className="text-[11px] font-semibold uppercase tracking-wide text-white/60">{t("newReview.durationTitle")}</h3>
                  <div className="mt-1 space-y-1 text-xs text-white/80">
                    {estimate && <p>{t("newReview.durationSearch").replace("{minutes}", fmt(Math.max(1, Math.round(estimate.budget_s / 60))))}</p>}
                    {plan && !plan.waits && (
                      <p>
                        {t("newReview.durationReading")
                          .replace("{low}", durationText(plan.low / pace, lang)).replace("{high}", durationText(plan.high / pace, lang))}
                      </p>
                    )}
                    {plan && (plan.waits || plan.capped) && (
                      <p className={plan.waits ? "text-amber-300" : "text-[11px] text-white/60"}>
                        {t(plan.waits ? "newReview.readingWaits" : "newReview.readingMayWait").replace("{max}", fmt(max))}
                      </p>
                    )}
                    <p className="text-[11px] text-white/60">{t("newReview.durationNote")}</p>
                  </div>
                </div>
                {seesCost && (
                  <div className="rounded-lg border border-white/10 bg-white/5 p-3" data-testid="new-review-cost">
                    <h3 className="text-[11px] font-semibold uppercase tracking-wide text-white/60">{t("newReview.costTitle")}</h3>
                    <p className="mt-1 text-xs text-white/80">
                      {costLine()}
                    </p>
                  </div>
                )}
              </section>
              {widest && widest.terms.length > 0 && (
                <section className="rounded-lg border border-amber-400/30 bg-amber-400/5 p-3 text-xs text-white/80">
                  <h3 className="font-medium text-white">{t("newReview.widestTitle")}</h3>
                  <ul className="mt-1 space-y-0.5">
                    {widest.terms.map((w) => (
                      <li key={w.term}>
                        <span className="font-mono text-[11px]">{w.term}</span>{" · "}
                        {t("newReview.widestLine").replace("{n}", fmt(w.only)).replace("{total}", fmt(widest.total ?? 0))}
                      </li>
                    ))}
                  </ul>
                  <p className="mt-1 text-[11px] text-white/60">{t("newReview.widestHint")}</p>
                </section>
              )}
              {launch.error && (
                <ActionError error={t("newReview.launchFailed").replace("{reason}", launch.error)} className="block" />
              )}
            </>
          )}
        </div>

        <footer className="flex items-center justify-between gap-2 border-t border-white/10 px-5 py-3">
          {step > 1
            ? (
              <button type="button" onClick={() => setStep((s) => (s === 3 ? 2 : 1))} disabled={launch.busy} className={secondary}>
                <ArrowLeft size={13} /> {t("newReview.back")}
              </button>
            )
            : <span />}
          {step === 1 && (
            <button type="button" onClick={() => void toCriteria()} disabled={busy || !canGoOn} className={primary}>
              {t("newReview.next")} <ArrowRight size={13} />
            </button>
          )}
          {step === 2 && (
            <button type="button" onClick={() => setStep(3)} className={primary}>
              {t("newReview.next")} <ArrowRight size={13} />
            </button>
          )}
          {step === 3 && (
            <button type="button" disabled={launch.busy}
              onClick={() => void launch.run({ question: question.trim(), strategy, eligibility, excludePreprints, includeLibrary, epmcFullText })}
              className={primary}>
              {launch.busy ? <Loader2 size={13} className="animate-spin" /> : <Rocket size={13} />}
              {launch.busy ? t("newReview.launching") : t("newReview.launch")}
            </button>
          )}
        </footer>
      </div>
    </Backdrop>
  );
}
