// The review page as the poster's seven steps (delivery 2, 11 November 2026), shown to the keys
// that try the preview `review_steps` (lib/preview.ts) instead of the nine tabs; every other key
// keeps the tabs. The steps are the navigation: a left rail, in the order a review is done,
// with three tools reachable at every step. Each step opens the screens the tabs had, and says
// where it stands (lib/stepStates.ts): done, out of date, n of N, or to do, with the one next
// step marked. Records are only read in step 2; their decisions are taken in step 3
// (lib/screeningMode.ts).
//
//   1 Question and search  the strategy and what each database receives  (was: Strategy)
//   2 Records              the ranked list and its threshold              (Corpus & Review, Corpus)
//   3 Screening            title and abstract decisions, double-blind and full text, the PRISMA flow
//                                                                         (Corpus & Review)
//   4 Extraction           reading cards, codebook and observations, register, automatic extraction
//                                                                         (PICO & Evidence, LLM Enrichment)
//   5 Analysis             the meta-analyses and the epidemiological parameters, pooled
//                                                                         (PICO & Evidence)
//   6 Evidence brief       written last, over the extraction and the analysis (PICO & Evidence)
//   7 Living updates       what is new, the schedule, the alerts          (Alerts)
//
// Steps 5 and 6 were the brief, then the parameters (10 December 2026): the brief came before
// the analysis it should report, and the meta-analyses sat in the extraction while the rail
// placed them in the brief's step. The brief now reads the analysis (api/pooling.py,
// `analysis_prompt_block`) and comes after it.
//   tools                  Ask the corpus, Map the field, Situation reports, and Forecast for a
//                          predictive scenario (Variables & Model), until it has its own workspace.
import React, { useCallback, Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { BarChart3, BookOpen, Check, Circle, ClipboardList, HelpCircle, ListChecks, ListTree, RefreshCw, Shield, ShieldAlert, Sigma, Users, Zap } from "lucide-react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { ExtractionSection } from "../../ExtractionSection";
import { PooledPanel } from "../../PooledPanel";
import { RiskOfBiasPanel } from "../../RiskOfBiasPanel";
import { VariablesOfInterestPanel } from "../../VariablesOfInterestPanel";
import { HoldLanguage, currentLang, useI18n } from "../../../i18n/LanguageProvider";
import {
  errorText, fetchScenarioOutputs, getLivingReviewStatus, getScenarioSettings, patchScenarioSettings, hasOneHealth, type LivingReviewStatus,
  type HumanWork, type ScenarioDetail, type ScenarioOutput,
} from "../../../lib/api";
import { DATE_TIME, formatDate } from "../../../lib/formatDate";
import { useScenarioCounts } from "../../../lib/scenarioCounts";
import { ScreeningModeContext, type ScreeningModeValue } from "../../../lib/screeningMode";
import { placeStates, type PlaceState } from "../../../lib/stepStates";
import { reviewTodos } from "../../../lib/nextActions";
import { useCallPrices } from "../../../lib/costs";
import { reviewCost } from "../../../lib/reviewCost";
import { onApiWrite, urlNamesScenario } from "../../../lib/scenarioResource";
import { LoadingSpinner, SubTabs } from "../shared";
import { AlertsSection } from "../AlertsSection";
import { EnrichmentSection } from "../EnrichmentSection";
import { QueriesSection } from "../QueriesSection";
import { RagSection } from "../RagSection";
import { SituationReportsSection } from "../SituationReportsSection";
import { CorpusSection } from "../review/CorpusSection";
import { ScreeningQueue } from "../review/ScreeningQueue";
import { ThresholdScreening } from "../review/ThresholdScreening";
import { useCanWrite, useIsMaster, useIsScenarioOwner } from "../../../lib/access";
import { ReviewTab } from "../review/ReviewTab";
import { NoticesPanel } from "../review/NoticesPanel";
import { FullTextStage } from "../review/FullTextStage";
import { readReviewerIdentity } from "../../../lib/reviewerIdentity";
import { EpidemicParametersPanel } from "../evidence/EpidemicParametersPanel";
import { GridSummary } from "../evidence/GridSummary";
import { EvidencesSection } from "../evidence/EvidencesSection";
import { PicoSection } from "../evidence/PicoSection";
import { VizTab } from "../viz/VizTab";
import { NextAction } from "./NextAction";
import { STEPS, toolsFor, type PlaceKey } from "./places";

const VariablesModelTab = lazy(() =>
  import("../model/VariablesModelTab").then((m) => ({ default: m.VariablesModelTab })));

// The places that cost seconds of server time to read stay mounted once opened, hidden while
// another one is shown, as the heavy tabs do (WP-26): the corpus list and the maps.
const KEPT_ALIVE: ReadonlySet<PlaceKey> = new Set<PlaceKey>(["records", "map"]);

// Step 3 decides: the same list as step 2, with the decision of each record, the import of
// decisions made elsewhere and the bulk exclusions; then the full text of the records kept, read
// alone or by two; double-blind screening; then the PRISMA flow that counts it all.
const DECIDING: ScreeningModeValue = { mode: "screening" };

function ScreeningStep({ scenarioId, focus, aim, onPlace }: {
  scenarioId: string;
  /** Changes when the next action asks for this step while it is open: back to the queue. */
  focus: number;
  /** What the next action asked to open: the full texts, else the titles and abstracts. */
  aim: string | null;
  onPlace: (place: PlaceKey) => void;
}) {
  const { t } = useI18n();
  const page = useScenarioCounts();
  const aimed = aim === "fullText" ? "fulltext" : aim === "doubleBlind" ? "screening" : "decide";
  const [sub, setSub] = useState<"decide" | "fulltext" | "screening" | "prisma">(aimed);
  // The records are screened one at a time (ScreeningQueue), or in the list, which holds the
  // bulk exclusions and the import of decisions made elsewhere. A key that cannot decide here
  // reads the list.
  const mayDecide = useCanWrite();
  const [view, setView] = useState<"queue" | "list">("queue");
  // Two reviewers screen: they vote in the double blind, each blind to the other. One person's
  // decision here would go around it, and the server refuses a reviewer's; the owner keeps the
  // list, to correct what a settled pair decided.
  const twoSeats = page.counts?.fulltext_stage?.one_reviewer === false;
  const owner = useIsScenarioOwner();
  const votesOnly = mayDecide && twoSeats && !owner;
  const queue = mayDecide && !votesOnly && view === "queue";
  // "Screen" pressed while on this step: the records to decide, one at a time. It did nothing,
  // since the step was already open.
  useEffect(() => {
    if (focus === 0) return;
    setSub(aimed);
    setView("queue");
  }, [focus, aimed]);
  return (
    <div className="space-y-4">
      {/* The screening can also be the threshold's: said, or offered, first. */}
      <ThresholdScreening scenarioId={scenarioId} kept={page.counts?.counts?.relevant ?? null}
        onChanged={page.refresh} onChooseThreshold={() => onPlace("records")}
        onNext={() => onPlace("extraction")} />
      <NoticesPanel scenarioId={scenarioId} sayNone />
      <SubTabs label={t("scenarioDetail.steps.screening")} current={sub} onSelect={setSub} items={[
        { key: "decide", label: t("scenarioDetail.steps.titleAbstract"), icon: <ListChecks size={12} /> },
        { key: "fulltext", label: t("scenarioDetail.steps.fullText"), icon: <BookOpen size={12} /> },
        { key: "screening", label: t("scenarioDetail.steps.doubleBlind"), icon: <Users size={12} /> },
        { key: "prisma", label: t("scenarioDetail.steps.prismaFlow"), icon: <Shield size={12} /> },
      ]} />
      {sub === "decide" ? (
        <ErrorBoundary resetKey={`${sub}:${view}`} label="scenarioDetail.page.errorBoundaryLabel">
          {mayDecide && twoSeats && (
            <p className="flex flex-wrap items-center gap-2 rounded-2xl border border-gold-500/30 bg-gold-500/5 px-3 py-2 text-xs leading-5 text-white/85"
              data-testid="two-seats">
              <span>{t(owner ? "scenarioDetail.queue.twoSeatsOwner" : "scenarioDetail.queue.twoSeats")}</span>
              <button type="button" onClick={() => setSub("screening")}
                className="font-semibold text-brand-300 underline underline-offset-2 hover:text-brand-200">
                {t("scenarioDetail.queue.openDoubleBlind")}
              </button>
            </p>
          )}
          {mayDecide && !votesOnly && (
            <div role="group" aria-label={t("scenarioDetail.queue.viewLabel")}
              className="flex w-fit items-center gap-1 rounded-xl border border-white/8 bg-white/3 p-0.5">
              {(["queue", "list"] as const).map((v) => (
                <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)}
                  className={`rounded-lg px-2.5 py-1 text-[11px] transition ${
                    view === v ? "bg-pill text-onpill font-semibold" : "text-muted hover:text-white hover:bg-white/8"}`}>
                  {t(v === "queue" ? "scenarioDetail.queue.viewQueue" : "scenarioDetail.queue.viewList")}
                </button>
              ))}
            </div>
          )}
          {queue ? (
            <ScreeningQueue scenarioId={scenarioId} onDecided={page.refresh} />
          ) : !votesOnly && (
            <ScreeningModeContext.Provider value={DECIDING}>
              <CorpusSection scenarioId={scenarioId} counts={page.counts?.counts} onCorpusChanged={page.refresh} />
            </ScreeningModeContext.Provider>
          )}
        </ErrorBoundary>
      ) : sub === "fulltext" ? (
        <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
          <FullTextStage scenarioId={scenarioId} reviewerCode={readReviewerIdentity(scenarioId).code}
            onDecided={page.refresh} onDoubleBlind={() => setSub("screening")} />
        </ErrorBoundary>
      ) : (
        <ReviewTab scenarioId={scenarioId} only={sub} />
      )}
    </div>
  );
}

function ExtractionStep({ scenarioId, detail, focus, aim }: {
  scenarioId: string; detail: ScenarioDetail; focus: number; aim: string | null;
}) {
  const { t } = useI18n();
  // The reading cards first: one per relevant paper, made for every review; then the codebook and
  // its observations, which the analysis (step 5) pools.
  const [sub, setSub] = useState<"pico" | "extraction" | "rob" | "register" | "automatic">(aim === "check" ? "extraction" : "pico");
  // "Check the values" pressed while on this step: the observations, where they are accepted.
  useEffect(() => { if (focus !== 0 && aim === "check") setSub("extraction"); }, [focus, aim]);
  return (
    <div className="space-y-4">
      <SubTabs label={t("scenarioDetail.steps.extraction")} current={sub} onSelect={setSub} items={[
        { key: "pico", label: t("scenarioDetail.steps.readingCards"), icon: <BookOpen size={12} /> },
        { key: "extraction", label: t("scenarioDetail.steps.codebookObservations"), icon: <ClipboardList size={12} /> },
        // The appraisal of each study: part of reading the papers, before anything is pooled.
        { key: "rob", label: t("scenarioDetail.steps.riskOfBias"), icon: <ShieldAlert size={12} /> },
        { key: "register", label: t("scenarioDetail.evidenceTab.subRegister"), icon: <ListTree size={12} /> },
        // The paid extraction runs inside the step that needs it, not in a tab of its own.
        { key: "automatic", label: t("scenarioDetail.steps.automaticExtraction"), icon: <Zap size={12} /> },
      ]} />
      <p className="max-w-3xl text-[11px] leading-5 text-muted" data-testid="extraction-intro">
        {t("scenarioDetail.steps.extractionIntro")}
      </p>
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
        {/* The pooled estimates are step 5's, the analysis: not repeated here. */}
        {sub === "extraction" && <ExtractionSection key={scenarioId} scenarioId={scenarioId} oneHealth={hasOneHealth(detail)} pooled={false} />}
        {sub === "pico" && <PicoSection scenarioId={scenarioId} />}
        {sub === "rob" && <RiskOfBiasPanel key={scenarioId} scenarioId={scenarioId} />}
        {sub === "register" && <VariablesOfInterestPanel key={scenarioId} scenarioId={scenarioId} />}
        {sub === "automatic" && <EnrichmentSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

/** Step 5: what the studies say together. The pooled proportions and odds ratios of a One Health
 *  review's observations (PooledPanel, which the extraction showed at its foot), what the review's
 *  own grid says, column by column, and the epidemiological parameters pooled for any review. A
 *  review without observations has the last two, one under the other: most questions have no
 *  epidemiological parameter, and the step was then empty. */
function AnalysisStep({ scenarioId, detail, onPlace }: {
  scenarioId: string; detail: ScenarioDetail; onPlace: (place: PlaceKey) => void;
}) {
  const { t } = useI18n();
  const oneHealth = hasOneHealth(detail);
  const [sub, setSub] = useState<"meta" | "grid" | "params">("meta");
  return (
    <div className="space-y-4" data-testid="analysis-step">
      <NoticesPanel scenarioId={scenarioId} />
      {oneHealth && (
        <SubTabs label={t("scenarioDetail.steps.analysis")} current={sub} onSelect={setSub} items={[
          { key: "meta", label: t("scenarioDetail.steps.metaAnalyses"), icon: <Sigma size={12} /> },
          { key: "grid", label: t("scenarioDetail.steps.ownGrid"), icon: <ClipboardList size={12} /> },
          { key: "params", label: t("scenarioDetail.steps.epiParameters"), icon: <BarChart3 size={12} /> },
        ]} />
      )}
      <p className="max-w-3xl text-[11px] leading-5 text-muted">{t(oneHealth ? "scenarioDetail.steps.analysisIntro" : "scenarioDetail.steps.analysisIntroAny")}</p>
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
        {oneHealth && sub === "meta" && <PooledPanel scenarioId={scenarioId} tick={0} />}
        {(!oneHealth || sub === "grid") && <GridSummary scenarioId={scenarioId} onExtraction={() => onPlace("extraction")} />}
        {(!oneHealth || sub === "params") && <EpidemicParametersPanel scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

function PlaceContent({ place, scenarioId, detail, openModel, reading, focus, aim, unscreened, onPlace }: {
  place: PlaceKey; scenarioId: string; detail: ScenarioDetail; openModel: boolean;
  /** Step 2's mode: the list without its decisions, and a way to step 3. */
  reading: ScreeningModeValue;
  /** Changes when the next action asks for the place already open. */
  focus: number;
  /** What the next action asked to open in it. */
  aim: string | null;
  /** The records above the threshold nobody decided on yet. */
  unscreened: number;
  onPlace: (place: PlaceKey) => void;
}) {
  switch (place) {
    case "search": return <QueriesSection detail={detail} scenarioId={scenarioId} />;
    case "records": return (
      <ScreeningModeContext.Provider value={reading}>
        <ReviewTab scenarioId={scenarioId} only="corpus" />
      </ScreeningModeContext.Provider>
    );
    case "screening": return <ScreeningStep scenarioId={scenarioId} focus={focus} aim={aim} onPlace={onPlace} />;
    case "extraction": return <ExtractionStep scenarioId={scenarioId} detail={detail} focus={focus} aim={aim} />;
    case "analysis": return <AnalysisStep scenarioId={scenarioId} detail={detail} onPlace={onPlace} />;
    case "synthesis": return (
      <div className="space-y-4">
        <NoticesPanel scenarioId={scenarioId} />
        <EvidencesSection scenarioId={scenarioId} detail={detail} unscreened={unscreened} />
      </div>
    );
    case "updates": return <AlertsSection scenarioId={scenarioId} />;
    case "ask": return <RagSection scenarioId={scenarioId} detail={detail} />;
    case "map": return <VizTab scenarioId={scenarioId} />;
    case "reports": return <SituationReportsSection scenarioId={scenarioId} />;
    case "forecast": return (
      <Suspense fallback={<LoadingSpinner />}>
        <VariablesModelTab detail={detail} scenarioId={scenarioId} initialSub={openModel ? "monitor" : undefined} />
      </Suspense>
    );
  }
}

/** Where a step stands, beside its name in the rail: a mark, its words for a screen reader and
 *  as a tooltip, and for a step under way the share done. */
function StateMark({ st }: { st: PlaceState }) {
  const { t, lang } = useI18n();
  const said = st.words
    ? Object.entries(st.words.vars ?? {}).reduce(
        (text, [k, v]) => text.replace(`{${k}}`, k === "when" ? formatDate(v, lang, DATE_TIME) : v),
        t(`scenarioDetail.steps.state.${st.words.key}`)).replace(/\s*:\s*$/, "")
    : null;
  const words = said ?? (st.state === "partial"
    ? t("scenarioDetail.steps.state.partial")
        .replace("{n}", (st.n ?? 0).toLocaleString()).replace("{of}", (st.of ?? 0).toLocaleString())
    : t(`scenarioDetail.steps.state.${st.state}`));
  const pct = st.state === "partial" && st.of ? Math.floor((100 * (st.n ?? 0)) / st.of) : null;
  const tone = st.state === "done" ? "text-emerald-300"
    : st.state === "stale" || st.state === "partial" ? "text-amber-300" : "text-muted";
  return (
    <span className={`inline-flex items-center gap-0.5 text-[10px] font-normal ${tone}`} title={words}
      data-state={st.state}>
      <span aria-hidden className="inline-flex items-center gap-0.5">
        {st.state === "done" && <Check size={12} />}
        {st.state === "stale" && <RefreshCw size={11} />}
        {st.state === "partial" && <>{pct}%</>}
        {st.state === "todo" && <Circle size={10} />}
        {st.state === "unknown" && <HelpCircle size={11} />}
      </span>
      <span className="sr-only">{words}</span>
    </span>
  );
}

/** The rail and the place open in it. The page holds which place is open (`place`), so that a
 *  request from elsewhere (the concept map's "filter the corpus", the readiness strip) opens
 *  the right one; `generation` changes when the page reloads everything, which mounts the
 *  places again. */
export function ReviewSteps({ scenarioId, detail, place, onPlace, generation, openModel = false }: {
  scenarioId: string;
  detail: ScenarioDetail;
  place: PlaceKey;
  onPlace: (place: PlaceKey) => void;
  generation: string;
  openModel?: boolean;
}) {
  const { t } = useI18n();
  const tools = toolsFor(detail.capabilities ?? null);
  const offered = new Set<PlaceKey>([...STEPS.map((s) => s.key), ...tools.map((x) => x.key)]);
  // A place this scenario no longer offers (made a review while on Forecast): back to the records.
  useEffect(() => {
    if (!offered.has(place)) onPlace("records");
  });

  const [kept, setKept] = useState<{ for: string; keys: ReadonlySet<PlaceKey> }>(
    () => ({ for: "", keys: new Set<PlaceKey>() }));
  useEffect(() => {
    if (!KEPT_ALIVE.has(place)) return;
    setKept((prev) => {
      const keys = prev.for === generation ? prev.keys : new Set<PlaceKey>();
      if (prev.for === generation && keys.has(place)) return prev;
      return { for: generation, keys: new Set(keys).add(place) };
    });
  }, [place, generation]);
  const keptNow = kept.for === generation ? kept.keys : new Set<PlaceKey>();

  // Step 2 reads the records; its note sends to step 3, where they are decided.
  const reading = useMemo<ScreeningModeValue>(
    () => ({ mode: "records", goToScreening: () => onPlace("screening") }), [onPlace]);

  // Where each step stands: the scenario's outputs (two SQL queries, no model call), read when
  // the scenario or its generation changes and again on a change of place at most every 20 s,
  // and the counts the page polls already.
  // Whether a person set the threshold (`threshold_chosen`), for the next action: read with
  // the outputs. A write the API accepts for this scenario (a decision, a threshold applied, a
  // brief generated) reads both again, two seconds after the last of a run of writes.
  const { counts } = useScenarioCounts();
  const [outputs, setOutputs] = useState<{ for: string; list: ScenarioOutput[]; human: HumanWork | null } | null>(null);
  // The read of the outputs that failed: said, or the next action and the marks were just absent.
  const [failed, setFailed] = useState<string | null>(null);
  const [again, setAgain] = useState(0);
  const [watch, setWatch] = useState<{ for: string; status: LivingReviewStatus } | null>(null);
  // Whether a person set the threshold, and whether a reviewer declared it the screening.
  const [chosen, setChosen] = useState<{ for: string; chosen: boolean | null; byThreshold: boolean; threshold: number | null } | null>(null);
  const [written, setWritten] = useState(0);
  useEffect(() => {
    let timer: number | undefined;
    const stop = onApiWrite((url) => {
      if (!urlNamesScenario(url, scenarioId)) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => setWritten((n) => n + 1), 2000);
    });
    return () => { stop(); window.clearTimeout(timer); };
  }, [scenarioId]);
  const read = useRef<{ for: string; at: number }>({ for: "", at: 0 });
  useEffect(() => {
    const key = `${scenarioId}:${generation}:${written}:${again}`;
    if (read.current.for === key && Date.now() - read.current.at < 20_000) return;
    read.current = { for: key, at: Date.now() };
    fetchScenarioOutputs(scenarioId, currentLang())
      .then((d) => {
        if (read.current.for !== key) return;
        setOutputs({ for: scenarioId, list: d.outputs ?? [], human: d.human ?? null });
        setFailed(null);
      })
      .catch((e) => { if (read.current.for === key) setFailed(errorText(e)); });
    getScenarioSettings(scenarioId)
      .then((s) => {
        if (read.current.for === key) {
          setChosen({ for: scenarioId, chosen: s.threshold_chosen ?? null, byThreshold: !!s.screening_by_threshold,
                      threshold: s.similarity_threshold ?? null });
        }
      })
      .catch(() => { if (read.current.for === key) setChosen({ for: scenarioId, chosen: null, byThreshold: false, threshold: null }); });
    getLivingReviewStatus(scenarioId)
      .then((st) => { if (read.current.for === key) setWatch({ for: scenarioId, status: st }); })
      .catch(() => {});
  }, [scenarioId, generation, place, written, again]);
  const byThreshold = chosen?.for === scenarioId && chosen.byThreshold;
  const states = useMemo(
    () => placeStates(outputs?.for === scenarioId ? outputs.list : null, counts?.counts,
                      watch?.for === scenarioId ? watch.status : null, byThreshold,
                      outputs?.for === scenarioId ? outputs.human : null,
                      counts?.fulltext_stage),
    [outputs, scenarioId, counts, watch, byThreshold]);
  const arbitrates = useIsScenarioOwner();
  // What to do next, in plain words (lib/nextActions.ts): said once the outputs and the counts
  // are read, never from half of them. The rail marks the step of the first thing to do.
  const todos = useMemo(
    () => (outputs?.for === scenarioId && counts
      ? reviewTodos({ states, counts: counts.counts, inProgress: counts.in_progress,
                      thresholdChosen: chosen?.for === scenarioId ? chosen.chosen : null,
                      threshold: chosen?.for === scenarioId ? chosen.threshold : null,
                      screeningByThreshold: byThreshold,
                      fullTextLeft: counts.fulltext_stage?.awaiting ?? null,
                      human: outputs.human, arbitrates })
      : null),
    [outputs, scenarioId, counts, states, chosen, byThreshold, arbitrates]);
  const scr = states.screening;
  // The step may wait for its full texts alone (`words`): its records are then all screened.
  const unscreened = scr && scr.state !== "done" && !scr.words ? Math.max(0, (scr.of ?? 0) - (scr.n ?? 0)) : 0;
  // Keeping the starting threshold makes it the review's choice; the outputs and the settings are
  // read again by the write itself (`onApiWrite`), and the button goes at once.
  const mayWrite = useCanWrite();
  const keepThreshold = useCallback(async (threshold: number) => {
    await patchScenarioSettings(scenarioId, { similarity_threshold: threshold });
    setChosen((c) => (c?.for === scenarioId ? { ...c, chosen: true } : c));
  }, [scenarioId]);
  const next = (todos ?? []).find((x) => !x.waiting)?.place ?? null;
  // The review's cost, said once, under its next action (Lot D), to the master key only: LiteRev
  // is free for a user key, which is never shown a cost.
  const seesCost = useIsMaster();
  const prices = useCallPrices(seesCost);
  const cost = useMemo(() => (seesCost && outputs?.for === scenarioId ? reviewCost(outputs.list, prices) : null),
    [seesCost, outputs, scenarioId, prices]);

  const railButton = (key: PlaceKey, icon: React.ReactNode, label: string, hint: string | null, n: number | null) => {
    const active = key === place;
    return (
      <button type="button" onClick={() => { setAim(null); onPlace(key); }} aria-current={active ? "step" : undefined}
        title={hint ?? undefined} data-place={key}
        // `relative`: the words of its state for a screen reader (`sr-only`, absolutely placed)
        // stay inside the rail, which scrolls on a phone. Placed by the page instead, they
        // stretched it to 1046 px at 390 px wide.
        className={`relative flex w-full min-w-max items-start gap-2 rounded-xl px-2.5 py-1.5 text-left text-xs transition md:min-w-0 ${
          active ? "bg-pill text-onpill font-semibold" : "text-white/70 hover:bg-white/8 hover:text-white"
        }`}>
        {n !== null ? (
          <span aria-hidden className={`mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full border text-[10px] ${
            active ? "border-current" : "border-white/25 text-white/60"}`}>{n}</span>
        ) : (
          <span aria-hidden className="mt-px shrink-0">{icon}</span>
        )}
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">
            <span>{label}</span>
            {key === next && (
              <span className="rounded-full border border-gold-500/40 px-1.5 text-[9px] font-normal uppercase tracking-wide text-gold-300"
                data-testid="next-step">
                {t("scenarioDetail.steps.next")}
              </span>
            )}
            {states[key] && <span className="ml-auto pl-1"><StateMark st={states[key]} /></span>}
          </span>
          {hint && <span className={`hidden text-[10px] font-normal leading-4 md:block ${
            active ? "opacity-80" : "text-muted"}`}>{hint}</span>}
        </span>
      </button>
    );
  };

  // The next action's button on the step already open: the step is shown again from its start
  // (`focus`), and the page scrolls to it. It changed nothing before, so "Screen" on step 3,
  // Screening, read as broken.
  const [focus, setFocus] = useState(0);
  // What it asked to open there (the full texts of the screening step); forgotten when the
  // rail opens a step.
  const [aim, setAim] = useState<string | null>(null);
  const content = useRef<HTMLDivElement>(null);
  const go = (to: PlaceKey, what?: string) => {
    setAim(what ?? null);
    if (to !== place) { onPlace(to); return; }
    setFocus((n) => n + 1);
    content.current?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  };

  const places: PlaceKey[] = [...STEPS.map((s) => s.key), ...tools.map((x) => x.key)];
  return (
    <div className="space-y-4">
    {failed && todos === null && (
      <p role="alert" className="rounded-2xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-xs text-rose-200">
        {t("scenarioDetail.next.failed").replace("{why}", failed)}{" "}
        <button type="button" onClick={() => setAgain((n) => n + 1)}
          className="font-semibold underline underline-offset-2">{t("common.retry")}</button>
      </p>
    )}
    <NextAction todos={todos} onPlace={go} here={place} cost={cost} onKeepThreshold={mayWrite ? keepThreshold : undefined} />
    <div className="flex flex-col gap-4 md:flex-row md:items-start" data-testid="review-steps">
      <nav aria-label={t("scenarioDetail.steps.railLabel")}
        className="md:sticky md:top-4 md:w-60 md:shrink-0">
        <ol className="flex gap-1 overflow-x-auto pb-1 md:flex-col md:overflow-visible md:pb-0">
          {STEPS.map((s, i) => (
            <li key={s.key}>
              {railButton(s.key, s.icon, t(`scenarioDetail.steps.${s.key}`), t(`scenarioDetail.steps.${s.key}Hint`), i + 1)}
            </li>
          ))}
        </ol>
        <p className="mb-1 mt-3 px-2.5 text-[10px] uppercase tracking-wide text-muted">
          {t("scenarioDetail.steps.toolsLabel")}
        </p>
        <ul className="flex gap-1 overflow-x-auto pb-1 md:flex-col md:overflow-visible md:pb-0">
          {tools.map((x) => (
            <li key={x.key}>
              {railButton(x.key, x.icon, t(`scenarioDetail.steps.${x.key}`),
                x.key === "forecast" ? t("scenarioDetail.steps.forecastHint") : null, null)}
            </li>
          ))}
        </ul>
      </nav>
      <div ref={content} className="min-w-0 flex-1 space-y-4 scroll-mt-4">
        <React.Fragment key={generation}>
          {places.map((key) => {
            const open = key === place;
            if (!open && !keptNow.has(key)) return null;
            return (
              <div key={key} hidden={!open} className={open ? "contents" : undefined} data-section={key}>
                <HoldLanguage hold={!open}>
                  <ErrorBoundary resetKey={`${generation}:${open}`} label="scenarioDetail.page.errorBoundaryLabel">
                    <PlaceContent place={key} scenarioId={scenarioId} detail={detail} openModel={openModel}
                      reading={reading} focus={focus} aim={aim} unscreened={unscreened} onPlace={onPlace} />
                  </ErrorBoundary>
                </HoldLanguage>
              </div>
            );
          })}
        </React.Fragment>
      </div>
    </div>
    </div>
  );
}
