/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
import React, { useState, useEffect, useLayoutEffect, useCallback, useRef, useMemo } from "react";
import { ErrorBoundary } from "./ErrorBoundary";
import { ExtractionSection } from "./ExtractionSection";
import { VariablesOfInterestPanel } from "./VariablesOfInterestPanel";
import { ReadinessStrip } from "./ReadinessStrip";
import { StaleNote } from "./StaleNote";
import { ConceptAnnotationStatus } from "./ConceptAnnotationStatus";
import { useEmbeddingStatus, useScoresStatus } from "./useEmbeddingStatus";
import { indexingCoverage, indexingPending } from "../lib/embeddingStatus";
import { SourcePlanPanel } from "./SourcePlanPanel";
import { SourceQueryTable } from "./SourceQueryTable";
import { formatEpiInterval, formatEpiNumber } from "../lib/epiFormat";
import { levelBadge, levelText } from "../lib/gradeLevels";
import { HoldLanguage, currentLang, useI18n } from "../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../theme/ThemeProvider";
import { DATE_TIME, LONG_DATE, SHORT_DAY, formatDate, localeOf } from "../lib/formatDate";
import { tOr } from "../i18n/tOr";
import { buildBriefHtml } from "../lib/briefPdf";
import { CrossEncoderContext, crossEncoderOnIn, useCrossEncoderOn } from "../lib/crossEncoder";
import { useAction } from "../lib/useAction";
import { isActivationKey, moveFocusAmongTabs } from "../lib/a11y";
import { ActionError } from "./ActionError";
import {
  ArrowLeft, Brain,
  ChevronDown, ChevronUp, Database, ExternalLink, FileText,
  Layers, MessageSquare, Clock, RefreshCw, RotateCcw, Search,
  Shield, Terminal, Zap, AlertTriangle, Radio,
  Globe, Upload, CheckCircle2, AlertCircle, Info,
  Microscope, Loader2, Download, Table2, BookOpen,
  Network, Bell, Users, Rss, Sparkles, ClipboardList,
  TrendingUp, X, Plus, Sliders, Activity, Target, ListTree
} from "lucide-react";
import {
  fetchScenarioDetail,
  errorText,
  patchUserScenario,
  fetchScenarioCorpus,
  appendCorpusPage,
  fetchDocumentDetail,
  fetchScenarioClustering,
  fetchScenarioClusteringStatus,
  askScenarioRagStreamFiltered,
  type RagMeta,
  projectionNote,
  fetchScenarioPrisma,
  uploadModelData,
  importDecisions,
  previewDecisions,
  retryFailedSources,
  undoDecisionImport,
  uploadScenarioPapers,
  type ImportDecisionsReport,
  type ImportDecisionsResult,
  type UploadPapersReport,
  screenArticle,
  fetchArticlePico,
  fetchAllScenarioPico,
  fetchEvidenceBrief,
  getLlmEvidenceBrief,
  generateEvidenceBrief,
  getBriefGenerationStatus,
  getScenarioVariables,
  fetchModelEvidence,
  generateScenarioVariables,
  getVariablesGenerationStatus,
  validateScenarioVariables,
  getModelRun,
  getModelDataset,
  listDataConnectors,
  autoFetchModelData,
  type DataConnector,
  type AutoFetchResponse,
  getScenarioModelSpec,
  trainModel,
  compareModels,
  generateSyntheticData,
  getModelTrainStatus,
  getModelMonitor,
  datasetCut,
  type DatasetRows,
  exportModelBundle,
  exportModelXlsx,
  listOutcomeTemplates,
  applyOutcomeTemplate,
  type OutcomeTemplate,
  fetchSeirProjection,
  postSeirProjection,
  postSeirObserved,
  deleteSeirObserved,
  calibrateSeir,
  type SeirProjection,
  type SeirBand,
  type SeirParamValue,
  type SeirOverride,
  type SeirCalibration,
  proposeSpec,
  getSpecProposal,
  validateSpecProposal,
  getScenarioSettings,
  patchScenarioSettings,
  fetchThresholdCurve,
  type ThresholdCurve,
  type CurveScore,
  fetchEvidenceGaps,
  type EvidenceGaps,
  fetchStudyDesignVocabulary,
  type StudyDesignVocabulary,
  downloadEvidenceReport,
  previewScenarioSubset,
  applyScenarioSubset,
  fetchScenarioSubsetState,
  undoScenarioSubset,
  type SubsetSelection,
  type SubsetPlan,
  type SubsetState,
  triggerRerank,
  getRerankStatus,
  fetchKnowledgeGraph,
  fetchConceptGraph,
  exportRelevantArticles,
  exportClusterArticles,
  exportConceptArticles,
  exportArticleIds,
  downloadBlob,
  RELEVANT_EXPORT_FORMATS,
  type RelevantExportFormat,
  type ConceptGraphData,
  type ConceptNode,
  type ConceptType,
  fetchKappaStats,
  fetchDoubleBlindConflicts,
  fetchDoubleBlindQueue,
  learnedSuggestionsExportUrl,
  type DoubleBlindQueue,
  registerDoubleBlindReviewer,
  resolveDoubleBlindConflict,
  submitDoubleBlindDecision,
  changeDoubleBlindDecision,
  fetchMyDoubleBlindDecisions,
  subscribeAlerts,
  triggerLivingReview,
  startEnrichmentBatch,
  fetchEnrichmentJobs,
  type EnrichmentJob,
  type EnrichmentKind,
  fetchEnrichmentStatus,
  fetchEpidemicParameterCandidates,
  extractEpidemicParameters,
  hasApiKey,
  searchLive,
  ingestLiveRecords,
  getSearchStrategy,
  type LiveSearchResult,
  type LiveSearchResponse,
  type SearchStrategy,
  type EnrichmentStatus,
  type EnrichmentScope,
  type EpidemicParameterCandidates,
  type PooledEpidemicParameter,
  type ScenarioCapability,
  type ScenarioKind,
  type ScenarioDetail,
  type ScenarioCorpus,
  type ScenarioClustering,
  type ScenarioRagResponse,
  type ScenarioPrisma,
  type CorpusArticle,
  type ClusterResult,
  type ClusterPoint,
  type PicoData,
  type PicoBulkResponse,
  type PicoScope,
  type EvidenceBriefData,
  type LlmEvidenceBrief,
  type ModelEvidence,
  type ScenarioVariables,
  type KnowledgeGraphData,
  type KGNode,
  type KappaStats,
  type MyDecisions,
  editModelSpec,
  type EditSpecPayload,
  type ModelRun,
  type ModelDataset,
  type ModelSpecResponse,
  type ProvArticle,
  type ModelMonitor,
  type SpecProposal,
  isUserScenario,
  fetchSituationReports,
  fetchReliefWebStatus,
  type SituationReport,
  type SituationReportsPage,
  type ReliefWebStatus,
  type CorpusCounts,
  fetchScenarioQuestions,
  fetchScenarioQuestionsUpTo,
  saveScenarioQuestion,
  deleteScenarioQuestion,
  decideQuestionProposal,
  questionExportUrl,
  type ScenarioQuestionsPage,
  type RerankJob,
  fetchSourceQueryPlan,
  putSearchStrategy,
  putScoringQuestion,
  rerunScenarioSource,
  type SourceQueryPlan,
  type SavedSearchStrategy,
  type SavedScoringQuestion,
} from "../lib/api";
import { pollJob, type PollHandle } from "../lib/poll";
import {
  GLOBAL_KEY, ResourceCache, ScenarioResourceContext, useResourceCache, useScenarioResource,
} from "../lib/scenarioResource";
import { ScenarioCountsContext, useCountsPoll, useScenarioCounts } from "../lib/scenarioCounts";
import { withQueued, withoutQueued } from "../lib/doubleBlindQueue";
import { picoRows, type PicoFilter, type PicoSort } from "../lib/picoRows";
import { scoresWrittenMark } from "../lib/scoresWritten";
import { actorLabel } from "../lib/actor";
import {
  CONCEPTS_DRAWN_PER_TYPE, composeConceptMap, composedConceptCount, composedFilter,
} from "../lib/conceptMap";
import { KeyedDownloadLink } from "./KeyedDownloadLink";

// ─── Helpers ──────────────────────────────────────────────────────────────────

/** Seuil de similarité par défaut, MIROIR de `DEFAULT_SIMILARITY_THRESHOLD` dans
 *  api/scenario_store.py. Repli uniquement : dès que le scénario a répondu, c'est SON
 *  seuil qui compte. À éparpiller la valeur en littéraux, un scénario passé à 0.60
 *  affichait encore ses articles comme « pertinents » à partir de 0.45. */
const DEFAULT_SIMILARITY_THRESHOLD = 0.45;

function SectionHeader({ icon, title, subtitle }: { icon: React.ReactNode; title: string; subtitle?: string }) {
  return (
    <div className="flex items-center gap-3 mb-4">
      <div className="rounded-xl border border-white/10 bg-white/5 p-2 shrink-0">{icon}</div>
      <div>
        <h3 className="text-sm font-semibold text-white uppercase tracking-wider">{title}</h3>
        {subtitle && <p className="text-xs text-white/50 mt-0.5">{subtitle}</p>}
      </div>
    </div>
  );
}

function LoadingSpinner({ text }: { text?: string }) {
  const { t } = useI18n();
  return (
    <div className="flex items-center justify-center py-8 text-white/50 gap-2">
      <RotateCcw size={16} className="animate-spin" />
      <span className="text-sm">{text ?? t("scenarioDetail.common.loading")}</span>
    </div>
  );
}

function ErrorBox({ message }: { message: string }) {
  return (
    <div className="rounded-2xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-sm text-rose-300">
      <AlertTriangle size={14} className="inline mr-2" />
      {message}
    </div>
  );
}

/** Une liste coupée pour la place dit ce qu'elle coupe (« +N ») et se déplie. `items` est
 *  la liste ENTIÈRE, `initial` ce qu'on en montre replié. */
function MoreList<T>({ items, initial, render, buttonClassName }: {
  items: T[]; initial: number; render: (item: T, i: number) => React.ReactNode; buttonClassName?: string;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const rest = items.length - initial;
  return (
    <>
      {(open ? items : items.slice(0, initial)).map(render)}
      {rest > 0 && (
        <button type="button" onClick={() => setOpen(o => !o)}
          className={buttonClassName ?? "text-[10px] text-brand-300/80 hover:text-brand-300 underline underline-offset-2"}>
          {open ? t("lists.showLess") : t("lists.more").replace("{n}", String(rest))}
        </button>
      )}
    </>
  );
}

// ─── Section: Queries ─────────────────────────────────────────────────────────

/** Ce que le panneau « recherche en direct » rapatrie de chaque source : un aperçu, pas
 *  le corpus (que la recherche construit, elle, jusqu'au plafond de l'application). */
const LIVE_PANEL_PER_SOURCE = 50;

function QueriesSection({ detail, scenarioId }: { detail: ScenarioDetail; scenarioId: string }) {
  const { t } = useI18n();
  // Le cross-encoder éteint, un seul score lit la question : les textes le disent.
  const ceOn = useCrossEncoderOn();
  const [showPrompt, setShowPrompt] = useState(false);
  const [strategy, setStrategy] = useState<SearchStrategy | null>(null);
  const [strategyLoading, setStrategyLoading] = useState(false);
  const [strategyError, setStrategyError] = React.useState<string | null>(null);
  // Ce que chaque base recevra de la requête, AVANT la recherche : jusqu'ici cela ne se
  // lisait qu'après, dans les notes du PRISMA, et seulement pour les sources réduites ou
  // découpées. Une source qui refusait la requête n'apparaissait que « en échec ».
  const [plan, setPlan] = useState<SourceQueryPlan | null>(null);
  // La stratégie, modifiable : une requête qu'on peut lire mais pas corriger n'est qu'un
  // constat. Enregistrée TELLE QUE SAISIE, avec une correction PROPOSÉE si elle est
  // déséquilibrée, et le corpus ne bouge qu'à la prochaine recherche.
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState<SavedSearchStrategy | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  // La phrase sur laquelle les deux scores de pertinence jugent. Ni le plongement ni le
  // cross-encoder ne lisent une stratégie booléenne : ils comparent un article à une
  // QUESTION, et la stratégie en tenait lieu. Elle vit à côté de la stratégie, parce que
  // c'est le même écran qui répond à « sur quoi ce scénario juge-t-il ? ».
  const [qEditing, setQEditing] = useState(false);
  const [qDraft, setQDraft] = useState("");
  const [qSaving, setQSaving] = useState(false);
  const [qSaved, setQSaved] = useState<SavedScoringQuestion | null>(null);
  const [qError, setQError] = useState<string | null>(null);
  // L'intention refusée faute de confirmation, gardée telle quelle pour la renvoyer.
  const [qConfirm, setQConfirm] = useState<{ question: string | null } | null>(null);
  // Une base interrogée de nouveau, seule : les autres sont rejouées depuis le cache.
  const [rerunning, setRerunning] = useState<string | null>(null);
  const [rerunNote, setRerunNote] = useState<string | null>(null);
  const [rerunError, setRerunError] = useState<string | null>(null);
  const [liveData, setLiveData] = useState<LiveSearchResponse | null>(null);
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);
  const [liveSort, setLiveSort] = useState<"hybrid" | "semantic" | "lexical" | "year_desc">("hybrid");
  // L'ajout au corpus des notices nouvelles de l'aperçu : une action explicite, jamais
  // une recherche (audit A8-06).
  const [liveIngesting, setLiveIngesting] = useState(false);
  const [liveIngestNote, setLiveIngestNote] = useState<string | null>(null);

  function ingestNewLiveRecords() {
    if (!liveData) return;
    const fresh = liveData.results.filter((r) => !r.in_local_db);
    if (fresh.length === 0) return;
    setLiveIngesting(true);
    setLiveIngestNote(null);
    ingestLiveRecords(scenarioId, fresh)
      .then((rep) => {
        setLiveIngestNote(t("scenarioDetail.queries.ingestedReport")
          .replace("{added}", String(rep.added))
          .replace("{already}", String(rep.already_in_corpus))
          .replace("{failed}", String(rep.failed)));
        // Les notices ajoutées sont désormais en bibliothèque : la liste le dit sans relire.
        const ids = new Set(rep.records.filter((x) => x.status === "added" || x.status === "already_in_corpus")
          .map((x) => x.title));
        setLiveData({
          ...liveData,
          new_count: Math.max(0, liveData.new_count - rep.added - rep.already_in_corpus),
          results: liveData.results.map((r) => (ids.has(r.title) ? { ...r, in_local_db: true } : r)),
        });
      })
      .catch((e) => setLiveIngestNote(errorText(e)))
      .finally(() => setLiveIngesting(false));
  }

  const sortedLiveResults = useMemo(() => {
    if (!liveData) return [];
    const arr = [...liveData.results];
    arr.sort((a, b) => {
      if (liveSort === "semantic") return (b.semantic_score ?? 0) - (a.semantic_score ?? 0);
      if (liveSort === "lexical") return (b.lexical_score ?? 0) - (a.lexical_score ?? 0);
      if (liveSort === "year_desc") return (b.year ?? 0) - (a.year ?? 0);
      return (b.hybrid_score ?? 0) - (a.hybrid_score ?? 0);
    });
    return arr;
  }, [liveData, liveSort]);

  useEffect(() => {
    if (!isUserScenario(scenarioId)) return;
    let alive = true;
    fetchSourceQueryPlan(scenarioId).then(p => { if (alive) setPlan(p); }).catch(() => {});
    return () => { alive = false; };
  }, [scenarioId]);

  const loadStrategy = useCallback(() => {
    if (!isUserScenario(scenarioId)) return;
    setStrategyLoading(true);
    setStrategyError(null);
    getSearchStrategy(scenarioId)
      .then(setStrategy)
      .catch(e => setStrategyError(errorText(e)))
      .finally(() => setStrategyLoading(false));
  }, [scenarioId]);

  // La stratégie booléenne est AFFICHÉE à l'ouverture. Elle n'était chargée que par le
  // bouton « Générer / Rafraîchir », si bien que le panneau restait vide : on ne voyait
  // nulle part la requête booléenne réellement envoyée aux bases, alors qu'elle est
  // générée et enregistrée pendant la recherche (user_scenarios.search_strategy).
  useEffect(() => { loadStrategy(); }, [loadStrategy]);

  const saveStrategy = useCallback(() => {
    const next = draft.trim();
    if (!next) return;
    setSaving(true);
    setSaveError(null);
    putSearchStrategy(scenarioId, next)
      .then(res => {
        setSaved(res);
        setPlan(res);
        setEditing(false);
        // Ce que l'écran doit désormais montrer, c'est la stratégie enregistrée.
        setStrategy(s => (s ? { ...s, general: next, pubmed: res.pubmed_query || next } : s));
      })
      .catch(e => setSaveError(errorText(e)))
      .finally(() => setSaving(false));
  }, [draft, scenarioId]);

  // `null` demande une question au modèle, "" la retire, une phrase l'enregistre.
  // Enregistrer ne rescore rien : la réponse dit si les scores en base répondent encore
  // au texte précédent, et c'est le prochain passage de score qui les refait. Un scénario
  // déjà scoré refuse le premier appel et dit ce que refaire ses scores coûte : on garde
  // alors l'intention sous la main, et le bouton de confirmation la renvoie telle quelle.
  const saveQuestion = useCallback((next: string | null, confirm = false) => {
    setQSaving(true);
    setQError(null);
    setQConfirm(null);
    putScoringQuestion(scenarioId, next, confirm)
      .then(res => {
        setQSaved(res);
        setQEditing(false);
        setStrategy(s => (s ? { ...s, scoring_question: res.question,
                                scoring_question_by: res.scoring_question_by } : s));
      })
      .catch(e => {
        setQError(errorText(e));
        if (e.needsConfirm) setQConfirm({ question: next });
      })
      .finally(() => setQSaving(false));
  }, [scenarioId]);

  // The rerun's note and its failure are two things: the refusal was written in the blue of
  // the "rerun started" note, and read as one.
  const rerunSource = useCallback((source: string) => {
    setRerunning(source);
    setRerunNote(null);
    setRerunError(null);
    rerunScenarioSource(scenarioId, source)
      .then(res => setRerunNote(
        t("scenarioDetail.queries.sourceQueryRerunStarted")
          .replace("{source}", res.source)
          .replace("{others}", String(res.replayed_from_cache.length))))
      .catch(e => setRerunError(errorText(e)))
      .finally(() => setRerunning(null));
  }, [scenarioId, t]);

  // The copy button says it copied (and says so only when the browser did).
  const [queryCopied, setQueryCopied] = useState(false);
  const copyQuery = (text: string) => {
    const done = navigator.clipboard?.writeText(text);
    if (!done) return;
    done.then(() => {
      setQueryCopied(true);
      window.setTimeout(() => setQueryCopied(false), 1600);
    }).catch(() => { /* a clipboard the browser refuses says nothing, as before */ });
  };

  function runLiveSearch() {
    if (!isUserScenario(scenarioId)) return;
    setLiveLoading(true);
    setLiveError(null);
    searchLive(scenarioId, LIVE_PANEL_PER_SOURCE)
      .then(setLiveData)
      .catch(e => setLiveError(errorText(e)))
      .finally(() => setLiveLoading(false));
  }

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-5">
      <SectionHeader
        icon={<Search size={14} className="text-brand-400" />}
        title={t("scenarioDetail.queries.title")}
        subtitle={t("scenarioDetail.queries.subtitle")}
      />
      {/* LA requête du scénario, celle qui part réellement aux bases. Elle vivait en tête
          de la page du scénario, où une stratégie de revue de plusieurs milliers de
          caractères repoussait tout le reste ; c'est ici qu'elle se lit, avec sa longueur,
          puis juste en dessous ce que chaque base en recevra. */}
      {isUserScenario(scenarioId) && (detail.combined_query || detail.query) && (
        <div className="rounded-2xl border border-white/10 bg-white/3 p-3 space-y-2">
          <div className="flex items-center gap-2">
            <Terminal size={12} className="text-brand-400" />
            <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">
              {t("scenarioDetail.queries.scenarioQuery")}
            </span>
            <span className="text-[10px] text-faint">
              {t("scenarioDetail.queries.queryChars")
                .replace("{chars}", (detail.combined_query || detail.query || "").length.toLocaleString())}
            </span>
            <button
              type="button"
              onClick={() => copyQuery(detail.combined_query || detail.query || "")}
              className="ml-auto rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition"
            >
              {queryCopied ? t("common.copied") : t("scenarioDetail.queries.copyQuery")}
            </button>
          </div>
          <code className="block max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-xl
                           bg-white/[0.03] p-2 font-mono text-[11px] leading-5 text-white/75">
            {detail.combined_query || detail.query}
          </code>
          {/* La requête du scénario et la stratégie fédérée peuvent différer : une question
              en langage naturel a été traduite, ou la stratégie a été modifiée depuis. Sans
              cette ligne, deux requêtes s'affichent l'une au-dessus de l'autre sans dire
              laquelle les bases reçoivent. */}
          {plan?.query && plan.query !== (detail.combined_query || detail.query || "") && (
            <p className="text-[11px] text-muted leading-5">
              {t("scenarioDetail.queries.strategyIsWhatIsSent")}
            </p>
          )}
        </div>
      )}
      {/* La question sur laquelle les deux scores jugent. Une stratégie booléenne dit
          quels articles entrent ; elle ne dit à aucun des deux modèles ce qu'on cherche,
          puisqu'ils comparent un article à une question. Ce bloc rend la phrase lisible,
          modifiable, et dit ce que l'enregistrer coûte. */}
      {isUserScenario(scenarioId) && (
        <div className="rounded-2xl border border-white/10 bg-white/3 p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <MessageSquare size={12} className="text-brand-400" />
            <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">
              {t("scenarioDetail.queries.scoringQuestion")}
            </span>
            {strategy?.scoring_question && (
              <>
                <span className="text-[10px] text-faint">
                  {t("scenarioDetail.queries.queryChars")
                    .replace("{chars}", strategy.scoring_question.length.toLocaleString())}
                </span>
                <span className="rounded-md border border-white/10 bg-white/5 px-1.5 py-0.5 text-[10px] text-white/50">
                  {strategy.scoring_question_by === "reviewer"
                    ? t("scenarioDetail.queries.scoringQuestionByReviewer")
                    : t("scenarioDetail.queries.scoringQuestionByModel")}
                </span>
              </>
            )}
            {!qEditing && (
              <div className="ml-auto flex flex-wrap gap-1">
                <button
                  type="button"
                  disabled={qSaving}
                  onClick={() => saveQuestion(null)}
                  className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition disabled:opacity-40"
                >
                  {qSaving
                    ? t("scenarioDetail.queries.scoringQuestionWorking")
                    : strategy?.scoring_question
                      ? t("scenarioDetail.queries.scoringQuestionRegenerate")
                      : t("scenarioDetail.queries.scoringQuestionGenerate")}
                </button>
                <button
                  type="button"
                  disabled={qSaving}
                  onClick={() => { setQDraft(strategy?.scoring_question || ""); setQEditing(true); }}
                  className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition disabled:opacity-40"
                >
                  {t("scenarioDetail.queries.scoringQuestionEdit")}
                </button>
                {strategy?.scoring_question && (
                  <button
                    type="button"
                    disabled={qSaving}
                    onClick={() => saveQuestion("")}
                    className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/50 hover:bg-white/10 transition disabled:opacity-40"
                  >
                    {t("scenarioDetail.queries.scoringQuestionRemove")}
                  </button>
                )}
              </div>
            )}
          </div>
          <p className="text-[11px] text-muted leading-5">
            {t(ceOn ? "scenarioDetail.queries.scoringQuestionHint" : "scenarioDetail.queries.scoringQuestionHintSemantic")}
          </p>
          {qEditing ? (
            <div className="space-y-2">
              <textarea
                value={qDraft}
                onChange={e => setQDraft(e.target.value)}
                rows={5}
                aria-label={t("scenarioDetail.queries.scoringQuestion")}
                className="w-full rounded-xl border border-white/15 bg-white/[0.03] p-2 text-[12px]
                           leading-5 text-white/85 outline-none focus:border-brand-400/50"
              />
              <p className="text-[11px] text-muted leading-5">
                {t("scenarioDetail.queries.scoringQuestionEditHint")}
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={qSaving}
                  onClick={() => saveQuestion(qDraft.trim())}
                  className="rounded-lg border border-brand-400/40 bg-brand-500/15 px-2.5 py-1 text-[11px] text-brand-200 hover:bg-brand-500/25 transition disabled:opacity-40"
                >
                  {qSaving
                    ? t("scenarioDetail.queries.scoringQuestionWorking")
                    : t("scenarioDetail.queries.scoringQuestionSave")}
                </button>
                <button
                  type="button"
                  onClick={() => setQEditing(false)}
                  className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:bg-white/10 transition"
                >
                  {t("scenarioDetail.queries.scoringQuestionCancel")}
                </button>
              </div>
            </div>
          ) : strategy?.scoring_question ? (
            <p className="whitespace-pre-wrap break-words rounded-xl bg-white/[0.03] p-2 text-[12px] leading-5 text-white/80">
              {strategy.scoring_question}
            </p>
          ) : (
            <p className="text-[11px] text-muted leading-5">
              {t(ceOn ? "scenarioDetail.queries.scoringQuestionNone" : "scenarioDetail.queries.scoringQuestionNoneSemantic")
                .replace("{chars}", (strategy?.general || detail.query || "").length.toLocaleString())}
            </p>
          )}
          {qSaved && (
            <p className="text-[11px] text-gold-300/80 leading-5">
              {qSaved.scores_stale
                ? t("scenarioDetail.queries.scoringQuestionSavedStale")
                    .replace("{n}", qSaved.scored_articles.toLocaleString())
                : t("scenarioDetail.queries.scoringQuestionSavedFresh")}
            </p>
          )}
          {saved?.scoring_question_stale && (
            <p className="text-[11px] text-gold-300/80 leading-5">
              {t("scenarioDetail.queries.scoringQuestionStrategyChanged")}
            </p>
          )}
          {qError && <p className="text-[11px] text-rose-300 leading-5">{qError}</p>}
          {qConfirm && (
            <button
              type="button"
              disabled={qSaving}
              onClick={() => saveQuestion(qConfirm.question, true)}
              className="rounded-lg border border-rose-400/40 bg-rose-500/15 px-2.5 py-1 text-[11px] text-rose-200 hover:bg-rose-500/25 transition disabled:opacity-40"
            >
              {t("scenarioDetail.queries.scoringQuestionConfirm")}
            </button>
          )}
        </div>
      )}
      {/* Recherche multi-facettes : les facettes DANS L'ORDRE avec l'opérateur
          réellement appliqué à chacune, puis l'expression complète. Les listes
          booléen/naturel ci-dessous perdent l'ordre et les opérateurs - le ET entre
          deux requêtes booléennes n'apparaissait donc nulle part. */}
      {detail.facets && detail.facets.length >= 2 && (
        <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 p-3 space-y-2">
          <div className="flex items-center gap-2">
            <Layers size={12} className="text-gold-400" />
            <span className="text-xs font-semibold text-gold-300 uppercase tracking-wider">
              {t("scenarioDetail.queries.combinedTitle")} ({detail.facets.length})
            </span>
          </div>
          <p className="text-[11px] text-muted leading-4">{t("scenarioDetail.queries.combinedHint")}</p>
          <div className="space-y-1.5">
            {detail.facets.map((f, i) => (
              <div key={i} className="flex items-start gap-2">
                <span
                  className={`shrink-0 mt-0.5 rounded-md border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                    i === 0
                      ? "border-white/10 bg-white/5 text-white/50"
                      : f.op === "and"
                        ? "border-gold-400/40 bg-gold-500/15 text-gold-300"
                        : "border-brand-400/40 bg-brand-500/15 text-brand-300"
                  }`}
                >
                  {i === 0
                    ? t("scenarioDetail.queries.facetMain")
                    : f.op === "and" ? t("search.interShort") : t("search.unionShort")}
                </span>
                <code className="text-xs text-brand-200 font-mono break-all leading-5">{f.text}</code>
                <span className="shrink-0 mt-0.5 text-[10px] text-faint">
                  {f.kind === "boolean" ? t("scenarioDetail.queries.facetBoolean") : t("scenarioDetail.queries.facetNatural")}
                </span>
              </div>
            ))}
          </div>
          {detail.combined_query && (
            <div className="border-t border-white/10 pt-2">
              <span className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.queries.combinedExpression")}</span>
              <code className="mt-1 block break-words font-mono text-xs text-gold-200">{detail.combined_query}</code>
            </div>
          )}
        </div>
      )}
      {/* Boolean Queries multi-sources */}
      <div>
        <div className="flex items-center gap-2 mb-3">
          <Terminal size={12} className="text-brand-400" />
          <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">
            {t("scenarioDetail.queries.booleanQueries")} ({detail.boolean_queries.length})
          </span>
        </div>
        <div className="space-y-2">
          {detail.boolean_queries.length > 0 ? detail.boolean_queries.map((q, i) => (
            <div key={i} className="group relative rounded-xl border border-brand-500/10 bg-brand-500/5 px-3 py-2">
              <div className="flex items-start gap-2">
                <span className="text-[10px] font-mono text-brand-500 shrink-0 mt-0.5">Q{i + 1}</span>
                <code className="text-xs text-brand-200 font-mono break-all leading-5">{q}</code>
              </div>
              <div className="absolute top-2 right-2 opacity-0 group-hover:opacity-100 transition flex gap-1">
                <a
                  href={`https://pubmed.ncbi.nlm.nih.gov/?term=${encodeURIComponent(q)}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-brand-400 hover:text-brand-300 text-[9px] font-mono"
                  title={t("scenarioDetail.queries.openInPubmed")}
                >PubMed</a>
                <span aria-hidden="true" className="text-white/20">|</span>
                <a
                  href={`https://scholar.google.com/scholar?q=${encodeURIComponent(q)}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-brand-400 hover:text-brand-300 text-[9px] font-mono"
                  title={t("scenarioDetail.queries.openInScholar")}
                >Scholar</a>
                <span aria-hidden="true" className="text-white/20">|</span>
                <a
                  href={`https://europepmc.org/search?query=${encodeURIComponent(q)}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-brand-400 hover:text-brand-300 text-[9px] font-mono"
                  title={t("scenarioDetail.queries.openInEuropepmc")}
                >EuropePMC</a>
              </div>
            </div>
          )) : (
            <p className="text-xs text-faint italic">{t("scenarioDetail.queries.noBooleanQuery")}</p>
          )}
        </div>
      </div>
      {/* Natural Language Queries */}
      <div>
        <div className="flex items-center gap-2 mb-3">
          <MessageSquare size={12} className="text-brand-400" />
          <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">
            {t("scenarioDetail.queries.nlQueries")} ({detail.nl_queries.length})
          </span>
        </div>
        <div className="space-y-2">
          {detail.nl_queries.length > 0 ? detail.nl_queries.map((q, i) => (
            <div key={i} className="rounded-xl border border-brand-500/10 bg-brand-500/5 px-3 py-2">
              <div className="flex items-start gap-2">
                <span className="text-[10px] font-mono text-brand-500 shrink-0 mt-0.5">NL{i + 1}</span>
                <span className="text-xs text-brand-200 leading-5">{q}</span>
              </div>
            </div>
          )) : (
            <p className="text-xs text-faint italic">{t("scenarioDetail.queries.noNlQuery")}</p>
          )}
        </div>
      </div>
      {/* Evidence Extraction Prompt */}
      {detail.evidence_extraction_prompt && (
        <div>
          <button
            onClick={() => setShowPrompt(!showPrompt)}
            className="flex items-center gap-2 text-xs font-semibold text-gold-300 uppercase tracking-wider hover:text-gold-200 transition"
          >
            {showPrompt ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
            {showPrompt ? t("scenarioDetail.queries.hidePrompt") : t("scenarioDetail.queries.showPrompt")} {t("scenarioDetail.queries.extractionPromptSuffix")}
          </button>
          {showPrompt && (
            <div className="mt-3 rounded-xl border border-gold-500/15 bg-gold-500/5 p-4">
              <pre className="text-xs text-gold-100 font-mono whitespace-pre-wrap leading-5">
                {detail.evidence_extraction_prompt}
              </pre>
            </div>
          )}
        </div>
      )}

      {/* AI Search Strategy (user scenarios only) */}
      {isUserScenario(scenarioId) && (
        <div>
          {/* Ce que chaque base recevra, dit AVANT d'interroger quoi que ce soit : d'abord
              les sources adaptées d'un coup d'œil, puis base par base la requête EXACTE,
              copiable, avec le bouton qui n'interroge que celle-là. */}
          {plan && <SourcePlanPanel plan={plan} className="mb-3" />}
          {plan && (
            <SourceQueryTable plan={plan} onRerun={rerunSource} running={rerunning}
              className="mb-3" />
          )}
          {rerunNote && (
            <p className="mb-3 rounded-xl border border-sky-500/20 bg-sky-500/5 px-3 py-2
                          text-[11px] text-sky-200/85 leading-5">{rerunNote}</p>
          )}
          {rerunError && (
            <p role="alert" className="mb-3 rounded-xl border border-rose-500/25 bg-rose-500/5 px-3 py-2
                          text-[11px] text-rose-300 leading-5">{rerunError}</p>
          )}
          <div className="flex items-center gap-2 mb-3">
            <Brain size={12} className="text-violet-400" />
            <span className="text-xs font-semibold text-violet-300 uppercase tracking-wider">
              {t("scenarioDetail.queries.booleanStrategy")}
            </span>
            <button
              onClick={loadStrategy}
              disabled={strategyLoading}
              className="ml-auto rounded-xl border border-violet-500/30 bg-violet-500/10 px-2.5 py-1 text-[10px] text-violet-300 hover:bg-violet-500/20 transition disabled:opacity-50"
            >
              {strategyLoading ? <Loader2 size={10} className="animate-spin inline" /> : t("scenarioDetail.queries.reloadStrategy")}
            </button>
          </div>
          {strategyError && <p className="text-xs text-rose-400">{strategyError}</p>}
          {strategyLoading && !strategy && (
            <p className="text-xs text-muted">{t("scenarioDetail.queries.strategyLoading")}</p>
          )}
          {/* Une requête sauvegardée en langage naturel a été TRADUITE avant d'interroger
              les bases : c'est cette traduction, ci-dessous, qui a défini le corpus. */}
          {strategy && detail.nl_queries && detail.nl_queries.length > 0 && (
            <p className="mb-3 rounded-xl border border-violet-500/20 bg-violet-500/5 px-3 py-2 text-[11px] text-violet-200/80 leading-5">
              {t("scenarioDetail.queries.strategyIsWhatWasSent")}
            </p>
          )}
          {strategy && (
            <div className="space-y-3">
              <div className="rounded-xl border border-violet-500/15 bg-violet-500/5 p-3">
                <div className="mb-1 flex items-center gap-2">
                  <p className="text-[10px] font-semibold text-violet-400 uppercase tracking-wider">{t("scenarioDetail.queries.generalQuery")}</p>
                  <button
                    type="button"
                    onClick={() => {
                      setEditing(e => !e);
                      setDraft(strategy.general || "");
                      setSaveError(null);
                    }}
                    className="ml-auto rounded-lg border border-violet-500/30 bg-violet-500/10 px-2 py-0.5
                               text-[10px] text-violet-300 hover:bg-violet-500/20 transition"
                  >
                    {editing ? t("scenarioDetail.queries.strategyCancel") : t("scenarioDetail.queries.strategyEdit")}
                  </button>
                </div>
                {!editing && (
                  <code className="text-xs text-violet-200 font-mono break-all leading-5">{strategy.general}</code>
                )}
                {editing && (
                  <div className="space-y-2">
                    <textarea
                      value={draft}
                      onChange={e => setDraft(e.target.value)}
                      rows={8}
                      aria-label={t("scenarioDetail.queries.generalQuery")}
                      spellCheck={false}
                      className="w-full rounded-lg border border-violet-500/25 bg-[rgb(var(--surface))] p-2
                                 font-mono text-[11px] leading-5 text-violet-100 outline-none
                                 focus:border-violet-400/50"
                    />
                    <p className="text-[11px] text-muted leading-5">
                      {t("scenarioDetail.queries.strategyEditHint")}
                    </p>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        onClick={saveStrategy}
                        disabled={saving || !draft.trim() || draft.trim() === (strategy.general || "")}
                        className="rounded-xl border border-violet-500/30 bg-violet-500/15 px-3 py-1
                                   text-[11px] text-violet-200 hover:bg-violet-500/25 transition
                                   disabled:opacity-40"
                      >
                        {saving ? <Loader2 size={10} className="animate-spin inline" />
                                : t("scenarioDetail.queries.strategySave")}
                      </button>
                      <span className="text-[10px] text-faint">
                        {t("scenarioDetail.queries.queryChars").replace("{chars}", draft.length.toLocaleString())}
                      </span>
                    </div>
                  </div>
                )}
                {saveError && <p className="mt-1 text-[11px] text-rose-400">{saveError}</p>}
                {saved && (
                  <div className="mt-2 space-y-1">
                    <p className="text-[11px] text-gold-300/90 leading-5">
                      {t("scenarioDetail.queries.strategySavedCorpusStale")}
                    </p>
                    {saved.issues?.length > 0 && saved.fixed && (
                      <div className="rounded-lg border border-gold-500/20 bg-gold-500/5 p-2">
                        <p className="text-[10px] text-gold-200/90 leading-5">
                          {t("scenarioDetail.queries.strategyProposed")
                            .replace("{issues}", saved.issues.map(i => `${i.kind} (${i.count})`).join(", "))}
                        </p>
                        <code className="mt-1 block max-h-28 overflow-auto whitespace-pre-wrap break-words
                                         font-mono text-[10px] leading-5 text-gold-100">{saved.fixed}</code>
                        <button
                          type="button"
                          onClick={() => { setEditing(true); setDraft(saved.fixed || ""); }}
                          className="mt-1 rounded border border-gold-500/30 bg-gold-500/10 px-2 py-0.5
                                     text-[10px] text-gold-200 hover:bg-gold-500/20 transition"
                        >
                          {t("scenarioDetail.queries.strategyUseProposed")}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </div>
              <div className="rounded-xl border border-blue-500/15 bg-blue-500/5 p-3">
                <div className="flex items-center justify-between mb-1">
                  <p className="text-[10px] font-semibold text-blue-400 uppercase tracking-wider">{t("scenarioDetail.queries.pubmedQueryMesh")}</p>
                  <a
                    href={`https://pubmed.ncbi.nlm.nih.gov/?term=${encodeURIComponent(strategy.pubmed)}`}
                    target="_blank" rel="noopener noreferrer"
                    className="text-[9px] text-blue-400 hover:text-blue-300"
                  >{t("scenarioDetail.queries.openInPubmedArrow")}</a>
                </div>
                <code className="text-xs text-blue-200 font-mono break-all leading-5">{strategy.pubmed}</code>
              </div>
              {strategy.explanation && (
                <div className="rounded-xl border border-white/10 bg-white/3 p-3">
                  <p className="text-[10px] font-semibold text-white/50 uppercase tracking-wider mb-1">{t("scenarioDetail.queries.explanation")}</p>
                  <p className="text-xs text-white/70 leading-5">{strategy.explanation}</p>
                </div>
              )}
              {strategy.synonyms && strategy.synonyms.length > 0 && (
                <div>
                  <p className="text-[10px] font-semibold text-white/50 uppercase tracking-wider mb-2">{t("scenarioDetail.queries.synonymGroups")}</p>
                  <div className="flex flex-wrap gap-2">
                    {strategy.synonyms.map((group, i) => (
                      <div key={i} className="rounded-xl border border-white/10 bg-white/3 px-3 py-1.5 flex gap-1.5 flex-wrap">
                        {group.map((term, j) => (
                          <span key={j} className={`text-[10px] rounded-full px-1.5 py-0.5 ${j === 0 ? 'bg-brand-500/20 text-brand-300' : 'bg-white/5 text-white/60'}`}>
                            {term}
                          </span>
                        ))}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Live Federated Search (user scenarios only) */}
      {isUserScenario(scenarioId) && (
        <div>
          <div className="flex items-center gap-2 mb-3">
            <Globe size={12} className="text-brand-400" />
            <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">
              {t("scenarioDetail.queries.liveSearchTitle")}
            </span>
            <button
              onClick={runLiveSearch}
              disabled={liveLoading}
              className="ml-auto rounded-xl border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 text-[10px] text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50 flex items-center gap-1"
            >
              {liveLoading ? <><Loader2 size={10} className="animate-spin" /> {t("scenarioDetail.queries.searching")}</> : t("scenarioDetail.queries.searchAllSources")}
            </button>
          </div>
          {liveError && <p className="text-xs text-rose-400">{liveError}</p>}
          {liveData && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-3 text-xs text-forest-400">
                <span className="text-white font-semibold">{liveData.total} {t("scenarioDetail.queries.liveResultsSuffix")}</span>
                <span>·</span>
                <span title={t("scenarioDetail.queries.livePerSourceHint")}>
                  {t("scenarioDetail.queries.livePerSource").replace("{n}", String(LIVE_PANEL_PER_SOURCE))}
                </span>
                <span>·</span>
                {liveData.new_count > 0 && (
                  <span className="rounded-full border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-amber-300">
                    {liveData.new_count} {t("scenarioDetail.queries.newUnindexed")}
                  </span>
                )}
                {liveData.new_count > 0 && hasApiKey() && (
                  <button
                    type="button"
                    onClick={ingestNewLiveRecords}
                    disabled={liveIngesting}
                    className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-[10px] text-amber-200 hover:bg-amber-500/20 transition disabled:opacity-50"
                    title={t("scenarioDetail.queries.addNewToCorpusHint")}
                  >
                    {liveIngesting
                      ? t("scenarioDetail.queries.addingToCorpus")
                      : t("scenarioDetail.queries.addNewToCorpus").replace("{n}", String(liveData.new_count))}
                  </button>
                )}
                {liveIngestNote && <span className="text-[11px] text-emerald-300">{liveIngestNote}</span>}
                <span>{liveData.sources_queried.join(", ")}</span>
              </div>
              {/* L'état de CHAQUE source interrogée. L'API le calcule et le renvoie
                  depuis le début ; aucun écran ne l'affichait, et la ligne ci-dessus
                  listait les sources en échec parmi celles qu'elle disait avoir
                  interrogées. Une source injoignable se lisait « aucun résultat ». */}
              {liveData.source_status && Object.keys(liveData.source_status).length > 0 && (
                <div className="flex flex-wrap gap-1.5 text-[10px] font-mono">
                  {Object.entries(liveData.source_status).map(([src, st]) => (
                    <span
                      key={src}
                      title={st.error || t(`scenarioDetail.queries.sourceStatus.${st.status}`)}
                      className={`rounded px-2 py-0.5 ${
                        st.status === "ok" ? "bg-emerald-900/40 text-emerald-300"
                        // Une source que les filtres écartent (les préprints exclus) n'a pas
                        // échoué : neutre, comme une source qui n'a rien trouvé.
                        : st.status === "empty" || st.status === "skipped" ? "bg-white/5 text-forest-400"
                        : st.status === "partial" ? "bg-amber-900/40 text-amber-300"
                        : st.status === "timeout" ? "bg-amber-900/30 text-amber-300/80"
                        : "bg-rose-900/40 text-rose-300"}`}
                    >
                      {src} · {t(`scenarioDetail.queries.sourceStatus.${st.status}`)}
                      {/* Rapatriés sur le total que la source annonce : « 50 » se lisait
                          comme tout ce que PubMed avait, quand il en annonçait 1 840. */}
                      {st.status === "ok" || st.status === "partial"
                        ? ` (${(() => {
                            const fetched = st.fetched ?? 0;
                            const raw = liveData.source_raw_counts?.[src] ?? st.count ?? fetched;
                            return raw > fetched
                              ? t("scenarioDetail.queries.fetchedOf")
                                  .replace("{n}", fetched.toLocaleString()).replace("{total}", raw.toLocaleString())
                              : fetched.toLocaleString();
                          })()})`
                        : ""}
                      {typeof st.latency_ms === "number" ? ` ${st.latency_ms} ms` : ""}
                    </span>
                  ))}
                </div>
              )}
              {typeof liveData.corpus_total === "number" && (
                <div className="rounded-xl border border-brand-500/20 bg-brand-500/5 px-3 py-2 text-[11px] text-brand-200"
                     title={t("scenarioDetail.queries.corpusTooltip")}>
                  {t("scenarioDetail.queries.corpusPrefix")} <span className="font-semibold text-white">{liveData.corpus_total.toLocaleString()}</span> {t("scenarioDetail.queries.corpusDocuments")}
                  {" · "}<span className="text-brand-300">{(liveData.corpus_above_threshold ?? 0).toLocaleString()} {t("scenarioDetail.queries.corpusAboveThresholdPrefix")} {liveData.threshold ?? DEFAULT_SIMILARITY_THRESHOLD}</span>
                  {" "}<span className="text-muted">{t("scenarioDetail.queries.corpusLexicalNote")}</span>
                </div>
              )}
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                <span className="text-forest-500">{t("scenarioDetail.queries.sortLabel")}</span>
                {([
                  ["hybrid", t("scenarioDetail.queries.sortRelevance")],
                  ["semantic", t("scenarioDetail.queries.sortSemantic")],
                  ["lexical", t("scenarioDetail.queries.sortLexical")],
                  ["year_desc", t("scenarioDetail.queries.sortYear")],
                ] as [typeof liveSort, string][]).map(([val, label]) => (
                  <button
                    key={val}
                    type="button"
                    onClick={() => setLiveSort(val)}
                    aria-pressed={liveSort === val}
                    className={`rounded-full border px-2 py-0.5 transition ${
                      liveSort === val
                        ? "border-brand-400/60 bg-brand-500/20 text-brand-300"
                        : "border-white/10 bg-white/5 text-forest-400 hover:border-white/20 hover:text-white"
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="space-y-2 max-h-96 overflow-y-auto">
                {sortedLiveResults.map((r: LiveSearchResult, i: number) => (
                  <div key={i} className={`rounded-xl border p-3 ${r.in_local_db ? 'border-white/10 bg-white/3' : 'border-amber-500/30 bg-amber-500/5'}`}>
                    <div className="flex items-start justify-between gap-2">
                      <div className="flex-1 min-w-0">
                        <p className="text-xs font-medium text-white leading-5 truncate" title={r.title || undefined}>{r.title || t("scenarioDetail.queries.untitled")}</p>
                        <div className="flex flex-wrap gap-1.5 mt-1 items-center">
                          {r.hybrid_score != null && (
                            <span className="text-[10px] rounded-full bg-violet-500/20 px-1.5 py-0.5 text-violet-300" title={t("scenarioDetail.queries.relevanceScoreTooltip")}>
                              {r.hybrid_score.toFixed(2)}
                            </span>
                          )}
                          {r.semantic_score != null && (
                            <span className="text-[10px] rounded-full bg-blue-500/10 px-1.5 py-0.5 text-blue-300 border border-blue-500/20" title={t("scenarioDetail.queries.semanticComponentTooltip")}>
                              {t("scenarioDetail.queries.semanticShort")} {r.semantic_score.toFixed(2)}
                            </span>
                          )}
                          {r.lexical_score != null && (
                            <span className="text-[10px] rounded-full bg-amber-500/10 px-1.5 py-0.5 text-amber-300 border border-amber-500/20" title={t("scenarioDetail.queries.lexicalComponentTooltip")}>
                              {t("scenarioDetail.queries.lexicalShort")} {r.lexical_score.toFixed(2)}
                            </span>
                          )}
                          <span className="text-[10px] text-forest-400">{r.source_name}</span>
                          {r.also_in_sources && r.also_in_sources.length > 0 && (
                            <span className="text-[10px] text-forest-500">+{r.also_in_sources.join(", ")}</span>
                          )}
                          {r.year && <span className="text-[10px] text-forest-400">{r.year}</span>}
                          {r.journal && <span className="text-[10px] text-forest-500 truncate max-w-[120px]" title={r.journal}>{r.journal}</span>}
                          {r.in_local_db
                            ? <span className="text-[10px] rounded-full border border-emerald-500/40 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300">{t("scenarioDetail.queries.alreadyIndexed")}</span>
                            : <span className="text-[10px] rounded-full border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-amber-300">{t("scenarioDetail.queries.notIndexed")}</span>}
                        </div>
                      </div>
                      {r.url && (
                        <a href={r.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-[10px] text-brand-400 hover:text-brand-300">
                          <ExternalLink size={10} />
                        </a>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ─── Section: Variables & Databases (NOUVEAU) ──────────────────────────────────

// Lien vers l'article source (le plus récent / le plus cité) d'un élément du spec.
function ArticleSourceLink({ a, label }: { a?: ProvArticle | null; label?: string }) {
  const { t } = useI18n();
  if (!a) return null;
  const resolvedLabel = label ?? t("scenarioDetail.common.source");
  const text = `${(a.title ?? 'article').slice(0, 70)}${a.year ? ` (${a.year})` : ''}`;
  const inner = (
    <span className="inline-flex items-center gap-1 text-[10px] text-brand-300/80 hover:text-brand-300">
      <FileText size={9} /> {resolvedLabel} : {text}
      {typeof a.citation_count === 'number' && a.citation_count > 0 && (
        <span className="text-faint">· {a.citation_count} {t("scenarioDetail.articleSourceLink.citations")}</span>
      )}
    </span>
  );
  return a.url
    ? <a href={a.url} target="_blank" rel="noreferrer" title={a.title} className="block mt-0.5">{inner}</a>
    : <span title={a.title} className="block mt-0.5">{inner}</span>;
}

// Familles sélectionnables (alignées sur model_trainer + _ALGO_FAMILIES côté API).
// prophet/sarimax = prévision de série temporelle (nécessite une colonne date).
const ALGO_FAMILY_OPTIONS = [
  "lightgbm", "xgboost", "gradient_boosting", "random_forest", "extremal_rf",
  "logistic_regression", "linear_regression", "elasticnet", "svm", "mlp", "knn",
  "prophet", "sarimax",
];
const TASK_TYPE_OPTIONS = ["classification", "regression", "count", "survival"];
const DTYPE_OPTIONS = ["float", "int", "bool", "category", "datetime"];

// Éditeur de spec : ajuster l'algorithme (parmi les candidats suggérés par
// l'évidence ou toute famille valide), le type de tâche, et ajouter/supprimer des
// variables - puis ré-entraîner. Le backend reconstruit le data_template et
// incrémente la version.
function SpecEditor({ scenarioId, spec, onApplied }: { scenarioId: string; spec: ModelSpecResponse; onApplied: () => void }) {
  const { t } = useI18n();
  const curFamily = spec.algorithm?.family ?? "gradient_boosting";
  const curTask = spec.outcome?.task_type ?? "classification";
  const [open, setOpen] = useState(false);
  const [family, setFamily] = useState(curFamily);
  const [taskType, setTaskType] = useState(curTask);
  const [removed, setRemoved] = useState<Set<string>>(new Set());
  const [added, setAdded] = useState<{ name: string; dtype: string; importance: string }[]>([]);
  const [addName, setAddName] = useState("");
  const [addDtype, setAddDtype] = useState("float");
  const [busy, setBusy] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);

  // Candidats issus de l'évidence en tête de liste, puis les autres familles.
  const candidates = (spec.algorithm?.candidates ?? []).filter(c => ALGO_FAMILY_OPTIONS.includes(c));
  const familyOptions = Array.from(new Set([...candidates, ...ALGO_FAMILY_OPTIONS]));
  const feats = spec.features ?? [];
  const remainingCount = feats.filter(f => f.machine_name && !removed.has(f.machine_name)).length + added.length;
  const dirty = family !== curFamily || taskType !== curTask || removed.size > 0 || added.length > 0;

  const toggleRemove = (mn?: string) => {
    if (!mn) return;
    setRemoved(prev => { const n = new Set(prev); if (n.has(mn)) n.delete(mn); else n.add(mn); return n; });
  };
  const addFeature = () => {
    const name = addName.trim();
    if (!name) return;
    setAdded(prev => [...prev, { name, dtype: addDtype, importance: "medium" }]);
    setAddName("");
  };

  const apply = async () => {
    setBusy(true); setErr(null); setWarnings([]);
    try {
      const payload: EditSpecPayload = { retrain: true };
      if (family !== curFamily) payload.algorithm_family = family;
      if (taskType !== curTask) payload.task_type = taskType;
      if (removed.size > 0) payload.remove_features = Array.from(removed);
      if (added.length > 0) payload.add_features = added;
      const res = await editModelSpec(scenarioId, payload);
      setWarnings(res.warnings ?? []);
      setRemoved(new Set()); setAdded([]);
      onApplied();
    } catch (e) { setErr(errorText(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
      <button onClick={() => setOpen(o => !o)} className="w-full flex items-center justify-between">
        <span className="text-[10px] font-bold uppercase tracking-wider text-faint flex items-center gap-1.5">
          <Sliders size={12} /> {t("scenarioDetail.specEditor.title")}
        </span>
        {open ? <ChevronUp size={14} className="text-muted" /> : <ChevronDown size={14} className="text-muted" />}
      </button>
      {open && (
        <div className="space-y-3">
          <p className="text-[11px] text-muted">{t("scenarioDetail.specEditor.subtitle")}</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="block">
              <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.algorithm")}</span>
              <select value={family} onChange={e => setFamily(e.target.value)}
                className="mt-1 w-full rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
                {familyOptions.map(f => (
                  <option key={f} value={f}>{f}{candidates.includes(f) ? ` · ${t("scenarioDetail.specEditor.suggested")}` : ""}</option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.taskType")}</span>
              <select value={taskType} onChange={e => setTaskType(e.target.value)}
                className="mt-1 w-full rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
                {TASK_TYPE_OPTIONS.map(tt => <option key={tt} value={tt}>{t(`scenarioDetail.specEditor.task_${tt}`)}</option>)}
              </select>
            </label>
          </div>
          <div>
            <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.variables")} ({remainingCount})</span>
            <div className="mt-1.5 space-y-1">
              {feats.map(f => {
                const gone = f.machine_name ? removed.has(f.machine_name) : false;
                return (
                  <div key={f.machine_name} className={`flex items-center gap-2 text-[11px] rounded-lg px-2 py-1 border ${gone ? "border-rose-500/20 bg-rose-500/5" : "border-white/8 bg-white/2"}`}>
                    <span className={`flex-1 truncate ${gone ? "line-through text-muted" : "text-white/70"}`} title={f.name || f.machine_name}>{f.name || f.machine_name}</span>
                    <span className="text-[9px] text-faint font-mono">{f.dtype}</span>
                    <button onClick={() => toggleRemove(f.machine_name)} className="text-muted hover:text-rose-300"
                      title={gone ? t("scenarioDetail.specEditor.restore") : t("scenarioDetail.specEditor.remove")}
                      aria-label={`${gone ? t("scenarioDetail.specEditor.restore") : t("scenarioDetail.specEditor.remove")} ${f.name || f.machine_name}`}>
                      {gone ? <RotateCcw size={12} /> : <X size={12} />}
                    </button>
                  </div>
                );
              })}
              {added.map((a, i) => (
                <div key={`add-${i}`} className="flex items-center gap-2 text-[11px] rounded-lg px-2 py-1 border border-brand-500/25 bg-brand-500/5">
                  <span className="flex-1 truncate text-brand-200" title={a.name}>{a.name}</span>
                  <span className="text-[9px] text-faint font-mono">{a.dtype}</span>
                  <span className="text-[9px] text-brand-300/60">{t("scenarioDetail.specEditor.new")}</span>
                  <button onClick={() => setAdded(prev => prev.filter((_, j) => j !== i))} className="text-muted hover:text-rose-300"
                    aria-label={`${t("scenarioDetail.specEditor.remove")} ${a.name}`}><X size={12} /></button>
                </div>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <input value={addName} onChange={e => setAddName(e.target.value)} placeholder={t("scenarioDetail.specEditor.newVarName")}
              aria-label={t("scenarioDetail.specEditor.newVarName")}
              onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); addFeature(); } }}
              className="flex-1 min-w-[120px] rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white" />
            <select value={addDtype} onChange={e => setAddDtype(e.target.value)} aria-label={t("a11y.variableType")}
              className="rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
              {DTYPE_OPTIONS.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
            <button onClick={addFeature} disabled={!addName.trim()}
              className="flex items-center gap-1 rounded-lg border border-white/15 text-white/70 px-2.5 py-1.5 text-xs hover:bg-white/5 disabled:opacity-40">
              <Plus size={12} /> {t("scenarioDetail.specEditor.add")}
            </button>
          </div>
          {warnings.map((w, i) => (
            <p key={i} className="text-[11px] text-amber-300 flex items-start gap-1.5"><AlertTriangle size={12} className="mt-px shrink-0" />{w}</p>
          ))}
          {err && <p className="text-[11px] text-rose-300">{err}</p>}
          <button onClick={apply} disabled={busy || !dirty || remainingCount === 0}
            className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 text-onsolid font-semibold py-2 text-xs hover:brightness-90 transition disabled:opacity-40">
            <RotateCcw size={12} className={busy ? "animate-spin" : ""} />
            {busy ? t("scenarioDetail.specEditor.applying") : t("scenarioDetail.specEditor.applyRetrain")}
          </button>
          {remainingCount === 0 && <p className="text-[10px] text-rose-300/70 text-center">{t("scenarioDetail.specEditor.needOne")}</p>}
        </div>
      )}
    </div>
  );
}

// Graphe de prévision (SVG autonome) : historique récent + ajustement sur le
// holdout (réel vs prévu) + prévision future avec intervalle. Rendu quand le
// modèle actif est un forecaster (task_type === "forecast").
function ForecastPanel({ run }: { run: ModelRun }) {
  const { t, lang } = useI18n();
  // The observed line and the seam were white on the chart's white surface in the light
  // theme, and the two dashed lines sky and amber 400, about 2:1 on white (audit A8-07).
  const chart = chartColors(useResolvedTheme());
  const s = (run.summary ?? {}) as any;
  const hist = s.history_tail ?? { dates: [], actual: [] };
  const hold = s.holdout ?? { dates: [], actual: [], predicted: [] };
  const fore = s.forecast ?? { dates: [], predicted: [], lower: [], upper: [] };
  const actual: number[] = (hist.actual ?? []).map(Number);
  const holdPred: number[] = (hold.predicted ?? []).map(Number);
  const foreVals: number[] = (fore.predicted ?? []).map(Number);
  const lower: number[] = (fore.lower ?? []).map(Number);
  const upper: number[] = (fore.upper ?? []).map(Number);
  const Lh = actual.length;
  const Hh = holdPred.length;      // holdout predicted aligns to the last Hh of history
  const Hf = foreVals.length;
  if (Lh < 2 || Hf < 1) return null;

  const totalN = Lh + Hf;
  const W = 640, H = 200, padL = 8, padR = 8, padT = 10, padB = 22;
  const allY = [...actual, ...holdPred, ...foreVals, ...lower, ...upper].filter(v => Number.isFinite(v));
  const yMin = Math.min(...allY), yMax = Math.max(...allY);
  const yPad = (yMax - yMin) * 0.08 || 1;
  const y0 = yMin - yPad, y1 = yMax + yPad;
  const xAt = (i: number) => padL + (i / Math.max(1, totalN - 1)) * (W - padL - padR);
  const yAt = (v: number) => padT + (1 - (v - y0) / Math.max(1e-9, y1 - y0)) * (H - padT - padB);
  const line = (vals: number[], startIdx: number) =>
    vals.map((v, k) => `${k === 0 ? "M" : "L"}${xAt(startIdx + k).toFixed(1)},${yAt(v).toFixed(1)}`).join(" ");

  // CI band polygon over the forecast region (top edge L→R, bottom edge R→L).
  const bandPts = (upper.length === Hf && lower.length === Hf)
    ? [
        ...upper.map((v, k) => `${xAt(Lh + k).toFixed(1)},${yAt(v).toFixed(1)}`),
        ...Array.from({ length: Hf }, (_unused, k) => {
          const j = Hf - 1 - k;
          return `${xAt(Lh + j).toFixed(1)},${yAt(lower[j]).toFixed(1)}`;
        }),
      ].join(" ")
    : "";
  // Bridge the actual line into the forecast (continuity at the seam).
  const foreLineStart = Lh - 1 >= 0 ? [actual[Lh - 1], ...foreVals] : foreVals;
  const foreLineStartIdx = Lh - 1 >= 0 ? Lh - 1 : Lh;

  const fmtDate = (iso?: string) => formatDate(iso, lang, SHORT_DAY);
  const firstDate = fmtDate(hist.dates?.[0]);
  const seamDate = fmtDate(hold.dates?.[0] ?? fore.dates?.[0]);
  const lastDate = fmtDate(fore.dates?.[fore.dates.length - 1]);
  const mape = run.metrics?.mape;

  return (
    <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <span className="text-[10px] text-faint uppercase tracking-wider flex items-center gap-1">
          <TrendingUp size={11} /> {t("scenarioDetail.model.forecastTitle")}
        </span>
        <span className="text-[10px] text-muted">
          {t("scenarioDetail.model.forecastHorizon")}: {s.horizon ?? Hf} · {run.metrics?.rmse != null ? `RMSE ${Number(run.metrics.rmse).toFixed(2)}` : ""}
          {typeof mape === "number" ? ` · MAPE ${mape.toFixed(1)}%` : ""}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="mt-2 w-full" style={{ height: "auto" }} preserveAspectRatio="none">
        {bandPts && <polygon points={bandPts} fill={chart.forecast} fillOpacity={0.12} stroke="none" />}
        {/* seam between observed and forecast */}
        <line x1={xAt(Lh - 1)} y1={padT} x2={xAt(Lh - 1)} y2={H - padB} stroke={chart.ink} strokeOpacity={0.12} strokeDasharray="3 3" />
        {/* actual (observed history incl. holdout) */}
        <path d={line(actual, 0)} fill="none" stroke={chart.ink} strokeOpacity={0.75} strokeWidth={1.6} />
        {/* holdout predicted (model fit on held-out window) */}
        {Hh > 0 && <path d={line(holdPred, Lh - Hh)} fill="none" stroke={chart.holdout} strokeWidth={1.4} strokeDasharray="4 2" />}
        {/* forward forecast */}
        <path d={line(foreLineStart, foreLineStartIdx)} fill="none" stroke={chart.forecast} strokeWidth={1.6} strokeDasharray="4 2" />
      </svg>
      <div className="flex items-center justify-between text-[9px] text-faint font-mono">
        <span>{firstDate}</span><span>{seamDate}</span><span>{lastDate}</span>
      </div>
      <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-[9px]">
        <span className="flex items-center gap-1"><span className="inline-block w-3 h-[2px] bg-white/70" />{t("scenarioDetail.model.forecastObserved")}</span>
        <span className="flex items-center gap-1"><span className="inline-block w-3 h-[2px] bg-amber-400" />{t("scenarioDetail.model.forecastHoldout")}</span>
        <span className="flex items-center gap-1"><span className="inline-block w-3 h-[2px] bg-sky-400" />{t("scenarioDetail.model.forecastFuture")}</span>
      </div>
    </div>
  );
}

// ── SEIR projection (modèle compartimental paramétré par la littérature) ─────
// `r_eff` est renvoyé par le backend et typé depuis toujours, mais ne figurait dans
// aucune liste sélectionnable : la série la plus parlante (R passant sous 1) était
// transportée puis jetée. C'est un RATIO, pas un effectif - d'où son unité propre.
const _SEIR_SERIES = ["incidence", "prevalence", "cumulative", "deaths", "r_eff"] as const;
// Séries optionnelles n'apparaissant que si le modèle a le compartiment (V / Q).
const _SEIR_SERIES_OPT = ["vaccinated", "quarantined"] as const;
type SeirSeriesKey = typeof _SEIR_SERIES[number] | typeof _SEIR_SERIES_OPT[number];
const _SEIR_COLOR: Record<SeirSeriesKey, string> = {
  incidence: "#38bdf8", prevalence: "#a78bfa", cumulative: "#34d399", deaths: "#f87171",
  vaccinated: "#2dd4bf", quarantined: "#fbbf24", r_eff: "#f0abfc",
};
// The parameter table's names, symbols and units are in the locale files
// (`scenarioDetail.seir.params`, `.symbols`): they were English constants here, and the French
// interface showed "Infectious (d)" and "Vaccination rate" (audit A9-18).
/** The name of a SEIR parameter in the interface language, or its key for an unknown one. */
function seirParamLabel(t: (k: string) => string, key: string): string {
  return tOr(t, `scenarioDetail.seir.params.${key}`, key);
}
/** Its symbol in the equations ("σ = 1/incub."), or "" when it has none. */
function seirSymbol(t: (k: string) => string, key: string): string {
  return tOr(t, `scenarioDetail.seir.symbols.${key}`, "");
}
/** A unit the API writes in English ("days", "ratio"), in the interface language. */
function unitLabel(t: (k: string) => string, unit: string): string {
  return tOr(t, `scenarioDetail.epiParams.units.${unit}`, unit);
}

// ─── Onglet SEIR : modèle · formule · paramètres éditables (liés aux articles) ─
const _SEIR_PARAM_ORDER = ["r0", "incubation_period_days", "infectious_period_days", "cfr", "immunity_duration_days", "serial_interval_days"];
// Paramètres d'INTERVENTION (politique, pas extraits de la littérature) : affichés dans
// leur propre bloc « avancé » pour activer les compartiments V (vaccination) / Q (quarantaine).
const _SEIR_INTERVENTION_KEYS = ["vaccination_rate", "vaccine_efficacy", "quarantine_rate"];
// Paramètres proposés à la SAISIE quand le corpus n'en a fourni aucun. R₀ est requis :
// sans lui, le moteur retomberait sur une valeur par défaut et la courbe n'apprendrait
// rien à personne. Les placeholders donnent un ordre de grandeur, pas une valeur imposée.
// Médiane d'une bande de résumé SEIR, ou null si la bande manque / n'est pas un nombre.
// Sans cette garde, un `summary` partiel emportait tout l'onglet dans l'ErrorBoundary.
function _med(band?: { median?: number } | null): number | null {
  return typeof band?.median === "number" && Number.isFinite(band.median) ? band.median : null;
}
const _SEIR_MANUAL_KEYS = ["r0", "incubation_period_days", "infectious_period_days", "cfr"];
/** An order of magnitude for each manual field, shown as "e.g. 1.3" / "ex. 1.3". */
const _SEIR_MANUAL_EXAMPLE: Record<string, string> = {
  r0: "1.3", incubation_period_days: "2", infectious_period_days: "5", cfr: "0.01",
};
// Équations du membre de droite selon les compartiments actifs du modèle sélectionné.
function _seirEquations(model: string): { compartments: string; eqs: string[] } {
  const hasV = model.includes("V");   // vaccination : S→V
  const hasE = model.includes("E");
  const hasQ = model.includes("Q");   // quarantaine/isolement : I→Q (Q ne transmet plus)
  const hasD = model.includes("D");
  const waning = model.endsWith("S");   // R→S (immunité décroissante) : SEIRS / SEIRDS / SIRS
  const compartments = ["S", hasV ? "V" : "", hasE ? "E" : "", "I", hasQ ? "Q" : "", "R", hasD ? "D" : ""].filter(Boolean).join(" · ");
  const inflow = hasQ ? "(I+Q)" : "I";  // le flux sortant infectieux (I et Q) alimente R/D
  const eqs: string[] = [`dS/dt = −β·S·I/N${hasV ? " − ν·S" : ""}${waning ? " + ω·R" : ""}`];
  if (hasV) eqs.push("dV/dt = ν·S");
  if (hasE) { eqs.push("dE/dt = β·S·I/N − σ·E", `dI/dt = σ·E − γ·I${hasQ ? " − κ·I" : ""}`); }
  else { eqs.push(`dI/dt = β·S·I/N − γ·I${hasQ ? " − κ·I" : ""}`); }
  if (hasQ) eqs.push("dQ/dt = κ·I − γ·Q");
  eqs.push(`dR/dt = γ·${hasD ? "(1−f)·" : ""}${inflow}${waning ? " − ω·R" : ""}`);
  if (hasD) eqs.push(`dD/dt = γ·f·${inflow}`);
  return { compartments, eqs };
}

// Format a magnitude compactly for a chart axis (1.2M, 340k, 4.5, 0).
function _fmtCompact(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e9) return `${(v / 1e9).toFixed(a >= 1e10 ? 0 : 1)}B`;
  if (a >= 1e6) return `${(v / 1e6).toFixed(a >= 1e7 ? 0 : 1)}M`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(a >= 1e4 ? 0 : 1)}k`;
  if (a >= 10) return v.toFixed(0);
  if (a >= 1) return v.toFixed(1);
  return v === 0 ? "0" : v.toFixed(2);
}

function SeirBandChart({ band, dates, color, lang, yUnit, observed, observedColor, label }: {
  band: SeirBand; dates: (string | number)[]; color: string; lang: string; yUnit?: string;
  observed?: { day: number; value: number }[]; observedColor?: string; label?: string;
}) {
  const { t } = useI18n();
  const median = (band?.median ?? []).map(Number);
  const lower = (band?.lower ?? []).map(Number);
  const upper = (band?.upper ?? []).map(Number);
  const N = median.length;
  if (N < 2) return null;
  const W = 680, H = 240, padL = 50, padR = 14, padT = 14, padB = 30;
  const obs = (observed ?? []).filter(p => Number.isFinite(p.value) && p.day >= 0 && p.day <= N - 1);
  const allY = [...median, ...lower, ...upper, ...obs.map(p => p.value)].filter(v => Number.isFinite(v));
  const dataMax = Math.max(...allY), dataMin = Math.min(...allY);
  const y0 = Math.min(0, dataMin);                                     // baseline at 0 (épidémio)
  const y1 = dataMax > y0 ? dataMax + (dataMax - y0) * 0.08 : y0 + 1;
  const xAt = (i: number) => padL + (i / Math.max(1, N - 1)) * (W - padL - padR);
  const yAt = (v: number) => padT + (1 - (v - y0) / Math.max(1e-9, y1 - y0)) * (H - padT - padB);
  // Les points NON FINIS sont sautés et coupent le tracé, au lieu d'être écrits tels
  // quels : une seule coordonnée "NaN" dans l'attribut `d` invalide TOUT le chemin, et
  // la courbe disparaît sans un mot.
  const linePath = (vals: number[]) => {
    let out = "", pen = false;
    vals.forEach((v, k) => {
      if (!Number.isFinite(v)) { pen = false; return; }
      out += `${pen ? "L" : "M"}${xAt(k).toFixed(1)},${yAt(v).toFixed(1)} `;
      pen = true;
    });
    return out.trim();
  };
  // Une bande dont les bornes n'ont pas la même longueur était SUPPRIMÉE en entier. On
  // trace la partie commune : une bande un peu plus courte reste bien plus informative
  // qu'une bande absente et inexpliquée.
  const bandN = Math.min(upper.length, lower.length, N);
  const bandPts = bandN > 1
    ? [...Array.from({ length: bandN }, (_u, k) => k)
         .filter(k => Number.isFinite(upper[k]) && Number.isFinite(lower[k]))
         .map(k => `${xAt(k).toFixed(1)},${yAt(upper[k]).toFixed(1)}`),
       ...Array.from({ length: bandN }, (_u, k) => bandN - 1 - k)
         .filter(j => Number.isFinite(upper[j]) && Number.isFinite(lower[j]))
         .map(j => `${xAt(j).toFixed(1)},${yAt(lower[j]).toFixed(1)}`)].join(" ")
    : "";
  const fmtX = (d: string | number | undefined) => {
    if (d == null) return "";
    if (typeof d === "number") return t("scenarioDetail.seir.dayN").replace("{n}", String(d));   // jour depuis le début
    return formatDate(d, lang, SHORT_DAY, String(d));
  };
  // Une série entièrement plate (souvent nulle : compartiment inactif) donnait des
  // graduations « 0.25 personne ». Sur une plage inférieure à quelques unités on
  // n'affiche que des entiers, et sans variation du tout on se limite à 0.
  const flat = !(dataMax > dataMin);
  const yTicks = flat
    ? [y0]
    : ((y1 - y0) < 4
        ? Array.from({ length: Math.max(2, Math.ceil(y1 - y0) + 1) }, (_v, i) => Math.round(y0) + i)
             .filter(v => v <= y1)
        : [0, 0.25, 0.5, 0.75, 1].map(f => y0 + f * (y1 - y0)));
  const nX = Math.min(6, N);
  const xTicks = Array.from({ length: nX }, (_v, i) => Math.round((i * (N - 1)) / (nX - 1)));
  const peakI = median.reduce((bi, v, i) => (v > median[bi] ? i : bi), 0);   // pic de la médiane
  const xAxisLabel = typeof dates[0] === "number"
    ? t("scenarioDetail.seir.axisDaysFromStart")
    : t("scenarioDetail.seir.axisDate");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="mt-2 w-full text-white/70" style={{ height: "auto" }} role="img"
      aria-label={t("scenarioDetail.seir.chartAria").replace("{series}", label ?? "")}>
      {/* y gridlines + value labels */}
      {yTicks.map((v, i) => (
        <g key={`y${i}`}>
          <line x1={padL} x2={W - padR} y1={yAt(v)} y2={yAt(v)} stroke="currentColor" strokeOpacity={0.1} strokeWidth={0.5} />
          <text x={padL - 6} y={yAt(v) + 3} textAnchor="end" fontSize={9} fill="currentColor" fillOpacity={0.6} fontFamily="monospace">{_fmtCompact(v)}</text>
        </g>
      ))}
      {yUnit && <text x={12} y={padT + (H - padT - padB) / 2} textAnchor="middle" fontSize={8.5} fill="currentColor" fillOpacity={0.45}
        transform={`rotate(-90 12 ${padT + (H - padT - padB) / 2})`}>{yUnit}</text>}
      {/* x axis line + ticks + labels */}
      <line x1={padL} x2={W - padR} y1={H - padB} y2={H - padB} stroke="currentColor" strokeOpacity={0.3} strokeWidth={0.6} />
      {xTicks.map((i, k) => (
        <g key={`x${k}`}>
          <line x1={xAt(i)} x2={xAt(i)} y1={H - padB} y2={H - padB + 4} stroke="currentColor" strokeOpacity={0.4} strokeWidth={0.6} />
          <text x={xAt(i)} y={H - padB + 16} textAnchor="middle" fontSize={9} fill="currentColor" fillOpacity={0.65} fontFamily="monospace">{fmtX(dates[i])}</text>
        </g>
      ))}
      <text x={padL + (W - padL - padR) / 2} y={H - 2} textAnchor="middle" fontSize={8.5} fill="currentColor" fillOpacity={0.4}>{xAxisLabel}</text>
      {/* uncertainty band + median line */}
      {bandPts && <polygon points={bandPts} fill={color} fillOpacity={0.16} stroke="none" />}
      <path d={linePath(median)} fill="none" stroke={color} strokeWidth={1.8} />
      {/* observed data overlay (real series, re-expressed in model units at the aligned day) */}
      {obs.map((p, k) => (
        <circle key={`obs${k}`} cx={xAt(p.day)} cy={yAt(p.value)} r={2.3}
          fill={observedColor ?? "#f472b6"} fillOpacity={0.92} stroke="currentColor"
          strokeWidth={0.3} strokeOpacity={0.25} />
      ))}
      {/* peak marker (median), labelled with its day/date */}
      {/* Pas de marqueur de « pic » sur une courbe plate : il désignerait le jour 0 au
          hasard et laisserait croire à un événement là où il ne se passe rien. */}
      {!flat && Number.isFinite(median[peakI]) && (
        <>
          <circle cx={xAt(peakI)} cy={yAt(median[peakI])} r={2.6} fill={color} />
          <text x={Math.min(Math.max(xAt(peakI), padL + 16), W - padR - 16)} y={yAt(median[peakI]) - 6}
            textAnchor="middle" fontSize={8.5} fill={color} fontFamily="monospace">{fmtX(dates[peakI])}</text>
        </>
      )}
    </svg>
  );
}

/** The key of the model spec in the page's cache: it is read in the interface's language. */
const specKey = (scenarioId: string) => `spec:${scenarioId}:${currentLang()}`;

/** The public-data connectors do not depend on the scenario: kept for ten minutes. */
const CONNECTORS_FRESH_MS = 10 * 60_000;
const NO_CONNECTORS: DataConnector[] = [];

/** The list of public-data connectors, read once for the page and shared by the SEIR tab and
 *  the auto-fetch panel, which read it on their own at every visit (audit A8-13). An empty
 *  list until read, and when it cannot be read. */
function useDataConnectors(): DataConnector[] {
  const { data } = useScenarioResource(`${GLOBAL_KEY}connectors`, listDataConnectors,
    { maxAgeMs: CONNECTORS_FRESH_MS });
  return data ?? NO_CONNECTORS;
}

function SeirModelView({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const [proj, setProj] = useState<SeirProjection | null>(null);
  const [provIndex, setProvIndex] = useState<Record<string, ProvArticle>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [series, setSeries] = useState<SeirSeriesKey>("incidence");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [popEdit, setPopEdit] = useState("");
  const [i0Edit, setI0Edit] = useState("");
  // Série observée (réelle) : upload/connecteur → superposition + calibration.
  const connectors = useDataConnectors();
  const resources = useResourceCache();
  const [obsText, setObsText] = useState("");
  const [obsConnector, setObsConnector] = useState("");
  const [obsVariable, setObsVariable] = useState("");
  const [obsRegion, setObsRegion] = useState("");
  const [obsColumn, setObsColumn] = useState<SeirSeriesKey>("incidence");
  const [obsBusy, setObsBusy] = useState(false);
  const [obsError, setObsError] = useState("");
  const [calib, setCalib] = useState<SeirCalibration | null>(null);

  // Une requête EN ÉCHEC ne doit pas se déguiser en « pas de modèle SEIR » : l'erreur
  // est conservée à part, sinon un 500 ou une coupure réseau est indiscernable d'un
  // scénario légitimement non transmissible et l'utilisateur cesse de chercher.
  const [loadError, setLoadError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [exportingSeir, setExportingSeir] = useState(false);
  // A failed export is the export's: it was written into `loadError`, and a projection on
  // screen turned into "the SEIR model could not be loaded".
  const [exportError, setExportError] = useState("");
  const doExportSeirXlsx = async () => {
    setExportingSeir(true);
    setExportError("");
    try {
      const { blob } = await exportModelXlsx(scenarioId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = `model_${scenarioId}.xlsx`; a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(url); }, 0);
    } catch (e) {
      setExportError(errorText(e));
    } finally {
      setExportingSeir(false);
    }
  };

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setLoadError("");
    Promise.all([
      fetchSeirProjection(scenarioId).catch((e: unknown) => {
        if (alive) setLoadError(errorText(e));
        return null;
      }),
      // The spec its sibling tabs read too, once for the page (lib/scenarioResource.ts).
      resources.read(specKey(scenarioId), () => getScenarioModelSpec(scenarioId)).catch(() => null),
    ]).then(([p, s]) => {
      if (!alive) return;
      setProj(p);
      setProvIndex((s?.provenance_index as Record<string, ProvArticle>) ?? {});
    }).finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, reloadKey, resources]);

  // Relance une projection avec les paramètres SAISIS. Défini AVANT le retour anticipé
  // ci-dessous pour que l'écran « pas applicable » puisse s'en servir : le backend accepte
  // parfaitement des overrides sur un scénario sans paramètres extraits, mais l'UI qui les
  // envoie n'était rendue qu'APRÈS une projection déjà applicable - impasse.
  const runWithOverrides = (onDone?: (ok: boolean) => void) => {
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(edits).forEach(([k, v]) => {
      const n = parseFloat(v);
      if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n };
    });
    const body: { overrides: Record<string, SeirOverride>; population?: number; initial_infected?: number } = { overrides };
    const pop = parseFloat(popEdit); if (popEdit.trim() !== "" && isFinite(pop)) body.population = pop;
    const i0 = parseFloat(i0Edit); if (i0Edit.trim() !== "" && isFinite(i0)) body.initial_infected = i0;
    setBusy(true);
    setLoadError("");
    postSeirProjection(scenarioId, body)
      .then(p => { if (p?.applicable) { setProj(p); onDone?.(true); } else { setLoadError(seirReasonText(p, t)); onDone?.(false); } })
      .catch((e: unknown) => { setLoadError(errorText(e)); onDone?.(false); })
      .finally(() => setBusy(false));
  };

  if (loading && !proj) return <LoadingSpinner text={t("scenarioDetail.seirTab.loading")} />;
  if (!proj || !proj.applicable) {
    const failed = !!loadError && !proj;
    return (
      <div className="space-y-3">
        <div className="rounded-2xl border border-white/8 bg-white/2 px-5 py-8 text-center space-y-2">
          {failed
            ? <AlertTriangle size={22} className="mx-auto text-rose-300/70" />
            : <TrendingUp size={22} aria-hidden="true" className="mx-auto text-white/25" />}
          <p className="text-sm font-medium text-white/70">
            {failed ? t("scenarioDetail.seirTab.loadFailed") : t("scenarioDetail.seirTab.notApplicableTitle")}</p>
          <p className="text-[12px] text-muted max-w-md mx-auto leading-relaxed">
            {failed ? loadError : seirReasonText(proj, t)}</p>
          {failed && (
            <button onClick={() => setReloadKey(k => k + 1)}
              className="mt-1 rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-[11px] text-white/80 hover:bg-white/10">
              {t("scenarioDetail.seirTab.retry")}
            </button>
          )}
        </div>

        {/* Saisie manuelle : disponible même sans paramètres extraits. */}
        {!failed && (
          <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
            <div>
              <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.manualTitle")}</p>
              <p className="text-[11px] text-muted leading-relaxed mt-1">{t("scenarioDetail.seirTab.manualHint")}</p>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px]">
              {_SEIR_MANUAL_KEYS.map(k => (
                <label key={k} className="space-y-1 block">
                  <span className="text-muted">{seirParamLabel(t, k)}</span>
                  <input type="number" step="any" value={edits[k] ?? ""}
                    placeholder={_SEIR_MANUAL_EXAMPLE[k] ? t("scenarioDetail.seir.example").replace("{v}", _SEIR_MANUAL_EXAMPLE[k]) : ""}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" />
                </label>
              ))}
              <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seir.population")}</span>
                <input type="number" step="any" value={popEdit} onChange={e => setPopEdit(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
              <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seirTab.initialInfected")}</span>
                <input type="number" step="any" value={i0Edit} onChange={e => setI0Edit(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
            </div>
            {loadError && <p className="text-[11px] text-rose-300/80">{loadError}</p>}
            <div className="flex items-center gap-2">
              <button onClick={() => runWithOverrides()} disabled={busy || !(edits.r0 ?? "").trim()}
                className="rounded-lg border border-brand-400/30 bg-brand-400/10 px-3 py-1.5 text-[11px] text-brand-100 disabled:opacity-40 hover:bg-brand-400/20">
                {busy ? t("scenarioDetail.seirTab.recomputing") : t("scenarioDetail.seirTab.runManual")}
              </button>
              <span className="text-[10px] text-faint">{t("scenarioDetail.seirTab.manualRequired")}</span>
            </div>
          </div>
        )}
      </div>
    );
  }

  const model = proj.model ?? "SEIR";
  const { compartments, eqs } = _seirEquations(model);
  const params = proj.effective_parameters ?? proj.parameters ?? {};
  const fmtPop = (n?: number) => (typeof n === "number"
    ? (n >= 1e9 ? `${(n / 1e9).toFixed(1)}B` : n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(0)}k` : `${Math.round(n)}`) : "-");
  const hasEdits = Object.values(edits).some(v => v.trim() !== "") || popEdit.trim() !== "" || i0Edit.trim() !== "";
  const hasOverrides = !!proj.overrides_applied && Object.keys(proj.overrides_applied).length > 0;

  const recompute = () => runWithOverrides();
  const reset = () => {
    setEdits({}); setPopEdit(""); setI0Edit(""); setBusy(true); setLoadError("");
    fetchSeirProjection(scenarioId)
      .then(p => setProj(p))
      .catch((e: unknown) => setLoadError(errorText(e)))
      .finally(() => setBusy(false));
  };

  // ── Série observée (réelle) : upload/connecteur → superposition + calibration ──
  const parseObsText = (txt: string): { date?: string; day?: number; value: number }[] => {
    const pts: { date?: string; day?: number; value: number }[] = [];
    txt.split(/\r?\n/).forEach(line => {
      const cells = line.split(/[,;\t]/).map(s => s.trim());
      if (cells.length < 2) return;
      const v = parseFloat(cells[1]); if (!isFinite(v)) return;
      if (/^\d{4}-\d{2}-\d{2}$/.test(cells[0])) pts.push({ date: cells[0], value: v });
      else { const d = parseFloat(cells[0]); if (isFinite(d)) pts.push({ day: d, value: v }); }
    });
    return pts;
  };
  const refetchProj = () => fetchSeirProjection(scenarioId).then(p => { if (p?.applicable) setProj(p); });
  const attachObserved = () => {
    setObsBusy(true); setObsError("");
    const body: Parameters<typeof postSeirObserved>[1] = { column: obsColumn };
    if (obsConnector && obsVariable) {
      body.connector_id = obsConnector; body.connector_variable = obsVariable;
      if (obsRegion.trim()) body.region = obsRegion.trim();
    } else {
      body.points = parseObsText(obsText);
    }
    postSeirObserved(scenarioId, body)
      .then(refetchProj)
      .then(() => { setObsText(""); setCalib(null); })
      .catch(e => setObsError(errorText(e)))
      .finally(() => setObsBusy(false));
  };
  const clearObserved = () => {
    setObsBusy(true); setObsError("");
    deleteSeirObserved(scenarioId).then(refetchProj).then(() => setCalib(null))
      .catch(e => setObsError(errorText(e))).finally(() => setObsBusy(false));
  };
  const runCalibrate = () => {
    setObsBusy(true); setObsError("");
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(edits).forEach(([k, v]) => { const n = parseFloat(v); if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n }; });
    calibrateSeir(scenarioId, { column: proj.observed?.column, overrides })
      .then(setCalib).catch(e => setObsError(errorText(e))).finally(() => setObsBusy(false));
  };
  const applyFitted = () => {
    if (calib?.fitted_r0 == null) return;
    const next = { ...edits, r0: String(calib.fitted_r0) };
    setEdits(next);
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(next).forEach(([k, v]) => { const n = parseFloat(v); if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n }; });
    const body: { overrides: Record<string, SeirOverride>; population?: number; initial_infected?: number } = { overrides };
    const pop = parseFloat(popEdit); if (popEdit.trim() !== "" && isFinite(pop)) body.population = pop;
    const i0 = parseFloat(i0Edit); if (i0Edit.trim() !== "" && isFinite(i0)) body.initial_infected = i0;
    setBusy(true);
    setLoadError("");
    postSeirProjection(scenarioId, body)
      .then(p => { if (p?.applicable) setProj(p); else setLoadError(seirReasonText(p, t)); })
      .catch((e: unknown) => setLoadError(errorText(e)))
      .finally(() => setBusy(false));
  };

  const sm = proj.summary;
  const seriesLabel: Record<SeirSeriesKey, string> = {
    incidence: t("scenarioDetail.seir.seriesIncidence"), prevalence: t("scenarioDetail.seir.seriesPrevalence"),
    cumulative: t("scenarioDetail.seir.seriesCumulative"), deaths: t("scenarioDetail.seir.seriesDeaths"),
    vaccinated: t("scenarioDetail.seir.seriesVaccinated"), quarantined: t("scenarioDetail.seir.seriesQuarantined"),
    r_eff: t("scenarioDetail.seir.seriesReff"),
  };
  const perDay = t("scenarioDetail.seir.unitPeoplePerDay");
  const people = t("scenarioDetail.seir.unitPeople");
  const seriesUnit: Record<SeirSeriesKey, string> = {
    incidence: perDay, prevalence: people, cumulative: people, deaths: people,
    vaccinated: people, quarantined: people,
    r_eff: t("scenarioDetail.seir.unitReff"),
  };
  // Séries de base + celles des compartiments V/Q seulement si le modèle les possède.
  // Le backend renvoie TOUJOURS les séries vaccinated/quarantined ; les proposer sur un
  // modèle qui n'a ni compartiment V ni compartiment Q offrait un onglet traçant une
  // ligne plate à zéro. On les conditionne au nom du modèle (S[V][E]I[Q]R[D][S] : les
  // lettres V et Q y sont non ambiguës).
  const _modelName = proj.model ?? "";
  const _hasCompartment: Record<string, boolean> = {
    vaccinated: _modelName.includes("V"), quarantined: _modelName.includes("Q"),
  };
  const availableSeries: SeirSeriesKey[] = [..._SEIR_SERIES,
    ..._SEIR_SERIES_OPT.filter(k => proj.series?.[k] && (_hasCompartment[k] ?? true))];
  const activeSeries: SeirSeriesKey = availableSeries.includes(series) ? series : "incidence";
  const band = proj.series?.[activeSeries];
  const orderedKeys = [..._SEIR_PARAM_ORDER.filter(k => k in params),
    ...Object.keys(params).filter(k => !_SEIR_PARAM_ORDER.includes(k) && !_SEIR_INTERVENTION_KEYS.includes(k))];

  // Une projection dont le R₀ est SAISI ou SUPPOSÉ doit le dire : sans cette mention,
  // l'UI promet « paramétré par la littérature extraite » au-dessus d'un chiffre inventé.
  const r0Source = proj.r0_source ?? "literature";
  // La période infectieuse compte autant que le R₀ : elle fixe gamma, donc le jour du
  // pic, sa hauteur et la durée. Elle était posée à 7 jours en silence.
  const assumed = proj.assumed_parameters ?? [];
  // Le bandeau s'ouvre sur ce qu'il a à dire, pas sur une source autre que « literature » :
  // le R₀ de la démonstration (« demo ») n'est ni saisi ni supposé, le bandeau de la
  // démonstration le dit déjà, et celui-ci n'affichait qu'une boîte vide.
  const r0Note = r0Source === "assumed"
    ? t("scenarioDetail.seirTab.r0Assumed")
    : r0Source === "user" || proj.forced === true
      ? t("scenarioDetail.seirTab.r0UserSupplied")
      : "";
  const notSourced = r0Note !== "" || assumed.length > 0;

  return (
    <div className="space-y-4">
      {proj.is_demo === true && (
        <div className="rounded-xl border border-gold-400/25 bg-gold-400/5 px-3 py-2 flex items-start gap-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-gold-300" />
          <p className="text-[11px] text-gold-100/80 leading-relaxed">{t("scenarioDetail.seirTab.demoParameters")}</p>
        </div>
      )}
      {notSourced && (
        <div className="rounded-xl border border-gold-400/25 bg-gold-400/5 px-3 py-2 flex items-start gap-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-gold-300" />
          <p className="text-[11px] text-gold-100/80 leading-relaxed">
            {r0Note}
            {assumed.length > 0 && (
              <>
                {r0Note !== "" ? " " : ""}
                {t("scenarioDetail.seirTab.parametersAssumed")
                  .replace("{params}", assumed
                    .map(k => seirParamLabel(t, k)).join(", "))
                  .replace("{value}", proj.infectious_period_days != null
                    ? String(proj.infectious_period_days) : "?")}
              </>
            )}
          </p>
        </div>
      )}
      <div className="rounded-2xl border border-white/8 bg-white/3 p-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-lg bg-brand-500/15 border border-brand-500/30 text-brand-300 px-2.5 py-1 text-sm font-bold font-mono">{model}</span>
            {proj.disease && <span className="text-sm text-white/70">{proj.disease}</span>}
          </div>
          <p className="text-[11px] text-muted mt-1">{t("scenarioDetail.seirTab.compartments")}: <span className="font-mono text-white/60">{compartments}</span></p>
        </div>
        <div className="text-right text-[11px] text-white/50">
          {/* L'export Excel - qui contient désormais la feuille « SEIR parameters » -
              n'était atteignable que depuis le tableau de bord du modèle, c'est-à-dire
              pas depuis l'écran où l'on regarde le SEIR. */}
          <button type="button" onClick={doExportSeirXlsx} disabled={exportingSeir}
            className="mb-1 inline-flex items-center gap-1.5 rounded-full border border-emerald-500/25 text-emerald-300/80 px-2.5 py-1 text-[10px] font-semibold hover:bg-emerald-500/10 hover:text-emerald-200 transition disabled:opacity-50">
            {exportingSeir ? <Loader2 size={11} className="animate-spin" /> : <Table2 size={11} />}
            {t("scenarioDetail.model.dashboard.exportExcel")}
          </button>
          <ActionError error={exportError} className="mb-1 block" />
          <p>{t("scenarioDetail.seir.population")}: <span className="font-mono text-white/80">{fmtPop(proj.population)}</span>{proj.geography ? ` · ${proj.geography}` : ""}</p>
          <p className="text-faint">{proj.n_samples} {t("scenarioDetail.seir.draws")}</p>
        </div>
      </div>

      <div className="rounded-2xl border border-white/8 bg-white/2 p-4">
        <p className="text-[10px] uppercase tracking-wider text-muted mb-2">{t("scenarioDetail.seirTab.equations")}</p>
        <div className="font-mono text-[13px] text-white/80 space-y-1 overflow-x-auto">
          {eqs.map((e, i) => <div key={i}>{e}</div>)}
        </div>
        <p className="text-[10px] text-faint mt-2 leading-relaxed">
          β = {t("scenarioDetail.seirTab.beta")}, σ = 1/{t("scenarioDetail.seirTab.incubation")}, γ = 1/{t("scenarioDetail.seirTab.infectious")}
          {model.includes("D") ? `, f = ${t("scenarioDetail.seirTab.cfr")}` : ""}{model.endsWith("S") ? `, ω = 1/${t("scenarioDetail.seirTab.immunity")}` : ""}
          {model.includes("V") ? `, ν = ${t("scenarioDetail.seirTab.vaccination")}` : ""}{model.includes("Q") ? `, κ = ${t("scenarioDetail.seirTab.quarantine")}` : ""}
        </p>
      </div>

      <div className="rounded-2xl border border-white/5 bg-white/2 p-3">
        <div className="flex flex-wrap gap-1.5">
          {availableSeries.map(k => (
            <button key={k} type="button" onClick={() => setSeries(k)} aria-pressed={activeSeries === k}
              className={`rounded-full px-2 py-0.5 text-[10px] border transition ${activeSeries === k ? "border-white/30 bg-white/10 text-white" : "border-white/10 text-white/50 hover:bg-white/5"}`}>{seriesLabel[k]}</button>
          ))}
        </div>
        {band && <SeirBandChart band={band} dates={proj.dates ?? []} color={_SEIR_COLOR[activeSeries]} lang={lang} yUnit={seriesUnit[activeSeries]}
          label={seriesLabel[activeSeries]}
          observed={proj.observed && proj.observed.column === activeSeries ? proj.observed.points : undefined} observedColor="#f472b6" />}
        {proj.observed && (
          <p className="text-[9px] text-faint mt-1">
            <span className="inline-block w-2 h-2 rounded-full bg-pink-400 mr-1 align-middle" />
            {t("scenarioDetail.seirTab.observedLegend")}{proj.observed.column !== activeSeries ? ` (${seriesLabel[proj.observed.column as SeirSeriesKey] ?? proj.observed.column})` : ""}
            {proj.observed.fit_r2 != null ? ` · R²=${proj.observed.fit_r2}` : ""}
          </p>
        )}
        {sm && (
          <div className="mt-2 grid grid-cols-2 sm:grid-cols-4 gap-2 text-[10px]">
            {/* Chaque bande est optional-chaînée : ces quatre-là étaient lues sans
                garde alors que les deux suivantes en avaient une. Un résumé partiel
                (payload plus ancien, champ retiré côté serveur) faisait donc tomber
                TOUT l'onglet SEIR dans l'ErrorBoundary - un panneau d'erreur à la
                place du modèle, pour une statistique manquante. On affiche « - ». */}
            <div><div className="text-muted">{t("scenarioDetail.seir.peakPrevalence")}</div><div className="font-mono text-white/80">{_med(sm.peak_prevalence) != null ? fmtPop(_med(sm.peak_prevalence)!) : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.peakDay")}</div><div className="font-mono text-white/80">{_med(sm.peak_prevalence_day) != null ? t("scenarioDetail.seir.dayN").replace("{n}", String(_med(sm.peak_prevalence_day))) : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.attackRate")}</div><div className="font-mono text-white/80">{_med(sm.attack_rate) != null ? `${(_med(sm.attack_rate)! * 100).toFixed(1)}%` : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.deaths")}</div><div className="font-mono text-white/80">{_med(sm.total_deaths) ?? "-"}</div></div>
            {(_med(sm.total_vaccinated) ?? 0) > 0 && (
              <div><div className="text-muted">{t("scenarioDetail.seir.totalVaccinated")}</div><div className="font-mono text-teal-300">{fmtPop(_med(sm.total_vaccinated)!)}</div></div>)}
            {(_med(sm.peak_quarantine) ?? 0) > 0 && (
              <div><div className="text-muted">{t("scenarioDetail.seir.peakQuarantine")}</div><div className="font-mono text-amber-300">{fmtPop(_med(sm.peak_quarantine)!)}</div></div>)}
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.parameters")}</p>
          <p className="text-[9px] text-faint">{t("scenarioDetail.seirTab.editHint")}</p>
        </div>
        <div className="space-y-2">
          {orderedKeys.map(k => {
            const p = params[k] as SeirParamValue;
            const arts = (p.provenance ?? []).map(id => provIndex[String(id)]).filter(Boolean) as ProvArticle[];
            return (
              <div key={k} className="grid grid-cols-12 items-center gap-2 text-[11px] border-b border-white/5 pb-2">
                <div className="col-span-4 sm:col-span-3">
                  <div className="text-white/80 font-medium">{seirParamLabel(t, k)}</div>
                  <div className="text-[9px] text-faint font-mono">{seirSymbol(t, k)}</div>
                </div>
                <div className="col-span-4 sm:col-span-3">
                  <input type="number" step="any" value={edits[k] ?? ""} placeholder={String(p.value)}
                    aria-label={seirParamLabel(t, k)}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono focus:border-brand-400/50 outline-none" />
                  {p.overridden && <span className="text-[8px] text-gold-300">{t("scenarioDetail.seirTab.overridden")}</span>}
                </div>
                <div className="col-span-4 sm:col-span-3 font-mono text-muted">
                  {p.ci_low != null && p.ci_high != null ? `[${p.ci_low}–${p.ci_high}]` : (p.n_studies ? `${p.n_studies} ${t("scenarioDetail.seir.studies")}` : "-")}
                  {p.unit ? ` ${unitLabel(t, p.unit)}` : ""}
                </div>
                <div className="hidden sm:flex col-span-3 flex-wrap gap-1 justify-end">
                  <MoreList items={arts} initial={3}
                    render={(a, i) => <ArticleSourceLink key={i} a={a} label={t("scenarioDetail.common.ref")} />} />
                </div>
              </div>
            );
          })}
        </div>
        <div className="grid grid-cols-2 gap-2 text-[11px]">
          <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seir.population")}</span>
            <input type="number" step="any" value={popEdit} placeholder={String(Math.round(proj.population ?? 0))}
              onChange={e => setPopEdit(e.target.value)} className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
          <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seirTab.initialInfected")}</span>
            <input type="number" step="any" value={i0Edit} placeholder={String(Math.round(proj.initial_infected ?? 0))}
              onChange={e => setI0Edit(e.target.value)} className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
        </div>

        {/* Paramètres d'intervention (avancés) : activent les compartiments V / Q d'un modèle plus riche */}
        <div className="rounded-xl border border-dashed border-white/12 bg-white/2 p-3 space-y-2">
          <div className="flex items-center gap-1.5">
            <Sliders size={12} className="text-teal-300/80" />
            <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.interventions")}</p>
          </div>
          <p className="text-[9px] text-faint leading-relaxed">{t("scenarioDetail.seirTab.interventionsHint")}</p>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]">
            {_SEIR_INTERVENTION_KEYS.map(k => {
              const cur = params[k] as SeirParamValue | undefined;
              return (
                <label key={k} className="space-y-1 block">
                  <span className="text-white/55">{seirParamLabel(t, k)} <span className="text-faint font-mono">{seirSymbol(t, k)}</span></span>
                  <input type="number" step="any" min="0" value={edits[k] ?? ""}
                    placeholder={cur ? String(cur.value) : (k === "vaccine_efficacy" ? "1.0" : "0")}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-teal-400/50" />
                  {cur?.overridden && <span className="text-[8px] text-teal-300">{t("scenarioDetail.seirTab.active")}</span>}
                </label>
              );
            })}
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button type="button" onClick={recompute} disabled={busy || !hasEdits}
            className="flex items-center gap-1.5 rounded-xl bg-brand-500 text-onsolid font-semibold py-1.5 px-4 text-xs hover:brightness-90 transition disabled:opacity-50">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}{t("scenarioDetail.seirTab.recompute")}</button>
          {(hasEdits || hasOverrides) && (
            <button type="button" onClick={reset} disabled={busy}
              className="rounded-xl border border-white/15 text-white/60 py-1.5 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">{t("scenarioDetail.seirTab.reset")}</button>
          )}
          {hasOverrides && <span className="text-[10px] text-gold-300">{t("scenarioDetail.seirTab.usingOverrides")}</span>}
        </div>
        {/* Recompute / Reset / Apply-fitted échouaient en silence : rien dans cette
            branche n'affichait l'erreur, de sorte qu'un bouton pouvait ne rien faire
            sans un mot d'explication. */}
        {loadError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/5 px-3 py-2">
            <AlertTriangle size={13} className="mt-0.5 shrink-0 text-rose-300" />
            <p className="text-[11px] text-rose-100/85 leading-relaxed">{loadError}</p>
          </div>
        )}
      </div>

      {/* Données observées (réelles) : superposition sur le graphe + calibration du modèle */}
      <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            <Target size={12} className="text-pink-300/80" />
            <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.observed")}</p>
          </div>
          {proj.observed && <span className="text-[9px] text-muted">{proj.observed.n} {t("scenarioDetail.seirTab.obsPoints")}</span>}
        </div>

        {proj.observed ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[10px]">
              <div className="truncate"><div className="text-muted">{t("scenarioDetail.seirTab.obsSource")}</div><div className="font-mono text-white/80 truncate" title={proj.observed.label ?? ""}>{proj.observed.label ?? proj.observed.source ?? "-"}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsSeries")}</div><div className="font-mono text-white/80">{seriesLabel[proj.observed.column as SeirSeriesKey] ?? proj.observed.column}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsFit")}</div><div className="font-mono text-white/80">{proj.observed.fit_r2 != null ? `R²=${proj.observed.fit_r2}` : "-"}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsShift")}</div><div className="font-mono text-white/80">{proj.observed.shift_days != null ? t("scenarioDetail.seir.shiftDays").replace("{n}", String(proj.observed.shift_days)) : "-"}</div></div>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <button type="button" onClick={runCalibrate} disabled={obsBusy}
                className="flex items-center gap-1.5 rounded-xl border border-teal-400/40 bg-teal-500/20 text-teal-100 font-semibold py-1.5 px-4 text-xs hover:bg-teal-500/30 transition disabled:opacity-50">
                {obsBusy ? <Loader2 size={12} className="animate-spin" /> : <Target size={12} />}{t("scenarioDetail.seirTab.calibrate")}</button>
              <button type="button" onClick={clearObserved} disabled={obsBusy}
                className="rounded-xl border border-white/15 text-white/60 py-1.5 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">{t("scenarioDetail.seirTab.obsClear")}</button>
            </div>
            {calib?.ok && (
              <div className="rounded-xl border border-teal-500/20 bg-teal-500/5 p-3 text-[11px] space-y-2">
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <span className="text-white/60">{t("scenarioDetail.seirTab.fittedR0")}: <span className="font-mono text-teal-300 font-semibold">{calib.fitted_r0}</span></span>
                  {calib.literature_r0 != null && <span className="text-white/60">{t("scenarioDetail.seirTab.literatureR0")}: <span className="font-mono text-white/80">{calib.literature_r0}</span></span>}
                  <span className="text-white/60">R²: <span className="font-mono text-white/80">{calib.r2}</span></span>
                  {calib.shift_days != null && <span className="text-white/60">{t("scenarioDetail.seirTab.obsShift")}: <span className="font-mono text-white/80">{t("scenarioDetail.seir.shiftDays").replace("{n}", String(calib.shift_days))}</span></span>}
                </div>
                <button type="button" onClick={applyFitted} disabled={busy}
                  className="rounded-lg border border-teal-400/40 bg-teal-500/15 text-teal-100 py-1 px-3 text-[11px] hover:bg-teal-500/25 transition disabled:opacity-50">{t("scenarioDetail.seirTab.applyFitted")}</button>
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-[9px] text-faint leading-relaxed">{t("scenarioDetail.seirTab.observedHint")}</p>
            <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 text-[11px]">
              <select value={obsConnector} onChange={e => { setObsConnector(e.target.value); setObsVariable(""); }}
                aria-label={t("a11y.dataSource")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                <option value="" className="bg-slate-800">{t("scenarioDetail.seirTab.obsUpload")}</option>
                {/* Le connecteur SEIR est exclu ICI (et seulement ici) : la série
                    « observée » sert à VALIDER le modèle SEIR, donc lui donner la
                    sortie du SEIR lui-même serait circulaire - et la requête échoue
                    de toute façon en 400, le connecteur ayant besoin de paramètres
                    épidémiologiques que cet endpoint ne lui transmet pas. Il reste
                    proposé dans le mapping d'auto-récupération, où il est légitime. */}
                {connectors.filter(c => c.id !== "seir-projection")
                  .map(c => <option key={c.id} value={c.id} className="bg-slate-800">{c.name}</option>)}
              </select>
              {obsConnector && (
                <select value={obsVariable} onChange={e => setObsVariable(e.target.value)}
                  aria-label={t("scenarioDetail.seirTab.obsVariable")}
                  className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                  <option value="" className="bg-slate-800">{t("scenarioDetail.seirTab.obsVariable")}</option>
                  {(connectors.find(c => c.id === obsConnector)?.variables ?? []).map(v => <option key={v.machine_name} value={v.machine_name} className="bg-slate-800">{v.label}</option>)}
                </select>
              )}
              {obsConnector && <input value={obsRegion} onChange={e => setObsRegion(e.target.value)} placeholder={t("scenarioDetail.seirTab.obsRegion")}
                aria-label={t("scenarioDetail.seirTab.obsRegion")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50" />}
              <select value={obsColumn} onChange={e => setObsColumn(e.target.value as SeirSeriesKey)}
                aria-label={t("a11y.observedSeries")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                {(["incidence", "prevalence", "cumulative", "deaths"] as SeirSeriesKey[]).map(k => <option key={k} value={k} className="bg-slate-800">{seriesLabel[k]}</option>)}
              </select>
            </div>
            {!obsConnector && (
              <textarea value={obsText} onChange={e => setObsText(e.target.value)} rows={3}
                aria-label={t("scenarioDetail.seirTab.obsUpload")}
                placeholder={"2023-01-08, 12.4\n2023-01-15, 15.1\n2023-01-22, 18.2"}
                className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono text-[11px] outline-none focus:border-teal-400/50" />
            )}
            <button type="button" onClick={attachObserved}
              disabled={obsBusy || (obsConnector ? !obsVariable : parseObsText(obsText).length < 3)}
              className="flex items-center gap-1.5 rounded-xl border border-teal-400/40 bg-teal-500/20 text-teal-100 font-semibold py-1.5 px-4 text-xs hover:bg-teal-500/30 transition disabled:opacity-50">
              {obsBusy ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />}{t("scenarioDetail.seirTab.obsAttach")}</button>
          </div>
        )}
        {obsError && <p className="text-[10px] text-rose-300">{obsError}</p>}
      </div>

      <p className="text-[9px] text-faint leading-tight">{t("scenarioDetail.seirTab.note")}</p>
    </div>
  );
}

// Outcomes GESICA prêts à l'emploi : appliquer une cible bien définie (surcharge urgences,
// occupation lits, volume/pic d'appels) en un clic, puis téléverser l'extract hospitalier.
function OutcomeTemplatePicker({ scenarioId, onApplied }: { scenarioId: string; onApplied: () => void }) {
  const { t } = useI18n();
  const [templates, setTemplates] = useState<OutcomeTemplate[]>([]);
  const [applying, setApplying] = useState<string | null>(null);
  const [applied, setApplied] = useState<string | null>(null);
  useEffect(() => { listOutcomeTemplates().then(setTemplates).catch(() => setTemplates([])); }, []);
  if (templates.length === 0) return null;
  const apply = (id: string) => {
    setApplying(id);
    applyOutcomeTemplate(scenarioId, id).then(() => { setApplied(id); onApplied(); }).catch(() => {}).finally(() => setApplying(null));
  };
  return (
    <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-2">
      <div className="flex items-center gap-1.5">
        <ClipboardList size={13} className="text-brand-400" />
        <span className="text-[11px] font-semibold text-white/75 uppercase tracking-wider">{t("scenarioDetail.outcomeTemplates.title")}</span>
      </div>
      <p className="text-[10px] text-muted leading-snug">{t("scenarioDetail.outcomeTemplates.hint")}</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1">
        {templates.map(tpl => (
          <div key={tpl.id} className="rounded-xl border border-white/8 bg-white/3 p-3 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold text-white/85">{tpl.name}</span>
              <span className="rounded bg-brand-500/15 text-brand-300 px-1.5 py-0.5 text-[8px] font-mono uppercase">{tpl.outcome.task_type}</span>
            </div>
            <p className="text-[10px] text-muted leading-snug">{tpl.description}</p>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[8px] font-mono text-faint truncate">{tpl.algorithm.family}{tpl.algorithm.quantile ? ` · q${tpl.algorithm.quantile}` : ""}</span>
              <button type="button" onClick={() => apply(tpl.id)} disabled={applying !== null}
                className="flex items-center gap-1 shrink-0 rounded-lg bg-brand-500 text-onsolid font-semibold px-2.5 py-1 text-[10px] hover:brightness-90 transition disabled:opacity-50">
                {applying === tpl.id ? <Loader2 size={10} className="animate-spin" /> : <Plus size={10} />}
                {applied === tpl.id ? t("scenarioDetail.outcomeTemplates.applied") : t("scenarioDetail.outcomeTemplates.apply")}
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function VariablesSection({ detail, scenarioId, onGoToModel }: { detail: ScenarioDetail; scenarioId: string; onGoToModel?: () => void }) {
  const { t, lang } = useI18n();
  // État du modèle entraîné + des données branchées, pour relier ce panneau au
  // "Modèle Prédictif" : on montre par variable si elle est branchée, et quel
  // algorithme a réellement été entraîné.
  const [modelRun, setModelRun] = useState<ModelRun | null>(null);
  const [modelDataset, setModelDataset] = useState<ModelDataset | null>(null);
  const [modelSpec, setModelSpec] = useState<ModelSpecResponse | null>(null);
  // The three reads of the latest reload, for the scenario shown: an earlier reload (or the
  // previous scenario) answering last wrote over them.
  const modelSeq = React.useRef(0);
  React.useEffect(() => () => { modelSeq.current += 1; }, []);
  const resources = useResourceCache();
  // `fromCache`: the opening read takes the spec the page already holds; a read again after
  // a change (an upload, a generation, a template) asks the server.
  const reloadModelState = React.useCallback((fromCache: boolean = false) => {
    const mine = ++modelSeq.current;
    const mineOnly = <T,>(set: (v: T) => void) => (v: T) => { if (modelSeq.current === mine) set(v); };
    getModelRun(scenarioId).then(mineOnly(setModelRun)).catch(() => mineOnly(setModelRun)(null));
    getModelDataset(scenarioId).then(mineOnly(setModelDataset)).catch(() => mineOnly(setModelDataset)(null));
    const readSpec = () => getScenarioModelSpec(scenarioId);
    (fromCache ? resources.read(specKey(scenarioId), readSpec) : resources.revalidate(specKey(scenarioId), readSpec))
      .then(mineOnly(setModelSpec)).catch(() => mineOnly(setModelSpec)(null));
  }, [scenarioId, resources]);
  React.useEffect(() => { reloadModelState(true); }, [reloadModelState]);

  // machine_name -> article source (le plus récent / cité) pour chaque variable.
  const sourceByVar: Record<string, ProvArticle | null> = {};
  (modelSpec?.features ?? []).forEach(f => { if (f.machine_name) sourceByVar[f.machine_name] = f.best_article ?? null; });

  const trained = modelRun?.status === "ready";
  const trainedMetricValue = (() => {
    if (!trained || !modelRun?.metrics || !modelRun.metric) return null;
    const v = modelRun.metrics[modelRun.metric];
    return typeof v === "number" ? v : null;
  })();
  const val = modelDataset?.validation;
  const dataStatusFor = (machineName?: string): "plugged" | "missing_user" | "public" | "unknown" => {
    if (!machineName || !val) return "unknown";
    if ((val.matched_features ?? []).includes(machineName)) return "plugged";
    if ((val.missing_public ?? []).includes(machineName)) return "public";
    if ((val.missing_user ?? []).includes(machineName)) return "missing_user";
    return "unknown";
  };

  const [file, setFile] = useState<File | null>(null);
  const [uploading, setLoading] = useState(false);
  const [uploadResult, setUploadResult] = useState<any | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // LLM Variables auto-fill
  const [llmVars, setLlmVars] = useState<ScenarioVariables | null>(null);
  const [llmLoading, setLlmLoading] = useState(false);
  const [llmGenerating, setLlmGenerating] = useState(false);
  const [llmGenStatus, setLlmGenStatus] = useState<string | null>(null);
  const [llmValidating, setLlmValidating] = useState(false);
  const [llmError, setLlmError] = useState<string | null>(null);
  const llmPollRef = useRef<PollHandle<unknown> | null>(null);
  // Anti-setState-après-démontage : garde-fou pour le suivi d'entraînement lancé
  // depuis l'upload (le poll ci-dessous peut survivre au démontage).
  const mountedRef = useRef(true);
  const trainPollRef = useRef<PollHandle<unknown> | null>(null);

  // Ce que l'extraction a LU de chaque entrée du modèle. Deux mesures différentes vivent
  // côte à côte : `evidence_count` compte les articles dont le résumé MENTIONNE le nom de
  // la variable, celle-ci les articles dont l'extraction la RAPPORTE, parce que le codebook
  // la leur a demandée par son nom. Lecture seule, sans appel de modèle.
  const [modelEv, setModelEv] = useState<ModelEvidence | null>(null);

  const loadLlmVars = React.useCallback(() => {
    setLlmLoading(true);
    getScenarioVariables(scenarioId)
      .then(d => { setLlmVars(d); setLlmLoading(false); })
      .catch(() => { setLlmLoading(false); });
    fetchModelEvidence(scenarioId, lang).then(setModelEv).catch(() => setModelEv(null));
  }, [scenarioId, lang]);

  React.useEffect(() => {
    loadLlmVars();
    return () => { llmPollRef.current?.cancel(); };
  }, [loadLlmVars]);

  // Démontage : stoppe le suivi d'entraînement et bloque tout setState tardif.
  React.useEffect(() => () => {
    mountedRef.current = false;
    trainPollRef.current?.cancel();
  }, []);

  // Suivre la génération jusqu'à ce que le serveur ne la dise plus en cours. Une erreur
  // réseau passagère n'affiche plus « Erreur de génération » : seules plusieurs de suite
  // arrêtent le suivi, et l'écran dit alors que la génération continue sans doute.
  const followGeneration = React.useCallback(() => {
    llmPollRef.current?.cancel();   // pas d'orphelin
    const h = pollJob({
      intervalMs: 5000,
      read: () => getVariablesGenerationStatus(scenarioId),
      running: s => s.status === "running",
    });
    llmPollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "cancelled") return;
      setLlmGenStatus(null);
      setLlmGenerating(false);
      if (out.kind === "lost") { setLlmError(t("jobs.lostContact")); return; }
      if (out.status.status === "error") {
        setLlmError(out.status.error ?? t("scenarioDetail.variables.genError"));
        return;
      }
      loadLlmVars();
      reloadModelState();   // le model_spec devient "ready" à la fin de la génération
                            // → rafraîchir pour afficher « Ajuster le modèle » sans reload
    });
  }, [scenarioId, loadLlmVars, reloadModelState, t]);

  // Polling si generation en cours
  React.useEffect(() => {
    if (!llmVars || llmVars.status !== 'generating') return;
    setLlmGenStatus(t("scenarioDetail.variables.genInProgress"));
    followGeneration();
    return () => { llmPollRef.current?.cancel(); };
  }, [llmVars, followGeneration, t]);

  const handleGenerateLlm = async () => {
    setLlmGenerating(true);
    setLlmGenStatus(t("scenarioDetail.variables.genStarting"));
    setLlmError(null);
    try {
      await generateScenarioVariables(scenarioId);
      followGeneration();
    } catch (e) {
      setLlmGenerating(false);
      setLlmGenStatus(null);
      setLlmError(errorText(e));
    }
  };

  const handleValidateLlm = async () => {
    setLlmValidating(true);
    try {
      await validateScenarioVariables(scenarioId, {});
      loadLlmVars();
      reloadModelState();   // garder le spec (et « Ajuster le modèle ») synchrone après validation
    } catch (e) {
      setLlmError(errorText(e));
    } finally {
      setLlmValidating(false);
    }
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      setFile(e.dataTransfer.files[0]);
      setUploadResult(null);
      setUploadError(null);
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) {
      setFile(e.target.files[0]);
      setUploadResult(null);
      setUploadError(null);
    }
  };

  const handleUpload = async () => {
    if (!file) return;
    setLoading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      // Branche les données sur le pipeline modèle : validation + (si suffisant)
      // entraînement automatique. Plus besoin de cliquer "Entraîner".
      const res = await uploadModelData(scenarioId, file);
      setUploadResult(res);
      setFile(null);
      // Rafraîchit l'état modèle/données ; si l'entraînement a démarré, on le suit.
      getModelDataset(scenarioId).then(setModelDataset).catch(() => {});
      if (res.training_started) {
        // Suivi jusqu'à la fin RÉELLE de l'entraînement. Une erreur réseau y mettait fin
        // en silence (`.catch(() => {})`) : le modèle affiché restait le précédent.
        trainPollRef.current?.cancel();
        const h = pollJob({
          intervalMs: 3000, firstDelayMs: 2000,
          read: () => getModelTrainStatus(scenarioId),
          running: s => s.status === "running",
        });
        trainPollRef.current = h as PollHandle<unknown>;
        h.promise.then(out => {
          if (!mountedRef.current || out.kind === "cancelled") return;   // composant démonté
          if (out.kind === "lost") { setUploadError(t("jobs.lostContact")); return; }
          if (out.status.status === "error") {
            setUploadError(out.status.error ?? t("scenarioDetail.variables.uploadError"));
          }
          getModelRun(scenarioId).then(r => { if (mountedRef.current) setModelRun(r); }).catch(() => {});
        });
      }
    } catch (err) {
      setUploadError(errorText(err, t("scenarioDetail.variables.uploadError")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4">

      {/* Banniere LLM Variables - pretes a valider */}
      {llmVars && !llmVars.status && !llmVars._validated && llmVars.predictor_variables && llmVars.predictor_variables.length > 0 && (
        <div className="rounded-2xl border border-gold-500/30 bg-gold-500/8 px-4 py-3 flex items-start gap-3">
          <Bell size={14} className="text-gold-400 shrink-0 mt-0.5" />
          <div className="flex-1 min-w-0">
            <p className="text-xs font-semibold text-gold-300 mb-1">
              {t("scenarioDetail.variables.llmBannerTitle")}
            </p>
            <p className="text-[10px] text-gold-200/70 leading-relaxed">
              {llmVars.predictor_variables?.length ?? 0} {t("scenarioDetail.variables.llmBannerBodyPart1")} {llmVars._meta?.pico_articles_used ?? '?'} {t("scenarioDetail.variables.llmBannerBodyPart2")}{llmVars._meta?.relevant_total != null ? `${t("scenarioDetail.variables.llmBannerBodyRelevantPrefix")}${llmVars._meta.relevant_total}${t("scenarioDetail.variables.llmBannerBodyRelevantSuffix")}` : ''}{llmVars._meta?.corpus_total != null ? `, ${llmVars._meta.corpus_total}${t("scenarioDetail.variables.llmBannerBodyCorpusSuffix")}` : (llmVars._meta?.relevant_total != null ? ')' : '')}{t("scenarioDetail.variables.llmBannerBodyClose")}
            </p>
          </div>
          <button onClick={handleValidateLlm} disabled={llmValidating}
            className="shrink-0 flex items-center gap-1.5 rounded-xl bg-gold-500/20 hover:bg-gold-500/30 border border-gold-500/30 text-gold-300 font-semibold px-3 py-1.5 text-xs transition disabled:opacity-50">
            {llmValidating ? (<Loader2 size={11} className="animate-spin" />) : (<CheckCircle2 size={11} />)}
            {t("scenarioDetail.variables.validate")}
          </button>
        </div>
      )}

      {/* Banniere : variables validees */}
      {llmVars && llmVars._validated && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-2.5 flex items-center gap-2">
          <CheckCircle2 size={12} className="text-brand-400 shrink-0" />
          <p className="text-[10px] text-brand-300">
            {t("scenarioDetail.variables.validatedBannerPrefix")} {formatDate(llmVars._generated_at, lang)}.
          </p>
        </div>
      )}

      {/* Etat vide : pas d'articles disponibles */}
      {llmVars && llmVars.status === 'empty' && (
        <div className="rounded-2xl border border-slate-500/20 bg-slate-500/5 px-4 py-3 flex items-start gap-3">
          <div className="text-xs text-slate-300/80">
            <strong className="text-slate-200">{t("scenarioDetail.variables.emptyTitle")}</strong> : {(llmVars as any).message ?? t("scenarioDetail.variables.emptyDefaultMsg")}
          </div>
        </div>
      )}

      {/* Pas encore générés : un GET ne lance plus la génération (un appel de modèle que
          personne n'authentifiait) ; le bouton ci-dessous est la voie, et il porte la clé. */}
      {llmVars && llmVars.status === 'not_generated' && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3 flex items-start gap-3">
          <Sparkles size={14} className="text-brand-300 shrink-0 mt-0.5" />
          <div className="text-xs text-brand-100/80">
            <strong className="text-brand-300">{t("scenarioDetail.variables.notGeneratedTitle")}</strong> : {(llmVars as any).message ?? t("scenarioDetail.variables.notGeneratedDefaultMsg")}
          </div>
        </div>
      )}

      {/* Bouton generer + erreur */}
      <div className="flex items-center gap-3 flex-wrap">
        <button onClick={handleGenerateLlm} disabled={llmGenerating || llmLoading}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-medium px-3 py-1.5 text-xs transition disabled:opacity-50">
          {llmGenerating ? (<Loader2 size={11} className="animate-spin" />) : (<Brain size={11} />)}
          {t("scenarioDetail.variables.generateFromPico")}
        </button>
        {llmGenStatus && (
          <span className="text-[10px] text-gold-400 flex items-center gap-1">
            <Loader2 size={10} className="animate-spin" />{llmGenStatus}
          </span>
        )}
        {llmError && <span className="text-[10px] text-rose-400">{llmError}</span>}
      </div>

      {/* Variables LLM generees */}
      {llmVars && !llmVars.status && llmVars.predictor_variables && llmVars.predictor_variables.length > 0 && (
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <SectionHeader
              icon={<Brain size={14} className="text-brand-400" />}
              title={t("scenarioDetail.variables.modelVariablesTitle")}
              subtitle={`${t("scenarioDetail.variables.modelVariablesSubtitlePart1")} ${llmVars._meta?.pico_articles_used ?? '?'} ${t("scenarioDetail.variables.modelVariablesSubtitlePart2")}${llmVars._meta?.relevant_total != null ? ` · ${llmVars._meta.relevant_total}${t("scenarioDetail.variables.modelVariablesSubtitleRelevant")}` : ''}${llmVars._meta?.corpus_total != null ? `${t("scenarioDetail.variables.modelVariablesSubtitleCorpusPrefix")}${llmVars._meta.corpus_total}${t("scenarioDetail.variables.modelVariablesSubtitleCorpusSuffix")}` : ''}`}
            />
            <div className="flex gap-2">
              {llmVars._validated ? (
                <span className="rounded-full bg-brand-500/10 border border-brand-500/20 px-2.5 py-1 text-[10px] font-semibold text-brand-300">{t("scenarioDetail.variables.validated")}</span>
              ) : (
                <span className="rounded-full bg-gold-500/10 border border-gold-500/20 px-2.5 py-1 text-[10px] font-semibold text-gold-300">{t("scenarioDetail.variables.pendingValidation")}</span>
              )}
            </div>
          </div>

          {/* Lien opérationnel avec le Modèle Prédictif */}
          <div className="rounded-2xl border border-white/10 bg-white/2 px-4 py-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px]">
            <span className="flex items-center gap-1.5 text-white/60">
              <span className={`h-1.5 w-1.5 rounded-full ${llmVars._validated ? 'bg-brand-400' : 'bg-gold-400'}`} />
              {llmVars._validated ? t("scenarioDetail.variables.specValidated") : t("scenarioDetail.variables.specToValidate")}
            </span>
            <span aria-hidden="true" className="text-white/20">·</span>
            <span className="flex items-center gap-1.5 text-white/60">
              <Database size={11} />
              {modelDataset?.status === 'ready' ? `${modelDataset.n_rows?.toLocaleString() ?? '?'} ${t("scenarioDetail.variables.rowsPlugged")}` : t("scenarioDetail.variables.noDataPlugged")}
            </span>
            <span aria-hidden="true" className="text-white/20">·</span>
            <span className="flex items-center gap-1.5 text-white/60">
              <Brain size={11} />
              {trained ? `${t("scenarioDetail.variables.modelPrefix")} ${modelRun?.family}${trainedMetricValue != null ? ` · ${modelRun?.metric} ${trainedMetricValue.toFixed(3)}` : ''}` : t("scenarioDetail.variables.modelNotTrained")}
            </span>
            {onGoToModel && (
              <button onClick={onGoToModel}
                className="ml-auto flex items-center gap-1 rounded-lg border border-brand-500/30 bg-brand-500/10 text-brand-300 px-2.5 py-1 font-semibold hover:bg-brand-500/20 transition">
                {t("scenarioDetail.common.openPredictiveModel")}
              </button>
            )}
          </div>

          {/* Outcome principal LLM */}
          {llmVars.primary_outcome && (
            <div className="rounded-2xl border border-gold-500/10 bg-gold-500/5 p-4 space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">{t("scenarioDetail.variables.primaryOutcome")}</p>
              <p className="text-sm font-medium text-gold-200">{llmVars.primary_outcome.name}</p>
              <p className="text-xs text-white/55">{llmVars.primary_outcome.definition}</p>
              <p className="text-[10px] text-faint">{t("scenarioDetail.variables.measurement")} {llmVars.primary_outcome.measurement} - {t("scenarioDetail.variables.timeframe")} {llmVars.primary_outcome.timeframe}{llmVars.primary_outcome.unit ? ` · ${t("scenarioDetail.variables.unit")} ${llmVars.primary_outcome.unit}` : ''}</p>
              <ArticleSourceLink a={modelSpec?.outcome?.best_article} />
            </div>
          )}

          {/* Seuils d'interprétation de l'outcome (issus des évidences) */}
          {llmVars.alert_thresholds && (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-2.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">
                {t("scenarioDetail.variables.outcomeThresholdsTitle")} <span className="text-faint normal-case font-normal">{t("scenarioDetail.variables.outcomeThresholdsSubtitle")}</span>
              </p>
              {(["green", "orange", "red"] as const).map((lvl) => {
                const band0 = llmVars.alert_thresholds?.[lvl];
                if (!band0) return null;
                const cfg = {
                  green:  { dot: "bg-emerald-400", cls: "text-emerald-300", def: t("scenarioDetail.variables.thresholdNormal") },
                  orange: { dot: "bg-amber-400",   cls: "text-amber-300",   def: t("scenarioDetail.variables.thresholdTension") },
                  red:    { dot: "bg-rose-400",     cls: "text-rose-300",    def: t("scenarioDetail.variables.thresholdAlert") },
                }[lvl];
                // Articles sources de la modalité (pool pertinent), résolus côté serveur.
                const band = modelSpec?.alert_thresholds?.[lvl];
                const srcArts = band?.provenance_articles?.length
                  ? band.provenance_articles
                  : (band?.best_article ? [band.best_article] : []);
                return (
                  <div key={lvl} className="flex items-start gap-2.5">
                    <span className={`mt-1 h-2 w-2 shrink-0 rounded-full ${cfg.dot}`} />
                    <div className="min-w-0">
                      <p className="text-xs">
                        <span className={`font-semibold ${cfg.cls}`}>{band0.label || cfg.def}</span>
                        {band0.range && <span className="ml-2 font-mono text-white/70">{band0.range}</span>}
                      </p>
                      {(band0.rationale || band0.description) && (
                        <p className="text-[10px] text-muted leading-snug">{band0.rationale || band0.description}</p>
                      )}
                      <MoreList items={srcArts} initial={3}
                        render={(a, i) => <ArticleSourceLink key={i} a={a} label={t("scenarioDetail.common.ref")} />} />
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-white/5 text-[10px] text-white/50 uppercase tracking-wider">
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableVariable")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableType")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableDefinition")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableSource")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableEvidence")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableAvailability")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableImportance")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5 text-xs">
                {llmVars.predictor_variables?.map((v, i) => (
                  <tr key={i} className="hover:bg-white/1">
                    <td className="py-3 px-3">
                      <p className="font-mono text-brand-300 font-medium">{v.name}</p>
                      {v.machine_name && <p className="text-[10px] text-faint font-mono mt-0.5">{t("scenarioDetail.variables.columnPrefix")} {v.machine_name}</p>}
                      {v.machine_name && <ArticleSourceLink a={sourceByVar[v.machine_name]} />}
                    </td>
                    <td className="py-3 px-3">
                      <span className="rounded bg-white/5 border border-white/10 px-1.5 py-0.5 text-[10px] text-white/50">{v.type}</span>
                    </td>
                    <td className="py-3 px-3 text-white/70 leading-5 max-w-[200px]">{v.definition}</td>
                    <td className="py-3 px-3 text-white/50 font-mono text-[11px]">
                      {(v.source === 'seir' || v._seir_role === 'derived')
                        ? t("scenarioDetail.variables.seirSourceLabel")
                        : v._seir_role === 'parameter'
                        ? t("scenarioDetail.variables.seirParamSourceLabel")
                        : v.data_source}
                    </td>
                    {/* La preuve, en deux mesures qui ne disent pas la même chose : les
                        articles dont l'extraction RAPPORTE la variable (le codebook la leur
                        a demandée), et à défaut les articles qui la MENTIONNENT. Jamais un
                        zéro quand le registre ne sait pas : une mention n'est pas une
                        lecture, et l'absence de jointure n'est pas l'absence de preuve. */}
                    <td className="py-3 px-3 text-center">
                      {(() => {
                        // Rapproché par POSITION : les deux listes sortent du même spec
                        // stocké, et le nom affiché ici peut être une traduction.
                        const ev = modelEv?.variables?.[i];
                        if (ev?.register_count != null && ev.register_variable) {
                          const top = ev.register_values.slice(0, 3)
                            .map(x => `${x.label} ${x.n}`).join(", ");
                          // Le nom de la QUESTION est affiché, pas seulement en infobulle :
                          // deux prédicteurs qui posent la même question du codebook
                          // portent le même nombre, et sans ce nom le lecteur y verrait
                          // une coïncidence ou une erreur.
                          return (
                            <span title={`${ev.register_name || ev.register_variable}${top ? ` - ${top}` : ""}`}
                              className="inline-flex flex-col items-center gap-0.5">
                              <span className="font-mono text-[11px] text-brand-300">
                                {ev.register_level} <span className="text-[9px] uppercase tracking-wider text-faint">{t("scenarioDetail.variables.evidenceRead")}</span>
                              </span>
                              <span className="max-w-[120px] truncate text-[9.5px] text-muted">{ev.register_name || ev.register_variable}</span>
                            </span>
                          );
                        }
                        if (v.evidence_count != null) {
                          return (
                            <span title={t("scenarioDetail.variables.evidenceMentionedHint")}
                              className="inline-flex flex-col items-center gap-0.5">
                              <span className="font-mono text-[11px] text-white/55">
                                {v.evidence_level ?? v.evidence_count} <span className="text-[9px] uppercase tracking-wider text-faint">{t("scenarioDetail.variables.evidenceMentioned")}</span>
                              </span>
                            </span>
                          );
                        }
                        return <span className="text-faint">-</span>;
                      })()}
                    </td>
                    <td className="py-3 px-3 text-center">
                      {(() => {
                        // Le sous-modèle SEIR prend le pas : une variable DÉRIVÉE est
                        // remplie automatiquement ; un PARAMÈTRE (R0/CFR…) n'est pas une
                        // feature du prédicteur (il alimente le SEIR).
                        if (v._seir_role === 'parameter') {
                          return (
                            <span title={t("scenarioDetail.variables.tipSeirParam")} className="inline-flex items-center gap-1.5 text-[10px] font-semibold text-muted">
                              <span className="h-1.5 w-1.5 rounded-full bg-white/30" />{t("scenarioDetail.variables.statusSeirParam")}
                            </span>
                          );
                        }
                        if (v._seir_role === 'derived' || v.source === 'seir') {
                          return (
                            <span title={t("scenarioDetail.variables.tipSeirDerived")} className="inline-flex items-center gap-1.5 text-[10px] font-semibold text-violet-300">
                              <span className="h-1.5 w-1.5 rounded-full bg-violet-400" />{t("scenarioDetail.variables.statusSeirDerived")}
                            </span>
                          );
                        }
                        // Statut clair (pastille + libellé + couleur, jamais la couleur
                        // seule - accessibilité). Sans jeu de données chargé, on déduit
                        // la disponibilité de la source déclarée de la variable.
                        let st = dataStatusFor(v.machine_name);
                        if (st === 'unknown') {
                          const auto = !!(v as any).public_provider
                            || (v as any).source === 'public_api'
                            || /public|api|m[ée]t[ée]o|open[- ]?data|open-?meteo/i.test(v.data_source ?? '');
                          st = auto ? 'public' : 'missing_user';
                        }
                        const cfg = ({
                          plugged:      { dot: 'bg-emerald-400', cls: 'text-emerald-300', label: t("scenarioDetail.variables.statusPlugged") },
                          public:       { dot: 'bg-sky-400',     cls: 'text-sky-300',     label: t("scenarioDetail.variables.statusPublic") },
                          missing_user: { dot: 'bg-amber-400',   cls: 'text-amber-300',   label: t("scenarioDetail.variables.statusMissingUser") },
                        } as const)[st as 'plugged' | 'public' | 'missing_user'];
                        const tip = st === 'plugged' ? t("scenarioDetail.variables.tipPlugged")
                          : st === 'public' ? t("scenarioDetail.variables.tipPublic")
                          : t("scenarioDetail.variables.tipMissingUser");
                        return (
                          <span title={`${v.machine_name ?? ''} - ${tip}`} className={`inline-flex items-center gap-1.5 text-[10px] font-semibold ${cfg.cls}`}>
                            <span className={`h-1.5 w-1.5 rounded-full ${cfg.dot}`} />
                            {cfg.label}
                          </span>
                        );
                      })()}
                    </td>
                    <td className="py-3 px-3 text-center">
                      <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        v.importance === 'high' ? 'bg-brand-500/15 text-brand-300' :
                        v.importance === 'medium' ? 'bg-gold-500/15 text-gold-300' :
                        'bg-white/5 text-muted'
                      }`}>{v.importance}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {/* Les deux dénominateurs, dits une fois sous le tableau : « lu » se compte sur
              les articles que l'extraction a lus, « mentionné » sur les pertinents. */}
          {modelEv?.status === "ok" && (
            <p className="text-[10px] leading-4 text-faint">
              {t("scenarioDetail.variables.evidenceNote")
                .replace("{matched}", String(modelEv.matched))
                .replace("{total}", String(modelEv.n_variables))
                .replace("{read}", String(modelEv.denominator))
                .replace("{relevant}", String(modelEv.evidence_count_denominator ?? "?"))}
            </p>
          )}

          {/* Algorithme recommande */}
          {llmVars.recommended_algorithm && (
            <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-2">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.variables.recommendedAlgorithm")}</p>
                {trained && (
                  <span className="rounded-full bg-brand-500/15 text-brand-300 px-2 py-0.5 text-[10px] font-semibold">
                    {t("scenarioDetail.variables.trainedPrefix")} {modelRun?.family}{trainedMetricValue != null ? ` · ${modelRun?.metric} ${trainedMetricValue.toFixed(3)}` : ''}
                  </span>
                )}
              </div>
              <p className="text-sm font-semibold text-white">{llmVars.recommended_algorithm.primary}</p>
              <p className="text-xs text-white/55">{llmVars.recommended_algorithm.rationale}</p>
              {llmVars.recommended_algorithm.alternatives?.length > 0 && (
                <p className="text-[10px] text-faint">{t("scenarioDetail.variables.alternatives")} {llmVars.recommended_algorithm.alternatives.join(', ')}</p>
              )}
              <ArticleSourceLink a={modelSpec?.algorithm?.best_article} />
            </div>
          )}

          {/* Outcomes GESICA prêts à l'emploi (surcharge urgences, appels, occupation lits…) */}
          <OutcomeTemplatePicker scenarioId={scenarioId} onApplied={() => reloadModelState()} />

          {/* Éditeur de spec : choisir l'algorithme (candidats de l'évidence),
              le type de tâche, ajouter/supprimer des variables, puis ré-entraîner. */}
          {/* Keyed on the spec's version: the editor seeds its selects from the spec
              once, at mount, and kept showing the previous family and task after a
              template, a proposal or another edit changed them (audit A8-33). */}
          {modelSpec?.status === "ready" && (
            <SpecEditor key={`spec-${modelSpec.version ?? 0}-${modelSpec.algorithm?.family ?? ""}-${modelSpec.outcome?.task_type ?? ""}`}
              scenarioId={scenarioId} spec={modelSpec} onApplied={() => reloadModelState()} />
          )}
        </div>
      )}

    {/* L'outcome et les variables (générés par LLM) sont présentés plus haut dans
        cet onglet ; les anciens encadrés (vides pour les scénarios utilisateur) ont
        été retirés. Restent les bases de données requises et l'import de données. */}
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Sources de données requises par le MODÈLE (et non la source de la
            littérature). On préfère required_databases du spec généré ; à défaut
            on liste detail.databases. */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Globe size={14} className="text-brand-400" />}
            title={t("scenarioDetail.variables.requiredSourcesTitle")}
            subtitle={t("scenarioDetail.variables.requiredSourcesSubtitle")}
          />
          {(() => {
            const feeds = ((llmVars as any)?.required_databases as string[] | undefined)
              ?? detail.databases ?? [];
            return feeds.length > 0 ? (
              <div className="space-y-2">
                {feeds.map((db, i) => (
                  <div key={i} className="flex items-center gap-2.5 rounded-xl border border-white/5 bg-white/3 px-3 py-2.5 text-xs text-white/70">
                    <Database size={12} className="text-brand-400 shrink-0" />
                    <span>{db}</span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-faint italic">{t("scenarioDetail.variables.requiredSourcesEmpty")}</p>
            );
          })()}
        </div>

        {/* Auto-remplissage des variables publiques (Phase 2) */}
        <AutoFetchPanel
          scenarioId={scenarioId}
          spec={modelSpec}
          onFetched={() => { getModelDataset(scenarioId).then(setModelDataset).catch(() => {}); }}
        />

        {/* Zone d'upload interactif */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Upload size={14} className="text-brand-400" />}
            title={t("scenarioDetail.variables.importTitle")}
            subtitle={t("scenarioDetail.variables.importSubtitle")}
          />

          <div
            role="button"
            tabIndex={0}
            onDragOver={handleDragOver}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={(e) => { if (isActivationKey(e)) fileInputRef.current?.click(); }}
            className="border-2 border-dashed border-white/10 hover:border-brand-500/30 bg-white/2 hover:bg-white/5 rounded-2xl p-6 text-center cursor-pointer transition flex flex-col items-center gap-2"
          >
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileChange}
              accept=".csv,.xlsx,.xls"
              className="hidden"
            />
            <Upload size={24} aria-hidden="true" className="text-white/35" />
            <p className="text-xs text-white/70 font-medium">{t("scenarioDetail.variables.dropHere")}</p>
            <p className="text-[10px] text-faint">{t("scenarioDetail.variables.acceptedFormats")}</p>
            {file && (
              <div className="mt-2 rounded-lg bg-brand-500/10 border border-brand-500/20 px-2.5 py-1 text-[11px] text-brand-300 font-mono">
                {file.name} ({(file.size / 1024).toFixed(1)} KB)
              </div>
            )}
          </div>

          {file && (
            <button
              onClick={handleUpload}
              disabled={uploading}
              className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 hover:bg-brand-400 text-forest-950 font-semibold py-2 text-xs transition disabled:opacity-50"
            >
              <RotateCcw size={12} className={uploading ? "animate-spin" : ""} />
              {uploading ? t("scenarioDetail.variables.importing") : t("scenarioDetail.variables.launchImport")}
            </button>
          )}

          {uploadError && <ErrorBox message={uploadError} />}

          {uploadResult && (
            <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 p-4 space-y-3">
              <div className="flex items-center gap-1.5 text-brand-300 text-xs font-semibold">
                <CheckCircle2 size={14} /> {t("scenarioDetail.variables.dataPlugged")}
              </div>
              <div className="rounded-lg bg-forest-900/50 p-2 text-[10px] font-mono text-white/50 space-y-1">
                <div>{t("scenarioDetail.variables.rows")} <span className="text-brand-300">{uploadResult.n_rows}</span> · {t("scenarioDetail.variables.columns")} <span className="text-brand-300">{uploadResult.n_cols}</span></div>
                {uploadResult.validation?.matched_features && (
                  <div>{t("scenarioDetail.variables.recognizedVariables")} <span className="text-brand-300">{uploadResult.validation.matched_features.length}</span></div>
                )}
                {(uploadResult.validation?.missing_user?.length ?? 0) > 0 && (
                  <div className="text-gold-300">{t("scenarioDetail.variables.toProvide")} {uploadResult.validation!.missing_user!.join(", ")}</div>
                )}
              </div>
              {uploadResult.training_started ? (
                <div className="flex items-start gap-1.5 text-[11px] text-brand-300">
                  <Loader2 size={12} className="animate-spin shrink-0 mt-0.5" />
                  <span>{t("scenarioDetail.variables.trainingStartedPrefix")} <strong>{t("scenarioDetail.variables.trainingStartedTab")}</strong>.</span>
                </div>
              ) : (
                <div className="flex items-start gap-1 text-[10px] text-muted">
                  <Info size={10} className="shrink-0 mt-0.5" />
                  <span>{uploadResult.validation?.readiness?.reasons?.[0] ?? t("scenarioDetail.variables.insufficientData")}</span>
                </div>
              )}
              {onGoToModel && (
                <button onClick={onGoToModel} className="text-[10px] font-semibold text-brand-300 hover:text-brand-200">
                  {t("scenarioDetail.common.openPredictiveModel")}
                </button>
              )}
            </div>
          )}
        </div>
    </div>
    </div>
  );
}

// ─── Section: Corpus ──────────────────────────────────────────────────────────

// Taille de page de la liste d'articles. Le corpus d'un scénario peut dépasser
// 25 000 articles (avec résumés) : tout charger en UNE requête pesait des dizaines
// de Mo, prenait des secondes côté serveur et se soldait par « Failed to fetch »
// dès que la connexion était coupée (redémarrage de l'API pendant un déploiement,
// délai dépassé). Les compteurs et distributions restent calculés sur le corpus
// ENTIER par le serveur ; seule la liste est paginée (« Charger plus »).
const CORPUS_PAGE_SIZE = 200;
// La plus grande page que le serveur sert (CORPUS_PAGE_MAX, api/scenario_store.py) :
// au-dessus il répond 422. Les relectures « des pages déjà affichées » s'y arrêtent.
const CORPUS_PAGE_MAX = 1000;
// La liste n'affiche qu'un extrait du résumé ; le résumé entier est lu au dépliage
// (/documents/{id}) quand l'extrait a été coupé. 200 résumés entiers pesaient 650 Ko
// à chaque ouverture de la page, pour un texte que personne ne lisait replié.
const ABSTRACT_EXCERPT_CHARS = 600;
const pageOf = (shownRows: number) => Math.min(CORPUS_PAGE_MAX, Math.max(CORPUS_PAGE_SIZE, shownRows));
// While a scoring pass runs, its light status is read this often (`pollJob`).
const CORPUS_SCORING_POLL_MS = 4000;
// The pause in typing (or in moving the threshold slider) after which the list is read.
const CORPUS_SEARCH_DEBOUNCE_MS = 300;
// The first page of the corpus kept by the page (lib/scenarioResource.ts), per threshold
// tried ("saved" for the scenario's own).
const CORPUS_KEY = "corpus:";
const corpusKey = (threshold?: number) => `${CORPUS_KEY}${threshold ?? "saved"}`;
// The trained model's live status, while its tab is open.
const MODEL_MONITOR_POLL_MS = 30_000;

/** "Export…" select: the relevant articles as csv, xlsx, ris, bibtex, json or md. */
/** Le MÊME sélecteur de format partout où l'on peut sortir une liste d'articles :
 *  corpus pertinent, cluster, concept, réponse du RAG. Seul `run` change, parce que
 *  seule la SÉLECTION des lignes change : le serveur rend les six mêmes formats avec
 *  les mêmes colonnes. `title` et `disabled` adaptent l'intitulé au sous-ensemble. */
function SubsetExportMenu({
  run, title, disabled = false, compact = false,
}: {
  run: (format: RelevantExportFormat) => Promise<{ blob: Blob; filename: string }>;
  title: string;
  disabled?: boolean;
  compact?: boolean;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const go = async (format: RelevantExportFormat) => {
    setBusy(true); setFailed(false);
    try {
      const { blob, filename } = await run(format);
      downloadBlob(blob, filename);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="flex items-center gap-1.5" title={title}>
      {busy ? <Loader2 size={11} className="animate-spin text-brand-300" /> : <Download size={11} className="text-brand-300" />}
      <select value="" disabled={busy || disabled} aria-label={title}
        onChange={e => { const f = e.target.value as RelevantExportFormat; if (f) void go(f); }}
        className={`rounded-lg border border-brand-500/30 bg-brand-500/10 px-2 text-brand-300 focus:outline-none disabled:opacity-40 ${
          compact ? "py-0.5 text-[9px]" : "py-1 text-[10px]"}`}>
        <option value="">{busy ? t("scenarioDetail.corpus.exporting") : t("scenarioDetail.corpus.exportPlaceholder")}</option>
        {RELEVANT_EXPORT_FORMATS.map(f => (
          <option key={f} value={f}>{t(`scenarioDetail.corpus.exportFormats.${f}`)}</option>
        ))}
      </select>
      {failed && <span className="text-[10px] text-rose-300">{t("scenarioDetail.corpus.exportFailed")}</span>}
    </span>
  );
}

function RelevantExportMenu({ scenarioId, threshold }: { scenarioId: string; threshold?: number }) {
  const { t } = useI18n();
  return (
    <SubsetExportMenu
      title={t("scenarioDetail.corpus.exportRelevant")}
      // Le seuil EN COURS (curseur), pas celui enregistré : sinon le fichier décrivait un
      // autre corpus que le compteur affiché juste à côté.
      run={format => exportRelevantArticles(scenarioId, format, { threshold })}
    />
  );
}

/**
 * L'histogramme des années de publication. Un histogramme, et non une liste de
 * barres triées : l'axe des abscisses est le TEMPS, continu, les années sans
 * article comprises. La liste précédente classait les années par effectif et
 * sautait les trous, si bien qu'un corpus concentré sur cinq ans ressemblait à
 * un corpus étalé sur soixante-dix.
 *
 * Les années hors domaine (0, 9999, saisies erronées) sont déjà écartées côté
 * serveur (1800 ≤ year ≤ année courante).
 */
function YearHistogram({ distribution }: { distribution: { year: number; count: number }[] }) {
  const { t } = useI18n();
  const bars = useMemo(() => {
    const counts = new Map<number, number>();
    for (const d of distribution) {
      if (typeof d.year !== "number" || !Number.isFinite(d.year)) continue;
      counts.set(d.year, (counts.get(d.year) ?? 0) + (d.count ?? 0));
    }
    const years = [...counts.keys()].sort((a, b) => a - b);
    if (!years.length) return [];
    const from = years[0];
    const to = years[years.length - 1];
    // Remplir les années creuses : c'est ce qui fait la différence entre un
    // histogramme et un diagramme en barres.
    const out: { year: number; count: number }[] = [];
    for (let y = from; y <= to; y++) out.push({ year: y, count: counts.get(y) ?? 0 });
    return out;
  }, [distribution]);

  if (!bars.length) {
    return <p className="text-xs text-muted">{t("scenarioDetail.corpus.yearHistogramEmpty")}</p>;
  }

  const max = Math.max(...bars.map(b => b.count), 1);
  const peak = bars.reduce((a, b) => (b.count > a.count ? b : a), bars[0]);
  const from = bars[0].year;
  const to = bars[bars.length - 1].year;
  // Une graduation tous les ~10 ans, plus les deux extrémités : au-delà, les
  // étiquettes se chevauchent dans la colonne étroite.
  const step = bars.length <= 12 ? 1 : bars.length <= 30 ? 5 : 10;
  const labelled = (y: number) => y === from || y === to || y % step === 0;

  return (
    <div className="space-y-2">
      <div className="flex items-baseline justify-between text-[10px] text-muted font-mono">
        <span>
          {t("scenarioDetail.corpus.yearHistogramSpan")
            .replace("{from}", String(from))
            .replace("{to}", String(to))
            .replace("{n}", String(bars.length))}
        </span>
        <span>
          {t("scenarioDetail.corpus.yearHistogramPeak")
            .replace("{n}", peak.count.toLocaleString())
            .replace("{year}", String(peak.year))}
        </span>
      </div>
      {/* Défilement horizontal plutôt que des barres d'un pixel : chaque année
          garde une largeur survolable même sur soixante-dix ans. */}
      <div className="overflow-x-auto pb-1">
        <div className="min-w-full inline-flex flex-col gap-1" style={{ minWidth: `${bars.length * 7}px` }}>
          <div className="flex items-end gap-px h-28">
            {bars.map(b => (
              <div
                key={b.year}
                className="flex-1 min-w-[4px] h-full flex items-end"
                title={t("scenarioDetail.corpus.yearHistogramTooltip")
                  .replace("{year}", String(b.year))
                  .replace("{n}", b.count.toLocaleString())}
              >
                <div
                  className={`w-full rounded-t-sm ${b.count ? "bg-brand-500 hover:bg-brand-300" : "bg-white/5"} transition-colors`}
                  // 2 px minimum pour une année non vide : une barre à zéro pixel
                  // se lit comme une année sans article.
                  style={{ height: b.count ? `${Math.max(2, (b.count / max) * 100)}%` : "2px" }}
                />
              </div>
            ))}
          </div>
          <div className="h-px bg-white/10" />
          <div className="flex gap-px text-[9px] text-faint font-mono">
            {bars.map(b => (
              <div key={b.year} className="flex-1 min-w-[4px] text-center overflow-visible whitespace-nowrap">
                {labelled(b.year) ? <span className="inline-block -rotate-90 origin-center mt-3">{b.year}</span> : null}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Outside papers into the corpus (api/additions.py): the files chosen, one request, and
 *  the report of what each became: added, already there, or not read. */
function AddPapersPanel({ scenarioId, onClose, onAdded }:
  { scenarioId: string; onClose: () => void; onAdded: () => void }) {
  const { t } = useI18n();
  const [files, setFiles] = useState<File[]>([]);
  const [include, setInclude] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<UploadPapersReport | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const fmt = (key: string, vars: Record<string, string | number>) =>
    Object.entries(vars).reduce((s, [k, v]) => s.replace(`{${k}}`, String(v)), t(key));
  const submit = async () => {
    if (!files.length) { setError(t("scenarioDetail.corpus.addPapersNoFile")); return; }
    setBusy(true); setError(null); setReport(null);
    try {
      const r = await uploadScenarioPapers(scenarioId, files, include);
      setReport(r);
      setFiles([]);
      if (inputRef.current) inputRef.current.value = "";
      if (r.totals.added + r.totals.already_in_corpus > 0) onAdded();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const statusKey = (s: string) => s === "added" ? "scenarioDetail.corpus.addPapersStatusAdded"
    : s === "already_in_corpus" ? "scenarioDetail.corpus.addPapersStatusAlready"
    : "scenarioDetail.corpus.addPapersStatusFailed";
  const statusStyle = (s: string) => s === "added" ? "bg-brand-500/15 text-brand-300"
    : s === "already_in_corpus" ? "bg-white/5 text-white/50" : "bg-rose-500/15 text-rose-300";
  return (
    <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold text-brand-200 flex items-center gap-1.5">
            <Upload size={12} />{t("scenarioDetail.corpus.addPapersTitle")}
          </p>
          <p className="text-[11px] text-white/55 leading-relaxed mt-1">
            {fmt("scenarioDetail.corpus.addPapersHelp", { files: 50, mb: 30 })}
          </p>
        </div>
        <button type="button" onClick={onClose} className="text-muted hover:text-white/80"
                title={t("scenarioDetail.corpus.addPapersClose")} aria-label={t("scenarioDetail.corpus.addPapersClose")}>
          <X size={14} />
        </button>
      </div>
      <div className="flex items-center gap-3 flex-wrap">
        <label className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 hover:text-white cursor-pointer">
          <FileText size={11} />{t("scenarioDetail.corpus.addPapersChoose")}
          <input ref={inputRef} type="file" multiple
                 accept=".pdf,.ris,.bib,.bibtex,.nbib,.txt,.csv,.tsv,.xlsx"
                 className="hidden"
                 onChange={e => setFiles(Array.from(e.target.files ?? []))} />
        </label>
        {files.length > 0 && (
          <span className="text-[11px] text-white/50">
            {fmt("scenarioDetail.corpus.addPapersChosen", { n: files.length })}
          </span>
        )}
        <label className="flex items-center gap-1.5 text-[11px] text-white/70 cursor-pointer">
          <input type="checkbox" checked={include} onChange={e => setInclude(e.target.checked)}
                 className="accent-brand-500" />
          {t("scenarioDetail.corpus.addPapersInclude")}
        </label>
        <button type="button" onClick={submit} disabled={busy || files.length === 0}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/15 px-3 py-1.5 text-[11px] font-semibold text-brand-200 hover:bg-brand-500/25 transition disabled:opacity-50">
          {busy ? <Loader2 size={11} className="animate-spin" /> : <Plus size={11} />}
          {busy ? t("scenarioDetail.corpus.addPapersBusy")
                : fmt("scenarioDetail.corpus.addPapersSubmit", { n: files.length })}
        </button>
      </div>
      {error && (
        <p className="text-[11px] text-rose-300">{t("scenarioDetail.corpus.addPapersFailed")} : {error}</p>
      )}
      {report && (
        <div className="space-y-1.5 text-[11px]">
          <p className="text-white/80 font-medium">
            {fmt("scenarioDetail.corpus.addPapersDone", {
              added: report.totals.added, newDocs: report.totals.new_documents,
              already: report.totals.already_in_corpus, skipped: report.totals.skipped })}
          </p>
          {report.totals.included > 0 && (
            <p className="text-brand-300">{fmt("scenarioDetail.corpus.addPapersIncluded", { n: report.totals.included })}</p>
          )}
          {report.totals.kept_decision > 0 && (
            <p className="text-white/55">{fmt("scenarioDetail.corpus.addPapersKeptDecision", { n: report.totals.kept_decision })}</p>
          )}
          {report.totals.fulltext_stored > 0 && (
            <p className="text-white/55">{fmt("scenarioDetail.corpus.addPapersFulltext", { n: report.totals.fulltext_stored })}</p>
          )}
          {(report.totals.added + report.totals.already_in_corpus) > 0 && (
            <p className={report.scoring_started ? "text-white/55" : "text-gold-300/80"}>
              {t(report.scoring_started ? "scenarioDetail.corpus.addPapersScoring" : "scenarioDetail.corpus.addPapersNoScoring")}
            </p>
          )}
          {report.files.filter(f => f.error).map(f => (
            <p key={f.name} className="text-rose-300/80">
              {fmt("scenarioDetail.corpus.addPapersFileError", { file: f.name, error: f.error ?? "" })}
            </p>
          ))}
          {report.articles.length > 0 && (
            <ul className="max-h-48 overflow-y-auto space-y-1 pt-1 border-t border-white/5">
              {report.articles.map((a, i) => (
                <li key={`${a.id ?? "x"}-${i}`} className="flex items-start gap-2 text-white/70">
                  <span className={`shrink-0 rounded px-1.5 py-0.5 text-[9px] font-medium ${statusStyle(a.status)}`}>
                    {t(statusKey(a.status))}
                  </span>
                  <span className="min-w-0">
                    {a.title}{a.year ? ` (${a.year})` : ""}
                    {a.metadata_from && (
                      <span className="text-faint"> · {t(a.metadata_from === "crossref"
                        ? "scenarioDetail.corpus.addPapersFromCrossref" : "scenarioDetail.corpus.addPapersFromText")}</span>
                    )}
                    {a.error && <span className="text-rose-300/80"> · {a.error}</span>}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** The decisions of a review screened elsewhere (api/review_import.py): preview first, so
 *  what it would do is on screen before anything is written, then apply, then undo. */
function ImportDecisionsPanel({ scenarioId, onClose, onApplied }:
  { scenarioId: string; onClose: () => void; onApplied: () => void }) {
  const { t } = useI18n();
  const [file, setFile] = useState<File | null>(null);
  const [overwrite, setOverwrite] = useState(false);
  const [busy, setBusy] = useState<"preview" | "apply" | "undo" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [report, setReport] = useState<ImportDecisionsReport | null>(null);
  const [result, setResult] = useState<ImportDecisionsResult | null>(null);
  const [undone, setUndone] = useState<number | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const K = (k: string) => `scenarioDetail.corpus.${k}`;
  const fmt = (k: string, vars: Record<string, string | number>) =>
    Object.entries(vars).reduce((s, [n, v]) => s.replace(`{${n}}`, String(v)), t(K(k)));
  const pairs = (m?: Record<string, string>) =>
    Object.entries(m ?? {}).map(([f, c]) => `${f} = ${c}`).join(", ");
  // The mapping a model proposed is sent back only when the file carried no readable one:
  // confirming it is the person's act, not the model's.
  const mappingToUse = report?.unreadable || !report?.mapping?.decision
    ? report?.suggested_mapping : undefined;
  const run = async (what: "preview" | "apply") => {
    if (!file) return;
    setBusy(what); setError(null); setUndone(null);
    try {
      if (what === "preview") {
        setResult(null);
        setReport(await previewDecisions(scenarioId, file));
      } else {
        const r = await importDecisions(scenarioId, file, { overwrite, mapping: mappingToUse });
        setResult(r);
        if (r.applied + r.added > 0) onApplied();
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const undo = async () => {
    setBusy("undo"); setError(null);
    try {
      const r = await undoDecisionImport(scenarioId);
      setUndone(r.restored); setResult(null); onApplied();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const c = report?.counts ?? {};
  const line = (key: string, n: number, cls: string) =>
    n > 0 ? <p className={cls}>{fmt(key, { n })}</p> : null;
  return (
    <div className="rounded-2xl border border-violet-500/20 bg-violet-500/5 px-4 py-3 space-y-3">
      <div className="flex items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold text-violet-200 flex items-center gap-1.5">
            <ClipboardList size={12} />{t(K("importTitle"))}
          </p>
          <p className="text-[11px] text-white/55 leading-relaxed mt-1 max-w-[760px]">{t(K("importHelp"))}</p>
        </div>
        <button type="button" onClick={onClose} className="text-muted hover:text-white/80" aria-label={t("common.close")}>
          <X size={14} />
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 hover:text-white cursor-pointer">
          <Table2 size={11} />{t(K("importChoose"))}
          <input ref={inputRef} type="file" accept=".csv,.tsv,.xlsx,.ris,.bib,.bibtex,.nbib,.txt"
            className="hidden"
            onChange={(e) => { setFile(e.target.files?.[0] ?? null); setReport(null); setResult(null); }} />
        </label>
        {file && <span className="text-[11px] text-white/50">{file.name}</span>}
        <button type="button" onClick={() => void run("preview")} disabled={!file || busy !== null}
          className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/75 hover:bg-white/10 transition disabled:opacity-50">
          {busy === "preview" ? <Loader2 size={11} className="animate-spin" /> : <Search size={11} />}
          {busy === "preview" ? t(K("importBusy")) : t(K("importPreview"))}
        </button>
        <button type="button" onClick={() => void run("apply")} disabled={!report || busy !== null || !!report?.unreadable}
          className="flex items-center gap-1.5 rounded-xl border border-violet-500/30 bg-violet-500/15 px-3 py-1.5 text-[11px] font-semibold text-violet-200 hover:bg-violet-500/25 transition disabled:opacity-50">
          {busy === "apply" ? <Loader2 size={11} className="animate-spin" /> : <CheckCircle2 size={11} />}
          {busy === "apply" ? t(K("importApplying")) : t(K("importApply"))}
        </button>
        <label className="flex items-center gap-1.5 text-[11px] text-white/60 cursor-pointer">
          <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)}
            className="accent-violet-500" />
          {t(K("importOverwrite"))}
        </label>
        <button type="button" onClick={() => void undo()} disabled={busy !== null}
          className="text-[11px] text-muted underline underline-offset-2 hover:text-white/70 disabled:opacity-50">
          {busy === "undo" ? <Loader2 size={11} className="animate-spin inline" /> : t(K("importUndo"))}
        </button>
      </div>
      {error && <p className="text-[11px] text-rose-300">{t(K("importFailed"))} : {error}</p>}
      {undone != null && <p className="text-[11px] text-brand-300">{fmt("importUndone", { n: undone })}</p>}
      {report && (
        <div className="space-y-1 text-[11px]">
          {report.unreadable ? (
            <>
              <p className="text-gold-300/90">{fmt("importUnreadable", { error: report.unreadable })}</p>
              <p className="text-muted">{fmt("importHeader", { columns: report.header.join(", ") })}</p>
              {Object.keys(report.suggested_mapping ?? {}).length > 0 && (
                <p className="text-brand-300">{fmt("importMappingSuggested", { pairs: pairs(report.suggested_mapping) })}</p>
              )}
            </>
          ) : (
            <>
              <p className="text-white/50">{fmt("importMappingRead", { pairs: pairs(report.mapping) })}</p>
              {line("importWouldApply", c.apply ?? 0, "text-white/80 font-medium")}
              {line("importWouldAdd", c.add_and_include ?? 0, "text-brand-300")}
              {line("importAlready", c.already ?? 0, "text-white/50")}
              {line("importConflicts", c.conflict ?? 0, "text-gold-300/90")}
              {line("importNoDecision", c.no_decision ?? 0, "text-muted")}
              {line("importNotInCorpus", c.not_in_corpus ?? 0, "text-muted")}
            </>
          )}
        </div>
      )}
      {result && (
        <div className="space-y-1 text-[11px]">
          <p className="text-brand-300 font-medium">
            {fmt("importDone", { applied: result.applied, added: result.added })}
          </p>
          {(result.counts.conflict ?? 0) > 0 && (
            <p className="text-gold-300/90">{fmt("importConflicts", { n: result.counts.conflict })}</p>
          )}
          {result.conflicts.length > 0 && (
            <ul className="max-h-40 overflow-y-auto space-y-0.5 text-white/60">
              {result.conflicts.slice(0, 50).map((r) => (
                <li key={r.id ?? r.title}>
                  {r.title} <span className="text-faint">({r.current_status} → {r.decision})</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** The search row of the corpus list: the field, the "relevant only" filter, the count of
 *  matches and "clear" (WP-26, audit A8-12). It holds the text being typed and hands it to the
 *  list once typing pauses, so that a keystroke renders this row and nothing else: it drew
 *  the whole section and its 200 rows again on every character. */
const CorpusSearchBar = React.memo(function CorpusSearchBar({
  query, onQuery, searching, relevantOnly, onToggleRelevant, matches, filtersOn, onClear,
}: {
  /** The text the list is filtered by. */
  query: string;
  onQuery: (q: string) => void;
  searching: boolean;
  relevantOnly: boolean;
  onToggleRelevant: () => void;
  matches: string | null;
  /** A filter other than the text is on (relevant only, without abstract). */
  filtersOn: boolean;
  onClear: () => void;
}) {
  const { t } = useI18n();
  const [draft, setDraft] = useState(query);
  // What this row handed to the list last. The list changing it itself ("clear") resets
  // the field; the list taking what was handed changes nothing.
  const [sent, setSent] = useState(query);
  if (query !== sent) {
    setSent(query);
    setDraft(query);
  }
  useEffect(() => {
    if (draft === sent) return;
    const tid = setTimeout(() => { setSent(draft); onQuery(draft); }, CORPUS_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(tid);
  }, [draft, sent, onQuery]);
  return (
    <div className="flex items-center gap-2 flex-wrap">
      <div className="relative flex-1 min-w-[220px]">
        <Search size={12} aria-hidden="true" className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
        <input
          type="search"
          value={draft}
          onChange={e => setDraft(e.target.value)}
          placeholder={t("scenarioDetail.corpus.searchPlaceholder")}
          aria-label={t("scenarioDetail.corpus.searchPlaceholder")}
          className="w-full rounded-xl border border-white/10 bg-white/5 pl-8 pr-8 py-2 text-xs text-white placeholder:text-faint focus:border-brand-500/40 focus:outline-none"
        />
        {(searching || draft !== sent) && (
          <Loader2 size={12} className="absolute right-3 top-1/2 -translate-y-1/2 animate-spin text-brand-400" />
        )}
      </div>
      <button
        type="button"
        onClick={onToggleRelevant}
        aria-pressed={relevantOnly}
        title={t("scenarioDetail.corpus.searchRelevantOnlyHint")}
        className={`rounded-xl border px-3 py-2 text-[11px] font-medium transition ${
          relevantOnly
            ? "border-gold-400/40 bg-gold-500/15 text-gold-300"
            : "border-white/10 bg-white/5 text-white/50 hover:text-white/80"
        }`}
      >
        {t("scenarioDetail.corpus.searchRelevantOnly")}
      </button>
      {matches != null && (
        <span className="text-[11px] text-muted font-mono">{matches}</span>
      )}
      {(draft || filtersOn) && (
        <button
          type="button"
          onClick={() => { setDraft(""); setSent(""); onClear(); }}
          className="text-[11px] text-muted hover:text-white/70 underline underline-offset-2"
        >
          {t("scenarioDetail.corpus.searchClear")}
        </button>
      )}
    </div>
  );
});

function CorpusSection({ scenarioId, threshold, counts, onUseAsThreshold, onCorpusChanged, refreshNonce }:
  { scenarioId: string; threshold?: number; counts?: CorpusCounts;
    /** Change quand des scores ont été recalculés : la liste se relit sur place, sans
        remonter la section (ce qui perdait la recherche, la page et l'article déplié). */
    refreshNonce?: number;
    onUseAsThreshold?: (kind: "similarity" | "rerank", value: number) => void;
    onCorpusChanged?: () => void }) {
  const { t } = useI18n();
  // Éteint, la carte des scores ne parle que du score sémantique : ni ligne de rerank, ni
  // voyant Cohere, ni « non configuré ».
  const ceOn = useCrossEncoderOn();
  // The list kept by the page for this threshold (lib/scenarioResource.ts): back on the corpus
  // within a minute, it is shown as it was left and nothing is read; later, it is shown at
  // once and read again behind it (audit A8-13).
  const resources = useResourceCache();
  const [kept] = useState(() => resources.peek<ScenarioCorpus>(corpusKey(threshold)));
  const [data, setData] = useState<ScenarioCorpus | null>(kept?.value ?? null);
  const [loading, setLoading] = useState(!kept);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  // The same functions at every render: the rows are memoized (ArticleRow), and a new
  // closure per render drew the 200 rows again on every keystroke and every count (A8-12).
  const onToggle = useCallback((id: number) => setExpandedId((cur) => (cur === id ? null : id)), []);
  const corpusChanged = useRef(onCorpusChanged);
  useEffect(() => { corpusChanged.current = onCorpusChanged; });
  // La carte des scores : lue quand elle est à l'écran, puis toutes les 15 s tant qu'un
  // scoring tourne (rerank_running) et que des articles attendent leur score ; relue quand
  // ce scoring démarre ou finit, quand un recalcul vient de finir (refreshNonce) ou que des
  // articles ont été ajoutés à la main (scoresRefresh). Sans scoring en cours (plafond du
  // jour atteint, scénario en pause), des articles non scorés ne bougent pas : les relire
  // toutes les 15 s coûtait 0,4 à 2 s de base par lecture, jusqu'à minuit.
  const [scoresRefresh, setScoresRefresh] = useState(0);
  const { status: embeddingStatus, anchorRef: scoresAnchorRef } =
    useScoresStatus(scenarioId, data?.rerank_running === true, `${refreshNonce ?? 0}.${scoresRefresh}`);
  // Outside papers (PDF, RIS, BibTeX, nbib, CSV, Excel) added by hand to the corpus.
  const [showAdd, setShowAdd] = useState(false);
  // The decisions of a review already screened elsewhere.
  const [showImport, setShowImport] = useState(false);
  // Recherche DANS le corpus. La liste est paginée côté serveur, donc la recherche
  // l'est aussi : filtrer ici n'aurait cherché que dans les cent articles affichés.
  const [query, setQuery] = useState("");
  const [relevantOnly, setRelevantOnly] = useState(false);
  // Les notices SANS résumé, à part : gardées au corpus, jamais pertinentes sur leur
  // score, elles attendent un relecteur qui les juge sur leur titre.
  const [noAbstractOnly, setNoAbstractOnly] = useState(false);
  const [searching, setSearching] = useState(false);
  const search = useMemo(
    () => ({ ...(query.trim() ? { q: query.trim() } : {}), ...(relevantOnly ? { relevantOnly: true } : {}),
             ...(noAbstractOnly ? { noAbstract: true } : {}) }),
    [query, relevantOnly, noAbstractOnly]);

  const onToggleRelevant = useCallback(() => setRelevantOnly((v) => !v), []);
  const onClearSearch = useCallback(() => { setQuery(""); setRelevantOnly(false); setNoAbstractOnly(false); }, []);

  // Recharge la PREMIÈRE page quand le seuil (curseur) ou la recherche change, avec un
  // léger debounce pour le curseur - une position par pixel ne doit pas faire une requête
  // par pixel. The text typed is debounced by the search bar itself, which hands it over
  // once typing pauses: it is read at once.
  const firstLoad = useRef(true);
  const lastThreshold = useRef(threshold);
  useEffect(() => {
    if (firstLoad.current) { firstLoad.current = false; return; }
    const sliding = lastThreshold.current !== threshold;
    lastThreshold.current = threshold;
    let cancelled = false;   // évite qu'une réponse lente d'un ancien état écrase un plus récent
    setSearching(true);
    const tid = setTimeout(() => {
      fetchScenarioCorpus(scenarioId, {
        limit: CORPUS_PAGE_SIZE, abstractChars: ABSTRACT_EXCERPT_CHARS,
        ...(threshold != null ? { threshold } : {}), ...search,
      })
        .then(d => { if (!cancelled) setData(d); })
        .catch(() => {})
        .finally(() => { if (!cancelled) setSearching(false); });
    }, sliding ? CORPUS_SEARCH_DEBOUNCE_MS : 0);
    return () => { cancelled = true; clearTimeout(tid); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [threshold, search]);

  const firstRead = useRef(true);
  useEffect(() => {
    let alive = true;
    const opening = firstRead.current;
    firstRead.current = false;
    setError(null);
    const opts = { abstractChars: ABSTRACT_EXCERPT_CHARS, ...(threshold != null ? { threshold } : {}) };
    // Opened again on a list the page kept: it is on screen already. Past its freshness, the
    // pages it holds are read again behind it, without a spinner.
    if (opening && kept) {
      if (kept.fresh) return;
      fetchScenarioCorpus(scenarioId, { ...opts, limit: pageOf(kept.value.articles.length) })
        .then((d) => { if (alive) setData(d); })
        .catch(() => { /* the kept list stays */ });
      return () => { alive = false; };
    }
    setLoading(true);
    // The threshold the section is opened with: a threshold being tried at the slider is
    // already the list's, and the first read ignored it until the slider moved again, so
    // the list and its badges described the saved threshold under a different one.
    resources.read(corpusKey(threshold), () => fetchScenarioCorpus(scenarioId, { ...opts, limit: CORPUS_PAGE_SIZE }))
      .then((d) => { if (alive) setData(d); })
      .catch((e) => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId]);

  // The list on screen is the one the page keeps, whenever it is the whole corpus at the saved
  // threshold (no search, no threshold being tried): a decision made on a row, pages loaded,
  // scores read again are there when one comes back to it. `threshold` and `search` are those
  // of the read that brought `data`: both change before it does.
  useEffect(() => {
    if (!data || threshold != null || search.q || search.relevantOnly || search.noAbstract) return;
    resources.put(corpusKey(), data);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  // A decision made on a row is the list's at once (the row's badge reads it), and the
  // counts above the list follow: the "none validated" line, the PRISMA, the strip.
  const onScreened = useCallback((id: number, status: string) => {
    setData((prev) => (prev ? {
      ...prev,
      articles: prev.articles.map((a) => (a.id === id ? { ...a, screening_status: status } : a)),
    } : prev));
    corpusChanged.current?.();
  }, []);

  // Tant qu'un scoring (rerank Cohere) tourne en arrière-plan, les badges de pertinence
  // (⊕ Cohere) et le compteur "auto-sélectionnés" apparaissent en direct, sans refresh
  // manuel. On recharge exactement les pages déjà affichées (même longueur de liste).
  // The pages shown were downloaded again every 4 s whether or not a score had been
  // written, and the first failed read ended it (audit A8-10). The pass's light status is
  // read every 4 s instead (`pollJob`), and the pages only when it has written scores
  // since, then once more at its end.
  const scoringMark = useRef<string | null>(null);
  useEffect(() => {
    if (!data?.rerank_running) { scoringMark.current = null; return; }
    const shown = pageOf(data.articles.length);
    let alive = true;
    let reading = false;
    const reread = () => {
      if (reading) return;
      reading = true;
      fetchScenarioCorpus(scenarioId, { limit: shown, abstractChars: ABSTRACT_EXCERPT_CHARS,
                                        ...(threshold != null ? { threshold } : {}), ...search })
        .then((d) => { if (alive) setData(d); })
        .catch(() => {})
        .finally(() => { reading = false; });
    };
    const job = pollJob({
      intervalMs: CORPUS_SCORING_POLL_MS,
      read: () => getRerankStatus(scenarioId),
      running: (s) => s.status === "running",
      onStatus: (s) => {
        const mark = scoresWrittenMark(s);
        const moved = scoringMark.current !== null && scoringMark.current !== mark;
        scoringMark.current = mark;
        if (moved) reread();
      },
    });
    void job.promise.then((end) => { if (alive && end.kind !== "cancelled") reread(); });
    return () => { alive = false; job.cancel(); };
  }, [data, scenarioId, threshold, search]);

  // Un recalcul de scores vient de finir : relire exactement les pages affichées (le
  // statut d'embedding, dont vit la carte des scores, suit `refreshNonce` de lui-même).
  // Pas de remontage : ce qui est à l'écran reste à l'écran.
  const firstNonce = useRef(true);
  useEffect(() => {
    if (firstNonce.current) { firstNonce.current = false; return; }
    const shown = pageOf(data?.articles.length ?? 0);
    fetchScenarioCorpus(scenarioId, {
      limit: shown, abstractChars: ABSTRACT_EXCERPT_CHARS,
      ...(threshold != null ? { threshold } : {}), ...search,
    }).then(setData).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshNonce]);

  const loadMore = () => {
    if (!data || loadingMore) return;
    setLoadingMore(true);
    fetchScenarioCorpus(scenarioId, {
      limit: CORPUS_PAGE_SIZE, offset: data.articles.length, abstractChars: ABSTRACT_EXCERPT_CHARS,
      pageOnly: true,
      ...(threshold != null ? { threshold } : {}), ...search,
    })
      // Une page suivante demandée avec `pageOnly` ne porte que ses articles : les
      // compteurs et les répartitions de la première restent.
      .then((next) => setData((prev) => (prev ? appendCorpusPage(prev, next) : next)))
      .catch((e) => setError(errorText(e)))
      .finally(() => setLoadingMore(false));
  };

  if (loading) return <LoadingSpinner text={t("scenarioDetail.corpus.loadingCorpus")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorCorpus")} />;
  // LE jeu de compteurs affiché par ce panneau. Les deux viennent de la même requête
  // SQL ; ce qui les distingue est le SEUIL avec lequel ils ont été comptés.
  //
  // La priorité était toujours donnée à ceux de la PAGE, calculés au seuil enregistré.
  // Dès qu'un seuil est en cours d'essai au curseur, la liste, les pastilles et
  // l'export suivent ce seuil pendant que les compteurs du titre restent sur l'ancien :
  // « 201 pertinents » au-dessus d'une liste de 602 articles. Quand la requête portait
  // un seuil, ses propres compteurs l'emportent, puisqu'ils ont été comptés pour lui.
  const n: CorpusCounts = (threshold != null ? data.counts : counts) ?? data.counts ?? counts ?? {
    threshold: data.threshold ?? DEFAULT_SIMILARITY_THRESHOLD,
    total: data.total, above_threshold: data.above_threshold ?? 0,
    below_threshold: data.below_threshold ?? 0, unscored: data.unscored ?? 0,
    scored: data.total - (data.unscored ?? 0), reranked: 0,
    relevant: data.relevant ?? data.above_threshold ?? 0,
    included: 0, excluded: 0, pending: data.total,
    with_fulltext: data.docs_with_fulltext ?? 0, chunkless: 0,
    newly_fetched: data.newly_fetched ?? 0, from_local: data.from_local ?? 0,
    years_covered: 0, journals_count: 0, year_min: null, year_max: null,
  };
  const hasMore = data.articles.length < (data.filtered_total ?? n.total);

  return (
    <div className="space-y-4">
      {/* Bannière avertissement sélection automatique */}
      <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 px-4 py-3 flex items-start gap-3">
        <AlertTriangle size={14} className="text-gold-400 shrink-0 mt-0.5" />
        <div className="text-xs text-gold-200/80 leading-relaxed">
          <strong className="text-gold-300">{t("scenarioDetail.corpus.autoSelectionTitle")}</strong>{t("scenarioDetail.corpus.autoSelectionBody1")} <strong>{t("scenarioDetail.corpus.autoSelectionBody2")}</strong> {t("scenarioDetail.corpus.autoSelectionBody3")}
        </div>
      </div>

      {/* Scores de pertinence = le classement AFFICHÉ (calculé en ligne pendant le
          scoring). L'indexation RAG (Assistant) vit désormais dans l'onglet
          « Assistant IA », pas ici : elle n'affecte pas ce classement. Le point d'ancrage
          est toujours rendu : c'est lui qui dit quand la carte entre dans l'écran. */}
      <div ref={scoresAnchorRef} data-testid="scores-card-anchor">
      {embeddingStatus && (() => {
        // « 441 / 433 articles scorés » : les deux nombres venaient de deux requêtes,
        // d'où un numérateur plus grand que son dénominateur. Un seul objet désormais.
        // Les notices sans résumé ne se scorent pas (jugées sur leur titre) : hors du
        // dénominateur, sinon la ligne ne serait jamais complète.
        const noAbstract = embeddingStatus.counts?.no_abstract ?? embeddingStatus.ranking?.no_abstract ?? 0;
        const total = embeddingStatus.counts?.total != null
          ? Math.max(0, embeddingStatus.counts.total - noAbstract)
          : embeddingStatus.ranking?.total ?? Math.max(0, (embeddingStatus.corpus_total ?? 0) - noAbstract);
        const scored = embeddingStatus.counts?.scored ?? embeddingStatus.ranking?.scored ?? 0;
        const reranked = embeddingStatus.ranking?.reranked ?? embeddingStatus.counts?.reranked ?? 0;
        const rerankScorable = embeddingStatus.ranking?.rerank_scorable ?? total;
        // Ce que l'API d'embedding ne parvient plus à scorer, et ce qui attend vraiment.
        const scoreFailed = embeddingStatus.ranking?.failed ?? 0;
        const scoreFailedReason = embeddingStatus.ranking?.failed_reason ?? null;
        const waiting = Math.max(0, total - scored - scoreFailed);
        const semanticReady = embeddingStatus.score_availability.semantic;
        const cohereReady = embeddingStatus.score_availability.cohere;
        const coherePartial = embeddingStatus.score_availability.cohere_partial ?? false;
        const cohereConfigured = embeddingStatus.score_availability.cohere_configured ?? false;
        // Voyant tri-état : vert (prêt) / ambre (en cours ou partiel) / gris (indisponible).
        type S = 'on' | 'pending' | 'off';
        const dot = (s: S) => s === 'on' ? 'bg-brand-400' : s === 'pending' ? 'bg-gold-400' : 'bg-white/20';
        const txt = (s: S) => s === 'on' ? 'text-forest-400' : s === 'pending' ? 'text-gold-300' : 'text-faint';
        const semanticState: S = semanticReady ? 'on' : (scored > 0 ? 'pending' : 'off');
        const cohereState: S = cohereReady ? 'on' : (cohereConfigured ? 'pending' : 'off');
        // Les deux scores, chacun avec SON compte. Le compte affiché était celui de la
        // similarité seule (« 15660 / 15660 scorés ») à côté d'un voyant Cohere vert, pour
        // 100 articles rerankés sur 15 660 : la carte disait « tout est classé » quand le
        // panneau du seuil, juste au-dessus, disait le contraire.
        const cohereSuffix = cohereState === 'off' ? t("scenarioDetail.corpus.cohereNotConfigured")
          : coherePartial ? t("scenarioDetail.corpus.coherePartial")
          : cohereState === 'pending' ? t("scenarioDetail.corpus.cohereWaiting") : '';
        return (
          <div className="rounded-2xl border border-white/10 bg-white/3 px-4 py-3">
            <div className="space-y-1.5">
              <div className="flex items-center gap-2">
                {semanticReady ? <CheckCircle2 size={14} className="text-forest-400" />
                  : <Loader2 size={14} className="text-gold-400 animate-spin" />}
                <span className={`text-xs font-semibold ${semanticReady ? 'text-forest-300' : 'text-gold-300'}`}>
                  {t("scenarioDetail.corpus.relevanceScores")}
                </span>
              </div>
              <p className="text-[11px] text-white/70">
                {t("scenarioDetail.corpus.semanticLine")
                  .replace("{scored}", scored.toLocaleString())
                  .replace("{total}", total.toLocaleString())}
                {/* Ce qui manque n'est pas forcément « en cours » : un article que l'API
                    d'embedding refuse ou omet ne sera pas sauvé par un passage de plus.
                    Les deux comptes sont distingués, sinon cinq articles perdus se
                    lisaient comme un scoring qui tourne encore, des jours après. */}
                {!semanticReady && waiting > 0 && ` · ${waiting.toLocaleString()} ${t("scenarioDetail.corpus.inProgressSuffix")}`}
              </p>
              {scoreFailed > 0 && (
                <p className="text-[11px] text-gold-300/90" title={scoreFailedReason ?? undefined}>
                  {t("scenarioDetail.corpus.scoreFailedLine").replace("{n}", scoreFailed.toLocaleString())}
                  {scoreFailedReason ? ` (${scoreFailedReason})` : ""}
                </p>
              )}
              {ceOn && cohereConfigured && (
                <p className={`text-[11px] ${cohereReady ? 'text-white/70' : 'text-gold-300/90'}`}>
                  {t("scenarioDetail.corpus.rerankLine")
                    .replace("{reranked}", reranked.toLocaleString())
                    .replace("{scorable}", rerankScorable.toLocaleString())}
                </p>
              )}
              <div className="flex items-center gap-3 flex-wrap">
                <span title={t("scenarioDetail.corpus.semanticTooltip")}
                  className={`text-[10px] flex items-center gap-1 ${txt(semanticState)}`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${dot(semanticState)}`} />
                  {t("scenarioDetail.corpus.semantic")}{semanticState === 'pending' ? t("scenarioDetail.corpus.semanticInProgress") : ''}
                </span>
                {ceOn && (
                  <span title={t("scenarioDetail.corpus.cohereTooltip")}
                    className={`text-[10px] flex items-center gap-1 ${txt(cohereState)}`}>
                    <span className={`h-1.5 w-1.5 rounded-full ${dot(cohereState)}`} />
                    {t("scenarioDetail.corpus.cohere")}{cohereSuffix}
                  </span>
                )}
              </div>
            </div>
          </div>
        );
      })()}
      </div>
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
      {/* Liste des articles.

          `n` : LE jeu de compteurs de la page (api/scenario_store.py : scenario_counts),
          celui qu'affiche aussi le bandeau. Un seul instantané pour tous les panneaux :
          ce titre annonçait 449 articles pendant que le bandeau en annonçait 433, chacun
          ayant interrogé la base à son propre instant. À défaut (corpus ouvert seul), on
          retombe sur les compteurs que /corpus porte lui-même, issus de la même requête. */}
      <div className="lg:col-span-2 space-y-4">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <SectionHeader
            icon={<FileText size={14} className="text-brand-400" />}
            title={`${t("scenarioDetail.corpus.corpusTitlePrefix")} (${n.total.toLocaleString()} ${t("scenarioDetail.corpus.corpusTitleArticles")})`}
            // « Aucun validé par un relecteur » était affiché sans condition, y compris
            // sur un corpus dont des articles portent un badge « inclus » juste dessous.
            // Then it read only the page on screen: 300 decisions beyond the first hundred
            // rows still said "none validated". The counts are the whole corpus's; the page
            // speaks too, for a decision made here before the counts are read again.
            subtitle={(n.included ?? 0) + (n.excluded ?? 0) > 0
                || data.articles.some(a => a.screening_status === "included" || a.screening_status === "excluded")
              ? t("scenarioDetail.corpus.corpusSubtitle")
              : t("scenarioDetail.corpus.corpusSubtitleNoneValidated")}
          />
          {/* Un seul bloc de badges. Les deux derniers vivaient dans une branche
              `above_threshold === undefined` que le serveur ne produit jamais (il renvoie
              toujours un entier) : l'avertissement « N non scorés, scoring en cours »
              était donc inatteignable, et le seuil paraissait définitif pendant que le
              scoring tournait encore. */}
          <div className="flex items-center gap-2 flex-wrap">
            <span className="rounded-full bg-brand-500/15 border border-brand-500/30 px-3 py-1 text-[10px] font-semibold text-brand-300">
              {n.above_threshold.toLocaleString()} {t("scenarioDetail.corpus.aboveThreshold")}
            </span>
            {/* Le badge ci-dessus compte les SCORES. Depuis qu'on peut restreindre la
                portée, des articles au-dessus du seuil peuvent être hors périmètre, et
                « 291 au-dessus du seuil » se lisait comme « 291 alimentent les analyses »
                alors qu'elles en lisaient 190. Le vrai nombre vient du serveur : le
                déduire d'une soustraction oubliait les articles repêchés sous le seuil. */}
            {n.relevant !== n.above_threshold && (
              <span className="rounded-full bg-gold-400/10 border border-gold-400/30 px-3 py-1 text-[10px] font-semibold text-gold-300">
                {t("scenarioDetail.corpus.relevantUsed").replace("{n}", n.relevant.toLocaleString())}
              </span>
            )}
            {n.below_threshold > 0 && (
              <span className="rounded-full bg-white/5 border border-white/10 px-3 py-1 text-[10px] text-muted">
                {n.below_threshold.toLocaleString()} {t("scenarioDetail.corpus.belowThresholdKept")}
              </span>
            )}
            {n.unscored > 0 && (
              <span className="rounded-full bg-gold-500/10 border border-gold-500/30 px-3 py-1 text-[10px] text-gold-300 flex items-center gap-1">
                {data.rerank_running && <Loader2 size={9} className="animate-spin" />}
                {n.unscored.toLocaleString()} {t("scenarioDetail.corpus.unscored")}{data.rerank_running ? t("scenarioDetail.corpus.scoringInProgress") : ''}
              </span>
            )}
            {/* Les notices sans résumé ne sont pas « non scorées » : elles ne le seront
                jamais. Elles ont leur pastille, qui les liste pour les juger sur leur titre. */}
            {(n.no_abstract ?? data.no_abstract ?? 0) > 0 && (
              <button
                type="button"
                onClick={() => setNoAbstractOnly(v => !v)}
                aria-pressed={noAbstractOnly}
                title={t("scenarioDetail.corpus.noAbstractHint")}
                className={`rounded-full border px-3 py-1 text-[10px] transition ${
                  noAbstractOnly
                    ? "bg-gold-500/15 border-gold-400/40 text-gold-300"
                    : "bg-white/5 border-white/15 text-white/55 hover:text-white/80"
                }`}
              >
                {t("scenarioDetail.corpus.noAbstractChip")
                  .replace("{n}", (n.no_abstract ?? data.no_abstract ?? 0).toLocaleString())}
              </button>
            )}
            <RelevantExportMenu scenarioId={scenarioId} threshold={threshold} />
            <button
              type="button"
              onClick={() => setShowAdd(v => !v)}
              aria-pressed={showAdd}
              title={t("scenarioDetail.corpus.addPapersTitle")}
              className={`flex items-center gap-1 rounded-full border px-3 py-1 text-[10px] font-semibold transition ${
                showAdd
                  ? "bg-brand-500/20 border-brand-500/40 text-brand-200"
                  : "bg-brand-500/10 border-brand-500/30 text-brand-300 hover:bg-brand-500/20"
              }`}
            >
              <Upload size={10} />{t("scenarioDetail.corpus.addPapers")}
            </button>
            {/* Les décisions d'une revue déjà screenée ailleurs : lues dans les colonnes de
                son export, jamais devinées, et annulables. */}
            <button
              type="button"
              onClick={() => setShowImport(v => !v)}
              aria-pressed={showImport}
              title={t("scenarioDetail.corpus.importTitle")}
              className={`flex items-center gap-1 rounded-full border px-3 py-1 text-[10px] font-semibold transition ${
                showImport
                  ? "bg-violet-500/20 border-violet-500/40 text-violet-200"
                  : "bg-violet-500/10 border-violet-500/30 text-violet-300 hover:bg-violet-500/20"
              }`}
            >
              <ClipboardList size={10} />{t("scenarioDetail.corpus.importDecisions")}
            </button>
          </div>
        </div>

        {showImport && (
          <ImportDecisionsPanel
            scenarioId={scenarioId}
            onClose={() => setShowImport(false)}
            onApplied={() => {
              const shown = pageOf(data.articles.length);
              fetchScenarioCorpus(scenarioId, { limit: shown, abstractChars: ABSTRACT_EXCERPT_CHARS,
                                                ...(threshold != null ? { threshold } : {}), ...search })
                .then(setData)
                .catch(() => {});
              onCorpusChanged?.();
            }}
          />
        )}

        {/* Des articles que la recherche ne peut pas atteindre (une base non interrogée,
            un PDF sur le bureau) : déposés ici, ils rejoignent le corpus, y restent aux
            recherches suivantes, et sont scorés comme les autres. */}
        {showAdd && (
          <AddPapersPanel
            scenarioId={scenarioId}
            onClose={() => setShowAdd(false)}
            onAdded={() => {
              const shown = pageOf(data.articles.length);
              fetchScenarioCorpus(scenarioId, { limit: shown, abstractChars: ABSTRACT_EXCERPT_CHARS,
                                                ...(threshold != null ? { threshold } : {}), ...search })
                .then(setData)
                .catch(() => {});
              setScoresRefresh((n) => n + 1);
              onCorpusChanged?.();
            }}
          />
        )}

        {/* Chercher DANS le corpus. La recherche est faite en base, sur tout le corpus :
            la liste n'affiche que cent articles à la fois, et un filtre posé sur ce qui
            est affiché n'aurait cherché que là-dedans. */}
        <CorpusSearchBar
          query={query} onQuery={setQuery} searching={searching}
          relevantOnly={relevantOnly} onToggleRelevant={onToggleRelevant}
          matches={data.filtered_total != null
            ? t("scenarioDetail.corpus.searchMatches")
                .replace("{n}", data.filtered_total.toLocaleString())
                .replace("{total}", n.total.toLocaleString())
            : null}
          filtersOn={relevantOnly || noAbstractOnly} onClear={onClearSearch} />
        {typeof data.from_local === "number" && (
          <p className="text-[11px] text-muted"
             title={t("scenarioDetail.corpus.fromLocalTooltip")}>
            {data.from_local.toLocaleString()} {t("scenarioDetail.corpus.alreadyInLocal")} · {(data.newly_fetched ?? 0).toLocaleString()} {t("scenarioDetail.corpus.fetchedForScenario")}
          </p>
        )}
        <div className="space-y-3">
          {data.articles.length > 0 ? data.articles.map((article) => (
            <ArticleRow
              key={article.id}
              article={article}
              scenarioId={scenarioId}
              threshold={data.threshold ?? threshold ?? DEFAULT_SIMILARITY_THRESHOLD}
              isExpanded={expandedId === article.id}
              onToggle={onToggle}
              onUseAsThreshold={onUseAsThreshold}
              onScreeningChange={onScreened}
            />
          )) : (
            <p className="text-xs text-faint italic">{t("scenarioDetail.corpus.noArticles")}</p>
          )}
          {data.articles.length > 0 && (
            <div className="flex items-center justify-between gap-3 pt-1 text-[11px] text-muted">
              {/* Les deux nombres comptent la VUE : pendant une recherche dans le corpus,
                  « 200 sur 6 031 » et « charger 200 de plus » parlaient du corpus entier
                  alors que la liste n'en retenait que 37. */}
              <span>
                {t("scenarioDetail.corpus.showing")
                  .replace("{shown}", data.articles.length.toLocaleString())
                  .replace("{total}", (data.filtered_total ?? data.total).toLocaleString())}
              </span>
              {hasMore && (
                <button
                  type="button"
                  onClick={loadMore}
                  disabled={loadingMore}
                  className="flex items-center gap-1.5 rounded-xl border border-brand-500/20 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
                >
                  {loadingMore ? <Loader2 size={11} className="animate-spin" /> : <ChevronDown size={11} />}
                  {t("scenarioDetail.corpus.loadMore").replace("{n}", String(Math.min(CORPUS_PAGE_SIZE,
                    (data.filtered_total ?? data.total) - data.articles.length)))}
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Distribution et stats. Les SOURCES d'abord : elles disent d'où vient le
          corpus, c'est la première question posée devant une liste d'articles.
          La distribution par année vient ensuite. */}
      <div className="space-y-6">
        {/* Sources */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Database size={14} className="text-brand-400" />}
            title={t("scenarioDetail.corpus.literatureSources")}
          />
          <div className="space-y-2 text-xs">
            {data.source_distribution.map((item) => (
              <div key={item.source} className="flex items-center gap-3">
                <span className="w-20 text-white/50 uppercase font-mono tracking-wider">{item.source}</span>
                <div className="flex-1 h-2 bg-white/5 rounded-full overflow-hidden">
                  <div
                    className="h-full bg-brand-500 rounded-full"
                    style={{ width: `${(item.count / data.total) * 100}%` }}
                  />
                </div>
                <span className="w-6 text-right text-white/70 font-mono">{item.count}</span>
              </div>
            ))}
          </div>
        </div>

        {/* Années */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Globe size={14} className="text-brand-400" />}
            title={t("scenarioDetail.corpus.distributionByYear")}
          />
          <YearHistogram distribution={data.year_distribution} />
        </div>
      </div>
    </div>
    </div>
  );
}

/** One article of the corpus list. Memoized (WP-26, audit A8-12): the list hands it the same
 *  callbacks at every render, and the counts poll or a keystroke in the search no longer draw
 *  the 200 rows again; a row renders again when its article, its threshold or its open state
 *  changes. `onToggle` receives the article's id. */
export const ArticleRow = React.memo(function ArticleRow({
  article,
  scenarioId,
  threshold,
  isExpanded,
  onToggle,
  onScreeningChange,
  onUseAsThreshold,
}: {
  article: CorpusArticle;
  scenarioId: string;
  /** Seuil RÉEL du scénario : le badge de similarité s'allume au-dessus de CE seuil,
      pas d'une constante. Avec un seuil déplacé à 0.60, un article à 0.50 était mis en
      avant alors que le corpus pertinent l'exclut. */
  threshold: number;
  isExpanded: boolean;
  /** « Couper ici » : porter le seuil exactement au score de CET article, qui reste donc
      le dernier gardé (la porte compare avec >=). Le curseur ne peut pas viser 0.4226,
      et le lire sur un article que l'on veut garder est la façon dont on choisit
      vraiment un seuil. */
  onUseAsThreshold?: (kind: "similarity" | "rerank", value: number) => void;
  onToggle: (articleId: number) => void;
  onScreeningChange?: (id: number, status: string) => void;
}) {
  const { t } = useI18n();
  const detailsId = React.useId();
  // Le score de rerank d'un article, même stocké, ne s'affiche que cross-encoder allumé.
  const ceOn = useCrossEncoderOn();
  // The badge is the article's, as the list holds it: it was a copy taken when the row first
  // drew, so a list read again (a decision imported, made by another reviewer, undone)
  // showed the new status in the counts and the old one on the row. A decision made here
  // reaches the list through `onScreeningChange`, and the row follows it from there.
  const screeningStatus: string = article.screening_status ?? 'pending';
  const [exclusionReason, setExclusionReason] = React.useState('');
  const [screeningNotes, setScreeningNotes] = React.useState('');
  const screening = useAction(async (status: 'included' | 'excluded' | 'pending') => {
    await screenArticle(scenarioId, article.id, status, exclusionReason || undefined, screeningNotes || undefined);
    onScreeningChange?.(article.id, status);
  });
  const screeningLoading = screening.busy;
  const [pico, setPico] = React.useState<PicoData | null>(null);
  const [picoLoading, setPicoLoading] = React.useState(false);
  const [picoLoaded, setPicoLoaded] = React.useState(false);
  // La liste ne porte qu'un extrait du résumé (abstract_cut) : le résumé entier est lu
  // au dépliage, une fois, et seulement s'il manque quelque chose.
  const [fullAbstract, setFullAbstract] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!isExpanded || !article.abstract_cut || fullAbstract != null) return;
    let alive = true;
    fetchDocumentDetail(article.id)
      .then((d) => { if (alive && d.document.abstract) setFullAbstract(d.document.abstract); })
      .catch(() => { /* l'extrait reste affiché */ });
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isExpanded, article.id, article.abstract_cut]);
  const abstractShown = fullAbstract ?? article.abstract;

  // A refused decision (no key, a key revoked, the article gone) is said in the row: it went
  // to the console, and the buttons came back as if it had been saved.
  const handleScreen = (status: 'included' | 'excluded' | 'pending') => {
    if (status === 'excluded' && !exclusionReason) return;
    void screening.run(status);
  };

  const loadPico = async () => {
    if (picoLoaded) return;
    setPicoLoading(true);
    try {
      const res = await fetchArticlePico(scenarioId, article.id);
      setPico(res.pico);
      setPicoLoaded(true);
    } catch (e) {
      console.error('PICO error:', e);
    } finally {
      setPicoLoading(false);
    }
  };

  React.useEffect(() => {
    if (isExpanded && !picoLoaded) loadPico();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- on opening only: picoLoaded guards a second read, and loadPico is a new function at every render
  }, [isExpanded]);

  const statusBadge = {
    included: 'bg-brand-500/20 text-brand-300 border border-brand-500/30',
    excluded: 'bg-rose-500/20 text-rose-300 border border-rose-500/30',
    pending: 'bg-gold-500/10 text-gold-400 border border-gold-500/20',
  }[screeningStatus] ?? 'bg-white/5 text-white/50 border border-white/10';

  const statusLabel = { included: t("scenarioDetail.articleRow.statusIncluded"), excluded: t("scenarioDetail.articleRow.statusExcluded"), pending: t("scenarioDetail.articleRow.statusPending") }[screeningStatus] ?? screeningStatus;

  return (
    <div className={`rounded-2xl border transition overflow-hidden ${
      screeningStatus === 'included' ? 'border-brand-500/20 bg-brand-500/3' :
      screeningStatus === 'excluded' ? 'border-rose-500/15 bg-rose-500/3 opacity-60' :
      'border-white/5 bg-white/2 hover:bg-white/3'
    }`}>
      {/* The whole header opens the row for a mouse. It holds buttons of its own (the
          scores), so it cannot be one: the keyboard and a screen reader use the chevron
          button at its end, named by the article and saying whether it is open. */}
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- a mouse shortcut for the chevron button below */}
      <div onClick={() => onToggle(article.id)} className="p-4 flex items-start gap-3 cursor-pointer">
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="rounded bg-white/5 px-1.5 py-0.5 text-[10px] font-mono text-white/50 uppercase tracking-wider">
              {article.source}
            </span>
            {article.year && (
              <span className="text-[10px] font-mono text-faint">{article.year}</span>
            )}
            {article.has_fulltext && (
              <span className="rounded-full bg-brand-500/10 border border-brand-500/20 px-2 py-0.5 text-[9px] text-brand-300 font-medium">
                {t("scenarioDetail.articleRow.fulltext")}
              </span>
            )}
            {/* Sans résumé : gardée au corpus, à juger sur son titre, jamais retenue sur un score. */}
            {article.has_abstract === false && (
              <span className="rounded-full bg-gold-500/10 border border-gold-500/25 px-2 py-0.5 text-[9px] text-gold-300 font-medium"
                    title={t("scenarioDetail.articleRow.noAbstractTooltip")}>
                {t("scenarioDetail.articleRow.noAbstract")}
              </span>
            )}
            {/* Score de PERTINENCE (Cohere) = celui qui détermine le classement,
                affiché en premier pour que l'ordre soit lisible. Cross-encoder éteint, il
                ne décide plus rien, et ne s'affiche pas. */}
            {ceOn && article.rerank_score !== undefined && article.rerank_score !== null && (
              <button
                type="button"
                disabled={!onUseAsThreshold}
                onClick={e => { e.stopPropagation(); onUseAsThreshold?.("rerank", article.rerank_score as number); }}
                className="rounded-full px-2 py-0.5 text-[9px] font-medium bg-violet-500/15 border border-violet-500/30 text-violet-300 enabled:hover:bg-violet-500/30 transition"
                title={onUseAsThreshold
                  ? t("scenarioDetail.articleRow.cutHereRerank")
                  : t("scenarioDetail.articleRow.rerankTooltip")}>
                ⊕ {article.rerank_score.toFixed(3)}
              </button>
            )}
            {article.similarity_score !== undefined && article.similarity_score !== null && (
              <button
                type="button"
                disabled={!onUseAsThreshold}
                onClick={e => { e.stopPropagation(); onUseAsThreshold?.("similarity", article.similarity_score as number); }}
                className={`rounded-full px-2 py-0.5 text-[9px] font-medium transition ${
                  article.similarity_score >= threshold
                    ? 'bg-brand-500/15 border border-brand-500/30 text-brand-300 enabled:hover:bg-brand-500/30'
                    : 'bg-white/5 border border-white/10 text-faint enabled:hover:bg-white/10'
                }`}
                title={onUseAsThreshold
                  ? t("scenarioDetail.articleRow.cutHereSimilarity")
                  : t("scenarioDetail.articleRow.similarityTooltip")}>
                ◎ {article.similarity_score.toFixed(3)}
              </button>
            )}
            <span className={`rounded-full px-2 py-0.5 text-[9px] font-medium ${statusBadge}`}>
              {statusLabel}
            </span>
          </div>
          <h4 className="text-sm font-semibold text-white mt-1.5 leading-5">{article.title}</h4>
          {/* La liste complète des auteurs quand l'article est déplié : elle n'était
              lisible nulle part. */}
          {article.authors && (
            <p className={`text-xs text-faint mt-1 ${isExpanded ? "" : "truncate"}`} title={article.authors}>{article.authors}</p>
          )}
        </div>
        <button type="button" className="text-faint hover:text-white shrink-0 mt-1"
          aria-expanded={isExpanded} aria-controls={isExpanded ? detailsId : undefined}
          aria-label={t(isExpanded ? "a11y.collapseArticle" : "a11y.expandArticle").replace("{title}", article.title)}>
          {isExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
        </button>
      </div>

      {isExpanded && (
        <div id={detailsId} className="border-t border-white/5 bg-white/1 p-4 text-xs space-y-4">
          {/* Screening PRISMA : Interface avancée */}
          <div className="rounded-xl border border-white/8 bg-white/3 p-3 space-y-3">
            <h5 className="text-[10px] font-semibold text-white/50 uppercase tracking-wider flex items-center gap-1">
              <CheckCircle2 size={10} />{t("scenarioDetail.articleRow.screeningDecision")}
            </h5>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor={`${detailsId}-reason`} className="block text-[10px] text-muted mb-1">{t("scenarioDetail.articleRow.exclusionReasonLabel")}</label>
                <select
                  id={`${detailsId}-reason`}
                  value={exclusionReason}
                  onChange={(e) => { e.stopPropagation(); setExclusionReason(e.target.value); }}
                  onClick={(e) => e.stopPropagation()}
                  className="w-full rounded-lg border border-white/10 bg-forest-950/80 px-2.5 py-1.5 text-xs text-white outline-none focus:border-brand-400"
                >
                  <option value="">{t("scenarioDetail.articleRow.selectReason")}</option>
                  <option value="wrong-population">{t("scenarioDetail.articleRow.reasonWrongPopulation")}</option>
                  <option value="wrong-intervention">{t("scenarioDetail.articleRow.reasonWrongIntervention")}</option>
                  <option value="wrong-outcome">{t("scenarioDetail.articleRow.reasonWrongOutcome")}</option>
                  <option value="no-fulltext">{t("scenarioDetail.articleRow.reasonNoFulltext")}</option>
                  <option value="duplicate">{t("scenarioDetail.articleRow.reasonDuplicate")}</option>
                  <option value="other">{t("scenarioDetail.articleRow.reasonOther")}</option>
                </select>
              </div>
              <div>
                <label htmlFor={`${detailsId}-notes`} className="block text-[10px] text-muted mb-1">{t("scenarioDetail.articleRow.screeningNotesLabel")}</label>
                <input
                  id={`${detailsId}-notes`}
                  value={screeningNotes}
                  onChange={(e) => { e.stopPropagation(); setScreeningNotes(e.target.value); }}
                  onClick={(e) => e.stopPropagation()}
                  placeholder={t("scenarioDetail.articleRow.screeningNotesPlaceholder")}
                  className="w-full rounded-lg border border-white/10 bg-forest-950/80 px-2.5 py-1.5 text-xs text-white outline-none focus:border-brand-400"
                />
              </div>
            </div>
            {screeningLoading ? (
              <div className="flex items-center gap-2 text-muted text-xs">
                <Loader2 size={12} className="animate-spin" />{t("scenarioDetail.articleRow.saving")}
              </div>
            ) : (
              <div className="flex items-center gap-2 flex-wrap">
                <button
                  onClick={(e) => { e.stopPropagation(); handleScreen('excluded'); }}
                  disabled={!exclusionReason}
                  aria-pressed={screeningStatus === 'excluded'}
                  className={`flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                    screeningStatus === 'excluded'
                      ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
                      : 'border-rose-500/30 bg-rose-500/10 hover:bg-rose-500/20 text-rose-300 disabled:opacity-40 disabled:cursor-not-allowed'
                  }`}
                >
                  <AlertCircle size={11} />{t("scenarioDetail.articleRow.excludeArticle")}
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); handleScreen('included'); }}
                  aria-pressed={screeningStatus === 'included'}
                  className={`flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                    screeningStatus === 'included'
                      ? 'border-brand-500/50 bg-brand-500/20 text-brand-200'
                      : 'border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300'
                  }`}
                >
                  <CheckCircle2 size={11} />{t("scenarioDetail.articleRow.includeInFinalCorpus")}
                </button>
                <button
                  onClick={(e) => { e.stopPropagation(); handleScreen('pending'); }}
                  aria-pressed={screeningStatus === 'pending'}
                  className={`flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold transition ${
                    screeningStatus === 'pending'
                      ? 'border-gold-500/30 bg-gold-500/15 text-gold-300'
                      : 'border-white/10 bg-white/5 hover:bg-white/10 text-white/50'
                  }`}
                >
                  {t("scenarioDetail.articleRow.pending")}
                </button>
              </div>
            )}
            {screening.error && (
              <ActionError className="block"
                error={t("scenarioDetail.articleRow.screenFailed").replace("{reason}", screening.error)} />
            )}
          </div>

          {/* PICO */}
          {picoLoading ? (
            <div className="flex items-center gap-2 text-faint">
              <Loader2 size={12} className="animate-spin" />
              <span>{t("scenarioDetail.articleRow.loadingPico")}</span>
            </div>
          ) : pico ? (
            <div className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2">
              <p className="text-[10px] font-semibold text-white/50 uppercase tracking-wider flex items-center gap-1">
                <Microscope size={10} />PICO
                {pico.pico_confidence != null && (
                  <span className="ml-auto font-mono text-faint">{t("scenarioDetail.articleRow.confidence")} {Math.round(pico.pico_confidence * 100)}%</span>
                )}
              </p>
              <div className="grid grid-cols-2 gap-2">
                {[['P', t("scenarioDetail.articleRow.populationLabel"), pico.P], ['I', t("scenarioDetail.articleRow.interventionLabel"), pico.I], ['C', t("scenarioDetail.articleRow.comparatorLabel"), pico.C], ['O', t("scenarioDetail.articleRow.outcomeLabel"), pico.O]].map(([key, label, val]) => val && (
                  <div key={key} className="rounded-lg bg-white/3 border border-white/5 p-2">
                    <span className="text-[9px] font-bold text-brand-400 uppercase">{key} : {label}</span>
                    <p className="text-white/70 mt-0.5 leading-4">{val as string}</p>
                  </div>
                ))}
              </div>
              {pico.study_design && (
                <p className="text-[10px] text-faint">{t("scenarioDetail.articleRow.studyType")} <span className="text-white/70">{pico.study_design}</span></p>
              )}
            </div>
          ) : picoLoaded ? (
            <p className="text-[10px] text-faint italic">{t("scenarioDetail.articleRow.picoNotExtracted")}</p>
          ) : null}

          {abstractShown && (
            <div>
              <p className="font-semibold text-white/50 mb-1">{t("scenarioDetail.articleRow.abstract")}</p>
              <p className="text-white/70 leading-5">{abstractShown}</p>
            </div>
          )}
          <div className="flex items-center gap-4 flex-wrap text-white/50 font-mono text-[10px] pt-1">
            {article.journal && <span>{t("scenarioDetail.articleRow.journal")} <span className="text-white/70">{article.journal}</span></span>}
            {article.doi && (
              <span>
                DOI:{" "}
                <a
                  href={`https://doi.org/${article.doi}`}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-brand-400 hover:underline"
                >
                  {article.doi}
                </a>
              </span>
            )}
            {article.url && (
              <a
                href={article.url}
                target="_blank"
                rel="noopener noreferrer"
                className="flex items-center gap-1 text-brand-400 hover:underline"
              >
                {t("scenarioDetail.articleRow.directLink")} <ExternalLink size={10} />
              </a>
            )}
            {article.country && (
              <span className="text-[10px] text-faint border border-white/5 rounded px-1.5 py-0.5">
                <Globe size={9} className="inline mr-0.5" />{article.country}
              </span>
            )}
            {article.keywords && (
              <div className="flex flex-wrap gap-1">
                <MoreList items={article.keywords.split(",").filter(kw => kw.trim())} initial={5}
                  buttonClassName="text-[10px] text-brand-300/80 hover:text-brand-300 px-1"
                  render={(kw, i) => (
                    <span key={i} className="text-[10px] text-faint bg-forest-800/50 px-1 rounded">
                      #{kw.trim()}
                    </span>
                  )} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
});

// ─── Section: Clustering UMAP & HDBSCAN (ENRICHI) ──────────────────────────────

function ClusteringSection({ scenarioId }: { scenarioId: string }) {
  // `lang` est une dépendance du chargement : les résumés de clusters sont servis dans
  // la langue demandée (régénérés côté serveur si le cache est dans l'autre langue).
  const { t, lang } = useI18n();
  const [data, setData] = useState<ScenarioClustering | null>(null);
  const [loading, setLoading] = useState(false);
  const [polling, setPolling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedCluster, setSelectedCluster] = useState<number | null>(null);
  // Les groupes cochés sont ceux qu'on GARDE : c'est le sens de la case, et c'est aussi
  // ce que l'API attend (`clusters` = la sélection retenue, le reste sort).
  const [keptClusters, setKeptClusters] = useState<Set<number>>(new Set());
  const pollRef = useRef<PollHandle<unknown> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      pollRef.current.cancel();
      pollRef.current = null;
    }
    setPolling(false);
  }, []);

  // Whether clusters are on screen: a read again for a change of language keeps them there,
  // and keeps the cluster open, instead of giving way to the spinner (WP-26, audit A8-11).
  const shown = useRef(false);
  const handleResult = useCallback((result: ScenarioClustering, keepSelection = false) => {
    setData(result);
    shown.current = true;
    if (result.clusters && result.clusters.length > 0) {
      const firstDense = result.clusters.find((c: any) => !c.is_noise);
      const first = firstDense ? firstDense.cluster_id : result.clusters[0].cluster_id;
      setSelectedCluster((prev) => (keepSelection && prev != null
        && result.clusters.some((c) => c.cluster_id === prev) ? prev : first));
    }
  }, []);

  // `force`: the "Recompute" button, which now computes again instead of reading the cache.
  const load = useCallback(async (force = false) => {
    const quiet = !force && shown.current;
    if (!quiet) setLoading(true);
    setError(null);
    stopPolling();
    try {
      const result = await fetchScenarioClustering(scenarioId, undefined, { forceRefresh: force });
      // Si le backend répond "running", démarrer le polling
      if ((result as any).status === "running") {
        setLoading(false);
        setPolling(true);
        setData(result);
        // ── Le sondage a une FIN, et ce n'est pas un plafond ─────────────────
        // Il s'arrête quand le serveur ne dit plus « en cours » : résultat (y compris à
        // zéro cluster), erreur, ou job disparu après un redémarrage (« not_started »).
        // Il s'arrêtait aussi au bout de 15 minutes en annonçant « n'a pas abouti,
        // relancez », pendant que le calcul continuait : il ralentit maintenant au lieu
        // de s'arrêter, et ne lâche qu'après plusieurs erreurs réseau de suite, en disant
        // que le calcul continue sans doute sur le serveur.
        const h = pollJob({
          intervalMs: 5000,
          read: () => fetchScenarioClusteringStatus(scenarioId),
          running: s => s.status === "running",
        });
        pollRef.current = h as PollHandle<unknown>;
        h.promise.then(out => {
          if (out.kind === "cancelled") return;
          stopPolling();
          if (out.kind === "lost") { setError(t("scenarioDetail.clustering.pollTimedOut")); return; }
          const status = out.status;
          if (status.status === "done") {
            handleResult(status);      // y compris un résultat à zéro cluster
          } else if (status.status === "error") {
            setError(status.error || t("scenarioDetail.clustering.errorClustering"));
          } else {
            // Plus de job et rien en cache : l'API a redémarré pendant le calcul.
            setError(t("scenarioDetail.clustering.interrupted"));
          }
        });
      } else {
        handleResult(result, quiet);
        setLoading(false);
      }
    } catch (e) {
      setError(errorText(e));
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- lang: a change of language reads the clusters again, in that language (lib/api.ts sends it)
  }, [scenarioId, lang, stopPolling, handleResult, t]);

  useEffect(() => {
    load();
    return () => stopPolling();
  }, [load, stopPolling]);

  const activeClusterData = data?.clusters.find((c) => c.cluster_id === selectedCluster);

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-5">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <SectionHeader
          icon={<Layers size={14} className="text-brand-400" />}
          title={t("scenarioDetail.clustering.title")}
          subtitle={t("scenarioDetail.clustering.subtitle")}
        />
        {/* A forced computation pays the cluster summaries again: the server asks the key
            for it, and the button is off without one. */}
        <button
          onClick={() => load(true)}
          disabled={loading || polling || !hasApiKey()}
          title={hasApiKey() ? undefined : t("scenarioDetail.clustering.needsKey")}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/20 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
        >
          <RotateCcw size={11} className={loading ? "animate-spin" : ""} />
          {loading ? t("scenarioDetail.clustering.calculating") : t("scenarioDetail.clustering.recalculate")}
        </button>
      </div>

      {(loading || polling) && (
        <LoadingSpinner text={polling
          ? t("scenarioDetail.clustering.pollingText")
          : t("scenarioDetail.clustering.startingText")
        } />
      )}
      {error && <ErrorBox message={error} />}

      {data && !loading && (
        <>
          {/* Ce clustering n'est plus effacé quand le corpus bouge : ses résumés coûtent
              un appel de modèle par groupe. Il est donc servi, et il doit dire qu'il
              décrit l'ensemble d'avant. */}
          {data.stale && <StaleNote builtAt={data.built_at} movedAt={data.corpus_moved_at} />}
          {data.message && (
            <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 px-3 py-2.5 text-xs text-gold-300">
              <Info size={12} className="inline mr-1.5 shrink-0" />
              {data.message}
            </div>
          )}

          {data.clusters && data.clusters.length > 0 && (
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
              {/* Carte UMAP 2D (SVG) */}
              <div className="lg:col-span-1 space-y-4">
                <div className="rounded-2xl border border-white/5 bg-white/2 p-4 flex flex-col gap-3">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-gold-400">
                    {t(data.projection?.method === "pca" ? "scenarioDetail.clustering.pcaProjection" : "scenarioDetail.clustering.umapProjection")}
                  </span>
                  <p className="text-[10px] text-muted leading-4">{t("scenarioDetail.clustering.umapCaption")}</p>
                  {(() => {
                    // The map says how it was drawn when UMAP did not draw it (WP-19).
                    const note = projectionNote(data.projection);
                    return note && (
                      <p role="note" className="text-[10px] text-amber-300/80 leading-4">
                        {Object.entries(note.vars).reduce((acc, [k, v]) => acc.replace(`{${k}}`, v.toLocaleString()),
                          t(`scenarioDetail.clustering.${note.key}`))}
                      </p>
                    );
                  })()}
                  <div className="w-full bg-[rgb(var(--surface))] rounded-xl border border-white/5 overflow-hidden">
                    <UmapScatterPlot clusters={data.clusters} selectedCluster={selectedCluster} onSelectCluster={setSelectedCluster}/>
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-faint font-mono">
                    <span>← {data.projection?.method === "pca" ? "PCA" : "UMAP"} dim 1 →</span>
                    <span>
                      {data.n_docs} {t("scenarioDetail.clustering.articles")} · {data.n_clusters} {t("scenarioDetail.clustering.articlesClustersSeparator")}
                      {data.n_docs_total != null && data.n_docs_total > data.n_docs && (
                        <> · {t("scenarioDetail.clustering.docsCapped")
                          .replace("{n}", data.n_docs.toLocaleString())
                          .replace("{total}", data.n_docs_total.toLocaleString())}</>
                      )}
                      {!!data.n_docs_no_vector && (
                        <> · {t("scenarioDetail.clustering.docsNoVector").replace("{n}", data.n_docs_no_vector.toLocaleString())}</>
                      )}
                      {data.points_total != null && data.points_shown != null && data.points_shown < data.points_total && (
                        <> · {t("scenarioDetail.clustering.pointsSampled")
                          .replace("{shown}", data.points_shown.toLocaleString())
                          .replace("{total}", data.points_total.toLocaleString())}</>
                      )}
                    </span>
                  </div>
                </div>

                {/* Sélecteur de cluster de gauche */}
                <div className="space-y-2">
                  <span className="text-[10px] font-bold uppercase tracking-wider text-white/50 block px-1">{t("scenarioDetail.clustering.selectGroup")}</span>
                  <div className="space-y-1 max-h-64 overflow-y-auto pr-1">
                    {data.clusters.map((c) => (
                      <div
                        key={c.cluster_id}
                        className={`w-full rounded-xl px-3 py-2 text-xs transition flex items-center justify-between border gap-2 ${
                          selectedCluster === c.cluster_id
                            ? "border-brand-500/30 bg-brand-500/10 text-brand-300"
                            : "border-transparent text-white/50 hover:text-white hover:bg-white/3"
                        }`}
                      >
                        {/* Cocher = garder ce groupe dans le corpus ; cliquer le nom =
                            l'afficher. Deux gestes distincts sur la même ligne. */}
                        <input
                          type="checkbox"
                          aria-label={c.cluster_name}
                          checked={keptClusters.has(c.cluster_id)}
                          onChange={e => setKeptClusters(prev => {
                            const next = new Set(prev);
                            if (e.target.checked) next.add(c.cluster_id); else next.delete(c.cluster_id);
                            return next;
                          })}
                          className="accent-brand-500 shrink-0"
                        />
                        <button onClick={() => setSelectedCluster(c.cluster_id)}
                          className="flex-1 text-left flex items-center justify-between gap-2 min-w-0">
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className="h-2 w-2 rounded-full shrink-0"
                              style={{ backgroundColor: getClusterColor(c.cluster_id, c.is_noise) }}
                            />
                            <span className="font-medium truncate">{c.cluster_name}</span>
                          </div>
                          <span className="text-[10px] font-mono opacity-70 bg-white/5 rounded px-1.5 py-0.5 shrink-0">{c.n_docs} {t("scenarioDetail.clustering.articles")}</span>
                        </button>
                      </div>
                    ))}
                  </div>
                  <SubsetNarrowPanel
                    scenarioId={scenarioId}
                    selection={{ clusters: [...keptClusters].sort((a, b) => a - b) }}
                    enabled={keptClusters.size > 0}
                    onApplied={() => { setKeptClusters(new Set()); load(); }}
                  />
                </div>
              </div>

              {/* Détails du cluster sélectionné */}
              <div className="lg:col-span-2 space-y-6">
                {activeClusterData && (
                  <div className="rounded-3xl border border-white/5 bg-white/2 p-5 space-y-5">
                    {/* En-tête */}
                    <div className="flex items-center justify-between flex-wrap gap-2 border-b border-white/5 pb-4">
                      <div className="flex items-center gap-3">
                        <span
                          className="h-3.5 w-3.5 rounded-full border border-white/10"
                          style={{ backgroundColor: getClusterColor(activeClusterData.cluster_id, activeClusterData.is_noise) }}
                        />
                        <div>
                          <h4 className="text-sm font-bold text-white uppercase tracking-wider">{activeClusterData.cluster_name}</h4>
                          <p className="text-xs text-white/50 mt-0.5">{activeClusterData.n_docs} {t("scenarioDetail.clustering.denseArticlesInGroup")}</p>
                        </div>
                      </div>
                      {/* La liste des articles DE CE GROUPE, dans les mêmes formats que
                          le corpus. Le fichier rappelle que le clustering est une
                          projection plafonnée, pas le corpus entier. */}
                      <SubsetExportMenu
                        title={t("scenarioDetail.clustering.exportCluster")}
                        run={format => exportClusterArticles(
                          scenarioId, activeClusterData.cluster_id, format, { lang })}
                      />
                    </div>

                    {/* Résumé clinique LLM */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-1.5 text-xs font-semibold text-brand-300 uppercase tracking-wider">
                        <Brain size={13} />
                        {t("scenarioDetail.clustering.groupSynthesis")}
                      </div>
                      <div className="rounded-2xl border border-brand-500/15 bg-brand-500/5 p-4 text-xs text-white/80 leading-6 italic">
                        "{activeClusterData.summary}"
                      </div>
                    </div>

                    {/* Mots-clés TF-IDF */}
                    <div className="space-y-2">
                      <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.clustering.topKeywords")}</p>
                      <div className="flex flex-wrap gap-1.5">
                        {activeClusterData.top_words.map((w, i) => (
                          <span
                            key={i}
                            className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[10px] text-white/70 font-mono"
                          >
                            {w}
                          </span>
                        ))}
                      </div>
                    </div>

                    {/* Article représentatif (peut être absent pour un petit cluster) */}
                    {activeClusterData.representative_doc && (
                      <div className="space-y-2 border-t border-white/5 pt-4">
                        <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.clustering.representativeArticle")}</p>
                        <div className="rounded-xl border border-white/5 bg-white/3 p-3">
                          <div className="flex items-center gap-1.5 text-[10px] text-faint font-mono">
                            <span>ID: #{activeClusterData.representative_doc.id}</span>
                            {activeClusterData.representative_doc.year && <span>• {activeClusterData.representative_doc.year}</span>}
                            {activeClusterData.representative_doc.journal && <span>• {activeClusterData.representative_doc.journal}</span>}
                          </div>
                          <h5 className="text-xs font-semibold text-white mt-1.5 leading-5">{activeClusterData.representative_doc.title}</h5>
                        </div>
                      </div>
                    )}
                  </div>
                )}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// Palette de couleurs pour les clusters
const CLUSTER_VIVID = [
  "#34d399","#38bdf8","#a78bfa","#fbbf24","#f472b6","#60a5fa","#2dd4bf","#c084fc","#fb7185",
];
/** Restreindre le corpus à une sélection de groupes ou de concepts.
 *
 * Trois choses doivent être dites avant qu'on clique, et aucune n'est cosmétique :
 * combien d'articles restent, combien sortent, et combien la sélection ne sait PAS juger.
 * Ce dernier nombre est celui qui trompe : le clustering est plafonné et la carte des
 * concepts ne couvre que les articles dont les concepts ont été extraits, donc sur un gros
 * corpus une sélection « garder ces deux groupes » ne dit rien de milliers d'articles. Ils
 * sont gardés par défaut ; les exclure est une case à cocher, jamais un effet de bord. */
function SubsetNarrowPanel({ scenarioId, selection, enabled, onApplied }: {
  scenarioId: string;
  selection: SubsetSelection;
  enabled: boolean;
  onApplied: () => void;
}) {
  const { t } = useI18n();
  const [plan, setPlan] = React.useState<SubsetPlan | null>(null);
  const [state, setState] = React.useState<SubsetState | null>(null);
  const [dropUnjudged, setDropUnjudged] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const key = JSON.stringify(selection);

  const refreshState = React.useCallback(() => {
    fetchScenarioSubsetState(scenarioId).then(setState).catch(() => {});
  }, [scenarioId]);
  React.useEffect(() => { refreshState(); }, [refreshState]);

  React.useEffect(() => {
    if (!enabled) { setPlan(null); setError(null); return; }
    let live = true;
    setError(null);
    previewScenarioSubset(scenarioId, { ...selection, unassigned: dropUnjudged ? "exclude" : "keep" })
      .then(p => { if (live) setPlan(p); })
      .catch(e => { if (live) { setPlan(null); setError(errorText(e, t("scenarioDetail.subset.error"))); } });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId, key, dropUnjudged, enabled, t]);

  const apply = async () => {
    if (!plan || plan.exclude === 0) return;
    setBusy(true);
    setError(null);
    try {
      await applyScenarioSubset(scenarioId, { ...selection, unassigned: dropUnjudged ? "exclude" : "keep" });
      setPlan(null);
      refreshState();
      onApplied();
    } catch (e) {
      setError(errorText(e, t("scenarioDetail.subset.error")));
    }
    setBusy(false);
  };

  const undo = async () => {
    setBusy(true);
    setError(null);
    try {
      await undoScenarioSubset(scenarioId);
      refreshState();
      onApplied();
    } catch (e) {
      setError(errorText(e, t("scenarioDetail.subset.error")));
    }
    setBusy(false);
  };

  return (
    <div className="rounded-xl border border-white/8 bg-white/5 px-3 py-2.5 space-y-2 text-[11px]">
      <div className="flex items-center gap-1.5 font-medium text-white/70">
        <Sliders size={11} className="text-brand-400" />
        {t("scenarioDetail.subset.title")}
      </div>

      {state?.narrowed && (
        <div className="rounded-lg border border-gold-400/20 bg-gold-400/5 px-2 py-1.5 space-y-1">
          <p className="text-gold-300/90">
            {t("scenarioDetail.subset.inForce").replace("{n}", state.excluded_by_scope.toLocaleString())}
          </p>
          {state.steps.map(s => (
            <p key={s.reason} className="text-[10px] text-muted truncate" title={s.reason}>
              {s.articles.toLocaleString()} · {s.reason}
            </p>
          ))}
          <button onClick={undo} disabled={busy}
            className="rounded-md border border-white/10 bg-white/5 hover:bg-white/10 px-2 py-0.5 text-white/60 hover:text-white/90 transition disabled:opacity-50">
            {t("scenarioDetail.subset.undo")}
          </button>
        </div>
      )}

      {!enabled && <p className="text-faint">{t("scenarioDetail.subset.pickSome")}</p>}
      {error && <p className="text-red-300">{error}</p>}

      {enabled && plan && !error && (
        <>
          <p className="text-white/60">
            {t("scenarioDetail.subset.summary")
              .replace("{keep}", plan.keep.toLocaleString())
              .replace("{relevant}", plan.relevant.toLocaleString())
              .replace("{exclude}", plan.exclude.toLocaleString())}
          </p>
          {plan.undecided > 0 && (
            <label className="flex items-start gap-1.5 text-gold-400/80 cursor-pointer">
              <input type="checkbox" checked={dropUnjudged}
                onChange={e => setDropUnjudged(e.target.checked)}
                className="accent-gold-400 mt-0.5 shrink-0" />
              <span>{t("scenarioDetail.subset.unjudged").replace("{n}", plan.undecided.toLocaleString())}</span>
            </label>
          )}
          <p className="text-[10px] text-faint">{t("scenarioDetail.subset.caveat")}</p>
          <button onClick={apply} disabled={busy || plan.exclude === 0}
            className="flex items-center gap-1 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/20 text-brand-300 px-2.5 py-1 font-medium transition disabled:opacity-40">
            {busy ? <Loader2 size={10} className="animate-spin" /> : <Sliders size={10} />}
            {plan.exclude === 0
              ? t("scenarioDetail.subset.nothingToDo")
              : t("scenarioDetail.subset.apply").replace("{n}", plan.exclude.toLocaleString())}
          </button>
        </>
      )}
    </div>
  );
}

function getClusterColor(clusterId: number, isNoise: boolean, noise = "#94a3b8"): string {
  if (isNoise) return noise;
  return CLUSTER_VIVID[clusterId % CLUSTER_VIVID.length];
}
// Convex hull (gift wrapping)
function convexHull(pts: Array<{x:number;y:number}>): Array<{x:number;y:number}> {
  if (pts.length < 3) return pts;
  const sorted = [...pts].sort((a,b) => a.x-b.x||a.y-b.y);
  const cross = (o:{x:number;y:number},a:{x:number;y:number},b:{x:number;y:number}) =>
    (a.x-o.x)*(b.y-o.y)-(a.y-o.y)*(b.x-o.x);
  const lower: Array<{x:number;y:number}> = [];
  for (const p of sorted) {
    while (lower.length>=2 && cross(lower[lower.length-2],lower[lower.length-1],p)<=0) lower.pop();
    lower.push(p);
  }
  const upper: Array<{x:number;y:number}> = [];
  for (let i=sorted.length-1;i>=0;i--) {
    const p=sorted[i];
    while (upper.length>=2 && cross(upper[upper.length-2],upper[upper.length-1],p)<=0) upper.pop();
    upper.push(p);
  }
  upper.pop(); lower.pop();
  return lower.concat(upper);
}
function expandHull(hull: Array<{x:number;y:number}>, margin: number): Array<{x:number;y:number}> {
  if (!hull.length) return hull;
  const cx=hull.reduce((s,p)=>s+p.x,0)/hull.length;
  const cy=hull.reduce((s,p)=>s+p.y,0)/hull.length;
  return hull.map(p=>{const dx=p.x-cx,dy=p.y-cy,d=Math.sqrt(dx*dx+dy*dy)||1;return{x:p.x+(dx/d)*margin,y:p.y+(dy/d)*margin};});
}
// Scatter plot UMAP moderne avec nuages pastel
function UmapScatterPlot({clusters,selectedCluster,onSelectCluster}:{clusters:ClusterResult[];selectedCluster:number|null;onSelectCluster:(id:number)=>void}) {
  const { t } = useI18n();
  // Le liseré d'un point sélectionné doit contraster avec le fond du graphique, qui
  // suit le thème : blanc sur fond sombre, vert très foncé sur fond clair.
  const chart = chartColors(useResolvedTheme());
  const allPoints: Array<ClusterPoint&{cluster_id:number;is_noise:boolean}>=[];
  clusters.forEach(c=>{if(c.points) c.points.forEach(p=>allPoints.push({...p,cluster_id:c.cluster_id,is_noise:c.is_noise}));});
  if(!allPoints.length) return <span className="text-xs text-muted">{t("scenarioDetail.clustering.noPoint")}</span>;
  const xs=allPoints.map(p=>p.x),ys=allPoints.map(p=>p.y);
  const minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
  const rX=maxX-minX||1,rY=maxY-minY||1;
  const W=420,H=370,PAD=28;
  const sv=(x:number,y:number)=>({cx:PAD+((x-minX)/rX)*(W-2*PAD),cy:H-PAD-((y-minY)/rY)*(H-2*PAD)});
  const hulls: Record<number,string>={};
  clusters.filter(c=>!c.is_noise&&c.points&&c.points.length>=3).forEach(c=>{
    const pts=c.points!.map(p=>{const s=sv(p.x,p.y);return{x:s.cx,y:s.cy};});
    const hull=expandHull(convexHull(pts),16);
    if(hull.length>=3) hulls[c.cluster_id]=hull.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  });
  const pastelColors=["rgba(52,211,153,0.13)","rgba(56,189,248,0.13)","rgba(167,139,250,0.13)","rgba(251,191,36,0.13)","rgba(244,114,182,0.13)","rgba(96,165,250,0.13)","rgba(45,212,191,0.13)","rgba(192,132,252,0.13)","rgba(251,113,133,0.13)"];
  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} className="overflow-visible">
      <defs>
        <filter id="ptglow"><feGaussianBlur stdDeviation="2.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
      </defs>
      {[0.25,0.5,0.75].map(f=>(
        <React.Fragment key={f}>
          <line x1={PAD} y1={PAD+f*(H-2*PAD)} x2={W-PAD} y2={PAD+f*(H-2*PAD)} stroke={chart.ink} strokeOpacity={0.06} strokeDasharray="4,4"/>
          <line x1={PAD+f*(W-2*PAD)} y1={PAD} x2={PAD+f*(W-2*PAD)} y2={H-PAD} stroke={chart.ink} strokeOpacity={0.06} strokeDasharray="4,4"/>
        </React.Fragment>
      ))}
      {Object.entries(hulls).map(([cid,pts])=>{
        const id=parseInt(cid),sel=selectedCluster===id;
        return(<polygon key={`h-${cid}`} points={pts}
          fill={pastelColors[id%pastelColors.length]}
          stroke={getClusterColor(id,false)} strokeWidth={sel?1.5:0.7}
          strokeOpacity={sel?0.55:0.2} strokeDasharray={sel?"none":"5,3"}
          className="transition-all duration-300 cursor-pointer" onClick={()=>onSelectCluster(id)}/>);
      })}
      {allPoints.map(p=>{
        const{cx,cy}=sv(p.x,p.y);
        const sel=selectedCluster===p.cluster_id;
        const col=getClusterColor(p.cluster_id,p.is_noise,chart.noise);
        const r=p.is_noise?2.5:sel?7:4.5;
        return(<g key={p.id} className="cursor-pointer" onClick={()=>onSelectCluster(p.cluster_id)}>
          {sel&&!p.is_noise&&<circle cx={cx} cy={cy} r={r+6} fill={col} opacity={0.14}/>}
          <circle cx={cx} cy={cy} r={r} fill={col}
            opacity={p.is_noise?0.22:sel?1:0.78}
            stroke={sel?chart.ink:p.is_noise?"transparent":col}
            strokeWidth={sel?2:0.5} strokeOpacity={0.5}
            filter={sel?"url(#ptglow)":undefined}
            className="transition-all duration-200">
            <title>{p.title} ({p.year||"?"})</title>
          </circle>
        </g>);
      })}
      {clusters.filter(c=>!c.is_noise&&c.points&&c.points.length>0).map(c=>{
        const pts=c.points!.map(p=>sv(p.x,p.y));
        const mx=pts.reduce((s,p)=>s+p.cx,0)/pts.length;
        const my=pts.reduce((s,p)=>s+p.cy,0)/pts.length;
        const sel=selectedCluster===c.cluster_id;
        return(<text key={`lbl-${c.cluster_id}`} x={mx} y={my} textAnchor="middle" dominantBaseline="middle"
          fontSize="9" fontWeight="700" fill={getClusterColor(c.cluster_id,false)}
          opacity={sel?1:0.5} letterSpacing="0.05em" className="pointer-events-none select-none uppercase">
          {c.cluster_name.replace("Cluster ","C")}
        </text>);
      })}
    </svg>
  );
}
// ─── Section: RAG ─────────────────────────────────────────────────────────────

/**
 * L'historique des questions posées à ce scénario.
 *
 * Une réponse n'est pas un tour de discussion qui défile. Elle porte une portée,
 * une date et des sources, donc elle se relit, se compare à la suivante, s'exporte
 * et peut proposer une mise à jour du scénario. Le panneau sert ces quatre usages
 * et rien d'autre.
 */
const QUESTIONS_PAGE = 50;

function QuestionHistory({ scenarioId, refreshKey, onReask, canAdopt }:
  { scenarioId: string; refreshKey: number; onReask: (q: string) => void; canAdopt: boolean }) {
  const { t, lang } = useI18n();
  const [page, setPage] = useState<ScenarioQuestionsPage | null>(null);
  const [openId, setOpenId] = useState<number | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // Combien de questions la liste montre. Une décision ou une suppression recharge ces
  // N-là, pas les cinquante premières : la liste ne se replie pas sous la main.
  const wantedRef = useRef(QUESTIONS_PAGE);

  const load = useCallback(() => {
    fetchScenarioQuestionsUpTo(scenarioId, wantedRef.current)
      .then(setPage)
      .catch(() => { /* non bloquant */ });
  }, [scenarioId]);
  useEffect(() => { load(); }, [load, refreshKey]);

  const loadMore = () => {
    if (!page || loadingMore) return;
    setLoadingMore(true);
    fetchScenarioQuestions(scenarioId, { limit: QUESTIONS_PAGE, offset: page.items.length })
      .then(next => {
        setPage(prev => (prev ? { ...next, items: [...prev.items, ...next.items] } : next));
        wantedRef.current = page.items.length + next.items.length;
      })
      .catch(() => { /* non bloquant */ })
      .finally(() => setLoadingMore(false));
  };

  // « Posée plusieurs fois » sur TOUTE la liste chargée : le serveur ne le compte que
  // dans la page qu'il rend, et la liste en assemble maintenant plusieurs.
  const repeats = useMemo(() => {
    const counts = new Map<string, number>();
    for (const it of page?.items ?? []) {
      const key = (it.question ?? "").trim().toLowerCase().replace(/\s+/g, " ");
      counts.set(key, (counts.get(key) ?? 0) + 1);
    }
    return counts;
  }, [page]);

  const decide = (qid: number, key: string, decision: "accepted" | "rejected") => {
    setBusy(`${qid}:${key}`);
    decideQuestionProposal(scenarioId, qid, key, decision)
      .then(load)
      .catch(() => { /* non bloquant */ })
      .finally(() => setBusy(null));
  };

  const remove = (qid: number) => {
    setBusy(`del:${qid}`);
    deleteScenarioQuestion(scenarioId, qid)
      .then(load)
      .catch(() => { /* non bloquant */ })
      .finally(() => setBusy(null));
  };

  if (!page || page.total === 0) return null;

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
      <SectionHeader
        icon={<Clock size={14} className="text-brand-400" />}
        title={`${t("scenarioDetail.rag.historyTitle")} (${page.total})`}
        subtitle={t("scenarioDetail.rag.historySubtitle")}
      />
      <div className="space-y-2">
        {page.items.map(q => {
          const open = openId === q.id;
          const pending = (q.proposals ?? []).filter(p => !p.decision);
          return (
            <div key={q.id} className="rounded-2xl border border-white/10 bg-white/2">
              <button
                type="button"
                onClick={() => setOpenId(open ? null : q.id)}
                className="w-full text-left px-4 py-3 flex items-start gap-3"
              >
                <div className="flex-1 min-w-0">
                  <p className="text-sm text-white leading-5">{q.question}</p>
                  <p className="mt-1 text-[11px] text-muted font-mono">
                    {formatDate(q.created_at, lang, DATE_TIME)}
                    {"  ·  "}{q.scope_label}
                    {q.papers_used != null && `  ·  ${q.papers_used.toLocaleString()} ${t("scenarioDetail.rag.historyArticles")}`}
                  </p>
                </div>
                <div className="shrink-0 flex items-center gap-1.5">
                  {(repeats.get((q.question ?? "").trim().toLowerCase().replace(/\s+/g, " ")) ?? 1) > 1 && (
                    <span className="rounded-full border border-brand-500/30 bg-brand-500/10 px-2 py-0.5 text-[10px] text-brand-300"
                          title={t("scenarioDetail.rag.historyRepeatHint")}>
                      {t("scenarioDetail.rag.historyRepeat")}
                    </span>
                  )}
                  {pending.length > 0 && (
                    <span className="rounded-full border border-gold-400/40 bg-gold-500/15 px-2 py-0.5 text-[10px] font-semibold text-gold-300">
                      {t("scenarioDetail.rag.historyProposals").replace("{n}", String(pending.length))}
                    </span>
                  )}
                  {open ? <ChevronUp size={14} className="text-faint" />
                        : <ChevronDown size={14} className="text-faint" />}
                </div>
              </button>
              {open && (
                <div className="px-4 pb-4 space-y-3 border-t border-white/5 pt-3">
                  <p className="text-xs text-white/70 leading-5 whitespace-pre-wrap">{q.answer}</p>

                  {(q.proposals ?? []).length > 0 && (
                    <div className="rounded-xl border border-gold-400/25 bg-gold-500/5 p-3 space-y-2">
                      <p className="text-[10px] font-semibold uppercase tracking-wider text-gold-300">
                        {t("scenarioDetail.rag.proposalsTitle")}
                      </p>
                      <p className="text-[11px] text-muted leading-4">
                        {t(canAdopt
                          ? "scenarioDetail.rag.proposalsHint"
                          : "scenarioDetail.rag.proposalsHintReview")}
                      </p>
                      {(q.proposals ?? []).map(prop => (
                        <div key={prop.key} className="flex items-center gap-2 flex-wrap text-[11px]">
                          <code className="font-mono text-gold-200">{prop.key}</code>
                          <span className="text-white/70 font-semibold">
                            {prop.value}
                            {prop.low != null && prop.high != null && ` (${prop.low}\u2013${prop.high})`}
                            {prop.unit ? ` ${prop.unit}` : ""}
                          </span>
                          <span className="text-faint">
                            {prop.current != null
                              ? t("scenarioDetail.rag.proposalCurrent").replace("{v}", String(prop.current))
                              : t("scenarioDetail.rag.proposalNew")}
                          </span>
                          {prop.decision ? (
                            <span className={`rounded-full border px-2 py-0.5 ${
                              prop.decision === "accepted"
                                ? "border-forest-400/40 bg-forest-500/10 text-forest-300"
                                : "border-white/10 bg-white/5 text-faint"}`}>
                              {prop.decision === "accepted"
                                ? t("scenarioDetail.rag.proposalAccepted")
                                : t("scenarioDetail.rag.proposalRejected")}
                            </span>
                          ) : (
                            <span className="flex items-center gap-1.5">
                              {canAdopt && (
                              <button type="button" disabled={busy === `${q.id}:${prop.key}`}
                                onClick={() => decide(q.id, prop.key, "accepted")}
                                className="rounded-lg border border-forest-400/40 bg-forest-500/10 px-2 py-0.5 text-forest-300 hover:bg-forest-500/20 transition disabled:opacity-50">
                                {t("scenarioDetail.rag.proposalAccept")}
                              </button>
                              )}
                              <button type="button" disabled={busy === `${q.id}:${prop.key}`}
                                onClick={() => decide(q.id, prop.key, "rejected")}
                                className="rounded-lg border border-white/10 px-2 py-0.5 text-muted hover:text-white/70 transition disabled:opacity-50">
                                {t("scenarioDetail.rag.proposalReject")}
                              </button>
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}

                  <div className="flex items-center gap-2 flex-wrap text-[11px]">
                    <button type="button" onClick={() => onReask(q.question)}
                      className="rounded-xl border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 text-brand-300 hover:bg-brand-500/20 transition">
                      {t("scenarioDetail.rag.historyReask")}
                    </button>
                    <span className="text-faint">{t("scenarioDetail.rag.historyExport")}</span>
                    {(["pdf", "docx", "md"] as const).map(fmt => (
                      <KeyedDownloadLink key={fmt} href={questionExportUrl(scenarioId, q.id, fmt)}
                         className="rounded-xl border border-white/10 px-2.5 py-1 text-white/50 hover:text-white hover:bg-white/10 transition font-mono uppercase">
                        {fmt}
                      </KeyedDownloadLink>
                    ))}
                    <button type="button" disabled={busy === `del:${q.id}`}
                      onClick={() => remove(q.id)}
                      className="ml-auto rounded-xl border border-white/10 px-2.5 py-1 text-faint hover:text-rose-300 hover:border-rose-500/25 transition disabled:opacity-50">
                      {t("common.delete")}
                    </button>
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>
      {page.total > page.items.length && (
        <div className="flex items-center justify-between gap-3 text-[11px] text-muted">
          <span>{t("scenarioDetail.rag.historyShownOf")
            .replace("{shown}", page.items.length.toLocaleString())
            .replace("{total}", page.total.toLocaleString())}</span>
          <button type="button" onClick={loadMore} disabled={loadingMore}
            className="flex items-center gap-1.5 rounded-xl border border-brand-500/20 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50">
            {loadingMore ? <Loader2 size={11} className="animate-spin" /> : <ChevronDown size={11} />}
            {t("lists.loadMore").replace("{n}", String(Math.min(QUESTIONS_PAGE, page.total - page.items.length)))}
          </button>
        </div>
      )}
    </div>
  );
}

export function RagSection({ scenarioId, detail }: { scenarioId: string; detail: ScenarioDetail }) {
  const { t, lang } = useI18n();
  const [question, setQuestion] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [streamedText, setStreamedText] = useState("");
  const [sources, setSources] = useState<ScenarioRagResponse['sources']>([]);
  const [meta, setMeta] = useState<RagMeta | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  // La réponse a atteint sa longueur maximale (événement `cut` du flux) : elle est
  // affichée et archivée AVEC cet avertissement, pas comme une réponse complète.
  const [cut, setCut] = useState(false);
  const cancelRef = useRef<(() => void) | null>(null);
  const answerRef = useRef<HTMLDivElement>(null);
  // Le texte, les sources et la méta tels qu'ils sont À LA FIN du flux : les états
  // React correspondants ne sont pas encore à jour quand onDone se déclenche.
  const answerSoFar = useRef("");
  const sourcesSoFar = useRef<ScenarioRagResponse['sources']>([]);
  const metaSoFar = useRef<RagMeta | null>(null);
  const cutSoFar = useRef(false);
  const [historyKey, setHistoryKey] = useState(0);

  // Indexation RAG du corpus : combien de documents l'Assistant peut déjà
  // interroger. Lue quand la carte est à l'écran, puis toutes les 15 s tant que des
  // morceaux restent à vectoriser (elle l'était toutes les 4 s, onglet visible ou non),
  // pour que la couverture se mette à jour sous les yeux de l'utilisateur.
  const { status: embeddingStatus, anchorRef: indexingAnchorRef } =
    useEmbeddingStatus(scenarioId, indexingPending);

  // Abandonner un stream RAG en cours au démontage (navigation hors du scénario) :
  // sinon le reader SSE continue de tourner et appelle setState sur un composant
  // démonté (fuite de connexion + avertissement React).
  useEffect(() => () => { cancelRef.current?.(); }, []);

  const ask = (qText: string) => {
    if (!qText.trim() || streaming) return;
    // Cancel previous
    if (cancelRef.current) cancelRef.current();
    setStreaming(true);
    setStreamedText("");
    setSources([]);
    setMeta(null);
    setError(null);
    setDone(false);
    setCut(false);
    answerSoFar.current = "";
    sourcesSoFar.current = [];
    metaSoFar.current = null;
    cutSoFar.current = false;

    const cancel = askScenarioRagStreamFiltered(scenarioId, qText, {
      onSources: (s) => { sourcesSoFar.current = s; setSources(s); },
      onMeta: (m) => { metaSoFar.current = m; setMeta(m); },
      onCut: () => { cutSoFar.current = true; setCut(true); },
      onToken: (t) => {
        answerSoFar.current += t;
        setStreamedText(prev => prev + t);
        // Auto-scroll
        if (answerRef.current) {
          answerRef.current.scrollTop = answerRef.current.scrollHeight;
        }
      },
      onDone: () => {
        setStreaming(false);
        setDone(true);
        // La réponse est CONSERVÉE avec sa portée, sa date et ses sources : sans
        // cela, elle n'est ni comparable à la prochaine, ni citable, ni vérifiable.
        // Échec silencieux : perdre l'archive ne doit pas effacer la réponse à
        // l'écran.
        saveScenarioQuestion(scenarioId, {
          question: qText,
          // Une réponse coupée garde son avertissement dans l'historique et dans les
          // documents exportés, qui la reprennent telle quelle.
          answer: cutSoFar.current
            ? `${answerSoFar.current}\n\n[${t("scenarioDetail.rag.answerCut")}]`
            : answerSoFar.current,
          lang,
          threshold: metaSoFar.current?.threshold ?? null,
          scope: {},
          sources: sourcesSoFar.current,
          papers_used: metaSoFar.current?.papers_used ?? null,
          papers_retrieved: metaSoFar.current?.papers_retrieved ?? null,
          digest_complete: Boolean(metaSoFar.current?.digest_complete),
        })
          .then(() => setHistoryKey(k => k + 1))
          .catch(() => { /* l'archive est un plus, pas une condition */ });
      },
      onError: (e) => {
        // Une réponse qui finit sur une erreur n'est pas une réponse : le texte reçu jusque-là
        // (un refus du modèle en cours de flux, une coupure) n'est ni archivé ni laissé à
        // l'écran, où il pourrait être copié ou cité. Seule l'erreur reste.
        answerSoFar.current = "";
        cutSoFar.current = false;
        setStreamedText("");
        setCut(false);
        setError(e);
        setStreaming(false);
      },
    });
    cancelRef.current = cancel;
  };

  const reset = () => {
    if (cancelRef.current) cancelRef.current();
    setStreamedText("");
    setSources([]);
    setMeta(null);
    setError(null);
    setDone(false);
    setCut(false);
    setStreaming(false);
    setQuestion("");
  };

  const suggestedQuestions = detail.nl_queries.slice(0, 3);

  return (
    <div className="space-y-4">
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-5">
      <SectionHeader
        icon={<MessageSquare size={14} className="text-brand-400" />}
        title={t("scenarioDetail.rag.title")}
        subtitle={t("scenarioDetail.rag.subtitle")}
      />

      {/* Indexation du corpus pour l'Assistant (RAG) - couverture documentaire.
          Déplacée ici depuis l'onglet Corpus : c'est la fonctionnalité concernée. Le
          point d'ancrage est toujours rendu : il dit quand la carte entre dans l'écran. */}
      <div ref={indexingAnchorRef} data-testid="indexing-card-anchor">
      {embeddingStatus && (() => {
        // Progrès réconcilié AU NIVEAU DOCUMENT (indexés + en cours + abandonnés ==
        // total) : un document dont le résumé et les sections attendent tous deux compte
        // une fois (`docs_pending`), et un document sans vecteur que le worker ne
        // reprendra plus n'est ni indexé ni en cours (`given_up_docs`), pas plus qu'un
        // document que le découpage ne prendra jamais (`chunkless_uncuttable`).
        const { total, uncuttableDocs, pendingChunks, pendingDocs, givenUpDocs, indexedDocs, complete } =
          indexingCoverage(embeddingStatus);
        return (
          <div className={`rounded-2xl border px-4 py-3 flex items-start gap-3 ${complete ? 'border-forest-500/20 bg-forest-500/5' : 'border-gold-500/20 bg-gold-500/5'}`}>
            <div className="shrink-0 mt-0.5">
              {complete ? <CheckCircle2 size={14} className="text-forest-400" />
                : <Loader2 size={14} className="text-gold-400 animate-spin" />}
            </div>
            <div className="flex-1 min-w-0 space-y-1">
              <p className={`text-xs font-semibold ${complete ? 'text-forest-300' : 'text-gold-300'}`}>
                {complete ? t("scenarioDetail.rag.indexingReady") : t("scenarioDetail.rag.indexingInProgress")}
              </p>
              <p className="text-[11px] text-white/70">
                <span className="text-white font-semibold">{indexedDocs}</span> / {total} {t("scenarioDetail.rag.documentsIndexed")}
                {pendingDocs > 0 && ` · ${pendingDocs} ${t("scenarioDetail.rag.docsInProgressSuffix")}`}
                {(embeddingStatus.fulltext?.total_docs ?? 0) > 0 && (
                  <span className="text-muted">{t("scenarioDetail.rag.inFulltextPrefix")}{embeddingStatus.fulltext?.docs_fully_embedded}/{embeddingStatus.fulltext?.total_docs}{t("scenarioDetail.rag.inFulltextSuffix")}</span>
                )}
              </p>
              {givenUpDocs > 0 && (
                <p className="text-[10px] text-gold-300" data-testid="indexing-given-up">
                  {t("scenarioDetail.rag.givenUpDocs").replace("{n}", givenUpDocs.toLocaleString())}
                </p>
              )}
              {uncuttableDocs > 0 && (
                <p className="text-[10px] text-gold-300" data-testid="indexing-uncuttable">{t("scenarioDetail.rag.chunklessWarningPrefix")}{uncuttableDocs}{t("scenarioDetail.rag.chunklessWarningSuffix")}</p>
              )}
              {complete ? (
                <p className="text-[10px] text-forest-400">{t("scenarioDetail.rag.coverageComplete")}</p>
              ) : (
                <p className="text-[10px] text-muted">
                  {t("scenarioDetail.rag.coverageExpandingPrefix")}{pendingChunks > 0 ? `${t("scenarioDetail.rag.chunksRemainingPrefix")}${pendingChunks}${t("scenarioDetail.rag.chunksRemainingSuffix")}` : ''}.
                </p>
              )}
            </div>
          </div>
        );
      })()}
      </div>

      {/* Questions suggérées */}
      {suggestedQuestions.length > 0 && !streamedText && !streaming && (
        <div className="space-y-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.rag.suggestedQuestions")}</p>
          <div className="flex flex-wrap gap-2">
            {suggestedQuestions.map((q, i) => (
              <button
                key={i}
                onClick={() => { setQuestion(q); ask(q); }}
                disabled={streaming}
                className="text-left rounded-xl border border-white/5 bg-white/2 hover:bg-white/5 px-3 py-2 text-xs text-white/70 hover:text-white transition disabled:opacity-50"
              >
                {q}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Zone de saisie */}
      <div className="flex gap-2">
        <input
          type="text"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && ask(question)}
          placeholder={t("scenarioDetail.rag.questionPlaceholder")}
          aria-label={t("scenarioDetail.rag.questionPlaceholder")}
          disabled={streaming}
          className="flex-1 rounded-xl border border-white/10 bg-white/5 px-4 py-2.5 text-xs text-white focus:outline-none focus:border-brand-500/50 transition disabled:opacity-50"
        />
        {streaming ? (
          <button onClick={reset}
            className="rounded-xl bg-rose-500/20 border border-rose-500/30 hover:bg-rose-500/30 text-rose-300 font-semibold px-4 text-xs transition shrink-0"
          >{t("scenarioDetail.rag.stop")}</button>
        ) : (
          <button
            onClick={() => ask(question)}
            disabled={!question.trim()}
            className="rounded-xl bg-brand-500 hover:bg-brand-400 text-forest-950 font-semibold px-4 text-xs transition disabled:opacity-50 shrink-0"
          >{t("scenarioDetail.rag.ask")}</button>
        )}
      </div>

      {error && <ErrorBox message={error} />}

      {(streaming || streamedText) && (
        <div className="grid grid-cols-1 gap-6 lg:grid-cols-3 border-t border-white/5 pt-5">
          {/* Réponse streaming */}
          <div className="lg:col-span-2 space-y-3">
            <div className="flex items-center justify-between">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.rag.answerTitle")}</p>
              {streaming && (
                <div className="flex items-center gap-1.5 text-[10px] text-brand-300">
                  <span className="h-1.5 w-1.5 rounded-full bg-brand-400 animate-pulse"/>
                  {t("scenarioDetail.rag.generating")}
                </div>
              )}
              {done && (
                <button onClick={reset} className="text-[10px] text-faint hover:text-white transition">{t("scenarioDetail.rag.newQuestion")}</button>
              )}
            </div>
            <div
              ref={answerRef}
              className="rounded-2xl border border-white/5 bg-white/2 p-4 text-xs text-white/80 leading-6 whitespace-pre-wrap max-h-[400px] overflow-y-auto"
            >
              {streamedText}
              {streaming && <span className="inline-block w-0.5 h-3 bg-brand-400 animate-pulse ml-0.5 align-middle"/>}
            </div>
            {cut && (
              <p className="mt-2 rounded-xl border border-gold-500/25 bg-gold-500/5 px-3 py-2 text-[11px] text-gold-300">
                {t("scenarioDetail.rag.answerCut")}
              </p>
            )}
            {/* Le nombre d'articles INTERROGÉS et le nombre d'articles CITÉS sont deux
                choses : la ligne annonçait « 2 170 articles utilisés » sous une réponse
                écrite sur une vingtaine d'extraits. Les chiffres de la réponse, eux,
                viennent du portrait du corpus entier, d'où la seconde ligne. */}
            {meta && meta.papers_used > 0 && (
              <div className="mt-2 space-y-0.5 text-[10px] text-muted">
                <p>
                  {meta.papers_used} {t("scenarioDetail.rag.papersSearchedSuffix")} (≥ {meta.threshold})
                </p>
                {/* Ce que la machine a LU de ces articles. Les trois états sont exclusifs
                    et leur somme est le nombre d'articles : un texte intégral porte déjà
                    le titre et le résumé. */}
                <p>
                  {t("scenarioDetail.rag.readAs")
                    .replace("{fulltext}", meta.papers_with_fulltext.toLocaleString())
                    .replace("{abstract}", (meta.papers_abstract_only ?? 0).toLocaleString())
                    .replace("{title}", (meta.papers_title_only ?? 0).toLocaleString())}
                </p>
                {meta.chunks_total ? (
                  <p>
                    {t("scenarioDetail.rag.passagesLine")
                      .replace("{used}", (meta.chunks_used ?? meta.papers_retrieved ?? 0).toLocaleString())
                      .replace("{total}", meta.chunks_total.toLocaleString())}
                  </p>
                ) : null}
                <p className={meta.digest_complete ? "text-faint" : "text-gold-400/70"}>
                  {meta.digest_complete
                    ? t("scenarioDetail.rag.digestCovers")
                    : t("scenarioDetail.rag.digestMissing")}
                </p>
                {meta.digest_complete ? (
                  <p className="text-faint">{t("scenarioDetail.rag.alsoReads")}</p>
                ) : null}
              </div>
            )}
          </div>

          {/* Sources citées */}
          {sources.length > 0 && (
            <div className="space-y-3">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.rag.citedSources")}</p>
                {/* Les articles sur lesquels CETTE réponse s'appuie, citables tels quels.
                    Export générique par identifiants : les sources en portent un. */}
                <SubsetExportMenu
                  compact
                  title={t("scenarioDetail.rag.exportSources")}
                  run={format => exportArticleIds(
                    scenarioId, sources.map(s => s.document_id).filter(Boolean), format,
                    { label: "rag-sources" })}
                />
              </div>
              <div className="space-y-2 max-h-[400px] overflow-y-auto pr-1">
                {sources.map((src, i) => (
                  <div key={i} className="rounded-xl border border-white/5 bg-white/3 p-2.5 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="rounded bg-brand-500/10 border border-brand-500/20 px-1.5 py-0.5 text-[9px] text-brand-300 font-mono">
                        {t("scenarioDetail.rag.sourceLabel")} {i + 1}
                      </span>
                      <span className="text-[10px] text-faint font-mono">{t("scenarioDetail.rag.relevance")} {(src.score * 100).toFixed(0)}%</span>
                    </div>
                    <h5 className="font-semibold text-white mt-1.5 leading-4 line-clamp-2" title={src.title}>{src.title}</h5>
                    <p className="text-[10px] text-faint mt-1 truncate" title={`${src.authors ?? ""} • ${src.year || "N/A"}`}>
                      {src.authors} • {src.year || "N/A"}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}
          {streaming && sources.length === 0 && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.rag.citedSources")}</p>
              <div className="rounded-xl border border-white/5 bg-white/2 p-3 text-center text-[10px] text-faint">
                <Loader2 size={12} className="animate-spin mx-auto mb-1"/>
                {t("scenarioDetail.rag.loadingSources")}
              </div>
            </div>
          )}
        </div>
      )}
      </div>

      <QuestionHistory scenarioId={scenarioId} refreshKey={historyKey}
                       canAdopt={(detail.capabilities ?? ["model_spec"]).includes("model_spec")}
                       onReask={(q) => { setQuestion(q); ask(q); }} />
    </div>
  );
}

// ─── Section: PRISMA ──────────────────────────────────────────────────────────

// ─── PRISMA 2020 SVG Diagram ──────────────────────────────────────────────────
// Layout PRISMA 2020 officiel :
//   Phase 1 : Identification par source (noeuds en haut, un par base)
//   Phase 2 : Regroupement (total) + deduplication
//   Phase 3 : Screening titre/résumé
//   Phase 4 : Eligibilité (texte intégral)
//   Phase 5 : Inclus
// Inspiré du template officiel PRISMA 2020 (Page, McKenzie et al. 2021)

// Heuristic default: map a public variable's machine_name to a likely connector+variable.
function _guessConnector(mn: string, connectors: DataConnector[]): { id: string; var: string } | null {
  const n = (mn || "").toLowerCase();
  const first = (cid: string): { id: string; var: string } | null => {
    const c = connectors.find(x => x.id === cid);
    return c && c.variables[0] ? { id: cid, var: c.variables[0].machine_name } : null;
  };
  const match = (cid: string): { id: string; var: string } | null => {
    const c = connectors.find(x => x.id === cid);
    const v = c?.variables.find(v => {
      const vn = v.machine_name.toLowerCase();
      return n.includes(vn.split("_")[0]) || vn.includes(n.split("_")[0]);
    });
    return c && v ? { id: cid, var: v.machine_name } : first(cid);
  };
  if (/(temp|humid|precip|wind|weather|met[eé]o)/.test(n)) return match("open-meteo-weather");
  if (/(pm2|pm10|no2|o3|ozone|air|pollut)/.test(n)) return match("open-meteo-air-quality");
  if (/(rsv|sars|sewage)/.test(n)) return match("eawag-wastewater");   // per-virus loads (archive)
  // clinical influenza-like-illness / ARI consultation incidence → FOPH Sentinella (live)
  if (/(ili|ari|grippal|grippe|influenza.?like|consultation|sentinella|incidence)/.test(n)) return match("foph-sentinella-ili");
  if (/(wastewater|viral.?load|influenza|flu|ww)/.test(n)) return match("foph-wastewater");  // live influenza WW
  return null;
}

const _REGION_OPTS = ["geneva", "lausanne", "sion", "neuchatel", "fribourg", "jura"];

// Slice 3b - per-variable pickers: for each PUBLIC data-template column, choose a
// connector + variable, set a shared region/date window + frequency, and fetch the
// dataset automatically instead of uploading a CSV.
function AutoFetchPanel({ scenarioId, spec, onFetched }: {
  scenarioId: string; spec: ModelSpecResponse | null; onFetched: () => void;
}) {
  const { t } = useI18n();
  const connectors = useDataConnectors();
  const [region, setRegion] = useState("geneva");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [freq, setFreq] = useState("W");
  const [autoTrain, setAutoTrain] = useState(true);
  const [sel, setSel] = useState<Record<string, { enabled: boolean; connectorId: string; variable: string }>>({});
  const [fetching, setFetching] = useState(false);
  const [result, setResult] = useState<AutoFetchResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const publicFeatures = (spec?.features ?? []).filter(f => f.source === "public_api" && f.machine_name);

  useEffect(() => {
    if (!publicFeatures.length || !connectors.length) return;
    setSel(prev => {
      const next = { ...prev };
      for (const f of publicFeatures) {
        const mn = f.machine_name!;
        if (next[mn]) continue;
        const g = _guessConnector(mn, connectors);
        next[mn] = { enabled: !!g, connectorId: g?.id ?? "", variable: g?.var ?? "" };
      }
      return next;
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectors.length, publicFeatures.length]);

  if (!publicFeatures.length) return null;   // nothing public → panel hidden entirely
  const AF = "scenarioDetail.variables.autoFetch";
  const varsFor = (cid: string) => connectors.find(c => c.id === cid)?.variables ?? [];
  const setRow = (mn: string, patch: Partial<{ enabled: boolean; connectorId: string; variable: string }>) =>
    setSel(prev => ({ ...prev, [mn]: { ...prev[mn], ...patch } }));

  const doFetch = async () => {
    const mappings = publicFeatures
      .filter(f => { const s = sel[f.machine_name!]; return s?.enabled && s.connectorId && s.variable; })
      .map(f => ({ template_column: f.machine_name!, connector_id: sel[f.machine_name!].connectorId, connector_variable: sel[f.machine_name!].variable }));
    if (!mappings.length || !startDate || !endDate) { setErr(t(`${AF}.needSelection`)); return; }
    setFetching(true); setErr(null); setResult(null);
    try {
      const res = await autoFetchModelData(scenarioId, { region, start_date: startDate, end_date: endDate, frequency: freq, mappings, auto_train: autoTrain });
      setResult(res); onFetched();
    } catch (e) { setErr(errorText(e)); }
    finally { setFetching(false); }
  };

  return (
    <div className="rounded-3xl border border-brand-500/20 bg-brand-500/5 p-5 space-y-4">
      <SectionHeader icon={<Database size={14} className="text-brand-400" />} title={t(`${AF}.title`)} subtitle={t(`${AF}.subtitle`)} />
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.region`)}</span>
          <select value={region} onChange={e => setRegion(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80">
            {_REGION_OPTS.map(r => <option key={r} value={r}>{r}</option>)}
          </select>
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.frequency`)}</span>
          <select value={freq} onChange={e => setFreq(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80">
            <option value="W">{t(`${AF}.freqWeekly`)}</option>
            <option value="D">{t(`${AF}.freqDaily`)}</option>
            <option value="MS">{t(`${AF}.freqMonthly`)}</option>
          </select>
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.from`)}</span>
          <input type="date" value={startDate} onChange={e => setStartDate(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80" />
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.to`)}</span>
          <input type="date" value={endDate} onChange={e => setEndDate(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80" />
        </label>
      </div>
      <div className="space-y-1.5">
        {publicFeatures.map(f => {
          const mn = f.machine_name!; const s = sel[mn] ?? { enabled: false, connectorId: "", variable: "" };
          return (
            <div key={mn} className="flex items-center gap-2 rounded-xl border border-white/5 bg-white/3 px-2.5 py-2 text-[11px]">
              <input type="checkbox" checked={s.enabled} onChange={e => setRow(mn, { enabled: e.target.checked })} className="accent-brand-500"
                aria-label={f.name || mn} />
              <span className="w-28 shrink-0 truncate text-white/70" title={f.name || mn}>{f.name || mn}</span>
              <select value={s.connectorId} onChange={e => setRow(mn, { connectorId: e.target.value, variable: varsFor(e.target.value)[0]?.machine_name ?? "" })}
                aria-label={`${f.name || mn}: ${t(`${AF}.pickConnector`)}`}
                className="flex-1 min-w-0 rounded-lg bg-forest-900/60 border border-white/10 px-1.5 py-1 text-white/80">
                <option value="">{t(`${AF}.pickConnector`)}</option>
                {connectors.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
              <select value={s.variable} onChange={e => setRow(mn, { variable: e.target.value })} disabled={!s.connectorId}
                aria-label={`${f.name || mn}: ${t(`${AF}.pickVariable`)}`}
                className="flex-1 min-w-0 rounded-lg bg-forest-900/60 border border-white/10 px-1.5 py-1 text-white/80 disabled:opacity-40">
                <option value="">{t(`${AF}.pickVariable`)}</option>
                {varsFor(s.connectorId).map(v => <option key={v.machine_name} value={v.machine_name}>{v.label}</option>)}
              </select>
            </div>
          );
        })}
      </div>
      <label className="flex items-center gap-1.5 text-[10px] text-white/50">
        <input type="checkbox" checked={autoTrain} onChange={e => setAutoTrain(e.target.checked)} className="accent-brand-500" />
        {t(`${AF}.autoTrain`)}
      </label>
      <button onClick={doFetch} disabled={fetching}
        className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 hover:bg-brand-400 text-forest-950 font-semibold py-2 text-xs transition disabled:opacity-50">
        {fetching ? <Loader2 size={12} className="animate-spin" /> : <Database size={12} />}
        {fetching ? t(`${AF}.fetching`) : t(`${AF}.fetch`)}
      </button>
      {err && <ErrorBox message={err} />}
      {result && (
        <div className="rounded-lg bg-forest-900/50 p-2 text-[10px] font-mono text-white/50 space-y-1">
          <div>{t(`${AF}.rows`)} <span className="text-brand-300">{result.n_rows}</span> · {t(`${AF}.filled`)} <span className="text-brand-300">{(result.filled_columns || []).join(", ") || "-"}</span></div>
          {(result.still_needed_user_columns?.length ?? 0) > 0 && (
            <div className="text-gold-300">{t(`${AF}.stillNeeded`)} {result.still_needed_user_columns.join(", ")}</div>
          )}
          {Object.keys(result.fetch_errors || {}).length > 0 && (
            <div className="text-rose-300">{t(`${AF}.errors`)} {Object.entries(result.fetch_errors).map(([k, v]) => `${k}: ${v}`).join(" · ")}</div>
          )}
          {result.training_started && <div className="text-brand-300">{t(`${AF}.trainingStarted`)}</div>}
        </div>
      )}
    </div>
  );
}

/** Porte SEIR fermée → phrase dans la langue choisie. Le backend renvoie un `reason_code`
 *  stable (et un texte français pour l'API / les logs) ; sans code connu, on montre ce
 *  texte plutôt que rien. */
function seirReasonText(
  p: {
    reason?: string; reason_code?: string; available_parameters?: string[];
    articles_reporting_parameters?: number;
    articles_with_values?: number | null;
    values_never_extracted?: boolean;
  } | null | undefined,
  t: (path: string) => string,
): string {
  switch (p?.reason_code) {
    case "no_parameters": {
      // « Aucun paramètre extrait de la littérature » est une affirmation sur les
      // articles. Elle s'affichait à côté d'un bloc de zéros sur des corpus où 55 à 73
      // articles pertinents rapportent un R0, parce que les compteurs venaient d'un
      // spec qui ne les portait pas et que « absent » devenait 0.
      const n = p.articles_reporting_parameters ?? 0;
      if (p.values_never_extracted && n > 0) {
        return t("scenarioDetail.seirTab.reasonValuesNeverExtracted").replace("{n}", String(n));
      }
      if (n > 0) {
        return t("scenarioDetail.seirTab.reasonNoUsableValue")
          .replace("{n}", String(n))
          .replace("{k}", String(p.articles_with_values ?? 0));
      }
      return t("scenarioDetail.seirTab.reasonNoParameters");
    }
    case "not_transmissible":
      return t("scenarioDetail.seirTab.reasonNotTransmissible");
    case "no_transmission_parameter": {
      const available = (p?.available_parameters ?? []).join(", ");
      return t("scenarioDetail.seirTab.reasonNoTransmissionParameter")
        .replace("{available}", available || t("scenarioDetail.seirTab.reasonNoneAvailable"));
    }
    default:
      return p?.reason ?? t("scenarioDetail.seirTab.notApplicable");
  }
}

const SOURCE_LABELS_MAP: Record<string, string> = {
  pubmed: "PubMed",
  pmc: "PMC",
  openalex: "OpenAlex",
  europepmc: "EuropePMC",
  crossref: "Crossref",
  medrxiv: "medRxiv",
  biorxiv: "bioRxiv",
  semantic_scholar: "Semantic Scholar",
  doaj: "DOAJ",
  clinicaltrials: "ClinicalTrials.gov",
  core: "CORE",
  arxiv: "arXiv",
  openaire: "OpenAIRE",
  db_cache: "Local database",
  preprint: "Preprints (Europe PMC)",
  preprints: "Preprints (Europe PMC)",
};

function PrismaStageCard({
  color,
  label,
  icon,
  children,
}: {
  color: string;
  label: string;
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className={`rounded-2xl border p-4 space-y-3 ${color}`}>
      <div className="flex items-center gap-2">
        {icon}
        <span className="text-[10px] font-bold uppercase tracking-widest opacity-70">{label}</span>
      </div>
      {children}
    </div>
  );
}

function PrismaBigNum({ value, sub }: { value: number; sub?: string }) {
  return (
    <div>
      <span className="text-3xl font-black font-mono">{value.toLocaleString()}</span>
      {sub && <p className="text-[10px] opacity-60 mt-0.5">{sub}</p>}
    </div>
  );
}

function PrismaRow({ label, value, accent }: { label: string; value: number | string; accent?: string }) {
  return (
    <div className="flex items-center justify-between text-[11px]">
      <span className="opacity-60">{label}</span>
      <span className={`font-mono font-semibold ${accent ?? ""}`}>{typeof value === "number" ? value.toLocaleString() : value}</span>
    </div>
  );
}

function PrismaConnector() {
  return (
    <div className="flex justify-center">
      <div className="flex flex-col items-center gap-0.5">
        <div className="w-px h-3 bg-white/20" />
        <div className="w-0 h-0 border-l-[5px] border-l-transparent border-r-[5px] border-r-transparent border-t-[6px] border-t-white/20" />
      </div>
    </div>
  );
}

function PrismaSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // Le seuil de rerank, même stocké, ne figure pas au PRISMA tant que le cross-encoder est
  // éteint : la porte le lit 0, il ne retire rien.
  const ceOn = useCrossEncoderOn();
  const [data, setData] = useState<ScenarioPrisma | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Les notes de méthode du premier cadre : repliées par défaut. Elles disent comment la
  // recherche a été faite (champs interrogés, requêtes découpées, tranches d'années,
  // préprints, repli mots-clés, plafonds) : nécessaires pour une section Méthodes, mais
  // une douzaine de paragraphes au-dessus des chiffres les noyait.
  const [showNotes, setShowNotes] = useState(false);
  const [retry, setRetry] = useState<{ busy: boolean; msg: string | null; error: boolean }>(
    { busy: false, msg: null, error: false });

  useEffect(() => {
    let alive = true;    // the answer for the scenario shown, never a slower previous one
    setLoading(true);
    setError(null);
    fetchScenarioPrisma(scenarioId)
      .then((d) => { if (alive) setData(d); })
      .catch((e) => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.prisma.calculatingFlow")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorPrisma")} />;

  // Garde-fous : selon l'avancement du scénario, l'API peut renvoyer un payload
  // partiel (section ou champ absent). Le panneau PRISMA ne doit jamais planter
  // pour autant - on substitue des objets vides / des 0 (PrismaBigNum appelle
  // value.toLocaleString() sans condition, donc un undefined ferait crasher l'app).
  const num = (v: unknown): number => (typeof v === "number" && isFinite(v) ? v : 0);
  const ident = data.identification ?? ({} as ScenarioPrisma["identification"]);
  const sem = data.semantic_screening ?? ({} as ScenarioPrisma["semantic_screening"]);
  const ft = data.full_text ?? ({} as ScenarioPrisma["full_text"]);
  const mc = data.manual_curation ?? ({} as ScenarioPrisma["manual_curation"]);
  const ev = data.evidence ?? ({} as ScenarioPrisma["evidence"]);

  // Toutes les sources LANCÉES, pas seulement celles qui ont rapporté quelque chose :
  // filtrer sur « > 0 » faisait disparaître du tableau les sources en échec, coupées par
  // le budget ou sans clé d'API, alors que le compte affiché juste au-dessus les
  // comptait. Un relecteur lisait « 7 sources interrogées » sans pouvoir voir que PubMed
  // n'en faisait pas partie.
  // Chaque source sous SON nom : des chiffres antérieurs au repli côté serveur portent
  // encore les enregistrements sous la clé d'écriture du fetcher (« preprint »,
  // « biorxiv », « medrxiv ») à côté d'une issue sous le nom de la source, ce qui donnait
  // deux puces, « preprint 249 » sans issue et « preprints 0 · a répondu ».
  const SOURCE_OF_RECORD_KEY: Record<string, string> = {
    preprint: "preprints", biorxiv: "biorxiv_medrxiv", medrxiv: "biorxiv_medrxiv",
  };
  const outcomesKnown = ident.source_outcomes != null;
  const outcomes = ident.source_outcomes ?? {};
  // Le plafond propre des passages classés par pertinence (Crossref, et OpenAlex en
  // standard), quand il est sous le plafond commun : la production lève ce dernier à
  // 100 000 et ces deux passages gardent leurs 2 000 plus pertinents.
  const rankedCap = typeof ident.source_caps?.crossref === "number"
    && ident.per_source_cap != null && ident.source_caps.crossref < ident.per_source_cap
    ? ident.source_caps.crossref : null;
  const counts: Record<string, number> = {};
  for (const [key, v] of Object.entries(ident.by_source ?? {})) {
    const src = SOURCE_OF_RECORD_KEY[key] ?? key;
    counts[src] = (counts[src] ?? 0) + num(v);
  }
  const allSourceNames = Array.from(new Set([...Object.keys(counts), ...Object.keys(outcomes)]));
  const SEARCHED = new Set(["ok", "empty", "cached"]);
  const activeSources = allSourceNames
    .map((src) => [src, counts[src] ?? 0] as [string, number])
    .filter(([src, v]) => v > 0 || outcomes[src] != null)
    .sort((a, b) => b[1] - a[1]);
  // Le dénominateur honnête : les sources dont la réponse est DANS ces chiffres. Quand la
  // recherche n'a pas enregistré d'issues (chiffres antérieurs au registre des sources),
  // on n'en invente pas : un `?? "ok"` faisait lire « 6 sources interrogées », en vert,
  // pour une recherche dont on ne sait pas ce que chaque source a fait.
  const searchedCount: number | null = ident.sources_searched
    ?? (outcomesKnown ? activeSources.filter(([src]) => SEARCHED.has(outcomes[src] ?? "")).length : null);
  const launchedCount: number | null = ident.sources_launched
    ?? (outcomesKnown ? activeSources.length : null);
  const notSearched = [
    ...(ident.sources_failed ?? []),
    ...(ident.sources_cut_off ?? []),
    ...(ident.sources_skipped ?? []),
  ];
  // Celles qu'une relance PEUT rattraper : une source en échec ou coupée par le budget.
  // Une source SAUTÉE ne l'est pas (pas de clé, préprints exclus) : la relancer ne ferait
  // que la sauter de nouveau.
  const failedSources = [...(ident.sources_failed ?? []), ...(ident.sources_cut_off ?? [])];
  // Combien de notes de méthode sont repliées : compté sur LES MÊMES conditions que les
  // blocs rendus plus bas, pour que le lien ne promette jamais un nombre qui n'y est pas.
  const methodNotes = [
    (ident.sources_capped?.length ?? 0) > 0,
    (ident.unranked_sources ?? []).some((s) => ident.sources_capped?.includes(s)),
    (ident.title_abstract_sources?.length ?? 0) > 0,
    (ident.facets_skipped?.length ?? 0) > 0,
    Boolean(ident.local_match_capped),
    Boolean(ident.preprints_excluded),
    ident.per_source_cap != null,
    ident.method !== "rebuild" && Boolean(ident.computed_at),
  ].filter(Boolean).length
    + Object.keys(ident.split_queries ?? {}).length
    + Object.keys(ident.year_slices ?? {}).length;
  // Les sources dont la réponse incomplète a fait garder le corpus d'avant la recherche.
  const keptBecause = (ident.kept_previous_failed_sources?.length ?? 0) > 0
    ? (ident.kept_previous_failed_sources ?? [])
    : [...(ident.sources_failed ?? []), ...(ident.sources_cut_off ?? [])];
  // Un paragraphe par requête distincte RÉELLEMENT soumise : les sources à la limite d'URL
  // reçoivent la même réduction, arXiv la sienne (syntaxe `all:`), OpenAIRE la sienne
  // (quatre opérateurs au plus). Les chiffres antérieurs n'ont qu'une requête pour toutes.
  const fallbackGroups: Array<[string, string[]]> = (() => {
    const perSource = ident.keyword_fallback_queries ?? {};
    const groups = new Map<string, string[]>();
    for (const s of ident.keyword_fallback_sources ?? []) {
      const q = perSource[s] ?? ident.keyword_fallback_query ?? "";
      groups.set(q, [...(groups.get(q) ?? []), s]);
    }
    return Array.from(groups.entries());
  })();
  // Le repli mots-clés compte aussi parmi les notes repliées : un paragraphe par requête.
  const methodNotesTotal = methodNotes + fallbackGroups.length;
  const outcomeStyle = (o?: string): string =>
    o == null ? "bg-slate-800/60 text-slate-300"
      : o === "error" ? "bg-rose-900/40 text-rose-300"
      : o === "cut_by_budget" ? "bg-amber-900/40 text-amber-300"
      : o === "skipped" ? "bg-slate-800/60 text-slate-400"
      : o === "empty" ? "bg-emerald-900/20 text-emerald-300/60"
      : "bg-emerald-900/40 text-emerald-300";

  const totalRecords = num(ident.total_records ?? ident.total_records_identified);
  // L'ensemble de preuves tel que le serveur le compte, par la porte de pertinence,
  // et non une addition de deux compteurs qui ignorent le seuil de rerank : poser ce
  // second seuil faisait tomber /counts et l'onglet Corpus pendant que l'étape 4
  // continuait d'afficher le chiffre d'avant comme « ensemble de preuves final ».
  const evidenceTotal = num(ev.total ?? (num(ev.ai_auto_selected) + num(ev.manually_rescued)));

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
      <SectionHeader
        icon={<Shield size={14} className="text-brand-400" />}
        title={t("scenarioDetail.prisma.title")}
        subtitle={t("scenarioDetail.prisma.subtitle")}
      />

      <div className="max-w-xl mx-auto space-y-1">

        {/* ── Stage 1: Identification ── */}
        <PrismaStageCard
          color="border-emerald-800/50 bg-emerald-950/30 text-emerald-200"
          label={t("scenarioDetail.prisma.stage1")}
          icon={<Database size={13} className="text-emerald-400" />}
        >
          <PrismaBigNum value={totalRecords} sub={
            searchedCount == null
              ? t("scenarioDetail.prisma.outcomesNotRecorded")
                  .replace("{reported}", String(activeSources.length))
              : (launchedCount ?? searchedCount) > searchedCount
                ? t("scenarioDetail.prisma.sourcesSearchedOfLaunched")
                    .replace("{searched}", String(searchedCount))
                    .replace("{launched}", String(launchedCount))
                : `${searchedCount} ${searchedCount !== 1 ? t("scenarioDetail.prisma.sourceSearchedPlural") : t("scenarioDetail.prisma.sourceSearchedSingular")}`
          } />
          {/* « records identified » = étape PRISMA d'identification : compté AVANT
              déduplication (norme PRISMA 2020), donc légitimement ≥ au corpus dédupliqué
              affiché ailleurs. La note l'explicite pour éviter la lecture « incohérence ». */}
          {/* figures_from="corpus" : scénario antérieur à la comptabilité par source - les
              nombres viennent du corpus DÉJÀ dédupliqué, donc « doublons : 0 » par
              construction. Le dire, plutôt que d'afficher un « avant déduplication » faux. */}
          <div className="text-center text-[10px] text-emerald-300/50 -mt-1">
            {ident.figures_from === "corpus"
              ? t("scenarioDetail.prisma.recordsIdentifiedNoteCorpus")
              : t("scenarioDetail.prisma.recordsIdentifiedNote")}
          </div>
          {/* Une reconstruction n'interroge AUCUNE source : elle rejoue la requête sur
              la bibliothèque locale. Le panneau appelait le résultat une recherche. */}
          {ident.method === "rebuild" && (
            <div className="text-center text-[10px] text-amber-300/80 -mt-0.5">
              {t("scenarioDetail.prisma.rebuiltFromLibrary")}
              {ident.last_search?.computed_at
                ? " " + t("scenarioDetail.prisma.lastRealSearch")
                    .replace("{date}", formatDate(ident.last_search.computed_at, lang))
                    .replace("{sources}", String(ident.last_search.sources_searched ?? 0))
                    .replace("{records}", (ident.last_search.records_identified_databases ?? 0).toLocaleString())
                : ""}
            </div>
          )}
          <div className="space-y-1">
            <PrismaRow label={t("scenarioDetail.prisma.duplicatesRemoved")} value={num(ident.duplicates_removed)} />
            {ident.unique_records != null && (
              <PrismaRow label={t("scenarioDetail.prisma.uniqueRecords")} value={num(ident.unique_records)} />
            )}
            {ident.figures_from === "search_run" && (
              <>
                {/* Les notices sans résumé ne sont plus retirées : la ligne ne reste que
                    pour des chiffres enregistrés avant (elle y porte un nombre). */}
                {num(ident.removed_no_abstract) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedNoAbstract")} value={num(ident.removed_no_abstract)} />
                )}
                {/* Une recherche sans préprints : un critère d'éligibilité appliqué par
                    l'outil, sur sa propre ligne (PRISMA 2020). */}
                {ident.preprints_excluded && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedPreprints")} value={num(ident.removed_preprints)} />
                )}
                <PrismaRow label={t("scenarioDetail.prisma.removedNotMatching")} value={num(ident.removed_not_matching)} />
                {num(ident.removed_other_reasons) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedOtherReasons")} value={num(ident.removed_other_reasons)} />
                )}
                {/* Passés au screening sans que la recherche les apparie, chacun sur sa
                    ligne pour que l'arithmétique tienne : le corpus d'avant une fédération
                    incomplète, et les liens qu'un relecteur a jugés (jamais supprimés). */}
                {num(ident.kept_previous_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptPreviousLinks")} value={`+${num(ident.kept_previous_links).toLocaleString()}`} accent="text-amber-300" />
                )}
                {num(ident.kept_reviewed_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptReviewedLinks")} value={`+${num(ident.kept_reviewed_links).toLocaleString()}`} />
                )}
                {/* Ajoutés à la main (fichier déposé ou panneau de recherche en direct) et non
                    retrouvés par la recherche : gardés eux aussi, sur leur ligne. */}
                {num(ident.kept_added_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptAddedLinks")} value={`+${num(ident.kept_added_links).toLocaleString()}`} />
                )}
                {/* Le corpus a changé depuis la recherche (reconstruction, pages tardives d'une
                    source, doublons marqués ensuite) : l'écart a sa ligne, dans son sens, pour
                    que identifiés − doublons − retraits (± depuis) = passés au screening. */}
                {num(ident.added_after_search) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.addedAfterSearch")} value={`+${num(ident.added_after_search).toLocaleString()}`} accent="text-amber-300" />
                )}
                {num(ident.removed_after_search) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedAfterSearch")} value={`−${num(ident.removed_after_search).toLocaleString()}`} accent="text-amber-300" />
                )}
                <PrismaRow label={t("scenarioDetail.prisma.recordsScreened")} value={num(ident.records_screened)} accent="text-emerald-300" />
                {/* Gardées SANS résumé : elles passent au screening (comptées ci-dessus),
                    jugées sur leur titre par un relecteur, jamais pertinentes sur un score. */}
                {num(ident.kept_no_abstract) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptNoAbstract")} value={num(ident.kept_no_abstract)} />
                )}
              </>
            )}
            <PrismaRow label={t("scenarioDetail.prisma.embeddedSearchable")} value={num(ident.embedded)} />
          </div>
          {/* La bibliothèque locale a sa propre ligne : PRISMA 2020 la range dans
              « autres méthodes », pas dans les bases interrogées. */}
          {num(ident.records_identified_library) > 0 && (
            <div className="space-y-1">
              <PrismaRow label={t("scenarioDetail.prisma.identifiedDatabases")} value={num(ident.records_identified_databases)} />
              <PrismaRow label={t("scenarioDetail.prisma.identifiedLibrary")} value={num(ident.records_identified_library)} />
            </div>
          )}
          {/* Les RECHERCHES. PRISMA demande les enregistrements identifiés sur toute la
              revue, et une revue vivante est cherchée plusieurs fois : les lignes
              au-dessus sont la dernière recherche. Deux cas, et ils se disent
              différemment : la somme EXACTE quand les recherches sont connues, et un
              PLANCHER pour une revue cherchée avant qu'elles soient gardées, dont
              l'histoire ne peut pas être reconstituée. */}
          {num(ident.rounds_count) > 1 && (
            <div className="space-y-1 rounded-xl border border-gold-500/20 bg-gold-500/5 p-2">
              <PrismaRow
                label={t("scenarioDetail.prisma.identifiedAllSearches").replace("{n}", String(num(ident.rounds_count)))}
                value={num(ident.records_identified_databases_all) + num(ident.records_identified_library_all)} />
              <p className="text-[11px] text-muted leading-5">
                {t("scenarioDetail.prisma.identifiedAllSearchesHint")}
              </p>
              {/* Une source rejouée du cache, déjà comptée par une recherche précédente de
                  la même requête, n'est pas recomptée : les recherches ci-dessous, chacune
                  entière, totalisent alors plus que la somme, et la carte dit de combien. */}
              {num(ident.records_replayed_not_counted) > 0 && (
                <p className="text-[11px] text-muted leading-5">
                  {t("scenarioDetail.prisma.identifiedAllSearchesReplayed")
                    .replace("{n}", num(ident.records_replayed_not_counted).toLocaleString())}
                </p>
              )}
              <div className="flex flex-wrap gap-1.5">
                {(ident.rounds ?? []).map((r, i) => {
                  const skipped = Object.entries(r.replayed_not_counted ?? {}).filter(([, n]) => n > 0);
                  const nSkipped = skipped.reduce((acc, [, n]) => acc + n, 0);
                  return (
                    <span key={i} className="rounded px-2 py-0.5 text-[10px] font-mono text-white/60 bg-white/5">
                      {formatDate(r.computed_at, lang, undefined, `#${i + 1}`)}
                      {" "}{(r.records_identified_databases + r.records_identified_library).toLocaleString()}
                      {nSkipped > 0 && (
                        <span className="text-muted">
                          {" · "}{t("scenarioDetail.prisma.identifiedRoundReplayed")
                            .replace("{n}", nSkipped.toLocaleString())
                            .replace("{sources}", skipped.map(([s]) => s).join(", "))}
                        </span>
                      )}
                    </span>
                  );
                })}
              </div>
            </div>
          )}
          {num(ident.rounds_count) <= 1 && num(ident.records_identified_floor) > 0 && (
            <div className="space-y-1 rounded-xl border border-gold-500/20 bg-gold-500/5 p-2">
              <PrismaRow label={t("scenarioDetail.prisma.identifiedFloor")}
                         value={num(ident.records_identified_floor)} />
              <p className="text-[11px] text-muted leading-5">
                {t("scenarioDetail.prisma.identifiedFloorHint")}
              </p>
            </div>
          )}
          {/* L'issue de chaque source, nommée. Une source à zéro reste dans le tableau :
              c'est la seule façon de lire qu'elle a échoué plutôt que de ne rien trouver. */}
          {activeSources.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1 border-t border-white/5">
              {activeSources.map(([src, cnt]) => (
                <span key={src}
                      // La RAISON de l'échec dans l'infobulle : l'issue était servie nue,
                      // et diagnostiquer « openalex : échec » demandait les journaux du
                      // serveur.
                      title={[outcomes[src] ? t(`scenarioDetail.prisma.outcome.${outcomes[src]}`) : null,
                              ident.source_error_reasons?.[src] || null]
                        .filter(Boolean).join(" : ") || undefined}
                      className={`rounded px-2 py-0.5 text-[10px] font-mono ${outcomeStyle(outcomes[src])}`}>
                  {SOURCE_LABELS_MAP[src] ?? src.toUpperCase()} {cnt.toLocaleString()}
                  {/* « n / total » quand l'API a annoncé plus que ce qu'on a gardé : au
                      plafond par source, le compte seul se lisait comme le total. */}
                  {(ident.source_totals?.[src] ?? 0) > cnt
                    ? ` / ${(ident.source_totals?.[src] ?? 0).toLocaleString()}`
                    : ""}
                  {ident.sources_capped?.includes(src) ? ` · ${t("scenarioDetail.prisma.capped")}` : ""}
                  {outcomes[src] && !SEARCHED.has(outcomes[src])
                    ? ` · ${t(`scenarioDetail.prisma.outcome.${outcomes[src]}`)}`
                    : ""}
                </span>
              ))}
            </div>
          )}
          {/* Le paragraphe qu'un relecteur peut citer : la recherche est-elle complète ?
              Et, juste dessous, le bouton qui y remédie : les sources en échec ne sont PAS
              mémorisées, celles qui ont répondu le sont (SOURCE_CACHE_TTL_S), donc une
              relance n'interroge que les premières. Sans ce bouton, la seule issue connue
              était de relancer la recherche entière. */}
          {(notSearched.length > 0 || ident.federation_incomplete) && (
            <div className="pt-1 space-y-1">
              <p className="text-[10px] text-amber-300/80 leading-relaxed">
                {notSearched.length > 0 && t("scenarioDetail.prisma.coverageIncomplete")
                  .replace("{sources}", notSearched.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                {ident.federation_incomplete ? ` ${t("scenarioDetail.prisma.federationIncomplete")}` : ""}
                {/* La raison, en clair sous le paragraphe : une infobulle ne se cite pas
                    dans un rapport, et c'est ce paragraphe qu'un relecteur recopie. */}
                {Object.entries(ident.source_error_reasons ?? {}).map(([src, why]) => (
                  <span key={src} className="block text-rose-300/70">
                    {(SOURCE_LABELS_MAP[src] ?? src)} : {why}
                  </span>
                ))}
              </p>
              {failedSources.length > 0 && hasApiKey() && (
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={retry.busy}
                    onClick={() => {
                      setRetry({ busy: true, msg: null, error: false });
                      retryFailedSources(scenarioId)
                        .then((r) => setRetry({ busy: false, error: false,
                          msg: t("scenarioDetail.prisma.retryStarted")
                            .replace("{sources}", r.retrying.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", ")) }))
                        .catch((e: Error) => setRetry({ busy: false, msg: errorText(e), error: true }));
                    }}
                    className="flex items-center gap-1.5 rounded-lg border border-amber-400/30 bg-amber-500/10 px-2.5 py-1 text-[10px] font-semibold text-amber-200 hover:bg-amber-500/20 transition disabled:opacity-50"
                  >
                    {retry.busy ? <Loader2 size={10} className="animate-spin" /> : <RefreshCw size={10} />}
                    {t("scenarioDetail.prisma.retryFailed")
                      .replace("{sources}", failedSources.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                  </button>
                  <span className="text-[10px] text-faint">{t("scenarioDetail.prisma.retryHint")}</span>
                  {retry.msg && (
                    <span className={retry.error ? "text-[10px] text-rose-300" : "text-[10px] text-brand-300"}>{retry.msg}</span>
                  )}
                </div>
              )}
            </div>
          )}
          {/* Le corpus d'avant la recherche, gardé parce qu'une source n'a pas répondu en
              entier : une relance pendant une panne d'Europe PMC faisait tomber le corpus
              de ce que seul son booléen natif apporte. Combien, pourquoi, et quoi faire. */}
          {num(ident.kept_previous_links) > 0 && keptBecause.length > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.keptPreviousNote")
                .replace("{n}", num(ident.kept_previous_links).toLocaleString())
                .replace("{sources}", keptBecause.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {/* ── Les notes de MÉTHODE, repliées ───────────────────────────────────
              Comment la recherche a été faite : plafonds atteints, champs interrogés,
              requêtes découpées, tranches d'années, préprints, repli mots-clés, date.
              Chacune compte pour une section Méthodes, et toutes ensemble faisaient une
              douzaine de paragraphes au-dessus des chiffres. Elles tiennent derrière un
              seul lien, qui dit combien il y en a ; rien n'est retiré. Ce qui APPELLE une
              action (une source en échec, le corpus gardé d'une recherche incomplète)
              reste au-dessus, visible. */}
          {methodNotesTotal > 0 && (
            <button
              type="button"
              onClick={() => setShowNotes((v) => !v)}
              className="w-full pt-1 text-left text-[10px] text-emerald-300/60 underline underline-offset-2 hover:text-emerald-300"
            >
              {showNotes
                ? t("scenarioDetail.prisma.methodNotesHide")
                : t("scenarioDetail.prisma.methodNotesShow").replace("{n}", String(methodNotesTotal))}
            </button>
          )}
          {showNotes && (<>
          {/* La stratégie RÉELLEMENT soumise, quand elle n'a pas été la même pour toutes.
              Sans cette ligne, les notices des sources en repli se lisaient comme le
              produit de la requête booléenne affichée au-dessus. */}
          {/* Le plafond, nommé : « pubmed 2 000 » se lisait comme un total. Cinq sources
              étaient au plafond sur le scénario de contrôle de production, sans un mot. */}
          {(ident.sources_capped?.length ?? 0) > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t(ident.search_mode === "exhaustive"
                  ? "scenarioDetail.prisma.cappedNoteExhaustive"
                  : "scenarioDetail.prisma.cappedNote")
                .replace("{sources}", (ident.sources_capped ?? [])
                  .map((s) => `${SOURCE_LABELS_MAP[s] ?? s} (${num(counts[s]).toLocaleString()} / ${num(ident.source_totals?.[s]).toLocaleString()})`)
                  .join(", "))}
            </p>
          )}
          {/* Une source dont l'ordre n'est pas la pertinence (Semantic Scholar, endpoint
              bulk) : plafonnée, elle garde un sous-ensemble ARBITRAIRE, pas ses notices les
              plus pertinentes. La note sur le plafond disait le contraire pour toutes. */}
          {(ident.unranked_sources ?? []).some((s) => ident.sources_capped?.includes(s)) && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.unrankedNote")
                .replace("{sources}", (ident.unranked_sources ?? [])
                  .filter((s) => ident.sources_capped?.includes(s))
                  .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {/* Les champs interrogés (PRISMA-S) quand ils ne sont pas ceux par défaut, et les
              sources qui ont reçu le booléen entier en plusieurs requêtes. */}
          {(ident.title_abstract_sources?.length ?? 0) > 0 && (
            <p className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.titleAbstractNote")
                .replace("{sources}", (ident.title_abstract_sources ?? [])
                  .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {Object.entries(ident.split_queries ?? {}).map(([src, parts]) => (
            <p key={src} className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.splitNote")
                .replace("{source}", SOURCE_LABELS_MAP[src] ?? src)
                .replace("{n}", String(parts.length))}
            </p>
          ))}
          {/* PubMed au-delà des 10 000 notices qu'eutils rend par requête : lue en entier,
              par tranches d'années. Le total affiché reste celui de la requête entière. */}
          {Object.entries(ident.year_slices ?? {}).map(([src, years]) => {
            const over = Object.entries(ident.year_slices_capped?.[src] ?? {});
            return (
              <p key={`years-${src}`} className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
                {t("scenarioDetail.prisma.yearSlicesNote")
                  .replace("{source}", SOURCE_LABELS_MAP[src] ?? src)
                  .replace("{n}", String(years.length))
                  .replace("{years}", years.join(", "))}
                {ident.sources_capped?.includes(src) && (
                  <span className="block">{t("scenarioDetail.prisma.yearSlicesShared")}</span>
                )}
                {over.length > 0 && (
                  <span className="block text-amber-300/80">
                    {t("scenarioDetail.prisma.yearSlicesCapped")
                      .replace("{years}", over.map(([y, n]) => `${y} (${num(n).toLocaleString()})`).join(", "))}
                  </span>
                )}
              </p>
            );
          })}
          {/* Les facettes OU d'une recherche multi-facettes trop longues pour être
              fédérées : aucune base ne les a reçues, la bibliothèque locale seule. */}
          {(ident.facets_skipped?.length ?? 0) > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed break-words">
              {t("scenarioDetail.prisma.facetsSkipped")}
              {(ident.facets_skipped ?? []).map((f, i) => (
                <span key={i} className="block">
                  · {f.length > 160 ? `${f.slice(0, 160)}…` : f}
                </span>
              ))}
            </p>
          )}
          {/* La correspondance locale a atteint sa borne de lignes : le corpus peut en
              manquer, et la carte le dit plutôt qu'un total qui se lirait complet. */}
          {ident.local_match_capped && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.localMatchCapped")}
            </p>
          )}
          {/* L'exclusion des préprints et ses trois moyens, à citer dans une section
              Méthodes : serveurs non interrogés, exclusion dans la requête, retrait. */}
          {ident.preprints_excluded && (
            <p className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.preprintsExcluded")}
              {(ident.preprint_sources_not_searched?.length ?? 0) > 0 && (
                <span className="block">
                  · {t("scenarioDetail.prisma.preprintsNotSearched")
                    .replace("{sources}", (ident.preprint_sources_not_searched ?? [])
                      .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                </span>
              )}
              {(ident.preprints_excluded_at_source?.length ?? 0) > 0 && (
                <span className="block">
                  · {t("scenarioDetail.prisma.preprintsAtSource")
                    .replace("{sources}", (ident.preprints_excluded_at_source ?? [])
                      .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                </span>
              )}
              <span className="block">
                · {t("scenarioDetail.prisma.preprintsRemoved")
                  .replace("{n}", num(ident.removed_preprints).toLocaleString())}
              </span>
            </p>
          )}
          {fallbackGroups.map(([q, srcs]) => (
            <p key={q} className="text-[10px] text-amber-300/80 pt-1 leading-relaxed break-words">
              {t("scenarioDetail.prisma.keywordFallback")
                .replace("{sources}", srcs.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))
                .replace("{keywords}", q)}
            </p>
          ))}
          {ident.per_source_cap != null && (
            <div className="text-center text-[9px] text-emerald-300/40">
              {ident.search_mode === "exhaustive"
                ? t("scenarioDetail.prisma.exhaustiveCap")
                    .replace("{cap}", ident.per_source_cap.toLocaleString())
                    .replace("{crossrefCap}", (ident.source_caps?.crossref ?? ident.per_source_cap).toLocaleString())
                : (rankedCap != null
                    ? t("scenarioDetail.prisma.perSourceCapRanked").replace("{rankedCap}", rankedCap.toLocaleString())
                    : t("scenarioDetail.prisma.perSourceCap"))
                    .replace("{cap}", ident.per_source_cap.toLocaleString())}
              {/* Une source découpée reçoit le plafond PAR MORCEAU de requête : la carte
                  annonçait un plafond par source pour ce qui en vaut plusieurs (audit A1-27). */}
              {Object.keys(ident.split_queries ?? {}).length > 0 && (
                <> {t("scenarioDetail.prisma.perSourceCapParts")
                  .replace("{sources}", Object.entries(ident.split_queries ?? {})
                    .map(([s, parts]) => `${SOURCE_LABELS_MAP[s] ?? s} (${parts.length})`).join(", "))}</>
              )}
            </div>
          )}
          {/* La date de la recherche (PRISMA-S, item 9) : elle était stockée avec les
              chiffres et ne s'affichait que pour une reconstruction. Une section Méthodes
              la demande, et c'est sur cette carte qu'on la cherche. */}
          {ident.method !== "rebuild" && ident.computed_at && (
            <div className="text-center text-[9px] text-emerald-300/40">
              {t("scenarioDetail.prisma.searchedOn").replace("{date}", formatDate(ident.computed_at, lang))}
            </div>
          )}
          </>)}
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── Stage 2: AI Semantic Pre-screening ── */}
        <PrismaStageCard
          color="border-violet-800/50 bg-violet-950/30 text-violet-200"
          label={t("scenarioDetail.prisma.stage2")}
          icon={<Sparkles size={13} className="text-violet-400" />}
        >
          <div className="grid grid-cols-2 gap-3">
            <div>
              <PrismaBigNum value={num(sem.above_threshold)} sub={t("scenarioDetail.prisma.aboveThresholdPreselected")} />
            </div>
            <div>
              <PrismaBigNum value={num(sem.below_threshold)} sub={t("scenarioDetail.prisma.belowThresholdDeprioritised")} />
            </div>
          </div>
          {/* Le TOTAL de l'étape, et son addition. Les deux grands nombres sont le corpus
              SCORÉ partagé par le seuil ; les notices sans résumé ne passent pas par lui et
              figuraient sur une ligne à part, sans jamais être additionnées : l'étape 2 ne
              retombait donc pas sur les « notices passées au screening » de l'étape 1, et
              le total n'était écrit nulle part. */}
          <p className="text-[10px] text-violet-200/70 leading-relaxed">
            {t(num(sem.no_abstract) > 0 ? "scenarioDetail.prisma.stage2TotalNoAbs"
                                        : "scenarioDetail.prisma.stage2Total")
              .replace("{total}", (num(sem.above_threshold) + num(sem.below_threshold)
                                   + num(sem.no_abstract)).toLocaleString())
              .replace("{above}", num(sem.above_threshold).toLocaleString())
              .replace("{below}", num(sem.below_threshold).toLocaleString())
              .replace("{noabs}", num(sem.no_abstract).toLocaleString())}
          </p>
          <div className="space-y-1">
            {/* Les notices sans résumé ne passent pas par le seuil : ni au-dessus ni
                au-dessous, elles attendent un relecteur qui les juge sur leur titre. */}
            {num(sem.no_abstract) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.noAbstractByTitle")} value={num(sem.no_abstract)} accent="text-amber-300" />
            )}
            <PrismaRow label={t("scenarioDetail.prisma.similarityThreshold")} value={`≥ ${(num(sem.threshold) * 100).toFixed(0)}%`} />
            {/* Le second seuil, quand il est posé : il retire des articles de l'ensemble de
                preuves, et l'étape 4 contredisait l'étape 2 sans que rien ne dise pourquoi. */}
            {ceOn && num(sem.rerank_threshold) > 0 && (
              <>
                <PrismaRow label={t("scenarioDetail.prisma.rerankThreshold")} value={`≥ ${num(sem.rerank_threshold).toFixed(2)}`} />
                <PrismaRow label={t("scenarioDetail.prisma.belowRerankThreshold")} value={num(sem.below_rerank_threshold)} />
              </>
            )}
            <PrismaRow label={t("scenarioDetail.prisma.method")} value={sem.method ?? "-"} />
            <PrismaRow
              label={t("scenarioDetail.prisma.fullTextsAvailable")}
              value={`${num(ft.with_fulltext).toLocaleString()} (${num(ft.pct).toFixed(0)}%)`}
              accent="text-violet-300"
            />
          </div>
          {/* Note traduite côté client : `ft.note` du backend est en français quelle
              que soit la langue choisie. */}
          <p className="text-[9px] opacity-40 italic">{t("scenarioDetail.prisma.fullTextNote")}</p>
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── Stage 3: Manual Curation ── */}
        <PrismaStageCard
          color="border-amber-800/50 bg-amber-950/30 text-amber-200"
          label={t("scenarioDetail.prisma.stage3")}
          icon={<ClipboardList size={13} className="text-amber-400" />}
        >
          <div className="grid grid-cols-3 gap-3">
            <div>
              <PrismaBigNum value={num(mc.included)} sub={t("scenarioDetail.prisma.included")} />
            </div>
            <div>
              <PrismaBigNum value={num(mc.excluded)} sub={t("scenarioDetail.prisma.excluded")} />
            </div>
            <div>
              <PrismaBigNum value={num(mc.pending)} sub={t("scenarioDetail.prisma.pending")} />
            </div>
          </div>
          <div className="space-y-1 border-t border-white/5 pt-2">
            <PrismaRow label={t("scenarioDetail.prisma.rescued")} value={num(mc.manually_rescued)} accent="text-green-400" />
            <PrismaRow label={t("scenarioDetail.prisma.vetoed")} value={num(mc.manually_vetoed)} accent="text-red-400" />
            {/* « Screening terminé » disait oui dès la PREMIÈRE décision : un article
                hors sujet écarté sur 6 564 et la carte annonçait une revue achevée.
                On affiche la couverture, qui est la seule chose qu'un lecteur peut
                vérifier. */}
            <PrismaRow
              label={t("scenarioDetail.prisma.screeningComplete")}
              value={mc.screening_complete
                ? t("scenarioDetail.prisma.yes")
                : t("scenarioDetail.prisma.screenedOf")
                    .replace("{screened}", num(mc.screened).toLocaleString())
                    .replace("{total}", num(mc.to_screen).toLocaleString())}
              accent={mc.screening_complete ? undefined : "text-amber-300"}
            />
          </div>
          {/* Le POURQUOI des exclusions. Une restriction de portée appliquée en un clic
              peut représenter l'essentiel du total : sans le motif, elle se lit comme un
              millier de décisions article par article, et ne peut pas s'écrire dans une
              section Méthodes. */}
          {(mc.excluded_by_reason?.length ?? 0) > 0 && (
            <div className="space-y-0.5 border-t border-white/5 pt-2">
              <p className="text-[9px] font-bold uppercase tracking-wider text-muted">
                {t("scenarioDetail.prisma.exclusionReasons")}
              </p>
              {/* La dernière ligne regroupe, quand il y en a, les motifs au-delà des douze
                  premiers : la liste somme ainsi au total des exclus. */}
              {mc.excluded_by_reason!.map(r => (
                <div key={r.other ? "__other" : r.reason} className="flex items-start justify-between gap-2 text-[10px]">
                  <span className={`break-words min-w-0 ${r.other ? "text-muted italic" : "text-white/50"}`}>
                    {r.other
                      ? t("scenarioDetail.prisma.otherReasons").replace("{n}", String(r.reasons ?? 0))
                      : r.reason}
                  </span>
                  <span className="font-mono text-white/70 shrink-0">{r.articles.toLocaleString()}</span>
                </div>
              ))}
            </div>
          )}
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── Stage 4: Evidence Synthesis ── */}
        <PrismaStageCard
          color="border-cyan-800/50 bg-cyan-950/30 text-cyan-200"
          label={t("scenarioDetail.prisma.stage4")}
          icon={<BookOpen size={13} className="text-cyan-400" />}
        >
          <PrismaBigNum
            value={evidenceTotal}
            sub={mc.screening_complete ? t("scenarioDetail.prisma.finalEvidenceSet") : t("scenarioDetail.prisma.evidenceSetInProgress")}
          />
          <div className="space-y-1">
            <PrismaRow label={t("scenarioDetail.prisma.aiPreselected")} value={num(ev.ai_auto_selected)} />
            <PrismaRow label={t("scenarioDetail.prisma.manuallyRescued")} value={num(ev.manually_rescued)} accent="text-green-400" />
            <PrismaRow label={t("scenarioDetail.prisma.withFullTextLabel")} value={`${num(ev.with_fulltext).toLocaleString()} ${t("scenarioDetail.prisma.withFullTextOf")} ${evidenceTotal.toLocaleString()}`} />
          </div>
        </PrismaStageCard>
      </div>

      {!mc.screening_complete && (
        <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 mt-2">
          <p className="text-[10px] text-amber-400">
            <span className="font-semibold">{t("scenarioDetail.prisma.manualScreeningInProgress")}</span> · {num(mc.pending).toLocaleString()} {t("scenarioDetail.prisma.articlesStillPending")}
          </p>
        </div>
      )}
    </div>
  );
}


// ─── Section: PICO Tableau Comparatif ─────────────────────────────────────────
const PICO_PAGE = 100;

function PicoSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [data, setData] = React.useState<PicoBulkResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [filter, setFilter] = React.useState<PicoFilter>('all');
  const [search, setSearch] = React.useState('');
  const [sortBy, setSortBy] = React.useState<PicoSort>('year');
  // Ce que la table couvre : le sous-ensemble pertinent, ou tout le corpus. Le second
  // est un choix explicite, parce qu'il coûte des dizaines de mégaoctets.
  const [picoScope, setPicoScope] = React.useState<PicoScope>('relevant');
  // Les lignes montrées, par tranches de 100, remises à 100 quand la vue change (même
  // mécanique que la table d'extraction). La table s'arrêtait aux cent premières sans
  // autre recours que le CSV.
  const viewKey = `${filter}|${search}|${sortBy}`;
  const [shownRows, setShownRows] = React.useState({ key: viewKey, n: PICO_PAGE });
  const visible = shownRows.key === viewKey ? shownRows.n : PICO_PAGE;
  // Les lignes dépliées : P, I, C et O étaient coupés à trois lignes, sans recours.
  const [openRows, setOpenRows] = React.useState<Set<number>>(new Set());
  const toggleRow = (id: number) => setOpenRows(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  React.useEffect(() => {
    // The answer for the scope asked last (switching scope twice let the first answer land
    // last), and a fresh start: an error stayed over the next scope's answer.
    let alive = true;
    setLoading(true);
    setError(null);
    // Les articles PERTINENTS, page par page. Le corpus entier était le défaut, et sur
    // 52 765 articles cela faisait 66 Mo de JSON que le navigateur n'a jamais fini de
    // lire : l'onglet restait sur « Chargement des données PICO ». Le PICO ne s'extrait
    // que sur les pertinents, donc le reste ne portait qu'un `has_pico: false`.
    fetchAllScenarioPico(scenarioId, 40, picoScope)
      .then(d => { if (alive) setData(d); })
      .catch(e => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, picoScope]);

  // The PICO table leaves through the server's export (six formats, the PICO columns and
  // the study design included, formula-leading cells guarded): the CSV this page built
  // itself had no such guard (audit A8-34).
  const exportPico = (format: RelevantExportFormat) =>
    exportArticleIds(scenarioId, (data?.articles ?? []).filter(a => a.has_pico).map(a => a.id), format, { label: "pico" });

  // Filtered and sorted once per change of the rows or of the view (lib/picoRows.ts).
  const filtered = React.useMemo(
    () => (data ? picoRows(data.articles, filter, search, sortBy) : []),
    [data, filter, search, sortBy]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.pico.loadingData")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorPico")} />;

  const coverage = data.total > 0 ? Math.round(data.with_pico/data.total*100) : 0;

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Table2 size={14} className="text-brand-400" />}
        title={t("scenarioDetail.pico.title")}
        subtitle={t("scenarioDetail.pico.subtitle")}
      />
      {/* Stats bar */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {[
          {label:t("scenarioDetail.pico.statTotalArticles"),value:data.total,color:'text-white'},
          {label:t("scenarioDetail.pico.statWithPico"),value:data.with_pico,color:'text-brand-300'},
          {label:t("scenarioDetail.pico.statCoverage"),value:coverage+'%',color:coverage>70?'text-brand-300':coverage>40?'text-gold-400':'text-rose-300'},
          {label:t("scenarioDetail.pico.statWithoutPico"),value:data.total-data.with_pico,color:'text-white/50'},
        ].map(s=>(
          <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
            <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
            <div className="text-[10px] text-muted mt-0.5">{s.label}</div>
          </div>
        ))}
      </div>
      {/* Ce que la table couvre, et comment en changer. Sans cette ligne, « 1 011
          articles » se lisait comme la taille du corpus. */}
      <p className="text-[11px] text-white/50">
        {(data.scope === "all"
          ? t("scenarioDetail.pico.scopeAll")
          : t("scenarioDetail.pico.scopeRelevant"))
          .replace("{n}", data.total.toLocaleString())
          .replace("{corpus}", (data.corpus_total ?? data.total).toLocaleString())}
        {" "}
        <button onClick={() => setPicoScope(data.scope === "all" ? "relevant" : "all")}
          className="underline underline-offset-2 text-brand-300/90 hover:text-brand-300">
          {data.scope === "all"
            ? t("scenarioDetail.pico.scopeToRelevant")
            : t("scenarioDetail.pico.scopeToAll")
                .replace("{corpus}", (data.corpus_total ?? data.total).toLocaleString())}
        </button>
      </p>
      {/* Coverage bar */}
      <div className="rounded-xl border border-white/5 bg-white/2 p-3">
        <div className="flex justify-between text-[10px] text-muted mb-1.5">
          <span>{t("scenarioDetail.pico.coverageLabel")}</span><span>{data.with_pico}/{data.total}</span>
        </div>
        <div className="h-2 bg-white/5 rounded-full overflow-hidden">
          <div className="h-full bg-brand-500 rounded-full transition-all" style={{width:`${coverage}%`}}/>
        </div>
      </div>
      {/* Le chargement suit les pages jusqu'à une limite : au-delà, le tableau, son tri
          et son CSV ne portent que ce qui a été chargé, et le disent. */}
      {data.truncated && (
        <p className="rounded-xl border border-gold-500/20 bg-gold-500/5 px-3 py-2 text-[10px] text-gold-300">
          {t("scenarioDetail.pico.truncated")
            .replace("{n}", data.articles.length.toLocaleString())
            .replace("{total}", data.total.toLocaleString())}
        </p>
      )}
      {/* Controls */}
      <div className="flex flex-wrap gap-2 items-center">
        <input
          type="text" placeholder={t("scenarioDetail.pico.searchArticlePlaceholder")} value={search}
          aria-label={t("scenarioDetail.pico.searchArticlePlaceholder")}
          onChange={e=>setSearch(e.target.value)}
          className="flex-1 min-w-[200px] rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-brand-500/50"
        />
        <div className="flex gap-1">
          {(['all','with_pico','without_pico'] as const).map(f=>(
            <button key={f} onClick={()=>setFilter(f)} aria-pressed={filter===f}
              className={`px-2.5 py-1.5 rounded-lg text-[10px] font-medium transition ${
                filter===f?'bg-pill text-onpill font-semibold':'text-white/60 hover:text-white hover:bg-white/8'
              }`}
            >
              {f==='all'?t("scenarioDetail.pico.filterAll"):f==='with_pico'?t("scenarioDetail.pico.filterWithPico"):t("scenarioDetail.pico.filterWithoutPico")}
            </button>
          ))}
        </div>
        <select value={sortBy} onChange={e=>setSortBy(e.target.value as PicoSort)} aria-label={t("a11y.sortOrder")}
          className="rounded-lg border border-white/10 bg-white/5 px-2 py-1.5 text-[10px] text-white/70 focus:outline-none"
        >
          <option value="year">{t("scenarioDetail.pico.sortByYear")}</option>
          <option value="confidence">{t("scenarioDetail.pico.sortByConfidence")}</option>
          <option value="design">{t("scenarioDetail.pico.sortByDesign")}</option>
        </select>
        {data.with_pico > 0 && (
          <SubsetExportMenu title={t("scenarioDetail.pico.exportCsv")} run={exportPico} />
        )}
      </div>
      {/* Table */}
      <div className="overflow-x-auto rounded-2xl border border-white/5">
        <table className="w-full text-[10px] border-collapse">
          <thead>
            <tr className="border-b border-white/5 bg-white/3">
              {[t("scenarioDetail.pico.colTitle"),t("scenarioDetail.pico.colYear"),t("scenarioDetail.pico.colStudyType"),t("scenarioDetail.pico.colConfidence"),t("scenarioDetail.pico.colPopulation"),t("scenarioDetail.pico.colIntervention"),t("scenarioDetail.pico.colComparator"),t("scenarioDetail.pico.colOutcome")].map(h=>(
                <th key={h} className="text-left px-3 py-2 text-muted font-semibold uppercase tracking-wider whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {/* Trié sur TOUTES les lignes filtrées, puis montré par tranches : la
                tranche affichée est le début de l'ordre choisi, jamais un tri des seules
                lignes déjà à l'écran. Un clic sur une ligne la déplie. */}
            {filtered.slice(0, visible).map((a,i)=>{
              const open = openRows.has(a.id);
              return (
              <tr key={a.id} onClick={() => toggleRow(a.id)}
                title={open ? t("scenarioDetail.pico.collapseRow") : t("scenarioDetail.pico.expandRow")}
                className={`border-b border-white/3 transition cursor-pointer ${i%2===0?'bg-white/1':'bg-transparent'} hover:bg-white/4`}>
                <td className="px-3 py-2 max-w-[200px]">
                  <div className="flex items-start gap-1.5">
                    {a.has_pico
                      ? <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-brand-400 shrink-0"/>
                      : <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-white/20 shrink-0"/>
                    }
                    {/* The row opens on a click anywhere; the title is the button a
                        keyboard and a screen reader use, and it says whether it is open. */}
                    <button type="button" aria-expanded={open}
                      onClick={(e) => { e.stopPropagation(); toggleRow(a.id); }}
                      className={`text-left text-white/70 leading-4 ${open ? "" : "line-clamp-2"}`}>{a.title}</button>
                  </div>
                </td>
                <td className="px-3 py-2 text-white/50 font-mono whitespace-nowrap">{a.year||'-'}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {a.study_design
                    ? <span className="rounded-md bg-brand-500/10 border border-brand-500/20 px-1.5 py-0.5 text-brand-300">{a.study_design}</span>
                    : <span className="text-faint"> - </span>
                  }
                </td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {a.pico_confidence!=null
                    ? <span className={`font-mono font-semibold ${a.pico_confidence>0.7?'text-brand-300':a.pico_confidence>0.4?'text-gold-400':'text-rose-300'}`}>
                        {Math.round(a.pico_confidence*100)}%
                      </span>
                    : <span className="text-faint"> - </span>
                  }
                </td>
                {(['P','I','C','O'] as const).map(key=>(
                  <td key={key} className="px-3 py-2 max-w-[160px]">
                    <span className={`text-white/60 leading-4 ${open ? "whitespace-pre-line" : "line-clamp-3"}`}>{(a as any)[key]||<span className="text-faint"> - </span>}</span>
                  </td>
                ))}
              </tr>
              );
            })}
          </tbody>
        </table>
        {filtered.length > visible && (
          <div className="text-center py-3 text-[10px] text-muted">
            {t("scenarioDetail.pico.showingFirst")
              .replace("{n}", visible.toLocaleString())
              .replace("{total}", filtered.length.toLocaleString())}{" "}
            <button onClick={() => setShownRows({ key: viewKey, n: visible + PICO_PAGE })}
              className="text-brand-300 underline">
              {t("lists.loadMore").replace("{n}", String(Math.min(PICO_PAGE, filtered.length - visible)))}
            </button>
          </div>
        )}
        {filtered.length === 0 && (
          <div className="text-center py-8 text-xs text-faint">{t("scenarioDetail.pico.noArticleMatch")}</div>
        )}
      </div>
    </div>
  );
}

// ─── Section: Knowledge Graph (co-citations) ─────────────────────────────────

// ─── Knowledge graph: concept map (default) and article similarity network ────
//
// The concept map relates what the articles are ABOUT: typed concepts (pathogen, vector,
// host, population, exposure, intervention, outcome, method, place, design, setting,
// topic), one column per type, node size = number of articles citing the concept, link =
// cited by the same articles. Every node and link opens its articles. The similarity
// network (articles as nodes, cosine similarity as links) is kept as the second mode.

const CONCEPT_TYPE_ORDER: ConceptType[] = [
  "pathogen", "vector", "host", "population", "exposure", "intervention",
  "outcome", "method", "place", "setting", "design", "topic",
];
const CONCEPT_TYPE_COLORS: Record<ConceptType, string> = {
  pathogen: "#f472b6", vector: "#fb923c", host: "#fbbf24", population: "#34d399",
  exposure: "#a78bfa", intervention: "#60a5fa", outcome: "#22c55e", method: "#e879f9",
  place: "#38bdf8", setting: "#c084fc", design: "#94a3b8", topic: "#4ade80",
};
/** The theme hue of each type, the same colours as above as Tailwind names them. The node
 *  and its legend dot keep the fixed mid tone (a series colour, legible on both surfaces);
 *  the type's badge is text on a tint of it, so it reads the theme's variables: its 400 tint
 *  was 1.7:1 on the white surface of the light theme (audit A8-07). */
const CONCEPT_TYPE_HUE: Record<ConceptType, string> = {
  pathogen: "pink", vector: "orange", host: "amber", population: "emerald",
  exposure: "violet", intervention: "blue", outcome: "green", method: "fuchsia",
  place: "sky", setting: "purple", design: "slate", topic: "green",
};
/** A shade of a theme hue as a CSS colour: the light theme gives it the opposite shade. */
function themedHue(hue: string, shade: number, alpha = 1): string {
  return `rgb(var(--c-${hue}-${shade}) / ${alpha})`;
}

/** Label of a concept in the interface language; a place is an ISO2 code localised by the browser. */
function conceptLabel(n: ConceptNode, lang: string): string {
  if (n.type === "place") {
    try {
      const name = new Intl.DisplayNames([lang], { type: "region" }).of(n.label.en);
      if (name) return name;
    } catch { /* unknown code: keep it */ }
    return n.label.en;
  }
  const l = lang === "en" ? n.label.en : n.label.fr;
  return l || n.label.en || n.label.fr;
}

function KnowledgeGraphSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [mode, setMode] = React.useState<"concepts" | "articles">("concepts");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {(["concepts", "articles"] as const).map(m => (
          <button key={m} type="button" onClick={() => setMode(m)} aria-pressed={mode === m}
            className={`rounded-lg border px-3 py-1.5 text-xs transition ${mode === m
              ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
              : "border-white/10 bg-white/3 text-white/50 hover:text-white/80"}`}>
            {t(m === "concepts" ? "scenarioDetail.knowledgeGraph.modeConcepts" : "scenarioDetail.knowledgeGraph.modeArticles")}
          </button>
        ))}
      </div>
      {mode === "concepts"
        ? <ConceptMapView scenarioId={scenarioId} />
        : <ArticleSimilarityGraph scenarioId={scenarioId} />}
    </div>
  );
}

function ConceptMapView({ scenarioId }: { scenarioId: string }) {
  const chart = chartColors(useResolvedTheme());
  const { t, lang } = useI18n();
  const [data, setData] = React.useState<ConceptGraphData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [selected, setSelected] = React.useState<number | null>(null);
  const [hovered, setHovered] = React.useState<number | null>(null);
  const [latestOnly, setLatestOnly] = React.useState(false);
  const [showAll, setShowAll] = React.useState(false);
  // Choix de l'utilisateur sur CE qui entre dans le graphe : catégories masquées,
  // concepts retirés un par un, et nombre minimal d'articles derrière un concept.
  // Conservé par scénario (localStorage) : un graphe composé pour une présentation
  // survit au rechargement de la page.
  const filterKey = `literev-kg-filter-${scenarioId}`;
  const [hiddenTypes, setHiddenTypes] = React.useState<Set<ConceptType>>(new Set());
  const [hiddenNodes, setHiddenNodes] = React.useState<Set<number>>(new Set());
  const [minArticles, setMinArticles] = React.useState(1);
  const [filtersReady, setFiltersReady] = React.useState(false);
  // Restreindre le corpus invalide la carte en cache : elle décrivait le corpus d'avant.
  const [reloadKey, setReloadKey] = React.useState(0);
  // Le suivi de l'annotation a perdu le contact : le serveur continue sans doute.
  const [pollLost, setPollLost] = React.useState(false);
  // Le concept dont les voisins sont dépliés (tous, et non les huit premiers).
  const [neighboursOpenFor, setNeighboursOpenFor] = React.useState<number | null>(null);

  React.useEffect(() => {
    setFiltersReady(false);
    try {
      const raw = localStorage.getItem(filterKey);
      const saved = raw ? JSON.parse(raw) : null;
      setHiddenTypes(new Set<ConceptType>(saved?.hiddenTypes ?? []));
      setHiddenNodes(new Set<number>(saved?.hiddenNodes ?? []));
      setMinArticles(Number(saved?.minArticles) > 0 ? Number(saved.minArticles) : 1);
    } catch {
      setHiddenTypes(new Set()); setHiddenNodes(new Set()); setMinArticles(1);
    }
    setFiltersReady(true);
  }, [filterKey]);

  React.useEffect(() => {
    if (!filtersReady) return;                       // ne pas écraser avant d'avoir lu
    try {
      localStorage.setItem(filterKey, JSON.stringify({
        hiddenTypes: [...hiddenTypes], hiddenNodes: [...hiddenNodes], minArticles,
      }));
    } catch { /* navigation privée : le filtre reste simplement en mémoire */ }
  }, [filterKey, filtersReady, hiddenTypes, hiddenNodes, minArticles]);

  const toggleType = (ty: ConceptType) => setHiddenTypes(prev => {
    const next = new Set(prev);
    if (next.has(ty)) next.delete(ty); else next.add(ty);
    return next;
  });
  const hideNode = (id: number) => setHiddenNodes(prev => new Set(prev).add(id));
  const resetFilters = () => { setHiddenTypes(new Set()); setHiddenNodes(new Set()); setMinArticles(1); };

  React.useEffect(() => {
    let cancelled = false;
    let poll: PollHandle<ConceptGraphData> | null = null;
    setLoading(true); setError(null); setSelected(null); setShowAll(false); setPollLost(false);
    fetchConceptGraph(scenarioId)
      .then(d => {
        if (cancelled) return;
        setData(d);
        setLoading(false);
        // The API normalises the missing concepts in the background: re-read the map for
        // as long as it says so. It stopped after 40 reads (4 minutes) and the banner kept
        // promising a refresh that never came.
        if (!d.enriching) return;
        poll = pollJob({
          intervalMs: 6000, read: () => fetchConceptGraph(scenarioId),
          running: s => !!s.enriching, onStatus: s => { if (!cancelled) setData(s); },
        });
        poll.promise.then(out => { if (!cancelled && out.kind === "lost") setPollLost(true); });
      })
      .catch((e: Error) => { if (!cancelled) { setError(errorText(e)); setLoading(false); } });
    return () => { cancelled = true; poll?.cancel(); };
  }, [scenarioId, reloadKey]);

  if (loading && !data) return <LoadingSpinner text={t("scenarioDetail.knowledgeGraph.calculating")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorKnowledgeGraph")} />;
  if (!data.nodes.length) {
    return (
      <div className="space-y-2 p-4 text-xs text-muted">
        <p>{t("scenarioDetail.knowledgeGraph.noConcepts")}</p>
        {data.enriching && <p className="flex items-center gap-2 text-brand-300"><Loader2 size={12} className="animate-spin" />{t("scenarioDetail.knowledgeGraph.enriching")}</p>}
        <ConceptAnnotationStatus scenarioId={scenarioId} data={data} onStarted={() => setReloadKey(k => k + 1)} />
      </div>
    );
  }

  // ── Layered layout: one column per type, nodes stacked by article count ─────
  // Le graphe ne montre que ce que l'utilisateur a retenu : catégories cochées,
  // concepts non retirés, au moins `minArticles` articles derrière chacun ; puis, faute
  // de place, quatorze concepts par colonne. Cette dernière coupe est l'affaire de
  // l'écran seul : l'export et la restriction envoient les FILTRES, que le serveur
  // applique à l'index complet des concepts (lib/conceptMap.ts).
  const presentTypes = CONCEPT_TYPE_ORDER.filter(ty => data.nodes.some(n => n.type === ty));
  const keep = (n: ConceptNode) => !hiddenNodes.has(n.id) && n.count >= minArticles;
  const countInType = (ty: ConceptType) => data.nodes.filter(n => n.type === ty && keep(n)).length;
  const mapFilters = { hiddenTypes, hiddenNodes, minArticles };
  const composed = composeConceptMap(data, mapFilters, CONCEPT_TYPE_ORDER);
  const { types, byType, shown, filtersActive } = composed;
  const composedCount = composedConceptCount(data, mapFilters);
  const cutTypes = composed.perType.filter(p => p.total > p.shown);
  const maxCount = Math.max(1, ...data.nodes.map(n => n.count));
  const radius = (n: ConceptNode) => 4 + 12 * Math.sqrt(n.count / maxCount);
  const W = 980;
  const rows = Math.max(1, ...types.map(ty => (byType[ty] ?? []).length));
  const H = Math.max(420, 70 + rows * 30);
  const colW = W / Math.max(1, types.length);
  const pos: Record<number, { x: number; y: number }> = {};
  types.forEach((ty, ci) => {
    const list = byType[ty] ?? [];
    const x = colW * ci + colW / 2;
    const step = Math.min(30, (H - 70) / Math.max(1, list.length));
    const total = step * (list.length - 1);
    list.forEach((n, ri) => { pos[n.id] = { x, y: 40 + (H - 40) / 2 - total / 2 + ri * step }; });
  });
  const nodeById = new Map(data.nodes.map(n => [n.id, n]));
  const edges = data.edges.filter(e => shown.has(e.source) && shown.has(e.target));
  const maxW = Math.max(1, ...edges.map(e => e.weight));
  const focus = selected ?? hovered;
  const incident = (id: number) => focus !== null && edges.some(e =>
    (e.source === focus && e.target === id) || (e.target === focus && e.source === id));
  const dimmed = (id: number) => focus !== null && id !== focus && !incident(id);
  const label = (n: ConceptNode) => conceptLabel(n, lang);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const sel = selected !== null ? (nodeById.get(selected) ?? null) : null;
  const neighbours = sel
    ? edges.filter(e => e.source === sel.id || e.target === sel.id)
        .map(e => ({ n: nodeById.get(e.source === sel.id ? e.target : e.source), w: e.weight }))
        .filter((x): x is { n: ConceptNode; w: number } => !!x.n)
        .sort((a, b) => b.w - a.w)
    : [];
  const selArticles = sel
    ? sel.articles.map(id => ({ id, a: data.articles[String(id)] })).filter(x => x.a)
        .filter(x => !latestOnly || (data.latest_year !== null && x.a.y === data.latest_year))
    : [];
  const links = [...edges].sort((a, b) => b.weight - a.weight).slice(0, 10);
  // Le sous-titre compte ce qui est AFFICHÉ : annoncer le total du payload pendant
  // qu'une partie est masquée serait exactement le genre d'écart qu'on corrige ailleurs.
  const subtitle = t("scenarioDetail.knowledgeGraph.conceptSubtitle")
    .replace("{n}", String(shown.size)).replace("{e}", String(edges.length))
    .replace("{a}", String(data.n_articles))
    + (filtersActive ? ` · ${t("scenarioDetail.knowledgeGraph.filtered")
        .replace("{total}", String(data.nodes.length))}` : "");
  const nameOf = (id: number) => { const n = nodeById.get(id); return n ? label(n) : "?"; };
  // A render helper, not a component: one declared here would be a new type at every render.
  const badge = (ty: ConceptType) => (
    <span className="rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider"
      style={{ background: themedHue(CONCEPT_TYPE_HUE[ty], 400, 0.13), color: themedHue(CONCEPT_TYPE_HUE[ty], 300) }}>
      {typeName(ty)}
    </span>
  );

  return (
    <div className="space-y-4">
      <SectionHeader icon={<Network size={14} className="text-brand-400" />}
        title={t("scenarioDetail.knowledgeGraph.conceptTitle")} subtitle={subtitle} />

      {/* La carte n'est plus effacée quand le corpus bouge : son annotation coûte un
          appel par article. Elle est servie, et elle dit de quel corpus elle parle. */}
      {data.stale && <StaleNote builtAt={data.built_at} movedAt={data.corpus_moved_at} />}
      {data.enriching && (
        <div className="flex items-center gap-2 rounded-xl border border-brand-500/20 bg-brand-500/5 px-3 py-2 text-xs text-brand-200">
          <Loader2 size={12} className="animate-spin shrink-0" />{t("scenarioDetail.knowledgeGraph.enriching")}
        </div>
      )}
      {!data.enriching && data.source === "structured" && (
        <div className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">
          {t("scenarioDetail.knowledgeGraph.structuredOnly")}
        </div>
      )}
      {/* L'annotation ne part plus à la lecture de la carte : ses comptes, et le bouton qui la lance. */}
      <ConceptAnnotationStatus scenarioId={scenarioId} data={data} onStarted={() => setReloadKey(k => k + 1)} />

      <div className="flex flex-wrap items-center gap-3">
        {data.latest_year !== null && (
          <button type="button" onClick={() => setLatestOnly(v => !v)} aria-pressed={latestOnly}
            className={`rounded-lg border px-2.5 py-1 text-[11px] transition ${latestOnly
              ? "border-amber-400/40 bg-amber-400/15 text-amber-200" : "border-white/10 bg-white/3 text-white/50 hover:text-white/80"}`}>
            {t("scenarioDetail.knowledgeGraph.highlightYear").replace("{year}", String(data.latest_year))}
          </button>
        )}
        {/* Catégories : cliquer en retire une du graphe, recliquer la remet. */}
        <div className="flex flex-wrap gap-2">
          {presentTypes.map(ty => {
            const off = hiddenTypes.has(ty);
            return (
              <button key={ty} type="button" onClick={() => toggleType(ty)} aria-pressed={!off}
                title={t(off ? "scenarioDetail.knowledgeGraph.includeType" : "scenarioDetail.knowledgeGraph.excludeType")
                  .replace("{type}", typeName(ty))}
                className={`flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[10px] transition ${off
                  ? "border-white/5 bg-transparent text-faint line-through"
                  : "border-white/10 bg-white/5 text-white/70 hover:border-white/25"}`}>
                <span className="h-2 w-2 rounded-full shrink-0"
                  style={{ background: off ? "transparent" : CONCEPT_TYPE_COLORS[ty],
                           border: off ? `1px solid ${CONCEPT_TYPE_COLORS[ty]}66` : undefined }} />
                {typeName(ty)} <span className="font-mono text-faint">{countInType(ty)}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Seuil d'inclusion et remise à zéro de la composition. */}
      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2 text-[11px] text-white/50">
          <span>{t("scenarioDetail.knowledgeGraph.minArticles")}</span>
          <input type="range" min={1} max={Math.max(2, Math.min(20, maxCount))} step={1} value={minArticles}
            onChange={e => setMinArticles(parseInt(e.target.value, 10))}
            className="w-28 accent-brand-500" />
          <span className="font-mono text-brand-300">{minArticles}</span>
        </label>
        {hiddenNodes.size > 0 && (
          <span className="text-[11px] text-muted">
            {t("scenarioDetail.knowledgeGraph.removedConcepts").replace("{n}", String(hiddenNodes.size))}
          </span>
        )}
        {filtersActive && (
          <button type="button" onClick={resetFilters}
            className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white">
            {t("scenarioDetail.knowledgeGraph.resetFilters")}
          </button>
        )}
        {/* La liste des articles de la carte TELLE QU'ELLE EST COMPOSÉE : tous les
            concepts de l'index que les choix de l'utilisateur retiennent, et non les seuls
            concepts que l'écran a la place de dessiner. Une carte filtrée pour une
            question précise devient ainsi une bibliographie complète. */}
        <SubsetExportMenu
          disabled={composedCount === 0}
          title={t("scenarioDetail.knowledgeGraph.exportVisible")
            .replace("{n}", composedCount.toLocaleString())}
          run={format => exportConceptArticles(
            scenarioId, [], format, { composed: composedFilter(data, mapFilters) })}
        />
      </div>

      {/* Ce que l'écran ne dessine pas, dit : quatorze concepts par colonne, sur les
          noeuds que le serveur garde pour la carte. L'export et la restriction n'en
          tiennent pas compte. */}
      {(cutTypes.length > 0 || (data.concepts_total ?? 0) > data.nodes.length || pollLost) && (
        <div className="rounded-xl border border-white/8 bg-white/2 px-3 py-2 text-[10px] leading-4 text-muted space-y-0.5">
          {cutTypes.length > 0 && (
            <p>
              {t("scenarioDetail.knowledgeGraph.drawnPerType")
                .replace("{max}", String(CONCEPTS_DRAWN_PER_TYPE))
                .replace("{list}", cutTypes.map(p => t("scenarioDetail.knowledgeGraph.drawnOf")
                  .replace("{type}", typeName(p.type))
                  .replace("{shown}", String(p.shown))
                  .replace("{total}", p.total.toLocaleString())).join(", "))}
            </p>
          )}
          {data.max_nodes != null && data.concepts_total != null && data.concepts_total > data.nodes.length && (
            <p>
              {t("scenarioDetail.knowledgeGraph.serverCap")
                .replace("{nodes}", String(data.nodes.length))
                .replace("{min}", String(data.min_count ?? 1))
                .replace("{total}", data.concepts_total.toLocaleString())
                .replace("{max}", String(data.max_nodes))}
            </p>
          )}
          {pollLost && <p className="text-gold-300/80">{t("jobs.lostContact")}</p>}
        </div>
      )}

      {/* Composer la carte est déjà une façon de dire ce qui compte : la restreindre au
          corpus est le geste suivant. La sélection est la carte composée, ses FILTRES,
          appliqués à l'index complet : exactement ce que l'export produit. Seul un choix
          de l'utilisateur l'ouvre, jamais la place qui manque à l'écran. */}
      <SubsetNarrowPanel
        scenarioId={scenarioId}
        selection={{ concept_filter: composedFilter(data, mapFilters) }}
        enabled={filtersActive && composedCount > 0}
        onApplied={() => setReloadKey(k => k + 1)}
      />

      {types.length === 0 && (
        <p className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">
          {t("scenarioDetail.knowledgeGraph.everythingFiltered")}
        </p>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 overflow-x-auto">
          <svg width="100%" viewBox={`0 0 ${W} ${H}`} className="bg-[rgb(var(--chart-surface))] rounded-2xl border border-white/5" style={{ minWidth: 640 }}>
            {types.map((ty, ci) => (
              <g key={ty}>
                <circle cx={colW * ci + 14} cy={18} r={3} fill={CONCEPT_TYPE_COLORS[ty]} />
                <text x={colW * ci + 22} y={21} fontSize="9.5" fontWeight="700" fill={chart.ink} fillOpacity={0.6}
                  className="uppercase select-none" style={{ letterSpacing: 0.8 }}>{typeName(ty)}</text>
              </g>
            ))}
            {edges.map((e, i) => {
              const a = pos[e.source], b = pos[e.target];
              if (!a || !b) return null;
              const mx = (a.x + b.x) / 2;
              const hot = focus !== null && (e.source === focus || e.target === focus);
              const base = 0.10 + 0.30 * (e.weight / maxW);
              return (
                <path key={i} d={`M ${a.x} ${a.y} C ${mx} ${a.y}, ${mx} ${b.y}, ${b.x} ${b.y}`} fill="none"
                  stroke={hot ? chart.ink : chart.edge} strokeWidth={0.6 + 3 * (e.weight / maxW)}
                  strokeOpacity={focus === null ? base : hot ? 0.85 : 0.04} className="cursor-pointer"
                  onClick={() => setSelected(e.source)}>
                  <title>{`${nameOf(e.source)} - ${nameOf(e.target)} · ${e.weight}`}</title>
                </path>
              );
            })}
            {types.map((ty, ci) => (byType[ty] ?? []).map(n => {
              const p = pos[n.id];
              if (!p) return null;
              const r = radius(n);
              const color = CONCEPT_TYPE_COLORS[n.type];
              const isSel = selected === n.id;
              const faded = dimmed(n.id) || (latestOnly && n.new_count === 0);
              const rightSide = ci < types.length - 1;
              const txt = label(n);
              return (
                <g key={n.id} className="cursor-pointer" opacity={faded ? 0.18 : 1}
                  onClick={() => setSelected(isSel ? null : n.id)}
                  onMouseEnter={() => setHovered(n.id)} onMouseLeave={() => setHovered(null)}>
                  <title>{`${txt} · ${n.count}`}</title>
                  {isSel && <circle cx={p.x} cy={p.y} r={r + 5} fill="none" stroke={chart.ink} strokeWidth="1.2" strokeDasharray="3,2" opacity={0.8} />}
                  {latestOnly && n.new_count > 0 && <circle cx={p.x} cy={p.y} r={r + 3} fill="none" stroke={chart.highlight} strokeWidth="1.5" />}
                  <circle cx={p.x} cy={p.y} r={r} fill={color} fillOpacity={0.85} stroke={isSel ? chart.ink : color} strokeWidth={isSel ? 1.5 : 0.6} />
                  <text x={rightSide ? p.x + r + 4 : p.x - r - 4} y={p.y + 3} fontSize="9" fill={chart.ink} fillOpacity={0.85}
                    textAnchor={rightSide ? "start" : "end"} className="select-none">
                    {txt.length > 26 ? `${txt.slice(0, 25)}…` : txt}
                    <tspan fill={chart.ink} fillOpacity={0.6} fontSize="7.5"> {n.count}</tspan>
                  </text>
                </g>
              );
            }))}
          </svg>
        </div>

        <div className="space-y-3">
          {sel ? (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1 min-w-0">
                  {badge(sel.type)}
                  <p className="text-sm font-bold text-white leading-5 break-words">{label(sel)}</p>
                  <p className="text-[10px] text-white/50">
                    {sel.count} {t("scenarioDetail.knowledgeGraph.subtitleArticles")}
                    {data.latest_year !== null && sel.new_count > 0 && (
                      <span className="text-amber-300"> · {sel.new_count} {t("scenarioDetail.knowledgeGraph.newIn").replace("{year}", String(data.latest_year))}</span>
                    )}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {/* TOUS les articles du concept, pas les 40 que le panneau liste :
                      le serveur recalcule la carte sans le plafond d'affichage. */}
                  <SubsetExportMenu
                    compact
                    title={t("scenarioDetail.knowledgeGraph.exportConcept")}
                    run={format => exportConceptArticles(
                      scenarioId, [{ type: sel.type, label: sel.label.en }], format)}
                  />
                  <button type="button" onClick={() => { hideNode(sel.id); setSelected(null); }}
                    title={t("scenarioDetail.knowledgeGraph.removeConcept")}
                    className="rounded border border-white/10 px-1.5 py-0.5 text-[9px] text-muted hover:border-rose-400/40 hover:text-rose-300">
                    {t("scenarioDetail.knowledgeGraph.removeConcept")}
                  </button>
                  <button type="button" onClick={() => setSelected(null)} aria-label={t("common.close")} className="text-faint hover:text-white text-xs">✕</button>
                </div>
              </div>
              {neighbours.length > 0 && (
                <div className="space-y-1">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.connectedConcepts")}</p>
                  {(neighboursOpenFor === sel.id ? neighbours : neighbours.slice(0, 8)).map(({ n, w }) => (
                    <button key={n.id} type="button" onClick={() => setSelected(n.id)}
                      className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3">
                      <span className="flex items-center gap-1.5 min-w-0">
                        <span className="h-1.5 w-1.5 rounded-full shrink-0" style={{ background: CONCEPT_TYPE_COLORS[n.type] }} />
                        <span className="truncate text-white/70" title={label(n)}>{label(n)}</span>
                      </span>
                      <span className="font-mono text-brand-300 shrink-0">{w}</span>
                    </button>
                  ))}
                  {neighbours.length > 8 && (
                    <button type="button" onClick={() => setNeighboursOpenFor(neighboursOpenFor === sel.id ? null : sel.id)}
                      className="text-[10px] text-brand-300 hover:underline">
                      {neighboursOpenFor === sel.id
                        ? t("lists.showLess")
                        : t("lists.showAll").replace("{n}", String(neighbours.length))}
                    </button>
                  )}
                </div>
              )}
              <div className="space-y-1">
                <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.articlesOf")}</p>
                {(showAll ? selArticles : selArticles.slice(0, 8)).map(({ id, a }) => {
                  const href = a.doi ? `https://doi.org/${a.doi}` : a.pmid ? `https://pubmed.ncbi.nlm.nih.gov/${a.pmid}/` : null;
                  return (
                    <div key={id} className="flex items-start gap-1.5 text-[10px]">
                      <span className="font-mono text-faint shrink-0 w-8">{a.y ?? "-"}</span>
                      <span className="text-white/65 leading-3 line-clamp-2 flex-1" title={a.t}>{a.t}</span>
                      {href && <a href={href} target="_blank" rel="noreferrer" className="text-brand-300 shrink-0"><ExternalLink size={10} /></a>}
                    </div>
                  );
                })}
                {!showAll && selArticles.length > 8 && (
                  <button type="button" onClick={() => setShowAll(true)} className="text-[10px] text-brand-300 hover:underline">
                    {t("scenarioDetail.knowledgeGraph.showAll")} ({selArticles.length})
                  </button>
                )}
                {/* La charge utile ne transporte qu'un échantillon des articles d'un
                    concept très fréquent. Le dire ICI : l'entête annonce le total (1 200)
                    et « Tout afficher » en listait 40 sans que rien n'explique l'écart. */}
                {(sel.articles_listed ?? sel.articles.length) < sel.count && (
                  <p className="text-[9px] text-faint leading-3">
                    {t("scenarioDetail.knowledgeGraph.articlesTruncated")
                      .replace("{listed}", String(sel.articles_listed ?? sel.articles.length))
                      .replace("{total}", String(sel.count))}
                  </p>
                )}
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <Network size={20} aria-hidden="true" className="text-white/20 mx-auto mb-2" />
              <p className="text-[10px] text-faint">{t("scenarioDetail.knowledgeGraph.clickConcept")}</p>
            </div>
          )}

          {links.length > 0 && (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.strongestLinks")}</p>
              {links.map((e, i) => (
                <button key={i} type="button" onClick={() => setSelected(e.source)}
                  className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3">
                  <span className="truncate text-white/65" title={`${nameOf(e.source)} - ${nameOf(e.target)}`}>{nameOf(e.source)} <span className="text-faint"> - </span> {nameOf(e.target)}</span>
                  <span className="font-mono text-brand-300 shrink-0">{e.weight}</span>
                </button>
              ))}
            </div>
          )}

          {data.triples.length > 0 && (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.documentedChains")}</p>
              {data.triples.map((tr, i) => (
                <div key={i} className="flex items-center justify-between gap-2 text-[10px]">
                  <span className="truncate text-white/65" title={tr.nodes.map(nameOf).join(" › ")}>{tr.nodes.map(nameOf).join(" › ")}</span>
                  <span className="font-mono text-brand-300 shrink-0">{tr.count}</span>
                </div>
              ))}
            </div>
          )}

          {data.gaps.length > 0 && (
            <div className="rounded-2xl border border-amber-400/15 bg-amber-400/5 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-amber-200/70">{t("scenarioDetail.knowledgeGraph.evidenceGaps")}</p>
              <p className="text-[9px] text-faint">{t("scenarioDetail.knowledgeGraph.gapsHint")}</p>
              {data.gaps.map((g, i) => (
                <div key={i} className="text-[10px] text-white/65 truncate" title={`${nameOf(g.nodes[0])} × ${nameOf(g.nodes[1])}`}>{nameOf(g.nodes[0])} <span className="text-amber-300/70">×</span> {nameOf(g.nodes[1])}</div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function ArticleSimilarityGraph({ scenarioId }: { scenarioId: string }) {
  const chart = chartColors(useResolvedTheme());
  const { t } = useI18n();
  const [data, setData] = React.useState<KnowledgeGraphData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [hoveredNode, setHoveredNode] = React.useState<number | null>(null);
  const [selectedNode, setSelectedNode] = React.useState<number | null>(null);
  const [tooltip, setTooltip] = React.useState<{x:number;y:number;node:KGNode}|null>(null);
  const [minSim, setMinSim] = React.useState(0.35);
  const [attempt, setAttempt] = React.useState(0);

  // Each read starts clean: a failed read left its error behind, and every later answer,
  // a good one too, still drew the error box. A read overtaken by the next (the slider
  // moved again) writes nothing.
  React.useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    fetchKnowledgeGraph(scenarioId, 400, minSim)
      .then(d => { if (alive) setData(d); })
      .catch(e => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, minSim, attempt]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.knowledgeGraph.calculating")} />;
  if (error || !data) return (
    <div className="space-y-2">
      <ErrorBox message={error ?? t("scenarioDetail.common.errorKnowledgeGraph")} />
      <button type="button" onClick={() => setAttempt(a => a + 1)}
        className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
        {t("common.retry")}
      </button>
    </div>
  );
  if (!data.nodes.length) return <div className="text-xs text-muted p-4">{t("scenarioDetail.knowledgeGraph.noArticleEmbeddings")}</div>;

  const W = 700, H = 500;
  const CLUSTER_COLORS = [
    "#22c55e","#38bdf8","#a78bfa","#fb923c","#f472b6",
    "#34d399","#fbbf24","#60a5fa","#e879f9","#4ade80",
  ];
  const PASTEL = [
    "rgba(34,197,94,0.08)","rgba(56,189,248,0.08)","rgba(167,139,250,0.08)",
    "rgba(251,146,60,0.08)","rgba(244,114,182,0.08)","rgba(52,211,153,0.08)",
    "rgba(251,191,36,0.08)","rgba(96,165,250,0.08)","rgba(232,121,249,0.08)",
  ];

  // Force-directed layout simulation (static, pre-computed)
  // Use cluster assignment to position nodes in cluster groups
  const clusterCenters: Record<number, {x:number;y:number}> = {};
  const uniqueClusters = [...new Set(data.nodes.map(n => n.cluster))];
  uniqueClusters.forEach((cid, i) => {
    const angle = (2 * Math.PI * i) / uniqueClusters.length - Math.PI / 2;
    const r = Math.min(W, H) * 0.3;
    clusterCenters[cid] = { x: W/2 + r * Math.cos(angle), y: H/2 + r * Math.sin(angle) };
  });

  // Position nodes around their cluster center with jitter based on degree
  const nodePositions: Record<number, {x:number;y:number}> = {};
  const clusterNodeCounts: Record<number, number> = {};
  data.nodes.forEach(n => { clusterNodeCounts[n.cluster] = (clusterNodeCounts[n.cluster] || 0) + 1; });
  const clusterNodeIdx: Record<number, number> = {};
  data.nodes.forEach(n => {
    const idx = clusterNodeIdx[n.cluster] || 0;
    clusterNodeIdx[n.cluster] = idx + 1;
    const count = clusterNodeCounts[n.cluster];
    const center = clusterCenters[n.cluster] || {x: W/2, y: H/2};
    const spread = Math.min(80, 20 + count * 4);
    const angle2 = (2 * Math.PI * idx) / count;
    const r2 = spread * (0.3 + 0.7 * (idx / count));
    nodePositions[n.id] = {
      x: Math.max(20, Math.min(W-20, center.x + r2 * Math.cos(angle2))),
      y: Math.max(20, Math.min(H-20, center.y + r2 * Math.sin(angle2))),
    };
  });

  const nodeMap = new Map(data.nodes.map(n => [n.id, n]));
  const maxDegree = Math.max(1, ...data.nodes.map(n => n.degree));

  const isActive = (nodeId: number) => {
    if (!selectedNode) return true;
    if (nodeId === selectedNode) return true;
    return data.edges.some(e =>
      (e.source === nodeId || e.target === nodeId) &&
      (e.source === selectedNode || e.target === selectedNode)
    );
  };

  const selectedNodeData = selectedNode ? nodeMap.get(selectedNode) : null;

  return (
    <div className="space-y-4">
      <SectionHeader
        icon={<Network size={14} className="text-brand-400" />}
        title={t("scenarioDetail.knowledgeGraph.title")}
        subtitle={
          (data.n_total && data.n_total > data.n_nodes
            ? `${data.n_nodes} ${t("scenarioDetail.knowledgeGraph.subtitleMostRelevantPrefix")} ${data.n_total} · `
            : `${data.n_nodes} ${t("scenarioDetail.knowledgeGraph.subtitleArticles")} · `) +
          `${data.n_edges} ${t("scenarioDetail.knowledgeGraph.subtitleLinks")} · ${data.n_clusters} ${t("scenarioDetail.knowledgeGraph.subtitleCommunities")} · ${t("scenarioDetail.knowledgeGraph.subtitleProximity")}`
        }
      />

      {/* Contrôles */}
      <div className="flex flex-wrap items-center gap-4">
        <div className="flex items-center gap-2 text-xs text-white/50">
          <span>{t("scenarioDetail.knowledgeGraph.similarityThreshold")}</span>
          <input type="range" min={0.2} max={0.7} step={0.05} value={minSim}
            aria-label={t("scenarioDetail.knowledgeGraph.similarityThreshold")}
            onChange={e => setMinSim(parseFloat(e.target.value))}
            className="w-28 accent-brand-500"
          />
          <span className="font-mono text-brand-300">{minSim.toFixed(2)}</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {[...data.clusters].sort((a,b)=>b.size-a.size).slice(0,5).map((c) => {
            const i = uniqueClusters.indexOf(c.id);
            return (
              <span key={c.id}
                className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/3 px-2 py-1 text-[10px] text-white/50"
              >
                <span className="h-2 w-2 rounded-full shrink-0" style={{background: CLUSTER_COLORS[i % CLUSTER_COLORS.length]}}/>
                <span className="text-white/70">{c.label || `${t("scenarioDetail.knowledgeGraph.groupFallback")} ${c.id + 1}`}</span>
                <span className="text-faint font-mono">· {c.size}</span>
              </span>
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* SVG Graph */}
        <div className="lg:col-span-2">
          <svg width="100%" viewBox={`0 0 ${W} ${H}`}
            className="bg-[rgb(var(--chart-surface))] rounded-2xl border border-white/5 overflow-visible"
            style={{maxHeight: 500}}
          >
            <defs>
              <filter id="kg-glow"><feGaussianBlur stdDeviation="3" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
              <filter id="kg-glow-sm"><feGaussianBlur stdDeviation="1.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
              {uniqueClusters.map((cid, i) => (
                <radialGradient key={cid} id={`kg-rg-${cid}`} cx="50%" cy="50%" r="50%">
                  <stop offset="0%" stopColor={CLUSTER_COLORS[i % CLUSTER_COLORS.length]} stopOpacity="0.9"/>
                  <stop offset="100%" stopColor={CLUSTER_COLORS[i % CLUSTER_COLORS.length]} stopOpacity="0.3"/>
                </radialGradient>
              ))}
            </defs>

            {/* Cluster halos */}
            {uniqueClusters.map((cid, i) => {
              const center = clusterCenters[cid];
              const count = clusterNodeCounts[cid] || 1;
              const r = Math.min(90, 30 + count * 5);
              return (
                <ellipse key={cid}
                  cx={center.x} cy={center.y}
                  rx={r * 1.4} ry={r}
                  fill={PASTEL[i % PASTEL.length]}
                  stroke={CLUSTER_COLORS[i % CLUSTER_COLORS.length]}
                  strokeWidth="0.5" strokeOpacity="0.3"
                />
              );
            })}

            {/* Edges */}
            {data.edges.map((e, i) => {
              const pa = nodePositions[e.source];
              const pb = nodePositions[e.target];
              if (!pa || !pb) return null;
              const active = isActive(e.source) && isActive(e.target);
              const highlighted = selectedNode && (e.source === selectedNode || e.target === selectedNode);
              return (
                <line key={i}
                  x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y}
                  stroke={chart.ink} strokeOpacity={highlighted ? 0.4 : 0.08}
                  strokeWidth={highlighted ? e.weight * 2 : e.weight * 0.5}
                  opacity={active ? 1 : 0.1}
                />
              );
            })}

            {/* Nodes */}
            {data.nodes.map(n => {
              const pos = nodePositions[n.id];
              if (!pos) return null;
              const ci = uniqueClusters.indexOf(n.cluster);
              const color = CLUSTER_COLORS[ci % CLUSTER_COLORS.length];
              const r = Math.max(4, Math.min(12, 3 + (n.degree / maxDegree) * 9));
              const active = isActive(n.id);
              const sel = selectedNode === n.id;
              const hov = hoveredNode === n.id;
              return (
                <g key={n.id}
                  className="cursor-pointer"
                  onClick={() => setSelectedNode(sel ? null : n.id)}
                  onMouseEnter={_e => { setHoveredNode(n.id); setTooltip({x: pos.x, y: pos.y, node: n}); }}
                  onMouseLeave={() => { setHoveredNode(null); setTooltip(null); }}
                >
                  {(sel || hov) && <circle cx={pos.x} cy={pos.y} r={r + 6} fill={color} opacity={0.15}/>}
                  {sel && <circle cx={pos.x} cy={pos.y} r={r + 4} fill="none" stroke={color} strokeWidth="1.5" strokeDasharray="3,2" opacity={0.7}/>}
                  <circle
                    cx={pos.x} cy={pos.y} r={sel || hov ? r + 2 : r}
                    fill={`url(#kg-rg-${n.cluster})`}
                    stroke={sel ? chart.ink : color}
                    strokeWidth={sel ? 1.5 : 0.8}
                    opacity={active ? 1 : 0.15}
                    filter={(sel || hov) ? "url(#kg-glow)" : undefined}
                  />
                </g>
              );
            })}

            {/* Tooltip */}
            {tooltip && (() => {
              const n = tooltip.node;
              const x = tooltip.x;
              const y = tooltip.y;
              const title = (n.title || '').slice(0, 50);
              const meta = `${n.year || 'N/A'} · ${n.design} · ${n.degree} ${t("scenarioDetail.knowledgeGraph.tooltipConnections")}`;
              const tw = Math.max(title.length, meta.length) * 4.5 + 16;
              const tx = Math.max(tw/2 + 4, Math.min(W - tw/2 - 4, x));
              const ty = y - 30;
              return (
                <g>
                  <rect x={tx - tw/2} y={ty - 22} width={tw} height={28}
                    rx="5" fill={chart.surface} fillOpacity={0.95} stroke={chart.ink} strokeOpacity={0.15} strokeWidth="0.8"/>
                  <text x={tx} y={ty - 10} textAnchor="middle" fontSize="7.5" fill={chart.ink} fillOpacity={0.9}
                    className="pointer-events-none select-none" fontWeight="600">{title}</text>
                  <text x={tx} y={ty + 1} textAnchor="middle" fontSize="6.5" fill={chart.ink} fillOpacity={0.6}
                    className="pointer-events-none select-none">{meta}</text>
                </g>
              );
            })()}
          </svg>
        </div>

        {/* Panel latéral */}
        <div className="space-y-3">
          {selectedNodeData ? (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <p className="text-xs font-bold text-white leading-4">{selectedNodeData.title}</p>
                <button onClick={() => setSelectedNode(null)} aria-label={t("common.close")} className="text-faint hover:text-white text-xs shrink-0">✕</button>
              </div>
              <div className="space-y-1.5 text-[10px] text-white/50">
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.year")}</span><span className="text-white/70">{selectedNodeData.year || 'N/A'}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.journal")}</span><span className="text-white/70 text-right max-w-[120px] truncate" title={selectedNodeData.journal || undefined}>{selectedNodeData.journal || '-'}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.studyType")}</span><span className="rounded bg-brand-500/10 border border-brand-500/20 px-1 text-brand-300">{selectedNodeData.design}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.connections")}</span><span className="text-brand-300 font-semibold">{selectedNodeData.degree}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.quality")}</span><span className="text-gold-400 font-semibold">{selectedNodeData.quality > 0 ? Math.round(selectedNodeData.quality * 100) + '%' : '-'}</span></div>
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <Network size={20} aria-hidden="true" className="text-white/20 mx-auto mb-2"/>
              <p className="text-[10px] text-faint">{t("scenarioDetail.knowledgeGraph.clickNode")}</p>
            </div>
          )}

          {/* Articles pivots (les plus connectés) */}
          {(() => {
            const hubs = [...data.nodes].filter(n => n.degree > 0).sort((a,b)=>b.degree-a.degree).slice(0,5);
            if (!hubs.length) return null;
            return (
              <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
                <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.hubArticles")}</p>
                {hubs.map(n => (
                  <button key={n.id} onClick={() => setSelectedNode(n.id)}
                    className="w-full text-left flex items-start gap-2 text-[10px] hover:bg-white/3 rounded px-1 py-0.5 transition">
                    <span className="text-brand-300 font-mono shrink-0 w-5">{n.degree}</span>
                    <span className="text-white/60 leading-3 line-clamp-2">{n.title}</span>
                  </button>
                ))}
              </div>
            );
          })()}

          {/* Légende des communautés thématiques */}
          <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
            <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.thematicCommunities")}</p>
            {[...data.clusters].filter(c => c.size > 1).sort((a,b)=>b.size-a.size).slice(0, 8).map((c) => {
              const i = uniqueClusters.indexOf(c.id);
              return (
                <div key={c.id} className="flex items-center justify-between gap-2 text-[10px]">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="h-2 w-2 rounded-full shrink-0" style={{background: CLUSTER_COLORS[i % CLUSTER_COLORS.length]}}/>
                    <span className="text-white/60 truncate">{c.label || `${t("scenarioDetail.knowledgeGraph.groupFallback")} ${c.id + 1}`}</span>
                  </div>
                  <span className="text-muted font-mono shrink-0">{c.size}</span>
                </div>
              );
            })}
          </div>

          {/* Stats */}
          <div className="grid grid-cols-2 gap-2">
            {[
              {label: t("scenarioDetail.knowledgeGraph.statArticles"), value: data.n_nodes},
              {label: t("scenarioDetail.knowledgeGraph.statConnections"), value: data.n_edges},
              {label: t("scenarioDetail.knowledgeGraph.statGroups"), value: data.n_clusters},
              {label: t("scenarioDetail.knowledgeGraph.statThreshold"), value: data.min_similarity.toFixed(2)},
            ].map(s => (
              <div key={s.label} className="rounded-xl border border-white/5 bg-white/2 p-2 text-center">
                <div className="text-sm font-bold text-brand-300">{s.value}</div>
                <div className="text-[9px] text-faint">{s.label}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

// ─── Section: Double-aveugle Screening + Kappa ────────────────────────────────

// Reviewer code storage key
const REVIEWER_CODE_KEY = 'literev_reviewer_code';
const REVIEWER_ROLE_KEY = 'literev_reviewer_role';
/** Taille de l'échantillon d'audit quand on l'allume, MIROIR de `AUDIT_SAMPLE_DEFAULT`
 *  dans api/double_blind.py. */
const AUDIT_SAMPLE_SIZE = 100;

/** Les motifs d'exclusion d'un screening, ceux qu'un PRISMA attend. Le motif voyage en
    texte, comme celui qu'un import Rayyan apporte, donc rien n'oblige à cette liste :
    elle évite d'écrire le même motif de dix façons. */
const EXCLUSION_REASONS = ["population", "exposure", "outcome", "design",
                           "setting", "language", "duplicate", "notRetrievable"] as const;

function DoubleBlindSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // Le score de rerank d'un article de la file, seulement cross-encoder allumé.
  const ceOn = useCrossEncoderOn();
  const [kappa, setKappa] = React.useState<KappaStats | null>(null);
  const [conflicts, setConflicts] = React.useState<any[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [submitting, setSubmitting] = React.useState<number|null>(null);
  // Le motif demandé pour CET article, et le motif libre en cours de frappe.
  const [reasonFor, setReasonFor] = React.useState<number|null>(null);
  const [otherReason, setOtherReason] = React.useState("");
  // L'historique de CE relecteur : ce qu'il a décidé, et de quoi revenir dessus.
  const [myDecisions, setMyDecisions] = React.useState<MyDecisions | null>(null);
  const [showDecisions, setShowDecisions] = React.useState(false);

  // Reviewer identity system
  const [reviewerCode, setReviewerCode] = React.useState<string>(
    () => localStorage.getItem(REVIEWER_CODE_KEY) ?? ''
  );
  const [reviewerRole, setReviewerRole] = React.useState<1|2|null>(
    () => { const r = localStorage.getItem(REVIEWER_ROLE_KEY); return r ? (parseInt(r) as 1|2) : null; }
  );
  const [codeInput, setCodeInput] = React.useState('');
  const [codeError, setCodeError] = React.useState('');
  const [queue, setQueue] = React.useState<DoubleBlindQueue | null>(null);
  const [auditError, setAuditError] = React.useState<string | null>(null);
  const reviewer: 1|2 = reviewerRole ?? 1;
  // Le relecteur vote sur le résumé ENTIER, que le serveur envoie : il était coupé à
  // trois lignes sans moyen de le déplier. Replier reste possible, article par article.
  const [collapsedAbstracts, setCollapsedAbstracts] = React.useState<Set<number>>(new Set());
  const toggleAbstract = (id: number) => setCollapsedAbstracts(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  // Le rôle est demandé AU SERVEUR, qui le tient par scénario. Il était calculé ici,
  // à partir d'un `sessionStorage` propre à l'onglet : deux relecteurs sur deux
  // machines, ce qui est la définition même du double aveugle, recevaient tous les deux
  // le rôle 1, et le second écrasait les décisions du premier.
  const handleCodeSubmit = async () => {
    const code = codeInput.trim().toUpperCase();
    if (!/^R-?\d{4}$/.test(code) && !/^\d{4}$/.test(code)) {
      setCodeError(t("scenarioDetail.doubleBlind.invalidCodeFormat"));
      return;
    }
    const normalized = code.startsWith('R-') ? code : `R-${code}`;
    try {
      const res = await registerDoubleBlindReviewer(scenarioId, normalized);
      localStorage.setItem(REVIEWER_CODE_KEY, normalized);
      localStorage.setItem(REVIEWER_ROLE_KEY, String(res.reviewer));
      setReviewerCode(normalized);
      setReviewerRole(res.reviewer);
      setCodeError('');
    } catch (e) {
      setCodeError(errorText(e, t("scenarioDetail.doubleBlind.invalidCodeFormat")));
    }
  };

  const handleResetCode = () => {
    localStorage.removeItem(REVIEWER_CODE_KEY);
    localStorage.removeItem(REVIEWER_ROLE_KEY);
    setReviewerCode('');
    setReviewerRole(null);
    setCodeInput('');
  };

  // The panel's reads. Only the first one shows the spinner: after a vote the panel, its
  // queue and its scroll position stay on screen, and the kappa, the conflicts and the
  // history are read again behind them (audit A8-15). The answer of the latest read wins,
  // and a read asked before a vote cannot bring the article voted on back into the queue.
  const readSeq = React.useRef(0);
  const reload = React.useCallback(() => {
    const mine = ++readSeq.current;
    Promise.all([
      fetchKappaStats(scenarioId),
      fetchDoubleBlindConflicts(scenarioId),
      // Le lot à juger : sans lui, le panneau n'offrait aucun moyen de voter, donc
      // aucun conflit ne pouvait apparaître et aucun kappa ne pouvait être calculé.
      reviewerCode ? fetchDoubleBlindQueue(scenarioId, reviewerCode).catch(() => null) : null,
      reviewerCode ? fetchMyDoubleBlindDecisions(scenarioId, reviewerCode).catch(() => null) : null,
    ]).then(([k, c, q, d]) => {
      if (readSeq.current !== mine) return;
      setKappa(k); setConflicts(c); setQueue(q); setMyDecisions(d);
    })
      .catch(() => {})
      .finally(() => { if (readSeq.current === mine) setLoading(false); });
  }, [scenarioId, reviewerCode]);

  React.useEffect(() => { reload(); }, [reload]);

  // What a vote, a change or an arbitration has to say, said in the section: it was an
  // `alert()`, which stopped the page until dismissed and left nothing on screen after.
  const [notice, setNotice] = React.useState<{ error: boolean; text: string } | null>(null);

  // A vote takes the article out of the queue at once (the panel used to give way to a
  // spinner, and came back at the top of the queue); a refused vote puts it back where it was.
  const decide = async (articleId: number, status: "included"|"excluded"|"pending", reason?: string | null) => {
    if (!reviewerCode) { setNotice({ error: true, text: t("scenarioDetail.doubleBlind.enterCodeFirst") }); return; }
    const index = queue?.articles.findIndex(a => a.id === articleId) ?? -1;
    const voted = index >= 0 ? queue!.articles[index] : null;
    readSeq.current += 1;   // a read already on its way describes the queue before this vote
    if (voted) setQueue(q => (q ? withoutQueued(q, voted) : q));
    setSubmitting(articleId);
    setNotice(null);
    try {
      await submitDoubleBlindDecision(scenarioId, {
        article_id: articleId, status, reason: reason ?? undefined, reviewer_code: reviewerCode });
      reload();
    } catch (e) {
      if (voted) setQueue(q => (q ? withQueued(q, voted, index) : q));
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  // Revenir sur sa propre décision. Le serveur dit ce que cela annule (un arbitrage rendu
  // sur l'ancienne paire de votes), et on le répète à l'écran plutôt que de le taire.
  const changeDecision = async (
    articleId: number, status: "included"|"excluded"|"pending"|"undecided",
  ) => {
    if (!reviewerCode) { setNotice({ error: true, text: t("scenarioDetail.doubleBlind.enterCodeFirst") }); return; }
    setSubmitting(articleId);
    setNotice(null);
    try {
      const r = await changeDoubleBlindDecision(scenarioId, {
        article_id: articleId, status, reviewer_code: reviewerCode });
      if (r.arbitration_cleared) setNotice({ error: false, text: t("scenarioDetail.doubleBlind.arbitrationCleared") });
      reload();
    } catch (e) {
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  const arbitrate = async (articleId: number, finalStatus: "included"|"excluded") => {
    setSubmitting(articleId);
    setNotice(null);
    try {
      await resolveDoubleBlindConflict(scenarioId, articleId, finalStatus);
      reload();
    } catch (e) {
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  // Allumer ou éteindre l'échantillon d'audit : une option du scénario, enregistrée par
  // le serveur (clé d'écriture), le même échantillon pour les deux relecteurs.
  const toggleAudit = async (on: boolean) => {
    setAuditError(null);
    try {
      await patchScenarioSettings(scenarioId, { double_blind_below_sample: on ? AUDIT_SAMPLE_SIZE : 0 });
      reload();
    } catch {
      setAuditError(t("scenarioDetail.doubleBlind.auditToggleFailed"));
    }
  };

  if (loading) return <LoadingSpinner text={t("scenarioDetail.doubleBlind.loading")} />;

  const kappaColor = !kappa?.kappa ? 'text-muted'
    : kappa.kappa >= 0.61 ? 'text-brand-300'
    : kappa.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';
  const audit = kappa?.strata?.audit_sample ?? null;
  const auditSize = kappa?.audit_sample_size ?? 0;
  const auditColor = !audit?.kappa ? 'text-muted'
    : audit.kappa >= 0.61 ? 'text-brand-300'
    : audit.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';
  // Les suggestions du modèle, servies sous le seuil : leur kappa est à part, sinon leurs
  // paires tombaient dans le sous-ensemble pertinent, dont le libellé les exclut.
  const suggested = kappa?.strata?.suggested ?? null;
  const suggestedColor = !suggested?.kappa ? 'text-muted'
    : suggested.kappa >= 0.61 ? 'text-brand-300'
    : suggested.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Users size={14} className="text-brand-400" />}
        title={t("scenarioDetail.doubleBlind.title")}
        subtitle={t("scenarioDetail.doubleBlind.subtitle")}
      />

      {notice && (
        <div role={notice.error ? "alert" : "status"}
          className={`flex items-start justify-between gap-3 rounded-xl border px-3 py-2 text-[11px] leading-5 ${
            notice.error ? "border-rose-500/25 bg-rose-500/5 text-rose-300" : "border-gold-500/25 bg-gold-500/5 text-gold-300"
          }`}>
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label={t("common.close")}
            className="shrink-0 opacity-70 hover:opacity-100"><X size={12} /></button>
        </div>
      )}

      {/* Identification reviewer */}
      {!reviewerCode ? (
        <div className="rounded-2xl border border-white/10 bg-white/3 p-5 space-y-3">
          <p className="text-xs font-semibold text-white/70">{t("scenarioDetail.doubleBlind.reviewerIdentification")}</p>
          <p className="text-[10px] text-muted leading-relaxed">
            {t("scenarioDetail.doubleBlind.reviewerIdentificationHint")}
          </p>
          <div className="flex gap-2">
            <input
              type="text"
              value={codeInput}
              onChange={e => { setCodeInput(e.target.value); setCodeError(''); }}
              onKeyDown={e => e.key === 'Enter' && handleCodeSubmit()}
              placeholder={t("scenarioDetail.doubleBlind.codePlaceholder")}
              aria-label={t("scenarioDetail.doubleBlind.codePlaceholder")}
              maxLength={7}
              className="flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-white placeholder-faint focus:outline-none focus:border-brand-500/50"
            />
            <button onClick={handleCodeSubmit}
              className="rounded-xl bg-brand-500 hover:brightness-90 text-onsolid font-semibold px-4 py-2 text-xs transition">
              {t("scenarioDetail.doubleBlind.confirm")}
            </button>
          </div>
          {codeError && <p className="text-[10px] text-red-400">{codeError}</p>}
          <p className="text-[9px] text-faint italic">{t("scenarioDetail.doubleBlind.codeSavedLocally")}</p>
        </div>
      ) : (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3">
          <div className="flex items-center gap-3">
            <div className="h-8 w-8 rounded-xl bg-brand-500/20 flex items-center justify-center">
              <span className="text-xs font-bold text-brand-300">R{reviewer}</span>
            </div>
            <div>
              <p className="text-xs font-semibold text-white/80">{t("scenarioDetail.doubleBlind.reviewerPrefix")} {reviewer} : <span className="font-mono text-brand-300">{reviewerCode}</span></p>
              <p className="text-[9px] text-faint">{t("scenarioDetail.doubleBlind.identitySaved")}</p>
            </div>
          </div>
          <button onClick={handleResetCode} className="text-[9px] text-faint hover:text-white/80 transition">{t("scenarioDetail.doubleBlind.change")}</button>
        </div>
      )}

      {/* Score Kappa. Les chiffres de tête sont ceux du sous-ensemble pertinent : ils
          ne mesurent l'accord que sur ce que la machine a retenu, et le panneau le dit. */}
      {kappa && (
        <div className="space-y-0.5">
          <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.doubleBlind.strataRelevant")}</p>
          <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataRelevantNote")}</p>
        </div>
      )}
      {kappa && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          {[
            {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: kappa.n_evaluated, color: 'text-white'},
            {label: t("scenarioDetail.doubleBlind.statKappa"), value: kappa.kappa != null ? kappa.kappa.toFixed(3) : 'N/A', color: kappaColor},
            {label: t("scenarioDetail.doubleBlind.statAgreement"), value: kappa.po_observed != null ? Math.round(kappa.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
            {label: t("scenarioDetail.doubleBlind.statConflicts"), value: kappa.conflicts, color: kappa.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
          ].map(s => (
            <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
              <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
              <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
            </div>
          ))}
        </div>
      )}
      {kappa?.kappa != null && (
        <div className="rounded-xl border border-white/5 bg-white/2 p-3 flex items-center gap-3">
          <div className={`text-sm font-bold ${kappaColor}`}>{kappa.kappa.toFixed(3)}</div>
          <div>
            <div className="text-xs font-semibold text-white/70">
              {kappa.interpretation_code
                ? tOr(t, `scenarioDetail.doubleBlind.kappaBands.${kappa.interpretation_code}`, kappa.interpretation)
                : kappa.interpretation}
            </div>
            <div className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.expectedByChance")} {Math.round((kappa.pe_expected || 0) * 100)}%</div>
          </div>
        </div>
      )}
      {kappa?.n_evaluated === 0 && (audit?.n_evaluated ?? 0) === 0 && (suggested?.n_evaluated ?? 0) === 0 && (
        <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-3 text-xs text-gold-300">
          {t("scenarioDetail.doubleBlind.noEvaluationYet")}
        </div>
      )}
      {suggested && suggested.n_evaluated > 0 && (
        <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 space-y-2">
          <div className="space-y-0.5">
            <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.doubleBlind.strataSuggested")}</p>
            <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataSuggestedNote")}</p>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: suggested.n_evaluated, color: 'text-white'},
              {label: t("scenarioDetail.doubleBlind.statKappa"), value: suggested.kappa != null ? suggested.kappa.toFixed(3) : 'N/A', color: suggestedColor},
              {label: t("scenarioDetail.doubleBlind.statAgreement"), value: suggested.po_observed != null ? Math.round(suggested.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
              {label: t("scenarioDetail.doubleBlind.statConflicts"), value: suggested.conflicts, color: suggested.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
            ].map(s => (
              <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
                <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
                <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* L'échantillon d'audit : des articles que la machine a ÉCARTÉS, jugés aussi par
          les deux relecteurs. Sans lui, l'exclusion automatique n'était jamais contrôlée.
          Son kappa est à part : il ne porte pas sur la même population. */}
      {kappa && (
        <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 space-y-2">
          <label className="flex items-start gap-2 text-xs text-white/70 cursor-pointer">
            <input type="checkbox" checked={auditSize > 0}
              onChange={e => toggleAudit(e.target.checked)}
              className="accent-brand-500 mt-0.5 shrink-0" />
            <span>
              {t("scenarioDetail.doubleBlind.auditToggle").replace("{n}", String(auditSize || AUDIT_SAMPLE_SIZE))}
              <span className="block text-[10px] text-faint">{t("scenarioDetail.doubleBlind.auditToggleHint")}</span>
            </span>
          </label>
          {auditError && <p className="text-[10px] text-rose-400">{auditError}</p>}
          {audit && (auditSize > 0 || audit.n_evaluated > 0) && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">
                {t("scenarioDetail.doubleBlind.strataAudit").replace("{n}", String(auditSize || AUDIT_SAMPLE_SIZE))}
              </p>
              {audit.n_evaluated === 0 ? (
                <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataAuditEmpty")}</p>
              ) : (
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  {[
                    {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: audit.n_evaluated, color: 'text-white'},
                    {label: t("scenarioDetail.doubleBlind.statKappa"), value: audit.kappa != null ? audit.kappa.toFixed(3) : 'N/A', color: auditColor},
                    {label: t("scenarioDetail.doubleBlind.statAgreement"), value: audit.po_observed != null ? Math.round(audit.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
                    {label: t("scenarioDetail.doubleBlind.statConflicts"), value: audit.conflicts, color: audit.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
                  ].map(s => (
                    <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
                      <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
                      <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ── Le lot à juger ──────────────────────────────────────────────────
          Il n'existait aucun moyen de voter : les deux seuls boutons du panneau
          étaient ceux d'arbitrage, et la liste des conflits ne se remplit que si les
          deux relecteurs ont voté. Le kappa affiché ne pouvait donc jamais exister. */}
      {reviewerCode && queue && (
        <div className="space-y-3">
          <p className="text-[10px] font-bold uppercase tracking-wider text-brand-300">
            {t("scenarioDetail.doubleBlind.toScreen")
              .replace("{remaining}", queue.remaining.toLocaleString())}
            {(queue.remaining_audit ?? 0) > 0 && (
              <span className="ml-1 normal-case font-normal text-gold-300/80">
                ({t("scenarioDetail.doubleBlind.toScreenSplit")
                  .replace("{audit}", (queue.remaining_audit ?? 0).toLocaleString())})
              </span>
            )}
          </p>
          {/* Le lot apprend des décisions (api/learning.py) : dès que le scénario porte
              assez d'inclusions et d'exclusions, un modèle entraîné sur SES décisions
              ordonne la liste, dit ce qu'il attend encore, et désigne les articles sous
              le seuil qu'il inclurait. */}
          {queue.learning && (
            <div className="rounded-xl border border-brand-500/15 bg-brand-500/5 px-3 py-2 text-[10px] text-white/60 space-y-1">
              <p className="font-semibold text-brand-300/90">{t("scenarioDetail.doubleBlind.learningTitle")}</p>
              {queue.learning.trained ? (
                <>
                  {/* Ce qu'un relecteur fait de ce panneau : savoir quoi lire d'abord,
                      et de quel côté du seuil cela vient. Le reste (l'espérance du
                      nombre d'inclusions, la somme des probabilités) disait vrai et ne
                      servait à rien : deux nombres du même modèle, lus côte à côte, se
                      contredisaient à l'oeil. */}
                  <p>
                    {t("scenarioDetail.doubleBlind.learningToReadFirst")
                      .replace("{n}", ((queue.learning.above_threshold_suggested ?? 0)
                        + (queue.learning.below_threshold_suggested ?? 0)).toLocaleString())
                      .replace("{above}", (queue.learning.above_threshold_suggested ?? 0).toLocaleString())
                      .replace("{below}", (queue.learning.below_threshold_suggested ?? 0).toLocaleString())}
                  </p>
                  <p className="text-muted">
                    {t("scenarioDetail.doubleBlind.learningTrainedShort")
                      .replace("{included}", String(queue.learning.n_included))
                      .replace("{excluded}", String(queue.learning.n_excluded))}
                    {queue.learning.cv_auc != null
                      ? " " + t("scenarioDetail.doubleBlind.learningAuc")
                          .replace("{auc}", queue.learning.cv_auc.toFixed(2))
                      : ""}
                  </p>
                  <KeyedDownloadLink href={learnedSuggestionsExportUrl(scenarioId)}
                     className="inline-flex items-center gap-1 text-gold-300/90 underline hover:text-gold-200">
                    {t("scenarioDetail.doubleBlind.learningDownloadAll")}
                  </KeyedDownloadLink>
                </>
              ) : (
                <p>
                  {t("scenarioDetail.doubleBlind.learningNotYet")
                    .replace(/\{min\}/g, String(queue.learning.min_per_class ?? 3))
                    .replace("{included}", String(queue.learning.n_included))
                    .replace("{excluded}", String(queue.learning.n_excluded))}
                </p>
              )}
            </div>
          )}
          {queue.articles.length === 0 ? (
            <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.queueEmpty")}</p>
          ) : (
            <div className="space-y-2 max-h-[400px] overflow-y-auto">
              {queue.articles.map(art => (
                <div key={art.id} className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2">
                  <p className="text-xs font-semibold text-white/80 leading-4">{art.title}</p>
                  <p className={`text-[10px] text-white/55 leading-4 whitespace-pre-line ${collapsedAbstracts.has(art.id) ? "line-clamp-3" : ""}`}>{art.abstract}</p>
                  {(art.abstract ?? "").length > 240 && (
                    <button type="button" onClick={() => toggleAbstract(art.id)}
                      className="flex items-center gap-1 text-[10px] text-brand-300/80 hover:text-brand-300">
                      {collapsedAbstracts.has(art.id)
                        ? <><ChevronDown size={10} />{t("scenarioDetail.doubleBlind.expandAbstract")}</>
                        : <><ChevronUp size={10} />{t("scenarioDetail.doubleBlind.collapseAbstract")}</>}
                    </button>
                  )}
                  <div className="flex items-center gap-3 text-[9px] text-faint font-mono">
                    {art.year ? <span>{art.year}</span> : null}
                    {art.journal ? <span className="truncate">{art.journal}</span> : null}
                    {/* LES TROIS scores, pas un seul : le rerank seul s'affichait quand il
                        existait, et la similarité qui décide du seuil disparaissait. */}
                    {art.similarity_score != null
                      ? <span>sim {art.similarity_score.toFixed(3)}</span> : null}
                    {ceOn && art.rerank_score != null
                      ? <span>rerank {art.rerank_score.toFixed(3)}</span> : null}
                    {art.learned_score != null
                      ? <span className="text-brand-300/80">{t("scenarioDetail.doubleBlind.learningBadge").replace("{score}", art.learned_score.toFixed(2))}</span>
                      : null}
                    {art.audit_sample
                      ? <span className="rounded bg-gold-500/15 border border-gold-500/30 px-1.5 text-gold-300">{t("scenarioDetail.doubleBlind.auditBadge")}</span>
                      : null}
                    {/* De quel côté du seuil vient cet article, TOUJOURS dit. Seul celui
                        venu de dessous portait une pastille, donc l'absence de pastille
                        pouvait se lire comme « au-dessus » ou comme « on ne sait pas ». */}
                    {art.below_threshold
                      ? <span className="rounded bg-brand-500/15 border border-brand-500/30 px-1.5 text-brand-200">{t("scenarioDetail.doubleBlind.suggestedBadge")}</span>
                      : <span className="rounded bg-white/5 border border-white/10 px-1.5 text-muted">{t("scenarioDetail.doubleBlind.aboveBadge")}</span>}
                  </div>
                  <div className="flex gap-2">
                    <button onClick={() => decide(art.id, 'included')} disabled={submitting === art.id}
                      className="flex-1 rounded-lg bg-brand-500/20 border border-brand-500/30 text-brand-300 text-[10px] py-1.5 hover:bg-brand-500/30 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteInclude")}</button>
                    {/* Exclure DEMANDE POURQUOI : un PRISMA doit dire combien d'articles
                        ont été écartés et pour quel motif, et un vote sans motif ne peut
                        pas être relu. Le motif part avec la décision (reviewer_N_reason). */}
                    <button onClick={() => setReasonFor(v => v === art.id ? null : art.id)}
                      disabled={submitting === art.id}
                      className="flex-1 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-300 text-[10px] py-1.5 hover:bg-rose-500/20 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteExclude")}</button>
                    {/* Le « peut-être » d'un screening : l'article sort de la file sans
                        être tranché, et se retrouve dans l'historique, modifiable. */}
                    <button onClick={() => decide(art.id, 'pending')} disabled={submitting === art.id}
                      title={t("scenarioDetail.doubleBlind.voteMaybeHint")}
                      className="rounded-lg bg-white/5 border border-white/10 text-white/50 text-[10px] px-3 py-1.5 hover:bg-white/10 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteMaybe")}</button>
                  </div>
                  {reasonFor === art.id && (
                    <div className="rounded-lg border border-rose-500/20 bg-rose-500/5 p-2 space-y-1.5">
                      <p className="text-[10px] text-rose-200/80">{t("scenarioDetail.doubleBlind.reasonAsk")}</p>
                      <div className="flex flex-wrap gap-1">
                        {EXCLUSION_REASONS.map(key => (
                          <button key={key}
                            onClick={() => { void decide(art.id, 'excluded', t(`scenarioDetail.doubleBlind.reason.${key}`)); setReasonFor(null); }}
                            className="rounded-md border border-rose-500/25 bg-rose-500/10 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20">
                            {t(`scenarioDetail.doubleBlind.reason.${key}`)}
                          </button>
                        ))}
                      </div>
                      <div className="flex gap-1">
                        <input value={otherReason} onChange={e => setOtherReason(e.target.value)}
                          placeholder={t("scenarioDetail.doubleBlind.reasonOtherPlaceholder")}
                          aria-label={t("scenarioDetail.doubleBlind.reasonOtherPlaceholder")}
                          className="flex-1 rounded-md border border-white/10 bg-white/5 px-2 py-0.5 text-[10px] text-white/80" />
                        <button onClick={() => { void decide(art.id, 'excluded', otherReason.trim() || null); setOtherReason(""); setReasonFor(null); }}
                          className="rounded-md border border-rose-500/25 bg-rose-500/10 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20">
                          {t("scenarioDetail.doubleBlind.reasonConfirm")}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ── Mon historique de décisions ─────────────────────────────────────────
          Un vote partait et disparaissait : la file ne montre que ce qui reste, donc
          rien ne disait ce qu'on avait déjà décidé, ni ne permettait d'y revenir. Un
          screening se relit, et une décision se corrige. */}
      {myDecisions && myDecisions.total > 0 && (
        <div className="space-y-2">
          <button onClick={() => setShowDecisions(v => !v)}
            className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-white/50 hover:text-white/80">
            {showDecisions ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
            {t("scenarioDetail.doubleBlind.myDecisions")
              .replace("{n}", myDecisions.total.toLocaleString())
              .replace("{included}", myDecisions.included.toLocaleString())
              .replace("{excluded}", myDecisions.excluded.toLocaleString())}
          </button>
          {showDecisions && (
            <div className="space-y-1.5 max-h-[420px] overflow-y-auto">
              {myDecisions.decisions.map(d => (
                <div key={d.id} className="rounded-xl border border-white/5 bg-white/2 p-2.5 space-y-1.5">
                  <p className="text-[11px] text-white/75 leading-4">{d.title}</p>
                  <div className="flex items-center gap-2 flex-wrap text-[9px] font-mono text-faint">
                    <span className={d.my_status === "included" ? "text-brand-300"
                                     : d.my_status === "excluded" ? "text-rose-300" : "text-white/50"}>
                      {t(`scenarioDetail.doubleBlind.status.${d.my_status}`)}
                    </span>
                    {d.my_reason ? <span className="text-muted font-sans">{d.my_reason}</span> : null}
                    {d.decided_at ? <span>{formatDate(d.decided_at, lang, DATE_TIME)}</span> : null}
                    {d.changes ? <span className="text-gold-300/80 font-sans">
                      {t("scenarioDetail.doubleBlind.changedTimes").replace("{n}", String(d.changes))}
                    </span> : null}
                    {d.kappa_final_status
                      ? <span className="text-gold-300/70 font-sans">{t("scenarioDetail.doubleBlind.arbitrated")}</span>
                      : null}
                    <span className={d.above_threshold ? "text-faint" : "text-brand-200"}>
                      {t(d.above_threshold ? "scenarioDetail.doubleBlind.aboveBadge"
                                           : "scenarioDetail.doubleBlind.suggestedBadge")}
                    </span>
                  </div>
                  <div className="flex gap-1.5">
                    {(["included", "excluded", "pending", "undecided"] as const).map(st => (
                      <button key={st} disabled={submitting === d.id || st === d.my_status}
                        onClick={() => changeDecision(d.id, st)}
                        className={`rounded-md border px-2 py-0.5 text-[10px] transition disabled:opacity-40 ${
                          st === "included" ? "border-brand-500/25 bg-brand-500/10 text-brand-300 hover:bg-brand-500/20"
                          : st === "excluded" ? "border-rose-500/25 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"
                          : "border-white/10 bg-white/5 text-white/50 hover:bg-white/10"}`}>
                        {t(`scenarioDetail.doubleBlind.changeTo.${st}`)}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Conflits */}
      {conflicts.length > 0 && (
        <div className="space-y-3">
          <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">
            {conflicts.length} {t("scenarioDetail.doubleBlind.conflictsToResolve")}
          </p>
          <div className="space-y-2 max-h-[400px] overflow-y-auto">
            {conflicts.map(art => (
              <div key={art.id} className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-3 space-y-2">
                <p className="text-xs font-semibold text-white/80 leading-4">{art.title}</p>
                <div className="flex items-center gap-4 text-[10px] text-white/50">
                  <span>R1 {art.reviewer_1_code ? <span className="font-mono text-muted">[{art.reviewer_1_code}]</span> : ''} : <span className={art.reviewer_1_status === 'included' ? 'text-brand-300' : 'text-rose-300'}>{art.reviewer_1_status}</span>{actorLabel(t, art.reviewer_1_by_name) ? <span className="text-faint"> · {actorLabel(t, art.reviewer_1_by_name)}</span> : null}</span>
                  <span>R2 {art.reviewer_2_code ? <span className="font-mono text-muted">[{art.reviewer_2_code}]</span> : ''} : <span className={art.reviewer_2_status === 'included' ? 'text-brand-300' : 'text-rose-300'}>{art.reviewer_2_status}</span>{actorLabel(t, art.reviewer_2_by_name) ? <span className="text-faint"> · {actorLabel(t, art.reviewer_2_by_name)}</span> : null}</span>
                </div>
                {/* ARBITRAGE, pas un vote : ces boutons appelaient l'endpoint de
                    décision, qui réécrivait le vote d'un relecteur. r1 == r2 devenait
                    alors vrai et le kappa comptait une concordance que personne
                    n'avait exprimée. */}
                <div className="flex gap-2">
                  <button onClick={() => arbitrate(art.id, 'included')} disabled={submitting === art.id}
                    className="flex-1 rounded-lg bg-brand-500/20 border border-brand-500/30 text-brand-300 text-[10px] py-1.5 hover:bg-brand-500/30 transition disabled:opacity-50"
                  >{t("scenarioDetail.doubleBlind.includeArbitration")}</button>
                  <button onClick={() => arbitrate(art.id, 'excluded')} disabled={submitting === art.id}
                    className="flex-1 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-300 text-[10px] py-1.5 hover:bg-rose-500/20 transition disabled:opacity-50"
                  >{t("scenarioDetail.doubleBlind.excludeArbitration")}</button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ─── Section: Alertes & Living Review ────────────────────────────────────────

function AlertsSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [email, setEmail] = React.useState('');
  const [frequency, setFrequency] = React.useState<'daily'|'weekly'|'immediate'>('weekly');
  const [subscribed, setSubscribed] = React.useState(false);
  const [ownerCovered, setOwnerCovered] = React.useState(false);
  const [subscribing, setSubscribing] = React.useState(false);
  const [lrStatus, setLrStatus] = React.useState<any>(null);
  const [lrLoading, setLrLoading] = React.useState(false);

  // A refusal is said next to its button: it was an `alert()` that stopped the page.
  const [subscribeError, setSubscribeError] = React.useState<string | null>(null);
  const [dryRunError, setDryRunError] = React.useState<string | null>(null);

  const handleSubscribe = async () => {
    if (!email.trim()) return;
    setSubscribing(true);
    setSubscribeError(null);
    try {
      const res = await subscribeAlerts(email, scenarioId, frequency);
      setSubscribed(true);
      setOwnerCovered(!!res.owner_set);
    } catch (e) {
      setSubscribeError(errorText(e));
    } finally {
      setSubscribing(false);
    }
  };

  const handleDryRun = async () => {
    setLrLoading(true);
    setDryRunError(null);
    try {
      const res = await triggerLivingReview(scenarioId, true);
      setLrStatus(res);
    } catch (e) {
      setDryRunError(errorText(e));
    } finally {
      setLrLoading(false);
    }
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        icon={<Bell size={14} className="text-brand-400" />}
        title={t("scenarioDetail.alerts.title")}
        subtitle={t("scenarioDetail.alerts.subtitle")}
      />

      {/* Alertes email */}
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Bell size={13} className="text-gold-400"/>
          <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.emailAlerts")}</h4>
        </div>
        <p className="text-xs text-white/50">{t("scenarioDetail.alerts.emailAlertsHint")}</p>
        {subscribed ? (
          <div className="space-y-2">
            <div className="rounded-xl border border-brand-500/20 bg-brand-500/5 p-3 flex items-center gap-2 text-xs text-brand-300">
              <CheckCircle2 size={13}/>
              {t("scenarioDetail.alerts.subscriptionConfirmedPrefix")} <strong>{email}</strong> {t("scenarioDetail.alerts.subscriptionFrequency")} {frequency}
            </div>
            {ownerCovered && (
              <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-2.5 flex items-start gap-2 text-[11px] text-gold-300">
                <Rss size={12} className="mt-0.5 shrink-0"/>
                {t("scenarioDetail.alerts.ownerCovered")}
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-3">
            <input
              type="email" value={email} onChange={e => setEmail(e.target.value)}
              placeholder={t("scenarioDetail.alerts.emailPlaceholder")}
              aria-label={t("scenarioDetail.alerts.emailPlaceholder")}
              className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-500/50"
            />
            <div className="flex gap-2">
              {(['immediate','daily','weekly'] as const).map(f => (
                <button key={f} onClick={() => setFrequency(f)} aria-pressed={frequency === f}
                  className={`px-3 py-1.5 rounded-lg text-[10px] font-medium transition ${
                    frequency === f
                      ? 'bg-pill text-onpill font-semibold'
                      : 'text-white/60 hover:text-white hover:bg-white/8'
                  }`}
                >{f === 'immediate' ? t("scenarioDetail.alerts.frequencyImmediate") : f === 'daily' ? t("scenarioDetail.alerts.frequencyDaily") : t("scenarioDetail.alerts.frequencyWeekly")}</button>
              ))}
            </div>
            <button onClick={handleSubscribe} disabled={subscribing || !email.trim()}
              className="flex items-center gap-2 rounded-xl bg-brand-500 hover:brightness-90 text-onsolid font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
            >
              {subscribing ? <Loader2 size={12} className="animate-spin"/> : <Bell size={12}/>}
              {t("scenarioDetail.alerts.subscribeButton")}
            </button>
          </div>
        )}
        <ActionError error={subscribeError} className="block" />
      </div>

      {/* Living Review */}
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Rss size={13} className="text-brand-400"/>
          <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.livingReviewPipeline")}</h4>
        </div>
        <p className="text-xs text-white/50">
          {t("scenarioDetail.alerts.livingReviewDesc")}
        </p>
        <div className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-1.5 text-[10px] text-muted">
          {/* Les étapes que la veille FAIT. Le panneau en annonçait sept, dont les
              embeddings, le PICO, les textes intégraux, le clustering et le rerank : le
              planificateur en fait deux (interroger PubMed, insérer), plus
              l'invalidation des vues. Les cinq autres sont faites ailleurs, et la
              dernière ligne le dit au lieu de les promettre ici. */}
          {[
            t("scenarioDetail.alerts.stepMultiSource"),
            t("scenarioDetail.alerts.stepInsert"),
            t("scenarioDetail.alerts.stepInvalidate"),
            t("scenarioDetail.alerts.stepAfterwards"),
          ].map((step, i) => (
            <div key={i} className="flex items-center gap-2">
              <span className="h-1 w-1 rounded-full bg-brand-400"/>
              {step}
            </div>
          ))}
        </div>
        <button onClick={handleDryRun} disabled={lrLoading}
          className="flex items-center gap-2 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
        >
          {lrLoading ? <Loader2 size={12} className="animate-spin"/> : <RefreshCw size={12}/>}
          {t("scenarioDetail.alerts.simulateDryRun")}
        </button>
        <ActionError error={dryRunError} className="block" />
        {lrStatus && (
          <div className="rounded-xl border border-brand-500/20 bg-brand-500/5 p-3 text-xs text-brand-300 space-y-1">
            <div className="font-semibold">{lrStatus.message}</div>
            {lrStatus.scenarios?.map((s: any, i: number) => (
              <div key={i} className="text-[10px] text-white/50">• {s.title} · {s.action}</div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

// ─── Section: Enrichissement LLM Batch ────────────────────────────────────────

// Un lot de liens d'accès ouvert interroge Unpaywall article par article (8 s au plus
// chacun) : il garde son plafond par exécution, que le bouton dit.
const FULLTEXT_BATCH_CAP = 1000;
const ENRICHMENT_KINDS: EnrichmentKind[] = ["pico", "metadata", "fulltext"];

export function EnrichmentSection({ scenarioId }: { scenarioId?: string }) {
  const { t } = useI18n();
  const [status, setStatus] = React.useState<EnrichmentStatus | null>(null);
  const [loadingStatus, setLoadingStatus] = React.useState(false);
  // Les lots tels que le SERVEUR les décrit : ils tournent en arrière-plan, et un lot
  // lancé avant d'ouvrir l'onglet (ou avant un rechargement) se suit aussi.
  const [jobs, setJobs] = React.useState<Partial<Record<EnrichmentKind, EnrichmentJob | null>>>({});
  const [starting, setStarting] = React.useState<EnrichmentKind | null>(null);
  const [lastResult, setLastResult] = React.useState<{ type: string; msg: string; error: boolean } | null>(null);
  // Vide : tout ce qui reste à traiter. Le défaut était 100 000, un nombre que le
  // bouton affichait tel quel (« Lancer (100000 articles) »).
  const [limit, setLimit] = React.useState<number | null>(null);
  // Sur un scénario, le défaut est le sous-ensemble PERTINENT : un enrichissement
  // coûte un appel de modèle par article, et c'est ce sous-ensemble que les
  // analyses lisent. Hors scénario la question ne se pose pas.
  const [scope, setScope] = React.useState<EnrichmentScope>(scenarioId ? "relevant" : "all");
  const pollRef = React.useRef<PollHandle<unknown> | null>(null);
  const lastStatusRef = React.useRef<Partial<Record<EnrichmentKind, string>>>({});

  const loadStatus = React.useCallback(async () => {
    setLoadingStatus(true);
    try {
      const s = await fetchEnrichmentStatus(scenarioId, scenarioId ? scope : undefined);
      setStatus(s);
    } catch {/* ignore */} finally {
      setLoadingStatus(false);
    }
  }, [scenarioId, scope]);

  React.useEffect(() => { loadStatus(); }, [loadStatus]);

  // Ce qu'un lot terminé a fait, dit dans la langue de l'écran.
  const describe = React.useCallback((kind: EnrichmentKind, job: EnrichmentJob): { msg: string; error: boolean } => {
    if (job.status === "error") {
      return { msg: `${t("scenarioDetail.enrichment.errorPrefix")} ${job.error ?? ""}`, error: true };
    }
    const r = job.result ?? {};
    if (kind === "fulltext") {
      return { msg: t("scenarioDetail.enrichment.resultTexts")
        .replace("{n}", String(r.fetched ?? 0)).replace("{na}", String(r.not_available ?? 0))
        .replace("{errors}", String(r.errors ?? 0)), error: false };
    }
    return { msg: t("scenarioDetail.enrichment.resultExtracted")
      .replace("{n}", String(r.extracted ?? 0)).replace("{skipped}", String(r.skipped ?? 0))
      .replace("{errors}", String(r.errors ?? 0)), error: false };
  }, [t]);

  // Suivre les lots du serveur jusqu'à ce qu'aucun ne tourne, sans plafond. Un lot qui
  // vient de finir dit ce qu'il a fait et rafraîchit les compteurs.
  const follow = React.useCallback(() => {
    pollRef.current?.cancel();
    const h = pollJob({
      intervalMs: 3000, firstDelayMs: 0,
      read: () => fetchEnrichmentJobs(scenarioId),
      running: r => ENRICHMENT_KINDS.some(k => r.jobs[k]?.status === "running"),
      onStatus: r => {
        setJobs(r.jobs);
        for (const k of ENRICHMENT_KINDS) {
          const job = r.jobs[k];
          if (lastStatusRef.current[k] === "running" && job && job.status !== "running") {
            setLastResult({ type: k, ...describe(k, job) });
            void loadStatus();
          }
          lastStatusRef.current[k] = job?.status;
        }
      },
    });
    pollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "lost") setLastResult({ type: "", msg: t("jobs.lostContact"), error: true });
    });
  }, [scenarioId, describe, loadStatus, t]);

  React.useEffect(() => {
    follow();
    return () => { pollRef.current?.cancel(); };
  }, [follow]);

  const run = async (type: EnrichmentKind) => {
    setStarting(type);
    setLastResult(null);
    const sc = scenarioId ? scope : undefined;
    const lim = type === "fulltext" ? Math.min(limit ?? FULLTEXT_BATCH_CAP, FULLTEXT_BATCH_CAP) : limit;
    try {
      const out = await startEnrichmentBatch(type, scenarioId, lim, sc);
      setJobs(prev => ({ ...prev, [type]: out.job }));
      lastStatusRef.current[type] = "running";
      follow();
    } catch (e) {
      setLastResult({ type, msg: `${t("scenarioDetail.enrichment.errorPrefix")} ${errorText(e)}`, error: true });
    } finally {
      setStarting(null);
    }
  };

  const anyRunning = ENRICHMENT_KINDS.some(k => jobs[k]?.status === "running");
  const JOBS = [
    {
      key: "pico" as const,
      label: t("scenarioDetail.enrichment.picoLabel"),
      desc: t("scenarioDetail.enrichment.picoDesc"),
      icon: <Microscope size={15} className="text-brand-400" />,
      stat: status ? `${status.pico.count} / ${status.total} (${status.pico.pct}%)` : "-",
      pct: status ? status.pico.pct : 0,
      todo: status ? status.pico.todo : null,
      cap: limit ?? Infinity,
      color: "bg-brand-500",
    },
    {
      key: "metadata" as const,
      label: t("scenarioDetail.enrichment.metadataLabel"),
      desc: t("scenarioDetail.enrichment.metadataDesc"),
      icon: <Database size={15} className="text-gold-400" />,
      stat: status ? `${status.metadata.count} / ${status.total} (${status.metadata.pct}%)` : "-",
      pct: status ? status.metadata.pct : 0,
      todo: status ? status.metadata.todo : null,
      cap: limit ?? Infinity,
      color: "bg-gold-500",
    },
    {
      key: "fulltext" as const,
      label: t("scenarioDetail.enrichment.fulltextLabel"),
      desc: t("scenarioDetail.enrichment.fulltextDesc"),
      icon: <Globe size={15} className="text-forest-300" />,
      stat: status ? `${status.fulltext.count} / ${status.total} (${status.fulltext.pct}%)` : "-",
      pct: status ? status.fulltext.pct : 0,
      todo: status ? status.fulltext.todo : null,
      cap: Math.min(limit ?? FULLTEXT_BATCH_CAP, FULLTEXT_BATCH_CAP),
      color: "bg-forest-400",
    },
  ];

  // Global (Corpus) usage passes no scenarioId; the auto-enrichment note applies
  // corpus-wide, so show it there too (and for user scenarios, as before).
  const showAutoNote = !scenarioId || isUserScenario(scenarioId);

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Zap size={16} className="text-gold-400" />}
        title={t("scenarioDetail.enrichment.title")}
        subtitle={t(scenarioId
          ? "scenarioDetail.enrichment.subtitleScenario"
          : "scenarioDetail.enrichment.subtitle")}
      />

      {showAutoNote && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3 flex items-start gap-3">
          <Info size={14} className="text-brand-400 shrink-0 mt-0.5" />
          <div className="text-xs text-brand-200/80 leading-relaxed">
            <strong className="text-brand-300">{t("scenarioDetail.enrichment.autoEnrichmentTitle")}</strong>{t("scenarioDetail.enrichment.autoEnrichmentBody")}
          </div>
        </div>
      )}

      {/* Portée : un enrichissement coûte un appel de modèle PAR ARTICLE, et le
          sous-ensemble pertinent est une fraction du scénario. Le choix est posé
          avant le bouton, avec les deux comptes, pour qu'on sache ce qu'on lance. */}
      {scenarioId && (
        <div className="rounded-2xl border border-white/8 bg-white/3 px-4 py-3 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <label className="text-xs text-white/50 shrink-0">{t("scenarioDetail.enrichment.scopeLabel")}</label>
            {(["relevant", "all"] as EnrichmentScope[]).map(opt => {
              const n = status?.by_scope?.[opt]?.total;
              const on = scope === opt;
              return (
                <button
                  key={opt}
                  onClick={() => setScope(opt)}
                  aria-pressed={on}
                  disabled={anyRunning || starting !== null}
                  className={`rounded-xl border px-3 py-1.5 text-xs transition disabled:opacity-50 ${
                    on
                      ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
                      : "border-white/10 text-white/50 hover:text-white hover:bg-white/8"
                  }`}
                >
                  {t(opt === "relevant"
                    ? "scenarioDetail.enrichment.scopeRelevant"
                    : "scenarioDetail.enrichment.scopeAll")}
                  {typeof n === "number" ? ` (${n.toLocaleString()})` : ""}
                </button>
              );
            })}
          </div>
          <p className="text-[11px] text-faint leading-relaxed">
            {t(scope === "relevant"
              ? "scenarioDetail.enrichment.scopeRelevantHint"
              : "scenarioDetail.enrichment.scopeAllHint")}
          </p>
        </div>
      )}

      {/* Paramètre lot */}
      <div className="flex items-center gap-3 rounded-2xl border border-white/8 bg-white/3 px-4 py-3">
        <label className="text-xs text-white/50 shrink-0">{t("scenarioDetail.enrichment.batchSizeLabel")}</label>
        <input
          type="number"
          min={1} step={100}
          value={limit ?? ""}
          placeholder={t("scenarioDetail.enrichment.batchSizeAll")}
          aria-label={t("scenarioDetail.enrichment.batchSizeLabel")}
          onChange={e => {
            const v = Math.floor(Number(e.target.value));
            setLimit(e.target.value === "" || !Number.isFinite(v) || v <= 0 ? null : v);
          }}
          className="w-24 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-xs text-white text-center placeholder:text-faint focus:outline-none focus:border-brand-500/50"
        />
        <span className="text-xs text-faint">{t("scenarioDetail.enrichment.articlesPerRun")}</span>
        <button
          onClick={loadStatus}
          disabled={loadingStatus}
          className="ml-auto flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-1.5 text-xs text-white/50 hover:text-white hover:bg-white/8 transition"
        >
          <RefreshCw size={11} className={loadingStatus ? "animate-spin" : ""} />
          {t("common.refresh")}
        </button>
      </div>

      {/* Cartes de jobs */}
      <div className="grid gap-4 sm:grid-cols-3">
        {JOBS.map(job => (
          <div key={job.key} className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
            <div className="flex items-start gap-2.5">
              {job.icon}
              <div className="flex-1 min-w-0">
                <p className="text-sm font-semibold text-white">{job.label}</p>
                <p className="text-xs text-muted mt-0.5 leading-relaxed">{job.desc}</p>
              </div>
            </div>

            {/* Barre de progression */}
            <div className="space-y-1">
              <div className="flex justify-between text-[10px] text-muted">
                <span>{t("scenarioDetail.enrichment.coverage")}</span>
                <span>{job.stat}</span>
              </div>
              <div className="h-1.5 rounded-full bg-white/5 overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all ${job.color}`}
                  style={{ width: `${job.pct}%` }}
                />
              </div>
              {/* Ce que CE bouton traiterait, annoncé avant qu'on le presse. */}
              {typeof job.todo === "number" && (
                <p className="text-[10px] text-faint">
                  {job.todo > 0
                    ? t("scenarioDetail.enrichment.toProcess")
                        .replace("{n}", Math.min(job.todo, job.cap).toLocaleString())
                      + (job.todo > job.cap
                          ? " " + t("scenarioDetail.enrichment.cappedBy")
                              .replace("{n}", job.todo.toLocaleString())
                          : "")
                    : t("scenarioDetail.enrichment.nothingToProcess")}
                </p>
              )}
              {/* Le lot tourne sur le serveur : où il en est, lu chez lui. */}
              {jobs[job.key]?.status === "running" && (
                <p className="text-[10px] text-brand-300/80">
                  {t("scenarioDetail.enrichment.progress")
                    .replace("{done}", (jobs[job.key]!.processed ?? 0).toLocaleString())
                    .replace("{total}", jobs[job.key]!.total != null ? jobs[job.key]!.total!.toLocaleString() : "?")}
                </p>
              )}
            </div>

            {(() => {
              // Le VRAI nombre : ce qui reste à traiter, borné par la taille de lot choisie
              // (et, pour les liens d'accès ouvert, par leur plafond par exécution).
              const n = typeof job.todo === "number" ? Math.min(job.todo, job.cap) : null;
              const isRunning = jobs[job.key]?.status === "running";
              return (
                <button
                  onClick={() => run(job.key)}
                  disabled={isRunning || starting !== null || n === 0}
                  className="w-full flex items-center justify-center gap-2 rounded-xl bg-brand-500/15 border border-brand-500/25 py-2 text-xs font-medium text-brand-300 hover:bg-brand-500/25 transition disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {isRunning || starting === job.key ? (
                    <><Loader2 size={12} className="animate-spin" /> {t("scenarioDetail.enrichment.running")}</>
                  ) : (
                    <><Zap size={12} /> {(job.key === "fulltext"
                      ? t("scenarioDetail.enrichment.launchLinks").replace("{cap}", FULLTEXT_BATCH_CAP.toLocaleString())
                      : t("scenarioDetail.enrichment.launch"))
                      .replace("{n}", n != null ? n.toLocaleString() : "?")}</>
                  )}
                </button>
              );
            })()}
          </div>
        ))}
      </div>

      {/* Résultat dernier job */}
      {lastResult && (
        <div className={`flex items-start gap-2.5 rounded-2xl border px-4 py-3 text-xs ${
          lastResult.error
            ? "border-red-500/20 bg-red-500/5 text-red-300"
            : "border-brand-500/20 bg-brand-500/5 text-brand-200"
        }`}>
          {lastResult.error ? <AlertCircle size={13} className="mt-0.5 shrink-0" /> : <CheckCircle2 size={13} className="mt-0.5 shrink-0" />}
          <span>{lastResult.type && <><strong className="font-semibold capitalize">{lastResult.type}</strong> : </>}{lastResult.msg}</span>
        </div>
      )}
    </div>
  );
}

// ─── Composite Tabs ──────────────────────────────────────────────────────────


/** Un seuil, écrit avec la précision qu'il a VRAIMENT.
 *
 * Le curseur affichait `toFixed(2)`. Choisir un seuil par le nombre d'articles en
 * enregistre un à quatre décimales, tiré du score d'un article réel (0.4226), et l'écran
 * le montrait comme « 0.42 ». Un article à 0.421 semblait donc devoir passer alors que la
 * base le coupait, à juste titre : 0.4212 < 0.4226. Le calcul était bon, l'affichage
 * mentait, et c'est pire qu'un bug de calcul parce que personne ne peut le voir.
 *
 * On montre donc jusqu'à quatre décimales, sans zéros inutiles : 0.45 reste « 0.45 ». */
function fmtThreshold(v: number): string {
  if (!Number.isFinite(v)) return "0";
  return String(Math.round(v * 1e4) / 1e4);
}

// ─── Seuil de similarite ajustable ─────────────────────────────────────────

function SeuilSection({ scenarioId, onSaved, onThresholdChange, incoming }: {
  scenarioId: string;
  /** `threshold` : le seuil enregistré a changé, les compteurs suivent, la liste non (elle
      affiche déjà ce seuil, au curseur). `scores` : des scores ont été recalculés, donc la
      liste elle-même doit être relue. */
  onSaved?: (reason: "threshold" | "scores") => void;
  onThresholdChange?: (v: number) => void;
  /** Un seuil demandé depuis ailleurs (le score d'un article). `nonce` change à chaque
      demande, y compris quand la valeur est la même : sans lui, recliquer le même
      article ne ferait rien. */
  incoming?: { kind: "similarity" | "rerank"; value: number; nonce: number };
}) {
  const { t } = useI18n();
  // L'interrupteur du cross-encoder, celui du serveur, lu dans le détail du scénario
  // (lib/crossEncoder.ts). Éteint, cette section ne parle que du score sémantique et de son
  // seuil : ni curseur de rerank, ni seuil endormi, ni ligne de couverture, ni étiquette
  // « éteint ». Le seuil de rerank stocké reste en base, intact, et la porte le lit 0.
  const ceOn = useCrossEncoderOn();
  const [threshold, setThreshold] = React.useState<number>(DEFAULT_SIMILARITY_THRESHOLD);
  // Le second seuil. 0 = pas de filtrage, donc la porte d'avant, pour tout scénario
  // auquel personne n'a touché.
  const [rerankThreshold, setRerankThreshold] = React.useState<number>(0);
  // Le seuil de similarité a-t-il été CHOISI par quelqu'un ? Tant que non, c'est la
  // valeur de départ de l'outil, et l'écran le dit comme le font les rapports. Une API
  // qui ne le précise pas ne vaut pas « non choisi » : pas d'étiquette.
  const [thresholdChosen, setThresholdChosen] = React.useState<boolean>(true);
  // Les deux seuils tels qu'ils sont enregistrés, pour savoir ce que l'utilisateur a bougé.
  const [savedThresholds, setSavedThresholds] =
    React.useState<{ similarity: number; rerank: number } | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [saved, setSaved] = React.useState(false);
  const [rerankStatus, setRerankStatus] = React.useState<string | null>(null);
  // Pourquoi un scoring s'est arrêté (refus du fournisseur, job sans signe de vie) : dit
  // en rouge, au lieu d'un « Lancement du scoring... » qui restait affiché des heures.
  const [rerankError, setRerankError] = React.useState<string | null>(null);
  const [saveError, setSaveError] = React.useState<string | null>(null);
  // Ce que le bouton va VRAIMENT faire : combien d'articles n'ont pas de score de rerank,
  // et combien n'en auront jamais faute de résumé exploitable. Lu seulement cross-encoder
  // allumé : éteint, aucun passage ne viendra, et ni bouton ni ligne n'en parlent.
  const [coverage, setCoverage] = React.useState<
    { scorable: number; missing: number; unscorable: number } | null>(null);
  const [showCurve, setShowCurve] = React.useState(false);
  const [curveKey, setCurveKey] = React.useState(0);
  const pollRef = React.useRef<PollHandle<unknown> | null>(null);

  // Ce que fait le scoring en cours, en une ligne : la phase, puis les lots notés et
  // refusés. Sans elle, l'écran restait sur « Lancement du scoring... » jusqu'à la fin.
  const describeJob = (s: RerankJob): string => {
    // Cross-encoder éteint, le passage n'est QUE le score sémantique : pas de « 0 sur 0
    // rerankés » à la fin du cosinus.
    if (!ceOn || s.phase === "cosine") return t("scenarioDetail.seuil.progressCosine");
    let line = t("scenarioDetail.seuil.progressRerank")
      .replace("{scored}", (s.reranked ?? 0).toLocaleString())
      .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString());
    if ((s.rerank_batches_failed ?? 0) > 0) {
      line += " · " + t("scenarioDetail.seuil.progressRefused")
        .replace("{n}", String(s.rerank_batches_failed))
        .replace("{reason}", s.rerank_last_error || "?");
    }
    return line;
  };

  const startPolling = () => {
    pollRef.current?.cancel();   // pas d'orphelin
    // Suivi sans plafond tant que le scoring tourne ; UNE erreur réseau affichait
    // « Erreur de scoring » pendant que le job continuait. Plusieurs de suite arrêtent le
    // suivi, et l'écran dit alors que le scoring continue sans doute sur le serveur.
    const h = pollJob({
      intervalMs: 3000,
      read: () => getRerankStatus(scenarioId),
      running: s => s.status === "running",
      onStatus: s => {
        // La couverture suit le scoring : le bouton « Noter les N manquants » descend
        // au fil des lots écrits.
        setCoverage({ scorable: s.scorable ?? 0, missing: s.missing ?? 0, unscorable: s.unscorable ?? 0 });
        if (s.status === "running") setRerankStatus(describeJob(s));
      },
    });
    pollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "cancelled") return;
      if (out.kind === "lost") {
        setRerankStatus(null);
        setRerankError(t("jobs.lostContact"));
        return;
      }
      const s = out.status;
      // Cross-encoder off: "0 of 0 reranked" means nothing; the cosine count is the pass.
      const semanticOnly = !ceOn || !!s.rerank_disabled;
      if (s.status === "done") {
        const cosine = t("scenarioDetail.seuil.scoringDoneCosine").replace("{n}", (s.updated ?? 0).toLocaleString());
        let msg = semanticOnly
          ? cosine
          : t("scenarioDetail.seuil.scoringDone")
              .replace("{reranked}", (s.reranked ?? 0).toLocaleString())
              .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString());
        if (!semanticOnly && (s.updated ?? 0) > 0) {
          msg += " · " + cosine;
        }
        setRerankStatus(msg);
        setTimeout(() => setRerankStatus(null), 8000);
      } else if (s.status === "partial") {
        // Ni un succès ni une panne : des articles restent sans score, donc hors du
        // corpus pertinent, et le serveur a prévu un nouvel essai.
        setRerankStatus(t("scenarioDetail.seuil.scoringPartial")
          .replace("{n}", (s.unscored ?? 0).toLocaleString()));
      } else {
        setRerankStatus(null);
        setRerankError(s.status === "stalled"
          ? t("scenarioDetail.seuil.scoringStalled")
          : semanticOnly
            ? t("scenarioDetail.seuil.scoringStoppedSemantic").replace("{reason}", s.error || "?")
            : t("scenarioDetail.seuil.scoringStopped")
                .replace("{scored}", (s.reranked ?? 0).toLocaleString())
                .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString())
                .replace("{reason}", s.rerank_stopped || s.error || "?"));
      }
      onSaved?.("scores");   // final refresh so the computed scores/badges show
    });
  };

  // The saved thresholds, read once: until they are, Apply stays off. A read that failed
  // left the slider on the tool's default with Apply on, and one click wrote that default
  // over the threshold the review had chosen. The failure is said, with a way to read again.
  // The outcome belongs to one read (this scenario, this attempt): anything else is a read
  // still under way, so another scenario, or "try again", is "loading" until it answers.
  const [settingsNonce, setSettingsNonce] = React.useState(0);
  const [settingsOutcome, setSettingsOutcome] = React.useState<
    { sid: string; nonce: number; error: string | null } | null>(null);
  const settingsCurrent = settingsOutcome?.sid === scenarioId && settingsOutcome.nonce === settingsNonce;
  const settingsRead: "loading" | "ok" | "failed" =
    !settingsCurrent ? "loading" : settingsOutcome?.error == null ? "ok" : "failed";
  const settingsError = settingsCurrent ? settingsOutcome?.error ?? null : null;
  React.useEffect(() => {
    let alive = true;
    getScenarioSettings(scenarioId)
      .then(s => {
        if (!alive) return;
        const similarity = s.similarity_threshold ?? DEFAULT_SIMILARITY_THRESHOLD;
        const rerank = s.rerank_threshold ?? 0;
        setThreshold(similarity);
        setRerankThreshold(rerank);
        setThresholdChosen(s.threshold_chosen ?? true);
        setSavedThresholds({ similarity, rerank });
        setSettingsOutcome({ sid: scenarioId, nonce: settingsNonce, error: null });
      })
      .catch(e => {
        if (alive) setSettingsOutcome({ sid: scenarioId, nonce: settingsNonce, error: errorText(e) });
      });
    return () => { alive = false; };
  }, [scenarioId, settingsNonce]);

  React.useEffect(() => {
    let alive = true;
    getRerankStatus(scenarioId)
      .then(s => {
        if (!alive) return;
        setCoverage({ scorable: s.scorable ?? 0, missing: s.missing ?? 0, unscorable: s.unscorable ?? 0 });
        // Un scoring lancé avant d'ouvrir la page (ou avant un rechargement) se suit aussi.
        if (s.status === "running") { setRerankStatus(describeJob(s)); startPolling(); }
      })
      .catch(() => {});
    return () => { alive = false; pollRef.current?.cancel(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId]);

  // Porter le seuil au score d'un article. On NE sauvegarde pas d'office : le curseur
  // bouge, la courbe suit, et c'est Enregistrer qui engage, comme pour toute autre
  // façon de le régler.
  React.useEffect(() => {
    if (!incoming) return;
    const v = Math.min(1, Math.max(0, incoming.value));
    if (incoming.kind === "rerank") { if (ceOn) setRerankThreshold(v); }
    else { setThreshold(v); onThresholdChange?.(v); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.nonce]);

  const handleSave = async () => {
    if (settingsRead !== "ok") return;     // never over thresholds this screen has not read
    setSaving(true);
    setSaved(false);
    // Le seuil de similarité ne part que s'il est un choix : déjà choisi, déplacé, ou
    // appliqué tel quel (rien d'autre n'a bougé). Régler le seul seuil de rerank ne
    // transforme pas le seuil de départ en décision de la revue.
    const similarityMoved = savedThresholds === null || threshold !== savedThresholds.similarity;
    // Le cross-encoder éteint, le curseur de rerank n'est plus à l'écran et l'API rend le
    // seuil EN VIGUEUR, c'est-à-dire 0 : l'envoyer écraserait la valeur réglée (0,6412 sur
    // le scénario B de l'ISS) au premier enregistrement du seuil de similarité. Il n'est
    // donc pas envoyé du tout, et ce que la base porte est gardé pour le jour où quelqu'un
    // rallume. L'interrupteur est celui du détail du scénario, connu avant que la section
    // s'affiche : lu sur `/rerank/status`, il manquait tant que cette lecture n'était pas
    // revenue, et un enregistrement fait entre-temps envoyait le 0.
    const rerankLive = ceOn;
    const rerankMoved = rerankLive && savedThresholds !== null
      && rerankThreshold !== savedThresholds.rerank;
    const sendSimilarity = thresholdChosen || similarityMoved || !rerankMoved;
    try {
      await patchScenarioSettings(scenarioId, {
        ...(sendSimilarity ? { similarity_threshold: threshold } : {}),
        ...(rerankLive ? { rerank_threshold: rerankThreshold } : {}),
      });
      if (sendSimilarity) setThresholdChosen(true);
      setSavedThresholds({ similarity: threshold, rerank: rerankThreshold });
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
      setCurveKey(k => k + 1);          // sinon la courbe garde l'ancien « seuil actuel »
      setSaveError(null);
      // Appliquer un seuil ne change AUCUN article : la liste affiche déjà ce seuil (le
      // curseur la pilote). Seuls les compteurs enregistrés changent. Remonter toute la
      // section rechargeait la liste, et perdait au passage la recherche en cours, la
      // page atteinte et l'article déplié.
      onSaved?.("threshold");
    } catch (e) {
      // L'erreur était AVALÉE : un 401 sans clé, un 422 sur une valeur hors de [0, 1]
      // ou une coupure réseau laissaient l'interface sur un seuil que le serveur n'a
      // jamais enregistré, et le prochain rechargement le faisait reculer sans
      // explication. L'échec s'affiche à côté du bouton.
      setSaveError(errorText(e, t("scenarioDetail.seuil.saveFailed")));
    }
    setSaving(false);
  };

  const handleRerank = async (missingOnly = false) => {
    // Recomputing every score overwrites the existing ones, and with the cross-encoder on it
    // passes the whole corpus through the billed reranker: it asks once more. Scoring the
    // missing ones only does not.
    if (!missingOnly && !window.confirm(t(ceOn
      ? "scenarioDetail.seuil.rescoreAllConfirm" : "scenarioDetail.seuil.rescoreAllConfirmSemantic"))) return;
    setRerankError(null);
    setRerankStatus(t("scenarioDetail.seuil.launchScoring"));
    try {
      const r = await triggerRerank(scenarioId, undefined, missingOnly);
      // Un scoring tourne déjà : le dire, avec son avancement, plutôt que de laisser
      // croire que ce clic en a lancé un.
      if (r.status === "already_running") {
        setRerankStatus(t("scenarioDetail.seuil.alreadyRunning") + (r.job ? " " + describeJob(r.job) : ""));
      }
      // Refresh the corpus so it picks up rerank_running and auto-refreshes the
      // relevance (Cohere) badges live, instead of only on a manual page reload.
      onSaved?.("scores");
      startPolling();
    } catch (e) {
      setRerankStatus(t("scenarioDetail.seuil.errorPrefix") + errorText(e));
    }
  };

  // Y a-t-il quelque chose à appliquer ? Non quand les deux seuils affichés sont déjà
  // enregistrés ET que le seuil de similarité est un choix assumé. Non plus tant que les
  // seuils enregistrés n'ont pas été lus.
  const canApply = settingsRead === "ok" && (savedThresholds === null
    || threshold !== savedThresholds.similarity
    || rerankThreshold !== savedThresholds.rerank
    || !thresholdChosen);

  return (
    <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 flex flex-wrap items-center gap-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-white/60">
        <Zap size={12} className="text-brand-400 shrink-0" />
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.thresholdLabel")}</span>
        <input
          type="range" min={0} max={1} step={0.0001}
          value={threshold}
          aria-label={t("a11y.sliderOf").replace("{label}", t("scenarioDetail.seuil.thresholdLabel"))}
          onChange={e => { const v = parseFloat(e.target.value); setThreshold(v); onThresholdChange?.(v); }}
          className="w-28 accent-brand-500"
        />
        {/* Le curseur ne peut pas viser 0.4226 ; la saisie, si. Les deux écrivent la
            même valeur, et le nombre affiché est celui qui sera enregistré. */}
        <input
          type="number" min={0} max={1} step={0.0001}
          value={fmtThreshold(threshold)}
          onChange={e => {
            const v = parseFloat(e.target.value);
            if (!Number.isFinite(v)) return;
            const c = Math.min(1, Math.max(0, v));
            setThreshold(c); onThresholdChange?.(c);
          }}
          aria-label={t("scenarioDetail.seuil.thresholdLabel")}
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-brand-300 text-center"
        />
        {/* Le seuil de départ n'est pas un choix : dit tant que personne ne l'a réglé et
            que le curseur n'a pas bougé. */}
        {!thresholdChosen && savedThresholds !== null && threshold === savedThresholds.similarity && (
          <span className="text-[10px] text-gold-400/80" title={t("scenarioDetail.seuil.notChosenHint")}>
            {t("scenarioDetail.seuil.notChosen")}
          </span>
        )}
      </div>
      {/* Le second seuil n'a de sens que si un score de rerank peut encore être calculé.
          Le cross-encoder éteint, la porte le lit 0 partout : le curseur disparaît plutôt
          que de promettre une coupe que rien ne fera. Un seuil réglé avant l'extinction
          reste en base, intact, et revient en vigueur si l'on rallume : la section n'en
          dit rien, elle ne parle que du score sémantique. */}
      {ceOn && (
      <div className="flex flex-wrap items-center gap-2 text-xs text-white/60"
           title={t("scenarioDetail.seuil.rerankHelp")}>
        <Target size={12} className="text-gold-400 shrink-0" />
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.rerankLabel")}</span>
        <input
          type="range" min={0} max={1} step={0.0001}
          value={rerankThreshold}
          aria-label={t("a11y.sliderOf").replace("{label}", t("scenarioDetail.seuil.rerankLabel"))}
          onChange={e => setRerankThreshold(parseFloat(e.target.value))}
          className="w-28 accent-gold-400"
        />
        <input
          type="number" min={0} max={1} step={0.0001}
          value={fmtThreshold(rerankThreshold)}
          onChange={e => {
            const v = parseFloat(e.target.value);
            if (!Number.isFinite(v)) return;
            setRerankThreshold(Math.min(1, Math.max(0, v)));
          }}
          aria-label={t("scenarioDetail.seuil.rerankLabel")}
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-gold-300 text-center"
        />
        <span className="text-[10px] text-faint w-6">
          {rerankThreshold > 0 ? "" : t("scenarioDetail.seuil.rerankOff")}
        </span>
      </div>
      )}
      <div className="flex items-center gap-2">
        {/* Rien à appliquer quand les deux seuils affichés sont ceux qui sont déjà en
            vigueur : le bouton devient gris et inerte, et dit que c'est le seuil appliqué.
            Il restait vif, invitait un second clic qui renvoyait les mêmes valeurs et
            rechargeait la liste pour rien. Exception : un seuil de départ que personne n'a
            choisi s'applique tel quel, et ce clic-là est une décision (`thresholdChosen`). */}
        <button onClick={handleSave} disabled={saving || !canApply}
          title={canApply ? undefined
            : settingsRead !== "ok" ? t("scenarioDetail.seuil.settingsNotRead")
            : t(ceOn ? "scenarioDetail.seuil.inForceHint" : "scenarioDetail.seuil.inForceHintSemantic")}
          className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
            canApply
              ? "bg-brand-500/15 hover:bg-brand-500/25 border-brand-500/20 text-brand-300"
              : "bg-white/5 border-white/10 text-faint cursor-default"
          } disabled:opacity-100`}>
          {saving || settingsRead === "loading" ? (<Loader2 size={10} className="animate-spin" />) : (<CheckCircle2 size={10} />)}
          {saved ? t("scenarioDetail.seuil.saved")
                 : canApply || settingsRead !== "ok" ? t("scenarioDetail.seuil.save") : t("scenarioDetail.seuil.inForce")}
        </button>
        <button onClick={() => handleRerank(false)}
          title={t(ceOn ? "scenarioDetail.seuil.rescoreAllHint" : "scenarioDetail.seuil.rescoreAllHintSemantic")}
          className="flex items-center gap-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-white/50 hover:text-white/70 px-2.5 py-1 text-[11px] font-medium transition">
          <RefreshCw size={10} />
          {t("scenarioDetail.seuil.recalculateScores")}
        </button>
        {/* Le cross-encoder est éteint : plus de bouton pour le lancer, et rien qui en
            parle. Il était payant et, mesuré sur les décisions d'une équipe de relecteurs,
            il classait moins bien que le score sémantique, qui est gratuit. Le bouton
            « recalculer » à côté reste : il refait le score sémantique. */}
        {ceOn && coverage && coverage.missing > 0 && (
          <button onClick={() => handleRerank(true)}
            title={t("scenarioDetail.seuil.scoreMissingHint")}
            className="flex items-center gap-1 rounded-lg bg-gold-400/15 hover:bg-gold-400/25 border border-gold-400/30 text-gold-300 px-2.5 py-1 text-[11px] font-medium transition">
            <Target size={10} />
            {t("scenarioDetail.seuil.scoreMissing").replace("{n}", coverage.missing.toLocaleString())}
          </button>
        )}
        <button onClick={() => setShowCurve(v => !v)} aria-pressed={showCurve}
          className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
            showCurve
              ? "bg-brand-500/15 border-brand-500/20 text-brand-300"
              : "bg-white/5 hover:bg-white/10 border-white/10 text-white/50 hover:text-white/70"
          }`}>
          <Target size={10} />
          {t("scenarioDetail.seuil.curve.toggle")}
        </button>
        {rerankStatus && (
          <span className="text-[10px] text-gold-400">{rerankStatus}</span>
        )}
        {rerankError && (
          <span className="text-[10px] text-rose-400">{rerankError}</span>
        )}
        {/* L'échec d'enregistrement, dit. Il était avalé, et l'interface restait sur un
            seuil que le serveur n'a jamais reçu. */}
        {saveError && (
          <span className="text-[10px] text-rose-400">{saveError}</span>
        )}
      </div>
      {settingsRead === "failed" && (
        <p role="alert" className="w-full text-[11px] text-rose-300">
          {t("scenarioDetail.seuil.settingsReadFailed").replace("{reason}", settingsError ?? "")}{" "}
          <button type="button" onClick={() => setSettingsNonce(n => n + 1)}
            className="underline underline-offset-2 hover:text-rose-200">
            {t("common.retry")}
          </button>
        </p>
      )}
      <p className="text-[10px] text-faint w-full">
        {t("scenarioDetail.seuil.footerMain")}
        <span className="ml-1 text-faint">{t("scenarioDetail.seuil.footerLegend")}</span>
      </p>
      {ceOn && (
        <p className="text-[10px] text-faint w-full -mt-2">{t("scenarioDetail.seuil.rerankFooter")}</p>
      )}
      {ceOn && coverage && (
        <p className="text-[10px] w-full -mt-2">
          <span className={coverage.missing > 0 ? "text-gold-400/80" : "text-faint"}>
            {t("scenarioDetail.seuil.coverageLine")
              .replace("{scored}", (coverage.scorable - coverage.missing).toLocaleString())
              .replace("{scorable}", coverage.scorable.toLocaleString())}
          </span>
          {coverage.unscorable > 0 && (
            <span className="ml-1 text-faint">
              {t("scenarioDetail.seuil.coverageUnscorable").replace("{n}", coverage.unscorable.toLocaleString())}
            </span>
          )}
        </p>
      )}
      {showCurve && (
        <ThresholdCurvePanel
          key={curveKey}
          scenarioId={scenarioId}
          onPick={v => { setThreshold(v); onThresholdChange?.(v); }}
          onPickRerank={ceOn ? (v => setRerankThreshold(v)) : undefined}
        />
      )}
    </div>
  );
}

/** Choisir le seuil par le NOMBRE d'articles gardés, sur les scores déjà en base.
 *
 * Le curseur seul demande de deviner : 0.45 ne dit pas s'il reste 80 articles ou 4 000,
 * ni ce qu'on écarte en descendant. Ce tableau répond dans l'autre sens (« je veux ~100
 * articles, quel seuil ? ») et montre, pour chaque seuil, combien d'articles rapportant
 * un paramètre épidémiologique il garde et combien il coupe : c'est cette colonne qui
 * rend le choix justifiable ailleurs que de mémoire. */
/**
 * The gap matrix. Counts come from SQL over every relevant article, so an empty cell
 * inside this grid means no article in the corpus pairs those two concepts. The coverage
 * line is mandatory, not decoration: articles whose concepts were never extracted cannot
 * appear here, and a gap figure that hides its denominator is the thing this replaces.
 */
/**
 * Which study design is which level of evidence, and why. Served from the same table the
 * charts and the claim grading are computed from (`api/study_design.py`), so there is no
 * second copy to drift. Collapsed by default: it is a reference, not a reading.
 */
/** La teinte d'un niveau, par sa VALEUR serveur (qui reste en français). */
const LEVEL_TONE: Record<string, string> = {
  "Élevée": "text-forest-300",
  "Modérée": "text-brand-300",
  "Faible": "text-gold-300",
  "Très faible": "text-gold-400/80",
  "Non applicable": "text-muted",
  "Non évaluée": "text-muted",
};

function StudyDesignLegend() {
  const { t, lang } = useI18n();
  const [open, setOpen] = React.useState(false);
  // The legend is read in the interface language, and kept with it: read once, it stayed in
  // the first language after a switch. A failed read said "Loading..." for ever.
  const [loaded, setLoaded] = React.useState<{ lang: string; data: StudyDesignVocabulary } | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  // The read that failed, by language and attempt: "try again" or another language is a
  // new read, shown as loading until it answers.
  const [failedRead, setFailedRead] = React.useState<{ lang: string; attempt: number } | null>(null);
  const data = loaded?.lang === lang ? loaded.data : null;
  const failed = failedRead?.lang === lang && failedRead.attempt === attempt;

  React.useEffect(() => {
    if (!open || loaded?.lang === lang) return;
    let alive = true;
    fetchStudyDesignVocabulary(lang)
      .then(d => { if (alive) setLoaded({ lang, data: d }); })
      .catch(() => { if (alive) setFailedRead({ lang, attempt }); });
    return () => { alive = false; };
  }, [open, loaded, lang, attempt]);

  return (
    <div className="rounded-xl border border-white/8 bg-white/5">
      <button onClick={() => setOpen(v => !v)}
        className="flex w-full items-center gap-1.5 px-3 py-2 text-[10px] font-bold uppercase tracking-wider text-muted hover:text-white/80 transition">
        {open ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
        {t("scenarioDetail.evidences.legend.title")}
      </button>
      {open && (
        <div className="space-y-2 px-3 pb-3">
          {!data && failed ? (
            <p role="alert" className="text-[10px] text-rose-300">
              {t("scenarioDetail.evidences.legend.loadFailed")}{" "}
              <button type="button" onClick={() => setAttempt(a => a + 1)}
                className="underline underline-offset-2 hover:text-rose-200">{t("common.retry")}</button>
            </p>
          ) : !data ? (
            <p className="text-[10px] text-faint">{t("common.loadingEllipsis")}</p>
          ) : (
            <>
              {/* Groupé par NIVEAU : la règle une fois, puis les devis qu'elle
                  couvre. Les seize lignes précédentes répétaient « observationnel :
                  départ en certitude faible » neuf fois. */}
              <div className="space-y-2">
                {data.groups.map(g => (
                  <div key={g.level ?? "inherited"}
                       className="rounded-lg border border-white/5 bg-white/2 px-3 py-2">
                    <div className="flex items-baseline gap-2 flex-wrap">
                      <span className={`text-[11px] font-semibold ${
                        g.level === null ? "text-white/50" : LEVEL_TONE[g.level] ?? "text-white/60"}`}>
                        {g.label}
                      </span>
                      <span className="text-[10px] text-muted leading-snug flex-1 min-w-[16rem]">
                        {g.why}
                      </span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap gap-1">
                      {g.designs.map(d => (
                        <span key={d.key} title={d.mesh}
                              className="rounded-md border border-white/8 bg-white/4 px-1.5 py-0.5 text-[10px] text-white/55">
                          {d.label}
                        </span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>
              <p className="text-[10px] text-muted leading-relaxed">{data.note}</p>
              <p className="text-[10px] text-faint leading-relaxed">
                {t("scenarioDetail.evidences.legend.sources")} {data.sources.join(" · ")}
              </p>
            </>
          )}
        </div>
      )}
    </div>
  );
}

function EvidenceGapsPanel({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [data, setData] = React.useState<EvidenceGaps | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  const load = React.useCallback((rows?: string, cols?: string) => {
    setLoading(true);
    setError(null);
    fetchEvidenceGaps(scenarioId, rows, cols)
      .then(setData)
      .catch(e => setError(errorText(e, t("scenarioDetail.evidences.gaps.error"))))
      .finally(() => setLoading(false));
  }, [scenarioId, t]);

  React.useEffect(() => { load(); }, [load]);

  const cells = React.useMemo(() => {
    const m = new Map<string, number>();
    (data?.cells ?? []).forEach(c => m.set(`${c.row}\u0000${c.col}`, c.n));
    return m;
  }, [data]);

  if (loading && !data) return <p className="text-[11px] text-muted">{t("common.loadingEllipsis")}</p>;
  if (error) return <p className="text-[11px] text-rose-300/70">{error}</p>;
  if (!data) return null;

  const types = data.available_types ?? [];
  const hasGrid = data.rows.length > 0 && data.cols.length > 0;
  const max = Math.max(1, ...(data.cells ?? []).map(c => c.n));

  return (
    <div className="space-y-2">
      <p className="text-[10px] font-bold uppercase tracking-wider text-faint">
        {t("scenarioDetail.evidences.gaps.title")}
      </p>
      <p className="text-[10px] text-muted leading-relaxed">
        {t("scenarioDetail.evidences.gaps.explain")}
      </p>
      {types.length > 1 && (
        <div className="flex flex-wrap items-center gap-2 text-[10px] text-white/50">
          <span>{t("scenarioDetail.evidences.gaps.axes")}</span>
          <select
            value={data.row_type}
            aria-label={t("a11y.rowAxis")}
            onChange={e => load(e.target.value, data.col_type)}
            className="rounded-md border border-white/10 bg-white/10 px-1.5 py-0.5 text-[10px] text-white/70"
          >
            {types.map(x => <option key={x.value} value={x.value}>{x.value} ({x.n})</option>)}
          </select>
          <span>×</span>
          <select
            value={data.col_type}
            aria-label={t("a11y.columnAxis")}
            onChange={e => load(data.row_type, e.target.value)}
            className="rounded-md border border-white/10 bg-white/10 px-1.5 py-0.5 text-[10px] text-white/70"
          >
            {types.map(x => <option key={x.value} value={x.value}>{x.value} ({x.n})</option>)}
          </select>
        </div>
      )}
      {!hasGrid ? (
        <p className="text-[11px] text-muted">
          {data.note || t("scenarioDetail.evidences.gaps.empty")}
        </p>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="text-[10px] border-separate border-spacing-0.5">
              <thead>
                <tr>
                  <th />
                  {data.cols.map(c => (
                    <th key={c.label} className="px-1 py-0.5 text-left align-bottom font-medium text-white/50">
                      <span className="block max-w-[5.5rem] truncate" title={`${c.label} (${c.n})`}>{c.label}</span>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {data.rows.map(r => (
                  <tr key={r.label}>
                    <th className="pr-2 text-right font-medium text-white/50">
                      <span className="block max-w-[7rem] truncate" title={`${r.label} (${r.n})`}>{r.label}</span>
                    </th>
                    {data.cols.map(c => {
                      const n = cells.get(`${r.label}\u0000${c.label}`) ?? 0;
                      return (
                        <td
                          key={c.label}
                          title={n === 0
                            ? t("scenarioDetail.evidences.gaps.cellGap")
                            : t("scenarioDetail.evidences.gaps.cellCount").replace("{n}", String(n))}
                          className={`px-1.5 py-1 text-center tabular-nums rounded ${
                            n === 0
                              ? "bg-rose-500/10 text-rose-300/50"
                              : "text-brand-200"}`}
                          style={n > 0 ? { backgroundColor: `rgb(var(--c-teal-400) / ${0.08 + 0.3 * (n / max)})` } : undefined}
                        >
                          {n === 0 ? "·" : n}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="text-[10px] text-faint leading-relaxed">
            {t("scenarioDetail.evidences.gaps.summary")
              .replace("{gaps}", String(data.gaps.length))
              .replace("{cells}", String(data.cells_shown))}
            {(data.rows_total > data.rows.length || data.cols_total > data.cols.length) &&
              ` · ${t("scenarioDetail.evidences.gaps.truncated")
                .replace("{rows}", String(data.rows.length))
                .replace("{rowsTotal}", String(data.rows_total))
                .replace("{cols}", String(data.cols.length))
                .replace("{colsTotal}", String(data.cols_total))}`}
          </p>
          <p className="text-[10px] text-faint leading-relaxed">
            {t("scenarioDetail.evidences.gaps.coverage")
              .replace("{with}", String(data.coverage.with_concepts))
              .replace("{total}", String(data.coverage.relevant))}
          </p>
        </>
      )}
    </div>
  );
}

function ThresholdCurvePanel({ scenarioId, onPick, onPickRerank }: { scenarioId: string; onPick: (v: number) => void; onPickRerank?: (v: number) => void }) {
  const { t } = useI18n();
  // La courbe du rerank n'est proposée que cross-encoder allumé : éteint, ni le choix du
  // score ni sa note sur les articles non notés.
  const ceOn = useCrossEncoderOn();
  const [data, setData] = React.useState<ThresholdCurve | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [target, setTarget] = React.useState<string>("");
  const [score, setScore] = React.useState<CurveScore>("similarity");

  // Only the curve asked last is drawn: switching score, or asking for a target, while a
  // curve was on its way let the earlier one land last. Closing the panel ends it.
  const seq = React.useRef(0);
  React.useEffect(() => () => { seq.current += 1; }, []);
  const load = React.useCallback((want?: number) => {
    const mine = ++seq.current;
    setLoading(true);
    setError(null);
    fetchThresholdCurve(scenarioId, want, score)
      .then(d => { if (seq.current === mine) setData(d); })
      .catch(e => { if (seq.current === mine) setError(errorText(e, t("scenarioDetail.seuil.curve.error"))); })
      .finally(() => { if (seq.current === mine) setLoading(false); });
  }, [scenarioId, t, score]);

  React.useEffect(() => { load(); }, [load]);

  const askedFor = Number(target);
  const rows = data?.curve ?? [];
  const pick = (v: number) => (data?.score === "rerank" ? onPickRerank?.(v) : onPick(v));

  return (
    <div className="w-full rounded-xl border border-white/8 bg-white/5 px-3 py-2.5 space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-white/60">
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.curve.targetLabel")}</span>
        <input
          type="number" min={1} step={25} value={target}
          aria-label={t("scenarioDetail.seuil.curve.targetLabel")}
          onChange={e => setTarget(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && askedFor > 0) load(askedFor); }}
          placeholder="100"
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/80 font-mono"
        />
        <span className="text-muted">{t("scenarioDetail.seuil.curve.targetUnit")}</span>
        {ceOn && (
        <div className="flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 p-0.5">
          {(["similarity", "rerank"] as CurveScore[]).map(k => (
            <button key={k}
              // One read per switch: the curve follows `score` (the effect above). Reading it
              // here as well asked for every curve twice (audit A8-22).
              onClick={() => setScore(k)}
              aria-pressed={score === k}
              className={`rounded-md px-2 py-0.5 text-[10px] transition ${
                score === k ? "bg-pill text-onpill font-semibold" : "text-muted hover:text-white"
              }`}>
              {t(k === "rerank" ? "scenarioDetail.seuil.curve.scoreRerank" : "scenarioDetail.seuil.curve.scoreSimilarity")}
            </button>
          ))}
        </div>
        )}
        <button
          onClick={() => load(askedFor > 0 ? askedFor : undefined)}
          className="rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/20 text-brand-300 px-2.5 py-1 font-medium transition">
          {t("scenarioDetail.seuil.curve.find")}
        </button>
        {loading && <Loader2 size={11} className="animate-spin text-muted" />}
      </div>

      {error && <p className="text-[10px] text-red-300">{error}</p>}

      {data && !error && (
        <>
          {/* Ce que la courbe ne peut pas deviner, dit explicitement plutôt que tu. */}
          <div className="space-y-0.5 text-[10px] text-faint">
            <p>{t("scenarioDetail.seuil.curve.corpusLine")
              .replace("{corpus}", data.corpus.toLocaleString())
              .replace("{param}", data.with_parameter_total.toLocaleString())}</p>
            {data.included > 0 && (
              <p>{t("scenarioDetail.seuil.curve.includedNote").replace("{n}", data.included.toLocaleString())}</p>
            )}
            {data.unscored > 0 && (
              <p className="text-gold-400/70">
                {t(data.unscored_are_kept
                    ? "scenarioDetail.seuil.curve.unscoredKeptNote"
                    : "scenarioDetail.seuil.curve.unscoredNote").replace("{n}", data.unscored.toLocaleString())}
              </p>
            )}
            {data.scoring_in_progress && (
              <p className="text-gold-400/70">{t("scenarioDetail.seuil.curve.scoringNote")}</p>
            )}
            {/* Un découpage par clusters ou concepts n'a jugé que les articles pertinents
                au moment où il a été posé. Sous ce seuil, la courbe propose des articles
                que la sélection n'a jamais vus, et elle le proposait sans le dire. */}
            {data.scope && data.scope.judged_above_threshold !== null && (
              <p className="text-gold-400/70">
                {t("scenarioDetail.seuil.curve.scopeNote")
                  .replace("{n}", data.scope.excluded_by_scope.toLocaleString())
                  .replace("{thr}", fmtThreshold(data.scope.judged_above_threshold))}
              </p>
            )}
          </div>

          {rows.length === 0 ? (
            <p className="text-[10px] text-muted">{t("scenarioDetail.seuil.curve.empty")}</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[10px] text-white/60">
                <thead className="text-faint">
                  <tr className="text-left">
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colThreshold")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colKept")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colParamKept")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colParamCut")}</th>
                    {/* La seule colonne qui permette de CHOISIR un seuil : combien des
                        articles que les relecteurs ont retenus cette coupe aurait trouvés.
                        Absente tant que personne n'a jugé, plutôt qu'une colonne de zéros. */}
                    {data.decided && data.decided.included > 0 && (
                      <th className="py-1 pr-3 font-medium text-brand-300/70"
                          title={t("scenarioDetail.seuil.curve.colFoundHint")}>
                        {t("scenarioDetail.seuil.curve.colFound")}
                      </th>
                    )}
                    <th className="py-1" />
                  </tr>
                </thead>
                <tbody>
                  {rows.map(p => (
                    <tr key={p.threshold} className="border-t border-white/5">
                      <td className="py-1 pr-3 font-mono text-brand-300">{fmtThreshold(p.threshold)}</td>
                      <td className="py-1 pr-3 font-mono text-white/80">
                        {p.kept.toLocaleString()}
                        {p.is_current && (
                          <span className="ml-1 text-faint">{t("scenarioDetail.seuil.curve.currentTag")}</span>
                        )}
                        {p.exact === false && (
                          <span className="ml-1 text-gold-400/70">
                            {t("scenarioDetail.seuil.curve.tieTag").replace("{n}", String(p.requested))}
                          </span>
                        )}
                      </td>
                      <td className="py-1 pr-3 font-mono">{p.with_parameter_kept.toLocaleString()}</td>
                      <td className={`py-1 pr-3 font-mono ${p.with_parameter_cut > 0 ? "text-gold-400/70" : "text-faint"}`}>
                        {p.with_parameter_cut.toLocaleString()}
                      </td>
                      {data.decided && data.decided.included > 0 && (
                        <td className="py-1 pr-3 font-mono">
                          <span className={(p.found ?? 0) * 2 >= (p.found_of ?? 1)
                            ? "text-brand-300" : "text-rose-300"}>
                            {(p.found ?? 0).toLocaleString()}
                          </span>
                          <span className="text-faint">/{(p.found_of ?? 0).toLocaleString()}</span>
                          {p.found_rejected !== null && (
                            <span className="ml-1 text-faint">
                              {t("scenarioDetail.seuil.curve.foundRejected")
                                .replace("{n}", p.found_rejected.toLocaleString())}
                            </span>
                          )}
                        </td>
                      )}
                      <td className="py-1">
                        <button
                          onClick={() => pick(p.threshold)}
                          className="rounded-md border border-white/10 bg-white/5 hover:bg-white/10 px-2 py-0.5 text-white/50 hover:text-white/80 transition">
                          {t("scenarioDetail.seuil.curve.use")}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {askedFor > 0 && data.suggestion === null && data.reachable && (
            <p className="text-[10px] text-gold-400/70">
              {t("scenarioDetail.seuil.curve.unreachable")
                .replace("{n}", String(askedFor))
                .replace("{min}", data.reachable.min.toLocaleString())
                .replace("{max}", data.reachable.max.toLocaleString())}
            </p>
          )}
          {/* Le taux de base, sans lequel « 11 retenus au-dessus du seuil » ne se lit pas. */}
          {data.decided && data.decided.included > 0 && (
            <p className="text-[10px] text-faint">
              {t("scenarioDetail.seuil.curve.decidedNote")
                .replace("{included}", data.decided.included.toLocaleString())
                .replace("{total}", data.decided.total.toLocaleString())
                .replace("{rate}", (data.decided.included / data.decided.total * 100).toFixed(1))}
            </p>
          )}
          <p className="text-[10px] text-faint">{t("scenarioDetail.seuil.curve.pickNote")}</p>
        </>
      )}
    </div>
  );
}

/** The bar of sub-tabs of a section: a tab list named after the section, the open tab
 *  marked for a screen reader (it was said by colour only), the arrow keys moving along it,
 *  and wrapping at phone width instead of running off the screen. */
function SubTabs<K extends string>({ items, current, onSelect, label }: {
  items: { key: K; label: string; icon: React.ReactNode }[];
  current: K; onSelect: (key: K) => void; label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="flex flex-wrap gap-1.5 border-b border-white/5 pb-3">
      {items.map(s => (
        <button key={s.key} type="button" role="tab" aria-selected={current === s.key}
          tabIndex={current === s.key ? 0 : -1} onKeyDown={moveFocusAmongTabs}
          onClick={() => onSelect(s.key)}
          className={`flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition ${
            current === s.key ? "bg-pill text-onpill font-semibold" : "text-white/60 hover:text-white hover:bg-white/8"
          }`}>
          {s.icon}{s.label}
        </button>
      ))}
    </div>
  );
}

/** ReviewTab : Corpus + PRISMA + Double-Aveugle (sous-tabs). Exporté pour ses tests.
 *  It reads the page's counts itself (lib/scenarioCounts.ts): `counts` and `onRefreshCounts`
 *  are for a review tab rendered outside a scenario page. */
export function ReviewTab({ scenarioId, counts: countsGiven, onRefreshCounts: refreshGiven }: { scenarioId: string; counts?: CorpusCounts; onRefreshCounts?: () => void }) {
  const { t } = useI18n();
  const page = useScenarioCounts();
  const counts = countsGiven ?? page.counts?.counts;
  const refreshCounts = refreshGiven ?? page.refresh;
  // The callbacks handed to the corpus list are the same at every render, so that its rows
  // (React.memo) do not render again when the counts move (audit A8-12).
  const refreshRef = React.useRef(refreshCounts);
  React.useEffect(() => { refreshRef.current = refreshCounts; });
  const onCorpusChanged = React.useCallback(() => refreshRef.current(), []);
  const resources = useResourceCache();
  const [sub, setSub] = React.useState<"corpus" | "prisma" | "screening">("corpus");
  const [corpusRefreshKey, setCorpusRefreshKey] = React.useState(0);
  const [askedThreshold, setAskedThreshold] =
    React.useState<{ kind: "similarity" | "rerank"; value: number; nonce: number } | undefined>();
  const [liveThreshold, setLiveThreshold] = React.useState<number | undefined>(undefined);
  const onUseAsThreshold = React.useCallback((kind: "similarity" | "rerank", value: number) =>
    setAskedThreshold(a => ({ kind, value, nonce: (a?.nonce ?? 0) + 1 })), []);
  // Leaving the corpus drops the threshold being tried: back on it, the slider reopens on
  // the saved threshold, and the list kept the one tried before (and an article's score
  // asked as a threshold came back with it).
  const showSub = (next: "corpus" | "prisma" | "screening") => {
    if (next !== sub) { setLiveThreshold(undefined); setAskedThreshold(undefined); }
    setSub(next);
  };
  const SUB = [
    { key: "corpus" as const,    label: t("scenarioDetail.review.subCorpus"),    icon: <FileText size={12} /> },
    { key: "prisma" as const,    label: t("scenarioDetail.review.subPrisma"),    icon: <Shield size={12} /> },
    { key: "screening" as const, label: t("scenarioDetail.review.subScreening"), icon: <Users size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={showSub} label={t("scenarioDetail.page.sections.review")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "corpus" && (
        <div className="space-y-4">
          <SeuilSection
            scenarioId={scenarioId}
            onSaved={(reason) => {
              refreshRef.current();
              // The list kept for the corpus was read at the threshold saved before.
              resources.forget((key) => key.startsWith(CORPUS_KEY));
              // Des scores ont bougé : la liste se relit. Un seuil appliqué ne bouge aucun
              // score, et la liste l'affiche déjà : la relire coûtait une requête et
              // remettait la section à zéro (recherche, page, article déplié).
              if (reason === "scores") setCorpusRefreshKey(k => k + 1);
            }}
            onThresholdChange={setLiveThreshold}
            incoming={askedThreshold} />
          <CorpusSection
            refreshNonce={corpusRefreshKey} scenarioId={scenarioId}
            threshold={liveThreshold} counts={counts}
            onCorpusChanged={onCorpusChanged}
            onUseAsThreshold={onUseAsThreshold} />
        </div>
      )}
      {sub === "prisma" && <PrismaSection scenarioId={scenarioId} />}
      {sub === "screening" && <DoubleBlindSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

/** EvidencesSection : Stats corpus + 5 articles PICO + Brief narratif LLM fusionnés */
function EvidencesSection({ scenarioId, detail }: { scenarioId: string; detail: ScenarioDetail }) {
  const { t, lang } = useI18n();
  // ── Evidence Brief data ──────────────────────────────────────────────────────
  const [briefData, setBriefData] = React.useState<EvidenceBriefData | null>(null);
  const [briefLoading, setBriefLoading] = React.useState(true);
  const [briefError, setBriefError] = React.useState<string | null>(null);

  // ── LLM Brief data ───────────────────────────────────────────────────────────
  const [llmData, setLlmData] = React.useState<LlmEvidenceBrief | null>(null);
  const [llmLoading, setLlmLoading] = React.useState(true);
  const [llmError, setLlmError] = React.useState<string | null>(null);
  const [regenerating, setRegenerating] = React.useState(false);
  const [genStatus, setGenStatus] = React.useState<string | null>(null);
  const pollRef = React.useRef<PollHandle<unknown> | null>(null);

  // ── Sélection par devis / niveau de preuve ───────────────────────────────────
  // Les deux distributions ci-dessous ne sont pas que des graphiques : chaque barre est
  // un filtre, comme les cases des clusters. Restreindre EXCLUT du corpus (même mécanique
  // `scope:`, même aperçu avant application, même annulation), donc toute extraction
  // ultérieure lit le sous-ensemble restreint.
  const [keptDesigns, setKeptDesigns] = React.useState<Set<string>>(new Set());
  const [keptLevels, setKeptLevels] = React.useState<Set<string>>(new Set());
  const toggle = (set: Set<string>, setter: (s: Set<string>) => void, value: string) => {
    const next = new Set(set);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    setter(next);
  };

  // ── PDF export ───────────────────────────────────────────────────────────────
  const [exporting, setExporting] = React.useState(false);
  const [reportError, setReportError] = React.useState<string | null>(null);

  // ── Load both ────────────────────────────────────────────────────────────────
  // Extrait en callback parce que restreindre le corpus par devis ou par niveau change
  // les deux distributions : l'écran doit se recharger sur le corpus qui vient d'être
  // réduit, pas rester sur celui d'avant.
  // Each load starts clean and only the latest one writes: an error stayed on screen over
  // the answer of the next load, and a slow answer for the previous scenario, or the
  // previous language, could land after the current one. Leaving the section ends both.
  const briefSeq = React.useRef(0);
  const llmSeq = React.useRef(0);
  React.useEffect(() => () => { briefSeq.current += 1; llmSeq.current += 1; }, []);

  const loadBrief = React.useCallback((refresh: boolean = false) => {
    const mine = ++briefSeq.current;
    setBriefLoading(true);
    setBriefError(null);
    // `refresh` recounts the portrait now: a PICO or a full text that arrived outside
    // the pipeline left the cached figures behind, and the tab could not recount them
    // (audit A5-25).
    fetchEvidenceBrief(scenarioId, { refresh })
      .then(d => { if (briefSeq.current === mine) setBriefData(d); })
      .catch(e => { if (briefSeq.current === mine) setBriefError(errorText(e)); })
      .finally(() => { if (briefSeq.current === mine) setBriefLoading(false); });
  }, [scenarioId]);

  React.useEffect(() => { loadBrief(false); }, [loadBrief]);

  const loadLlm = React.useCallback(() => {
    const mine = ++llmSeq.current;
    setLlmLoading(true);
    setLlmError(null);
    getLlmEvidenceBrief(scenarioId)
      .then(d => { if (llmSeq.current === mine) { setLlmData(d); setLlmLoading(false); } })
      .catch(e => { if (llmSeq.current === mine) { setLlmError(errorText(e)); setLlmLoading(false); } });
    // `lang` in deps: switching the UI language re-requests the brief in that
    // language (the backend regenerates it when the cached language differs).
    // eslint-disable-next-line react-hooks/exhaustive-deps -- lang: see the comment above
  }, [scenarioId, lang]);

  React.useEffect(() => {
    loadLlm();
    return () => { pollRef.current?.cancel(); };
  }, [loadLlm]);

  // Suivre la génération jusqu'à ce que le serveur ne la dise plus en cours. La première
  // erreur réseau affichait « Erreur de génération » pendant que le brief s'écrivait ;
  // seules plusieurs de suite arrêtent maintenant le suivi, en disant qu'il continue.
  const followBrief = React.useCallback((errorKey: string, reloadFigures: boolean) => {
    pollRef.current?.cancel();   // pas d'orphelin
    const h = pollJob({
      intervalMs: 5000,
      read: () => getBriefGenerationStatus(scenarioId),
      running: s => s.status === "running",
    });
    pollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "cancelled") return;
      setGenStatus(null);
      setRegenerating(false);
      if (out.kind === "lost") { setLlmError(t("jobs.lostContact")); return; }
      if (out.status.status === "error") { setLlmError(out.status.error ?? t(errorKey)); return; }
      // Les DEUX après une régénération : le PDF est construit sur `briefData` autant
      // que sur le récit, et ne recharger que le second le faisait sortir avec les
      // chiffres de la version précédente.
      loadLlm();
      if (reloadFigures) loadBrief();
    });
  }, [scenarioId, loadLlm, loadBrief, t]);

  // Polling si génération LLM en cours
  React.useEffect(() => {
    if (!llmData || llmData.status !== 'generating') return;
    setGenStatus(t("scenarioDetail.evidences.generatingInProgress"));
    followBrief("scenarioDetail.evidences.genError", false);
    return () => { pollRef.current?.cancel(); };
  }, [llmData, followBrief, t]);

  const handleRegenerate = async () => {
    setRegenerating(true);
    setGenStatus(t("scenarioDetail.evidences.regenLaunched"));
    try {
      await generateEvidenceBrief(scenarioId, true);
      followBrief("scenarioDetail.evidences.regenError", true);
    } catch (e) {
      setRegenerating(false);
      setGenStatus(null);
      setLlmError(errorText(e));
    }
  };

  // ── PDF export ───────────────────────────────────────────────────────────────
  // The document is built in `lib/briefPdf.ts`, every value escaped: the title, the
  // labels and the brief's prose are data (database, model), and the document opens on
  // this page's origin (audit A8-08).
  const handleExport = async () => {
    if (!briefData) return;
    setExporting(true);
    try {
      const html = buildBriefHtml({ detail, brief: briefData, llm: llmData, t, lang });
      const blob = new Blob([html], {type:'text/html;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const win = window.open(url, '_blank');
      if (win) setTimeout(() => { win.print(); }, 800);
      URL.revokeObjectURL(url);
    } finally {
      setExporting(false);
    }
  };

  // Les distributions (types d'étude / sources / niveaux de preuve) sont calculées
  // sur le SOUS-ENSEMBLE PERTINENT (≥ seuil), pas le corpus entier : on divise donc
  // par `relevant`, sinon les % étaient minuscules et le reste « Autres » gonflait
  // artificiellement (corpus entier − comptes pertinents).
  const relevant = briefData ? ((briefData.corpus_stats.relevant ?? briefData.corpus_stats.total) || 1) : 1;
  const meta = llmData?._meta;
  const hasLlmContent = !!(llmData?.executive_summary || (llmData?.key_findings?.length ?? 0) > 0);

  return (
    <div className="space-y-6">
      {/* ─── HEADER ─────────────────────────────────────────────────────────── */}
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div>
          <SectionHeader
            icon={<BookOpen size={14} className="text-brand-400" />}
            title={t("scenarioDetail.evidences.title")}
            subtitle={t("scenarioDetail.evidences.subtitle")}
          />
          {meta && (
            <p className="text-[10px] text-faint mt-1">
              {meta.articles_used} {t("scenarioDetail.evidences.metaArticlesAnalyzed")} {meta.threshold?.toFixed(2)} · {meta.human_validated} {t("scenarioDetail.evidences.metaHumanValidated")}
              {meta.year_range ? ` · ${meta.year_range}` : ''}
            </p>
          )}
          {!meta && briefData && (
            <p className="text-[10px] text-faint mt-1">
              {t("scenarioDetail.evidences.generatedOn")} {formatDate(briefData.generated_at, lang, LONG_DATE)}
              {" · "}
              <button type="button" onClick={() => loadBrief(true)} disabled={briefLoading}
                title={t("scenarioDetail.evidences.recountPortraitHint")}
                className="inline-flex items-center gap-1 text-brand-300 hover:text-brand-200 disabled:opacity-50">
                {briefLoading ? <Loader2 size={9} className="animate-spin" /> : <RefreshCw size={9} />}
                {t("scenarioDetail.evidences.recountPortrait")}
              </button>
            </p>
          )}
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {genStatus && (
            <span className="text-[10px] text-gold-400 flex items-center gap-1">
              <Loader2 size={10} className="animate-spin" />{genStatus}
            </span>
          )}
          <button onClick={handleRegenerate} disabled={regenerating || llmLoading}
            className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-medium px-3 py-1.5 text-xs transition disabled:opacity-50">
            {regenerating ? (<Loader2 size={11} className="animate-spin" />) : (<RefreshCw size={11} />)}
            {t("scenarioDetail.evidences.regenerateBrief")}
          </button>
          {briefData && (
            <button onClick={handleExport} disabled={exporting}
              className="flex items-center gap-2 rounded-2xl bg-brand-500 hover:brightness-90 text-onsolid font-semibold px-4 py-2 text-xs transition disabled:opacity-50">
              {exporting ? <Loader2 size={12} className="animate-spin"/> : <Download size={12}/>}
              {exporting ? t("scenarioDetail.evidences.generating") : t("scenarioDetail.evidences.exportPdf")}
            </button>
          )}
          {briefData && (
            /* Le rapport citable : markdown assemblé côté serveur (api/report.py), avec
               citations renumérotées, tableau des affirmations, matrice de lacunes et
               bibliographie construite depuis la base.
               Un BOUTON et non un lien : un `<a download>` enregistre ce qu'on lui
               donne, et quand aucun brief n'était généré le endpoint répondait 200 avec
               un corps JSON d'erreur. Le navigateur sauvegardait donc 166 octets
               d'erreur sous le nom du rapport. On lit la réponse, puis on enregistre. */
            <button type="button"
              onClick={async () => {
                setReportError(null);
                try { await downloadEvidenceReport(scenarioId, lang); }
                catch (e) { setReportError(errorText(e)); }
              }}
              className="flex items-center gap-2 rounded-2xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-semibold px-4 py-2 text-xs transition"
              title={t("scenarioDetail.evidences.exportReportHint")}>
              <FileText size={12}/>
              {t("scenarioDetail.evidences.exportReport")}
            </button>
          )}
        </div>
      </div>

      {/* Pourquoi le rapport n'est pas sorti. Le navigateur enregistrait l'erreur
          elle-même, sous le nom du rapport. */}
      {reportError && (
        <p className="text-[10px] text-rose-400">{reportError}</p>
      )}

      {/* ─── BANNIÈRE AVERTISSEMENT ──────────────────────────────────────────── */}
      {briefData && briefData.corpus_stats.included === 0 && (
        <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 px-4 py-3 flex items-start gap-3">
          <AlertTriangle size={14} className="text-gold-400 shrink-0 mt-0.5" />
          <div className="text-xs text-gold-200/80 leading-relaxed">
            <strong className="text-gold-300">{t("scenarioDetail.evidences.noHumanValidatedTitle")}</strong>{t("scenarioDetail.evidences.noHumanValidatedBody")}
          </div>
        </div>
      )}

      {/* ─── STATS CORPUS ────────────────────────────────────────────────────── */}
      {briefLoading && <LoadingSpinner text={t("scenarioDetail.evidences.loadingCorpusStats")} />}
      {briefError && <ErrorBox message={briefError} />}
      {briefData && (
        <>
          {/* KPIs - l'analyse (Evidence Brief, PICO, modèle) repose sur les
              articles PERTINENTS (au-dessus du seuil sémantique). On montre le
              corpus total pour le contexte, puis tout le reste sur les pertinents.
              Les compteurs de screening (inclus/exclus/en attente) vivent dans
              l'onglet Revue, pas ici. */}
          {(()=>{
            const cs = briefData.corpus_stats;
            const dups = cs.duplicates ?? 0;
            // `total` EXCLUT déjà les doublons côté backend (COUNT FILTER
            // is_duplicate IS NOT TRUE) → même valeur que la carte scénario.
            // (Soustraire `dups` de nouveau ici = double déduplication.)
            const uniqueTotal = cs.total;
            const relevant = cs.relevant ?? uniqueTotal;
            const rTotal = relevant || 1;
            const thr = cs.threshold ?? DEFAULT_SIMILARITY_THRESHOLD;
            const boxes = [
              {label:t("scenarioDetail.evidences.statCorpusArticles"), value:uniqueTotal,                            color:'text-white',       sub:dups>0?`${t("scenarioDetail.evidences.subDuplicatesPrefix")} ${dups} ${t("scenarioDetail.evidences.subDuplicatesSuffix")}`:t("scenarioDetail.evidences.subUnique")},
              {label:t("scenarioDetail.evidences.statRelevantUsed"), value:relevant,                           color:'text-brand-300',   sub:`${t("scenarioDetail.evidences.subThresholdPrefix")} ${thr} · ${Math.round(relevant/(uniqueTotal||1)*100)}% ${t("scenarioDetail.evidences.subOfCorpus")}`},
              {label:t("scenarioDetail.evidences.statPicoExtracted"),     value:cs.relevant_with_pico ?? cs.with_pico,  color:'text-gold-400',    sub:`${Math.round((cs.relevant_with_pico ?? cs.with_pico)/rTotal*100)}% ${t("scenarioDetail.evidences.subOfRelevant")}`},
              {label:t("scenarioDetail.evidences.statFulltext"),    value:cs.relevant_with_fulltext ?? cs.with_fulltext ?? 0, color:'text-blue-300', sub:`${Math.round((cs.relevant_with_fulltext ?? cs.with_fulltext ?? 0)/rTotal*100)}% ${t("scenarioDetail.evidences.subOfRelevant")}`},
            ];
            return (
              <div className="grid grid-cols-2 lg:grid-cols-4 gap-2.5">
                {boxes.map(s=>(
                  <div key={s.label} className="rounded-2xl border border-white/5 bg-white/2 p-3 text-center">
                    <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
                    {s.sub && <div className="text-[9px] text-faint font-mono">{s.sub}</div>}
                    <div className="text-[9px] text-faint mt-0.5 leading-tight">{s.label}</div>
                  </div>
                ))}
              </div>
            );
          })()}

          {/* Couverture temporelle */}
          {briefData.corpus_stats.year_min && briefData.corpus_stats.year_max && (
            <div className="flex flex-wrap gap-4 text-xs text-white/50">
              <span>{t("scenarioDetail.evidences.coverage")} <span className="text-white/70 font-semibold">{briefData.corpus_stats.year_min} – {briefData.corpus_stats.year_max}</span></span>
              {briefData.corpus_stats.avg_citations != null && (
                <span>{t("scenarioDetail.evidences.avgCitations")}{" "}
                  <span className="text-white/70 font-semibold">{briefData.corpus_stats.avg_citations.toFixed(1)}</span>
                  {/* Le dénominateur : « moyenne 24,0 · max 24 » pouvait décrire UN
                      article sur quatre cent soixante-sept sans le dire. */}
                  {briefData.corpus_stats.citations_known != null && (
                    <span className="text-faint">{" "}
                      {t("scenarioDetail.evidences.citationsOver").replace("{n}", String(briefData.corpus_stats.citations_known))}
                    </span>
                  )}
                </span>
              )}
              {briefData.corpus_stats.max_citations != null && <span>{t("scenarioDetail.evidences.max")} <span className="text-white/70 font-semibold">{briefData.corpus_stats.max_citations}</span></span>}
            </div>
          )}

          {/* Distributions */}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.evidences.studyTypes")}</p>
              <div className="space-y-1.5">
                {(() => {
                  // Toutes les catégories + « Autres » (reste) pour que la somme corresponde au corpus
                  const top = briefData.study_design_distribution;
                  const remainder = relevant - top.reduce((s,d)=>s+d.count,0);
                  return [
                    ...top.map(d=>(
                  <button key={d.design} type="button"
                    onClick={() => toggle(keptDesigns, setKeptDesigns, d.design)}
                    aria-pressed={keptDesigns.has(d.design)}
                    title={t("scenarioDetail.subset.byDesign.hint")}
                    className={`flex w-full items-center gap-2 text-[10px] rounded px-1 -mx-1 transition ${keptDesigns.has(d.design) ? "bg-brand-500/15" : "hover:bg-white/5"}`}>
                    <span className={`w-28 truncate text-left ${keptDesigns.has(d.design) ? "text-brand-200" : "text-white/60"}`}
                          title={d.design}>{(lang === "en" && d.design_en) || d.design}</span>
                    <div className="flex-1 h-1 bg-white/5 rounded-full overflow-hidden">
                      <div className={`h-full rounded-full ${keptDesigns.has(d.design) ? "bg-brand-300" : "bg-brand-500"}`} style={{width:`${Math.round(d.count/relevant*100)}%`}}/>
                    </div>
                    <span className="w-7 text-right text-muted font-mono">{d.count}</span>
                  </button>
                    )),
                    // Le reste n'est PAS un devis : un clic le passait au serveur comme
                    // filtre (le mot « Autres » traduit), qui ne pouvait que le refuser.
                    // Il se lit, il ne se sélectionne pas.
                    remainder > 0 && (
                  <div key="__other" className="flex w-full items-center gap-2 text-[10px] px-1 -mx-1"
                    title={t("scenarioDetail.evidences.otherNotSelectable")}>
                    <span className="w-28 truncate text-left text-muted italic">{t("scenarioDetail.evidences.other")}</span>
                    <div className="flex-1 h-1 bg-white/5 rounded-full overflow-hidden">
                      <div className="h-full rounded-full bg-white/20" style={{width:`${Math.round(remainder/relevant*100)}%`}}/>
                    </div>
                    <span className="w-7 text-right text-muted font-mono">{remainder}</span>
                  </div>
                    ),
                  ];
                })()}
              </div>
            </div>
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.evidences.sources")}</p>
              <div className="space-y-1.5">
                {(() => {
                  const top = (briefData.source_distribution ?? []);
                  const remainder = relevant - top.reduce((s,d)=>s+d.count,0);
                  const rows = remainder > 0 ? [...top, {source:t("scenarioDetail.evidences.other"), count:remainder}] : top;
                  return rows.map(d=>(
                  <div key={d.source} className="flex items-center gap-2 text-[10px]">
                    <span className="w-28 text-white/60 truncate capitalize" title={d.source}>{d.source}</span>
                    <div className="flex-1 h-1 bg-white/5 rounded-full overflow-hidden">
                      <div className="h-full bg-blue-500/60 rounded-full" style={{width:`${Math.round(d.count/relevant*100)}%`}}/>
                    </div>
                    <span className="w-7 text-right text-muted font-mono">{d.count}</span>
                  </div>
                  ));
                })()}
              </div>
            </div>
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.evidences.evidenceLevels")}</p>
              <div className="space-y-1.5">
                {/* Tous les niveaux : la distribution est complète côté serveur, et la
                    coupe à six aurait fait disparaître le septième sans le dire. */}
                {(briefData.evidence_level_distribution ?? []).map(d=>(
                  <button key={d.level} type="button"
                    onClick={() => toggle(keptLevels, setKeptLevels, d.level)}
                    aria-pressed={keptLevels.has(d.level)}
                    title={t("scenarioDetail.subset.byLevel.hint")}
                    className={`flex w-full items-center gap-2 text-[10px] rounded px-1 -mx-1 transition ${keptLevels.has(d.level) ? "bg-gold-500/15" : "hover:bg-white/5"}`}>
                    <span className={`w-28 truncate text-left ${keptLevels.has(d.level) ? "text-gold-200" : "text-white/60"}`}
                          title={d.level}>{(lang === "en" && d.level_en) || d.level}</span>
                    <div className="flex-1 h-1 bg-white/5 rounded-full overflow-hidden">
                      <div className={`h-full rounded-full ${keptLevels.has(d.level) ? "bg-gold-300" : "bg-gold-400/60"}`} style={{width:`${Math.round(d.count/relevant*100)}%`}}/>
                    </div>
                    <span className="w-7 text-right text-muted font-mono">{d.count}</span>
                  </button>
                ))}
              </div>
            </div>
          </div>
          {/* Restreindre le corpus aux devis / niveaux cochés : même mécanique que les
              clusters, donc même aperçu, même exclusion réelle et même annulation. */}
          <SubsetNarrowPanel
            scenarioId={scenarioId}
            selection={{
              designs: [...keptDesigns].sort(),
              levels: [...keptLevels].sort(),
              combine: "all",
            }}
            enabled={keptDesigns.size > 0 || keptLevels.size > 0}
            // `loadLlm()` aussi : restreindre le corpus rechargeait les CHIFFRES et
            // laissait le récit, qui porte l'ancien nombre d'articles dans son propre
            // bandeau et dans le PDF qu'on exporte juste à côté.
            onApplied={() => {
              setKeptDesigns(new Set()); setKeptLevels(new Set());
              loadBrief(); loadLlm();
            }}
          />
        </>
      )}

      {/* ─── SÉPARATEUR ─────────────────────────────────────────────────────── */}
      {/* La légende des deux distributions ci-dessus : quel devis vaut quel niveau, et
          pourquoi. Elle sert la MÊME table que les graphiques et la notation des
          affirmations, donc l'explication ne peut pas diverger du comportement. */}
      {briefData && <StudyDesignLegend />}

      {briefData && (hasLlmContent || llmLoading) && (
        <div className="border-t border-gold-500/20 pt-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400/60">{t("scenarioDetail.evidences.narrativeBriefLlm")}</p>
        </div>
      )}

      {/* ─── BRIEF LLM ──────────────────────────────────────────────────────── */}
      {llmLoading && <LoadingSpinner text={t("scenarioDetail.evidences.loadingBrief")} />}
      {llmError && <ErrorBox message={llmError} />}
      {llmData && llmData.status === 'empty' && (
        <div className="rounded-2xl border border-slate-500/20 bg-slate-500/5 px-4 py-3">
          <p className="text-xs text-slate-300/80">
            <strong className="text-slate-200">{t("scenarioDetail.evidences.noArticleForBriefTitle")}</strong> : {llmData.message ?? t("scenarioDetail.evidences.noArticleForBriefDefault")}
          </p>
        </div>
      )}
      {llmData && llmData.status === 'generating' && (
        <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 px-5 py-4 flex items-start gap-3">
          <Loader2 size={14} className="text-gold-400 animate-spin shrink-0 mt-0.5" />
          <div className="text-xs text-gold-200/80">
            <strong className="text-gold-300">{t("scenarioDetail.evidences.briefGeneratingTitle")}</strong> : {llmData.message ?? t("scenarioDetail.evidences.briefGeneratingDefault")}
          </div>
        </div>
      )}
      {/* Un GET ne dépense plus : il répond « pas encore généré » au lieu de lancer une
          génération LLM complète, non authentifiée, qui écrasait le brief en cache. Le
          bouton « régénérer » juste au-dessus est la voie, et il porte la clé. */}
      {llmData && llmData.status === 'not_generated' && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-5 py-4 flex items-start gap-3">
          <Sparkles size={14} className="text-brand-300 shrink-0 mt-0.5" />
          <div className="text-xs text-brand-100/80">
            <strong className="text-brand-300">{t("scenarioDetail.evidences.briefNotGeneratedTitle")}</strong>
            {" : "}
            {llmData.message ?? t("scenarioDetail.evidences.briefNotGeneratedDefault")}
          </div>
        </div>
      )}
      {llmData && !llmData.status && !hasLlmContent && (
        <div className="rounded-2xl border border-white/10 bg-white/3 px-4 py-6 text-center text-xs text-muted">
          {t("scenarioDetail.evidences.noBriefAvailable")}
        </div>
      )}
      {llmData && hasLlmContent && (
        <div className="space-y-5">
          {/* Un rapport DATÉ, et jamais absent. Il n'était pas servi du tout dès que le
              corpus avait bougé d'un article ou que la langue de lecture différait de
              celle de l'écriture, et comme un GET ne dépense pas, rien ne le réécrivait :
              le panneau restait vide. Il arrive maintenant avec ce sur quoi il a été
              écrit, ce que le corpus porte aujourd'hui, et le bouton pour le refaire. */}
          {llmData.stale && (
            <div className="rounded-2xl border border-gold-400/25 bg-gold-400/[0.05] px-4 py-2.5">
              <p className="text-[11px] leading-5 text-gold-200/90">
                {t("scenarioDetail.evidences.briefStale")
                  .replace("{when}", llmData._generated_at
                    ? formatDate(llmData._generated_at, lang)
                    : "?")
                  .replace("{written}", llmData._corpus_n != null ? String(llmData._corpus_n) : "?")
                  .replace("{now}", llmData._corpus_now != null ? String(llmData._corpus_now) : "?")}
                {llmData._lang_mismatch && " " + t("scenarioDetail.evidences.briefOtherLanguage")}
              </p>
              <p className="mt-0.5 text-[10px] text-muted">{t("scenarioDetail.evidences.briefStaleHow")}</p>
            </div>
          )}
          {/* Niveau de preuve + Grade */}
          {(llmData.evidence_level || llmData.grade_recommendation) && (
            <div className="flex flex-wrap gap-2">
              {llmData.evidence_level && (
                <span className={`rounded-xl px-3 py-1 text-xs font-semibold border ${
                  /fort|strong|high|élev/.test(llmData.evidence_level.toLowerCase()) ? 'bg-brand-500/15 border-brand-500/30 text-brand-300' :
                  llmData.evidence_level.toLowerCase().includes('mod') ? 'bg-gold-500/15 border-gold-500/30 text-gold-300' :
                  'bg-white/5 border-white/10 text-white/50'
                }`}>{t("scenarioDetail.evidences.levelPrefix")} {llmData.evidence_level}</span>
              )}
              {llmData.grade_recommendation && (
                <span className="rounded-xl px-3 py-1 text-xs font-semibold border bg-brand-500/10 border-brand-500/20 text-brand-200">
                  {t("scenarioDetail.evidences.gradePrefix")} {llmData.grade_recommendation}
                </span>
              )}
            </div>
          )}
          {/* Résumé exécutif */}
          {llmData.executive_summary && (
            <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 p-4">
              <p className="text-[10px] font-bold uppercase tracking-wider text-brand-400 mb-2">{t("scenarioDetail.evidences.executiveSummary")}</p>
              <p className="text-sm text-white/80 leading-relaxed">{llmData.executive_summary}</p>
            </div>
          )}
          {/* Contexte clinique */}
          {llmData.clinical_context && (
            <div className="space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.clinicalContext")}</p>
              <p className="text-xs text-white/65 leading-relaxed">{llmData.clinical_context}</p>
            </div>
          )}
          {/* Résultats clés */}
          {llmData.key_findings && llmData.key_findings.length > 0 && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.keyFindings")}</p>
              <ul className="space-y-1.5">
                {llmData.key_findings.map((f, i) => (
                  <li key={i} className="flex items-start gap-2 text-xs text-white/70">
                    <span className="shrink-0 mt-0.5 h-4 w-4 rounded-full bg-brand-500/20 border border-brand-500/30 flex items-center justify-center text-[9px] font-bold text-brand-300">{i+1}</span>
                    {f}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {/* Synthèse des évidences */}
          {llmData.evidence_synthesis && (
            <div className="space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.evidenceSynthesis")}</p>
              <p className="text-xs text-white/65 leading-relaxed whitespace-pre-line">{llmData.evidence_synthesis}</p>
            </div>
          )}
          {/* Affirmations notées : la force est CALCULÉE (devis des articles cités, plafonnée
              par le corpus), jamais écrite par le modèle. `basis` est affiché parce qu'une
              note sans ses entrées ne se discute pas. */}
          {llmData.claims && llmData.claims.length > 0 && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">
                {t("scenarioDetail.evidences.claims.title")}
              </p>
              <p className="text-[10px] text-muted leading-relaxed">
                {t("scenarioDetail.evidences.claims.computed")}
              </p>
              <div className="space-y-2">
                {llmData.claims.map((c, i) => (
                  <div key={i} className="rounded-xl border border-white/8 bg-white/3 p-3 space-y-1.5">
                    <div className="flex items-start gap-2">
                      {/* Claim strength, computed by the backend from the cited studies' designs
                          (a GRADE level, `api/evidence.py`), shown in the interface's language. */}
                      <span className={`shrink-0 rounded-md px-2 py-0.5 text-[9px] font-bold uppercase tracking-wider ${levelBadge(c.strength)}`}>
                        {levelText(c.strength, t)}
                      </span>
                      <p className="text-xs text-white/80 leading-relaxed">{c.claim}</p>
                    </div>
                    {c.reasoning && (
                      <p className="text-[11px] text-white/55 leading-relaxed pl-1">{c.reasoning}</p>
                    )}
                    <p className="text-[10px] text-faint pl-1">
                      {t("scenarioDetail.evidences.claims.basis")
                        .replace("{n}", String(c.basis.n_articles))
                        .replace("{designs}", Object.entries(c.basis.designs)
                          .map(([d, n]) => `${d} (${n})`).join(", ") || "-")}
                      {c.basis.downgraded_single_study && ` · ${t("scenarioDetail.evidences.claims.singleStudy")}`}
                      {c.basis.capped_by_corpus && ` · ${t("scenarioDetail.evidences.claims.capped").replace("{level}", levelText(c.basis.from_designs, t))}`}
                    </p>
                    {c.articles.length > 0 && (
                      <ul className="pl-1 space-y-0.5">
                        {c.articles.map((a) => (
                          <li key={a.id} className="text-[10px] text-muted leading-snug">
                            [{a.id}] {a.title}{a.year ? ` (${a.year})` : ""}
                            {a.study_design ? ` · ${a.study_design}` : ""}
                          </li>
                        ))}
                      </ul>
                    )}
                    {c.unverified_ids && c.unverified_ids.length > 0 && (
                      <p className="text-[10px] text-rose-300/70 pl-1">
                        {t("scenarioDetail.evidences.claims.unverified")
                          .replace("{ids}", c.unverified_ids.map((x) => String(x)).join(", "))}
                      </p>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}
          {/* PICO Summary */}
          {(llmData.population_summary || llmData.intervention_summary || llmData.outcome_summary) && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {llmData.population_summary && (
                <div className="rounded-xl border border-white/8 bg-white/3 p-3">
                  <p className="text-[9px] font-bold uppercase tracking-wider text-faint mb-1">{t("scenarioDetail.evidences.population")}</p>
                  <p className="text-xs text-white/60 leading-relaxed">{llmData.population_summary}</p>
                </div>
              )}
              {llmData.intervention_summary && (
                <div className="rounded-xl border border-white/8 bg-white/3 p-3">
                  <p className="text-[9px] font-bold uppercase tracking-wider text-faint mb-1">{t("scenarioDetail.evidences.intervention")}</p>
                  <p className="text-xs text-white/60 leading-relaxed">{llmData.intervention_summary}</p>
                </div>
              )}
              {llmData.outcome_summary && (
                <div className="rounded-xl border border-white/8 bg-white/3 p-3">
                  <p className="text-[9px] font-bold uppercase tracking-wider text-faint mb-1">{t("scenarioDetail.evidences.outcome")}</p>
                  <p className="text-xs text-white/60 leading-relaxed">{llmData.outcome_summary}</p>
                </div>
              )}
            </div>
          )}
          {/* Actions recommandées */}
          {llmData.recommended_actions && llmData.recommended_actions.length > 0 && (
            <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 p-4 space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">{t("scenarioDetail.evidences.recommendedActions")}</p>
              <ul className="space-y-1.5">
                {llmData.recommended_actions.map((a, i) => (
                  <li key={i} className="flex items-start gap-2 text-xs text-gold-200/80">
                    <Zap size={10} className="shrink-0 mt-0.5 text-gold-400" />
                    {a}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {/* Implications cliniques */}
          {llmData.clinical_implications && (
            <div className="space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.clinicalImplications")}</p>
              <p className="text-xs text-white/65 leading-relaxed">{llmData.clinical_implications}</p>
            </div>
          )}
          {/* Recommandations d'implémentation */}
          {llmData.implementation_recommendations && llmData.implementation_recommendations.length > 0 && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.implementationRecommendations")}</p>
              <ul className="space-y-1">
                {llmData.implementation_recommendations.map((r, i) => (
                  <li key={i} className="flex items-start gap-2 text-xs text-white/60">
                    <CheckCircle2 size={10} className="shrink-0 mt-0.5 text-brand-400" />
                    {r}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {/* Limites + Lacunes */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            {llmData.limitations && llmData.limitations.length > 0 && (
              <div className="space-y-1.5">
                <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.limitations")}</p>
                <ul className="space-y-1">
                  {llmData.limitations.map((l, i) => (
                    <li key={i} className="flex items-start gap-1.5 text-xs text-white/50">
                      <AlertCircle size={9} className="shrink-0 mt-0.5 text-rose-400" />
                      {l}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {llmData.research_gaps && llmData.research_gaps.length > 0 && (
              <div className="space-y-1.5">
                <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.researchGaps")}</p>
                <ul className="space-y-1">
                  {llmData.research_gaps.map((g, i) => (
                    <li key={i} className="flex items-start gap-1.5 text-xs text-white/50">
                      <Search size={9} className="shrink-0 mt-0.5 text-gold-400" />
                      {g}
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {/* La même question, comptée : lacunes calculées sur TOUT le sous-ensemble
                pertinent, en SQL, sans LLM. À lire contre la liste en prose au-dessus. */}
            <EvidenceGapsPanel scenarioId={scenarioId} />
          </div>
          {/* Recherches futures */}
          {llmData.future_research && (
            <div className="space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.evidences.futureResearch")}</p>
              <p className="text-xs text-white/55 leading-relaxed">{llmData.future_research}</p>
            </div>
          )}

          {/* Références. Le modèle cite par identifiant d'article, le seul repère
              dont il dispose ; laissé tel quel, le lecteur voyait « [8472] », une clé
              de base de données qui n'ouvre rien. Résolues côté serveur, les mêmes
              que celles du rapport citable, et cliquables. */}
          {(llmData.references?.length ?? 0) > 0 && (
            <div className="space-y-1.5 pt-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-faint">
                {t("scenarioDetail.evidences.references")} ({llmData.references!.length})
              </p>
              <ol className="space-y-1">
                {llmData.references!.map(r => (
                  <li key={r.n} className="flex gap-2 text-[11px] leading-snug">
                    <span className="shrink-0 w-5 text-right text-faint font-mono">{r.n}.</span>
                    <span className="text-white/55">
                      {r.authors ? `${r.authors.replace(/\.$/, "")}. ` : ""}
                      {r.url ? (
                        <a href={r.url} target="_blank" rel="noopener noreferrer"
                           className="text-brand-300 hover:text-brand-200 underline underline-offset-2">
                          {r.title || t("scenarioDetail.evidences.untitled")}
                        </a>
                      ) : (r.title || t("scenarioDetail.evidences.untitled"))}
                      {r.journal ? `. ${r.journal}` : ""}{r.year ? `. ${r.year}` : ""}.
                    </span>
                  </li>
                ))}
              </ol>
              {(llmData.unresolved_citations?.length ?? 0) > 0 && (
                <p className="text-[10px] text-gold-400/70">
                  {t("scenarioDetail.evidences.unresolvedCitations")
                    .replace("{n}", String(llmData.unresolved_citations!.length))}
                </p>
              )}
            </div>
          )}

        </div>
      )}
    </div>
  );
}

/** EvidenceTab : Evidences fusionnées + Tableau PICO (sous-tabs) */
/** Les paramètres épidémiologiques mis en commun sur le corpus pertinent.
 *
 *  Posé DANS l'onglet des preuves, et non dans la moitié prédictive, parce qu'un R0
 *  pondéré par la qualité, avec son intervalle et la provenance de chaque étude, est
 *  le produit d'une méta-analyse de paramètres : c'est une revue. Le rangement
 *  précédent le laissait derrière l'onglet Variables & Modèle, donc invisible aux
 *  scénarios qui en font leur objet même. */
function EpidemicParametersPanel({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [cands, setCands] = React.useState<EpidemicParameterCandidates | null>(null);
  const [pooled, setPooled] = React.useState<Record<string, PooledEpidemicParameter> | null>(null);
  const [running, setRunning] = React.useState(false);
  const [note, setNote] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    fetchEpidemicParameterCandidates(scenarioId, 0)
      .then(c => { if (alive) setCands(c); })
      .catch(() => {});
    // Ce qui est déjà en commun, s'il y en a : on ne relance rien pour l'afficher.
    getScenarioVariables(scenarioId)
      .then((v: any) => {
        if (!alive) return;
        const block = v?.epidemic_parameters_pooled ?? v?.model_spec?.epidemic_parameters;
        if (block?.params) setPooled(block.params);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [scenarioId]);

  const run = async () => {
    setRunning(true); setNote(null);
    try {
      const out = await extractEpidemicParameters(scenarioId);
      if (out.parameters && Object.keys(out.parameters).length) setPooled(out.parameters);
      else setNote(out.message ?? t("scenarioDetail.epiParams.none"));
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setRunning(false);
    }
  };

  // Rien dans le corpus ne rapporte de paramètre : on ne propose pas une extraction
  // qui ne trouverait rien, et on ne laisse pas un panneau vide sans explication.
  if (cands && cands.n_candidates === 0 && !pooled) return null;

  const rows = Object.entries(pooled ?? {});
  return (
    <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <p className="text-sm font-semibold text-white">{t("scenarioDetail.epiParams.title")}</p>
          <p className="text-[11px] text-muted mt-0.5 leading-relaxed">
            {t("scenarioDetail.epiParams.subtitle")}
          </p>
        </div>
        {hasApiKey() ? (
          <button
            onClick={run}
            disabled={running}
            className="shrink-0 rounded-xl border border-brand-500/25 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
          >
            {running ? t("common.loadingEllipsis") : t("scenarioDetail.epiParams.recompute")}
          </button>
        ) : (
          <span className="shrink-0 max-w-[220px] text-right text-[10px] leading-4 text-faint">
            {t("scenarioDetail.epiParams.needsKey")}
          </span>
        )}
      </div>

      {cands && (
        <p className="text-[11px] text-muted">
          {t("scenarioDetail.epiParams.candidates").replace("{n}", String(cands.n_candidates))}
          {Object.keys(cands.by_parameter).length > 0
            ? " · " + Object.entries(cands.by_parameter)
                .sort((a, b) => b[1] - a[1])
                .map(([k, n]) => `${k} (${n})`).join(", ")
            : ""}
        </p>
      )}

      {rows.length > 0 ? (
        <div className="space-y-1.5">
          {rows.map(([k, p]) => (
            <div key={k} className="grid grid-cols-12 items-baseline gap-2 text-[11px] border-b border-white/5 pb-1.5">
              <code className="col-span-4 sm:col-span-3 font-mono text-white/75">{k}</code>
              <span className="col-span-3 sm:col-span-2 font-mono text-white/90">
                {formatEpiNumber(p.value, p.unit)}{p.unit && p.unit !== "proportion" ? ` ${unitLabel(t, p.unit)}` : ""}
              </span>
              <span className="col-span-5 sm:col-span-4 font-mono text-muted">
                {formatEpiInterval(p.ci_low, p.ci_high, p.unit)}
              </span>
              <span className="hidden sm:block col-span-3 text-right text-muted">
                {p.n_studies != null
                  ? t("scenarioDetail.epiParams.studies").replace("{n}", String(p.n_studies))
                  : ""}
              </span>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-[11px] text-faint">{t("scenarioDetail.epiParams.notYet")}</p>
      )}

      {note && <p className="text-[11px] text-gold-300/80">{note}</p>}
    </div>
  );
}

function EvidenceTab({ scenarioId, detail }: { scenarioId: string; detail: ScenarioDetail }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"evidences" | "pico" | "extraction" | "register">("evidences");
  const SUB = [
    { key: "evidences" as const, label: t("scenarioDetail.evidenceTab.subEvidences"), icon: <BookOpen size={12} /> },
    { key: "pico" as const,      label: t("scenarioDetail.evidenceTab.subPicoTable"), icon: <Table2 size={12} /> },
    { key: "extraction" as const, label: t("scenarioDetail.evidenceTab.subExtraction"), icon: <ClipboardList size={12} /> },
    // Le registre vient APRÈS l'extraction : il liste ce que la revue demande à chaque
    // article, et l'extraction est ce qui en remplit la moitié.
    { key: "register" as const, label: t("scenarioDetail.evidenceTab.subRegister"), icon: <ListTree size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.evidence")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "evidences" && (
        <>
          <EpidemicParametersPanel scenarioId={scenarioId} />
          <EvidencesSection scenarioId={scenarioId} detail={detail} />
        </>
      )}
      {sub === "pico" && <PicoSection scenarioId={scenarioId} />}
      {sub === "extraction" && <ExtractionSection key={scenarioId} scenarioId={scenarioId} />}
      {sub === "register" && <VariablesOfInterestPanel key={scenarioId} scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

/** VizTab : Clustering + Knowledge Graph (sous-tabs) */
function VizTab({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"clustering" | "kg">("clustering");
  const SUB = [
    { key: "clustering" as const, label: t("scenarioDetail.vizTab.subClustering"), icon: <Layers size={12} /> },
    { key: "kg" as const,         label: t("scenarioDetail.vizTab.subKnowledgeGraph"),     icon: <Network size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.viz")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "clustering" && <ClusteringSection scenarioId={scenarioId} />}
      {sub === "kg" && <KnowledgeGraphSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

/** VariablesModelTab : Variables & Données + Modèle prédictif (sous-tabs) */
function VariablesModelTab({ scenarioId, detail, initialSub }: { scenarioId: string; detail: ScenarioDetail; initialSub?: "variables" | "monitor" }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"variables" | "monitor" | "seir">(initialSub ?? "variables");
  // L'ordre suit celui du travail : on établit d'abord les données et les variables, on
  // en tire ensuite une projection SEIR, et le modèle prédictif vient en dernier parce
  // qu'il se nourrit des deux. SEIR ouvrait la section, ce qui plaçait une projection
  // avant les variables dont elle dépend.
  // Il reste TOUJOURS affiché : quand la projection n'est pas applicable (maladie non
  // transmissible, aucune variable dérivable par SEIR), SeirModelView le dit plutôt que
  // l'onglet ne disparaisse.
  const SUB = [
    { key: "variables" as const, label: t("scenarioDetail.variablesModelTab.subData"), icon: <Database size={12} /> },
    { key: "seir" as const, label: t("scenarioDetail.variablesModelTab.subSeir"), icon: <TrendingUp size={12} /> },
    { key: "monitor" as const, label: t("scenarioDetail.variablesModelTab.subModel"), icon: <Brain size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.variables")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "variables" && <VariablesSection detail={detail} scenarioId={scenarioId} onGoToModel={() => setSub("monitor")} />}
      {sub === "monitor" && <ModelMonitorSection scenarioId={scenarioId} />}
      {sub === "seir" && <SeirModelView scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

// ─── Tableau de bord du modèle (vue clinicien) ────────────────────────────────
// Statut clair (pastille + libellé + couleur - jamais la couleur seule, accessibilité).
/** The model's alert status, one table for every card that shows it. The model tab had
 *  its own table, which read an unknown status as green, while the dashboard read it as
 *  unavailable (audit A8-20). `modelStatus` is the only way in: what is not a known
 *  status is "unavailable", never green. */
const MODEL_STATUS = {
  green:  { dot: "bg-emerald-400", text: "text-emerald-300", bg: "bg-emerald-500/10", border: "border-emerald-500/30", ring: "ring-emerald-400/40" },
  orange: { dot: "bg-amber-400",   text: "text-amber-300",   bg: "bg-amber-500/10",   border: "border-amber-500/30",   ring: "ring-amber-400/40" },
  red:    { dot: "bg-rose-400",    text: "text-rose-300",     bg: "bg-rose-500/10",    border: "border-rose-500/30",    ring: "ring-rose-400/40" },
  unavailable: { dot: "bg-white/30", text: "text-white/60", bg: "bg-white/5", border: "border-white/10", ring: "ring-white/20" },
} as const;
type ModelStatus = keyof typeof MODEL_STATUS;
function modelStatus(color: unknown): ModelStatus {
  return typeof color === "string" && Object.prototype.hasOwnProperty.call(MODEL_STATUS, color)
    ? (color as ModelStatus) : "unavailable";
}

function ModelDashboard({ scenarioId, run, monitor, spec }: { scenarioId: string; run: ModelRun; monitor: ModelMonitor | null; spec: ModelSpecResponse | null }) {
  const { t, lang } = useI18n();
  const locale = localeOf(lang);
  const fmtDate = (d?: string | null) => formatDate(d, lang, DATE_TIME, "-");
  const [exporting, setExporting] = useState(false);
  const [exportingXlsx, setExportingXlsx] = useState(false);
  // Un export qui échoue doit le DIRE. Le catch vide avalait un message déjà traduit
  // (401 « accès non autorisé » quand la clé API n'est pas mémorisée, 501 si openpyxl
  // manque côté serveur…) : l'utilisateur cliquait, rien ne se passait, rien ne
  // l'expliquait. L'export ne doit pas casser la page - mais il doit se plaindre.
  const [exportError, setExportError] = useState("");
  // The dataset cut at the export's cap (50,000 rows): the file says so, and so does the screen.
  const [exportCut, setExportCut] = useState<DatasetRows | null>(null);
  const _download = (blob: Blob, name: string) => {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = name;
    // L'ancre doit être DANS le document et l'URL révoquée au tick suivant, sinon
    // certains navigateurs annulent le téléchargement avant de l'avoir démarré.
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(url); }, 0);
  };
  const _exportErr = (e: unknown) => setExportError(errorText(e));
  const doExport = async () => {
    setExporting(true);
    setExportError("");
    setExportCut(null);
    try {
      const { bundle, rows } = await exportModelBundle(scenarioId, true, lang);
      _download(new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" }), `model_${scenarioId}.json`);
      setExportCut(datasetCut(rows));
    } catch (e) { _exportErr(e); }
    finally { setExporting(false); }
  };
  const doExportXlsx = async () => {
    setExportingXlsx(true);
    setExportError("");
    setExportCut(null);
    try {
      const { blob, rows } = await exportModelXlsx(scenarioId, lang);
      _download(blob, `model_${scenarioId}.xlsx`);
      setExportCut(datasetCut(rows));
    } catch (e) { _exportErr(e); }
    finally { setExportingXlsx(false); }
  };

  const sc: ModelStatus = modelStatus(monitor?.status_color);
  const cfg = MODEL_STATUS[sc];
  const outcomeName = spec?.outcome?.name || monitor?.outcome || t("scenarioDetail.model.dashboard.outcome");
  const unit = monitor?.unit || spec?.outcome?.unit || "";
  const hasPrediction = monitor?.status === "ready" && typeof monitor?.value === "number";
  const valueLabel = hasPrediction
    ? (monitor!.kind === "probability" ? `${(monitor!.value! * 100).toFixed(0)}%` : monitor!.value!.toLocaleString(locale))
    : "-";
  const metricKey = run.metric ?? monitor?.model?.metric;
  const metricVal = (metricKey && run.metrics && typeof run.metrics[metricKey] === "number") ? run.metrics[metricKey] : null;

  // Facteurs clés (importances par VARIABLE, noms lisibles) - repli sur les brutes.
  const nameByMachine: Record<string, string> = {};
  (spec?.features ?? []).forEach(f => { if (f.machine_name) nameByMachine[f.machine_name] = f.name || f.machine_name; });
  const byVar = (run.summary?.importances_by_variable ?? null) as Record<string, number> | null;
  const drivers = (byVar && Object.keys(byVar).length > 0
    ? Object.entries(byVar).map(([mn, v]) => ({ label: nameByMachine[mn] ?? mn, value: Number(v) }))
    : (run.feature_importances ?? []).map(fi => {
        const base = fi.feature.includes("__") ? fi.feature.split("__").slice(1).join("__") : fi.feature;
        return { label: nameByMachine[base] ?? base, value: fi.importance };
      })
  ).sort((a, b) => b.value - a.value).slice(0, 5);
  const maxDriver = drivers.length ? Math.max(...drivers.map(d => Math.abs(d.value))) || 1 : 1;

  const bands = (["green", "orange", "red"] as const)
    .map(lvl => ({ lvl, ...(spec?.alert_thresholds?.[lvl] ?? {}) }))
    .filter(b => b.range || b.label);

  return (
    <div className={`rounded-3xl border ${cfg.border} ${cfg.bg} p-5 space-y-4`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <SectionHeader icon={<Activity size={14} className="text-brand-400" />}
          title={t("scenarioDetail.model.dashboard.title")} subtitle={outcomeName} />
        <div className="flex items-center gap-2 shrink-0">
          <button type="button" onClick={doExportXlsx} disabled={exportingXlsx}
            title={t("scenarioDetail.model.dashboard.exportExcelTip")}
            className="flex items-center gap-1.5 rounded-full border border-emerald-500/25 text-emerald-300/80 px-2.5 py-1 text-[10px] font-semibold hover:bg-emerald-500/10 hover:text-emerald-200 transition disabled:opacity-50">
            {exportingXlsx ? <Loader2 size={11} className="animate-spin" /> : <Table2 size={11} />}{t("scenarioDetail.model.dashboard.exportExcel")}
          </button>
          <button type="button" onClick={doExport} disabled={exporting}
            title={t("scenarioDetail.model.dashboard.exportTip")}
            className="flex items-center gap-1.5 rounded-full border border-white/15 text-white/60 px-2.5 py-1 text-[10px] font-semibold hover:bg-white/5 hover:text-white transition disabled:opacity-50">
            {exporting ? <Loader2 size={11} className="animate-spin" /> : <Download size={11} />}{t("scenarioDetail.model.dashboard.export")}
          </button>
          <span className={`rounded-full px-3 py-1 text-xs font-bold border ${cfg.bg} ${cfg.text} ${cfg.border} flex items-center gap-1.5`}>
            <span className={`h-2 w-2 rounded-full ${cfg.dot}`} />
            {monitor?.status_label ?? t("scenarioDetail.model.dashboard.noSignal")}
          </span>
        </div>
      </div>
      {exportError && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/5 px-3 py-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-rose-300" />
          <p className="text-[11px] text-rose-100/85 leading-relaxed">
            {t("scenarioDetail.model.dashboard.exportFailed")} {exportError}
          </p>
        </div>
      )}
      {exportCut && (
        <p role="status" className="rounded-xl border border-amber-400/25 bg-amber-400/5 px-3 py-2 text-[11px] text-amber-100/85 leading-relaxed">
          {t("scenarioDetail.model.dashboard.exportCut")
            .replace("{rows}", exportCut.rows.toLocaleString(locale))
            .replace("{total}", exportCut.total.toLocaleString(locale))}
        </p>
      )}

      {/* Prédiction actuelle (héros) */}
      <div className="rounded-2xl border border-white/5 bg-white/2 px-4 py-3">
        <p className="text-[10px] uppercase tracking-wider text-muted">
          {monitor?.kind === "probability"
            ? `${t("scenarioDetail.model.dashboard.currentRisk")}${monitor?.positive_class ? ` (${monitor.positive_class})` : ""}`
            : t("scenarioDetail.model.dashboard.currentPrediction")}
        </p>
        <div className="flex items-baseline gap-2 mt-1">
          <span className={`text-5xl font-black font-mono ${cfg.text}`}>{valueLabel}</span>
          {hasPrediction && unit && <span className="text-sm font-normal text-white/50">{unit}</span>}
        </div>
        {!hasPrediction && (
          <p className="text-[11px] text-muted mt-1.5">{t("scenarioDetail.model.dashboard.awaitingData")}</p>
        )}
        {typeof monitor?.n_scored === "number" && monitor.n_scored > 0 && (
          <p className="text-[10px] text-faint mt-1 font-mono">
            {monitor.n_scored.toLocaleString(locale)} {t("scenarioDetail.model.dashboard.scored")}
            {typeof monitor.window === "number" ? ` · ${t("scenarioDetail.model.dashboard.window")} ${monitor.window}` : ""}
          </p>
        )}
      </div>

      {/* Bandes d'alerte (Normal / Tension / Alerte) - la bande courante est mise en avant */}
      {bands.length > 0 && (
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
          {bands.map(b => {
            const bc = MODEL_STATUS[b.lvl];
            const active = b.lvl === sc && hasPrediction;
            return (
              <div key={b.lvl} title={b.rationale || undefined}
                className={`rounded-xl border ${bc.border} ${bc.bg} px-3 py-2 ${active ? `ring-2 ${bc.ring}` : ""}`}>
                <div className={`flex items-center gap-1.5 text-[11px] font-semibold ${bc.text}`}>
                  <span className={`h-1.5 w-1.5 rounded-full ${bc.dot}`} />{b.label || b.lvl}
                  {active && <span className="ml-auto text-[9px] uppercase tracking-wide">{t("scenarioDetail.model.dashboard.here")}</span>}
                </div>
                {b.range && <p className="text-[11px] text-white/55 font-mono mt-0.5">{b.range}</p>}
              </div>
            );
          })}
        </div>
      )}

      {/* Méta : algorithme · métrique · dernier entraînement · dernier calcul */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[11px]">
        <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
          <div className="text-muted">{t("scenarioDetail.model.algorithm")}</div>
          <div className="font-semibold text-white mt-0.5 font-mono truncate">{run.family ?? "-"}</div>
        </div>
        <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
          <div className="text-muted uppercase">{metricKey ?? t("scenarioDetail.model.dashboard.metric")}</div>
          <div className="font-semibold text-brand-300 mt-0.5 font-mono">{metricVal != null ? metricVal.toFixed(3) : "-"}</div>
        </div>
        <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
          <div className="text-muted">{t("scenarioDetail.model.dashboard.trainedOn")}</div>
          <div className="font-medium text-white/80 mt-0.5">{fmtDate(run.created_at)}</div>
        </div>
        <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
          <div className="text-muted">{t("scenarioDetail.model.dashboard.computedOn")}</div>
          <div className="font-medium text-white/80 mt-0.5">{fmtDate(monitor?.generated_at)}</div>
        </div>
      </div>

      {/* Facteurs clés (importances) */}
      {drivers.length > 0 && (
        <div className="rounded-2xl border border-white/5 bg-white/2 px-4 py-3">
          <p className="text-[10px] uppercase tracking-wider text-muted flex items-center gap-1 mb-2">
            <TrendingUp size={11} /> {t("scenarioDetail.model.dashboard.keyDrivers")}
          </p>
          <div className="space-y-1.5">
            {drivers.map((d, i) => (
              <div key={i} className="flex items-center gap-2 text-[11px]">
                <span className="w-40 truncate text-white/70" title={d.label}>{d.label}</span>
                <span className="flex-1 h-1.5 rounded-full bg-white/5 overflow-hidden">
                  <span className="block h-full rounded-full bg-brand-400/70" style={{ width: `${Math.max(4, (Math.abs(d.value) / maxDriver) * 100)}%` }} />
                </span>
                <span className="w-12 text-right font-mono text-muted">{d.value.toFixed(3)}</span>
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}


// ─── Section: Suivi & Évolution du modèle entraîné (Phases 3-5) ────────────────

function ModelMonitorSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const [run, setRun] = useState<ModelRun | null>(null);
  const [monitor, setMonitor] = useState<ModelMonitor | null>(null);
  const [proposal, setProposal] = useState<SpecProposal | null>(null);
  const [spec, setSpec] = useState<ModelSpecResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // The training job's last word: "interrupted" after an API restart cut it.
  const [trainState, setTrainState] = useState<{ status: string } | null>(null);
  // Read once: a read again (a change of language, the end of a training) keeps the cards on
  // screen instead of replacing them by the spinner (audit A8-11).
  const [loaded, setLoaded] = useState(false);
  const resources = useResourceCache();

  // `fromCache`: the opening read takes the spec the page already holds (lib/scenarioResource.ts);
  // a read after a training, a comparison or a proposal asks the server.
  const load = useCallback((fromCache: boolean = false) => {
    setLoading(true);
    const readSpec = () => getScenarioModelSpec(scenarioId);
    Promise.all([
      // Le modèle entraîné et son statut live se lisent avec la clé, comme les données
      // chargées dont ils sont tirés : sans clé, pas d'appel, et la carte dit pourquoi.
      hasApiKey() ? getModelRun(scenarioId).catch(() => null) : Promise.resolve(null),
      hasApiKey() ? getModelMonitor(scenarioId).catch(() => null) : Promise.resolve(null),
      getSpecProposal(scenarioId).catch(() => null),
      (fromCache ? resources.read(specKey(scenarioId), readSpec)
        : resources.revalidate(specKey(scenarioId), readSpec)).catch(() => null),
      getModelTrainStatus(scenarioId).catch(() => null),
    ]).then(([r, m, p, s, ts]) => {
      setRun(r); setMonitor(m); setProposal(p); setSpec(s); setTrainState(ts);
    }).catch((e) => setError(errorText(e))).finally(() => { setLoading(false); setLoaded(true); });
    // eslint-disable-next-line react-hooks/exhaustive-deps -- lang: a change of language reads the monitor again, in that language
  }, [scenarioId, lang, resources]);   // les libellés du moniteur sont rendus dans la langue de l'interface

  useEffect(() => { load(true); }, [load]);

  // Rafraîchissement live : le statut se met à jour seul (sans spinner). Every 30 s while
  // the tab is open (`pollJob`), and not while the browser tab is hidden.
  useEffect(() => {
    const job = pollJob({
      intervalMs: MODEL_MONITOR_POLL_MS, maxErrors: Infinity, pauseWhileHidden: true,
      delayAfter: () => MODEL_MONITOR_POLL_MS,
      running: () => true,
      // Each read on its own: one failing leaves the other's answer on screen.
      read: () => (hasApiKey()
        ? Promise.all([getModelMonitor(scenarioId).catch(() => undefined), getModelRun(scenarioId).catch(() => undefined)])
        : Promise.resolve<[ModelMonitor | undefined, ModelRun | undefined]>([undefined, undefined])),
      onStatus: ([m, r]) => {
        if (m !== undefined) setMonitor(m);
        if (r !== undefined) setRun(r);
      },
    });
    return () => job.cancel();
  }, [scenarioId]);

  // Anti-setState-après-démontage : le suivi ci-dessous appelle done()
  // (→ setBusy/load) et peut survivre au démontage de l'onglet Modèle.
  const mountedRef = useRef(true);
  const pollTimerRef = useRef<PollHandle<unknown> | null>(null);
  useEffect(() => () => {
    mountedRef.current = false;
    pollTimerRef.current?.cancel();
  }, []);

  // Suivi d'un entraînement, d'une comparaison ou d'une proposition jusqu'à sa fin
  // RÉELLE. Il s'arrêtait au bout de 40 essais (2 minutes) ou à la première erreur et
  // appelait done() : l'écran montrait alors le modèle PRÉCÉDENT comme l'actuel, sans un
  // mot. Une erreur du travail est dite ; une perte de contact aussi, comme telle.
  const poll = (fn: () => Promise<{ status: string; error?: string }>, done: () => void) => {
    pollTimerRef.current?.cancel();
    const h = pollJob({ intervalMs: 3000, firstDelayMs: 2000, read: fn, running: s => s.status === "running" });
    pollTimerRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (!mountedRef.current || out.kind === "cancelled") return;
      if (out.kind === "lost") setError(t("jobs.lostContact"));
      else if (out.status.status === "error") setError(out.status.error ?? t("scenarioDetail.model.jobFailed"));
      done();
    });
  };

  const doTrain = async () => {
    setBusy("train"); setError(null);
    try {
      await trainModel(scenarioId);
      poll(() => getModelTrainStatus(scenarioId), () => { setBusy(null); load(); });
    } catch (e) { setError(errorText(e)); setBusy(null); }
  };

  const doCompare = async () => {
    setBusy("compare"); setError(null);
    try {
      await compareModels(scenarioId);
      poll(() => getModelTrainStatus(scenarioId), () => { setBusy(null); load(); });
    } catch (e) { setError(errorText(e)); setBusy(null); }
  };

  const doSynthetic = async () => {
    setBusy("synthetic"); setError(null);
    try {
      // L'endpoint synthétique déclenche déjà l'entraînement (auto_train) ;
      // on se contente de suivre le job.
      await generateSyntheticData(scenarioId);
      poll(() => getModelTrainStatus(scenarioId), () => { setBusy(null); load(); });
    } catch (e) { setError(errorText(e)); setBusy(null); }
  };

  const doPropose = async () => {
    setBusy("propose"); setError(null);
    try {
      await proposeSpec(scenarioId);
      poll(async () => { const p = await getSpecProposal(scenarioId); return { status: p.status === "generating" ? "running" : "done" }; },
        () => { setBusy(null); load(); });
    } catch (e) { setError(errorText(e)); setBusy(null); }
  };

  const doValidate = async (action: 'accept' | 'reject') => {
    setBusy(action); setError(null);
    try {
      await validateSpecProposal(scenarioId, action);
      if (action === 'accept') {
        poll(() => getModelTrainStatus(scenarioId), () => { setBusy(null); load(); });
      } else { setBusy(null); load(); }
    } catch (e) { setError(errorText(e)); setBusy(null); }
  };

  if (loading && !loaded) return <LoadingSpinner text={t("scenarioDetail.model.loadingTrained")} />;

  const mcolors = MODEL_STATUS[modelStatus(monitor?.status_color)];
  const diff = proposal?.diff;

  // Importances par VARIABLE (mêmes noms que l'onglet Variables), repliées et
  // mappées machine_name -> nom lisible. Fallback: feature_importances nettoyées.
  const nameByMachine: Record<string, string> = {};
  (spec?.features ?? []).forEach(f => { if (f.machine_name) nameByMachine[f.machine_name] = f.name || f.machine_name; });
  const byVar = (run?.summary?.importances_by_variable ?? null) as Record<string, number> | null;
  const topImportances: { label: string; value: number }[] = byVar && Object.keys(byVar).length > 0
    ? Object.entries(byVar)
        .map(([mn, v]) => ({ label: nameByMachine[mn] ?? mn, value: Number(v) }))
        .sort((a, b) => b.value - a.value).slice(0, 6)
    // Trier AVANT de couper : sans quoi les six premiers dans l'ordre de la réponse
    // passaient pour les six plus influents.
    : [...(run?.feature_importances ?? [])].sort((a, b) => b.importance - a.importance).slice(0, 6).map(fi => {
        const base = fi.feature.includes("__") ? fi.feature.split("__").slice(1).join("__") : fi.feature;
        return { label: nameByMachine[base] ?? base, value: fi.importance };
      });

  return (
    <div className="space-y-6">
      {error && <ErrorBox message={error} />}
      {/* A restart cut the last training: the row it opened reads "interrupted". */}
      {trainState?.status === "interrupted" && !busy && (
        <p className="text-[11px] text-amber-300/80">{t("scenarioDetail.model.interrupted")}</p>
      )}

      {/* Tableau de bord clinicien - dès qu'un modèle est entraîné : prédiction + bande
          d'alerte (couleur), performance, dates d'entraînement/calcul, facteurs clés. */}
      {run?.status === "ready" && <ModelDashboard scenarioId={scenarioId} run={run} monitor={monitor} spec={spec} />}

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
        {/* Statut live piloté par le modèle entraîné */}
        <div className={`rounded-3xl border ${mcolors.border} ${mcolors.bg} p-6 flex flex-col justify-between space-y-6`}>
          <div>
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.model.liveStatus")}</span>
              <span className="flex h-2 w-2 rounded-full relative">
                <span className={`animate-ping absolute inline-flex h-full w-full rounded-full opacity-75 ${mcolors.dot}`} />
                <span className={`relative inline-flex rounded-full h-2 w-2 ${mcolors.dot}`} />
              </span>
            </div>
            {monitor?.status === "ready" ? (
              <>
                <p className="mt-4 text-3xl font-extrabold text-white">{monitor.status_label}</p>
                <div className="mt-4 rounded-2xl bg-white/5 p-4 border border-white/5">
                  <p className="text-[10px] text-white/50 uppercase tracking-wider">
                    {monitor.kind === "probability" ? `${t("scenarioDetail.model.riskPrefix")}${monitor.positive_class ?? t("scenarioDetail.model.riskPositiveClass")})` : t("scenarioDetail.model.predictedValue")}
                  </p>
                  <p className="text-3xl font-black text-brand-300 mt-1 font-mono">
                    {monitor.kind === "probability" && typeof monitor.value === "number"
                      ? `${(monitor.value * 100).toFixed(0)}%`
                      : (typeof monitor.value === "number" ? monitor.value.toLocaleString() : monitor.value)}
                    {monitor.unit && <span className="text-sm font-normal ml-1 text-white/50">{monitor.unit}</span>}
                  </p>
                  {monitor.generated_at && (
                    <p className="text-[10px] text-faint mt-1.5 font-mono">{t("scenarioDetail.model.computedOn")} {formatDate(monitor.generated_at, lang, DATE_TIME)}</p>
                  )}
                </div>
              </>
            ) : (
              <p className="mt-4 text-sm text-white/60">{monitor?.message ?? t("scenarioDetail.model.modelNotTrainedOrNoData")}</p>
            )}
          </div>
        </div>

        {/* Modèle entraîné : métriques */}
        <div className="lg:col-span-2 rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader icon={<Brain size={14} className="text-brand-400" />} title={t("scenarioDetail.model.trainedModel")}
            subtitle={t("scenarioDetail.model.trainedModelSubtitle")} />
          {run?.status === "ready" && (run.summary as any)?.is_synthetic && (
            <div className="rounded-xl border border-amber-500/25 bg-amber-500/10 px-3 py-2 flex items-start gap-2 text-[11px] text-amber-300">
              <Sparkles size={12} className="mt-0.5 shrink-0" />
              {t("scenarioDetail.model.syntheticBadge")}
            </div>
          )}
          {run?.status === "ready" ? (
            <div className="space-y-3">
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 text-xs">
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
                  <span className="text-faint">{t("scenarioDetail.model.algorithm")}</span>
                  <p className="font-semibold text-white mt-1">{run.family}</p>
                </div>
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
                  <span className="text-faint">{t("scenarioDetail.model.task")}</span>
                  <p className="font-semibold text-white mt-1">{run.task_type}</p>
                </div>
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
                  <span className="text-faint">{t("scenarioDetail.model.metricPrefix")}{run.metric})</span>
                  <p className="font-semibold text-brand-300 mt-1 font-mono">
                    {run.metrics && run.metric && typeof run.metrics[run.metric] === "number"
                      ? run.metrics[run.metric].toFixed(3)
                      : "-"}
                  </p>
                </div>
              </div>
              {run.task_type === "forecast" && <ForecastPanel run={run} />}
              {topImportances.length > 0 && (
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
                  <span className="text-[10px] text-faint uppercase tracking-wider flex items-center gap-1"><TrendingUp size={11} /> {t("scenarioDetail.model.influentialVariables")}</span>
                  <div className="mt-2 space-y-1.5">
                    {topImportances.map((fi) => (
                      <div key={fi.label} className="flex items-center gap-2">
                        <div className="h-1.5 rounded-full bg-brand-500/60" style={{ width: `${Math.max(4, Math.min(100, fi.value * 100))}%` }} />
                        <span className="text-[10px] text-white/50 truncate" title={fi.label}>{fi.label}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
              {run.best_params && Object.keys(run.best_params).length > 0 && (
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
                  <span className="text-[10px] text-faint uppercase tracking-wider">{t("scenarioDetail.model.hyperparameters")}</span>
                  <div className="mt-2 flex flex-wrap gap-1.5">
                    {Object.entries(run.best_params).map(([k, v]) => (
                      <span key={k} className="rounded-lg border border-white/10 bg-white/5 px-2 py-0.5 text-[10px] font-mono text-white/70">
                        {k} = <span className="text-brand-300">{typeof v === 'number' ? (Number.isInteger(v) ? v : (v as number).toFixed(3)) : String(v)}</span>
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {/* Hypothèses de régression (Gauss-Markov) : multicolinéarité, homoscédasticité,
                  autocorrélation, normalité des résidus. Uniquement pour les tâches de régression. */}
              {(((run.summary as any)?.assumptions?.checks?.length ?? 0) > 0) && (
                <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
                  <span className="text-[10px] text-faint uppercase tracking-wider">{t("scenarioDetail.model.assumptions")}</span>
                  <div className="mt-2 space-y-1.5">
                    {(run.summary as any).assumptions.checks.map((c: any) => (
                      <div key={c.key} className="flex items-start gap-2 text-[10px]" title={c.detail || ""}>
                        <span className={`mt-px shrink-0 rounded px-1 py-0.5 font-semibold ${
                          c.status === "ok" ? "bg-forest-500/20 text-forest-300"
                          : c.status === "warn" ? "bg-amber-500/20 text-amber-300"
                          : "bg-rose-500/20 text-rose-300"}`}>
                          {c.status === "ok" ? "OK" : c.status === "warn" ? "!" : "×"}
                        </span>
                        <span className="text-white/60">
                          <span className="text-white/80">{c.name}</span>
                          {typeof c.p_value === "number" && <span className="text-muted"> · p={c.p_value}</span>}
                          {typeof c.statistic === "number" && <span className="text-muted"> · {c.statistic}</span>}
                        </span>
                      </div>
                    ))}
                  </div>
                  {(run.summary as any).assumptions.applies === false && (
                    <p className="mt-1.5 text-[9px] text-faint leading-snug">{t("scenarioDetail.model.assumptionsTreeNote")}</p>
                  )}
                </div>
              )}
              {/* Garde-fous : fuite de cible, équilibre des classes, stabilité CV +
                  intervalle de confiance bootstrap de la métrique. */}
              {(((run.summary as any)?.guardrails?.checks?.length ?? 0) > 0) && (() => {
                const gr = (run.summary as any).guardrails;
                const ci = gr.metric_ci;
                return (
                  <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
                    <span className="text-[10px] text-faint uppercase tracking-wider flex items-center gap-1"><Shield size={11} /> {t("scenarioDetail.model.guardrails")}</span>
                    <div className="mt-2 space-y-1.5">
                      {gr.checks.map((c: any) => (
                        <div key={c.key} className="flex items-start gap-2 text-[10px]" title={c.detail || ""}>
                          <span className={`mt-px shrink-0 rounded px-1 py-0.5 font-semibold ${
                            c.status === "ok" ? "bg-forest-500/20 text-forest-300"
                            : c.status === "warn" ? "bg-amber-500/20 text-amber-300"
                            : "bg-rose-500/20 text-rose-300"}`}>
                            {c.status === "ok" ? "OK" : c.status === "warn" ? "!" : "×"}
                          </span>
                          <span className="text-white/60">
                            <span className="text-white/80">{c.name}</span>
                            {typeof c.statistic === "number" && <span className="text-muted"> · {c.statistic}</span>}
                            {c.detail && <span className="text-muted"> - {c.detail}</span>}
                          </span>
                        </div>
                      ))}
                    </div>
                    {ci && typeof ci.low === "number" && (
                      <p className="mt-2 text-[10px] text-white/50">
                        {t("scenarioDetail.model.metricCi")} ({ci.metric}) : <span className="font-mono text-white/70">[{ci.low.toFixed(3)}, {ci.high.toFixed(3)}]</span> <span className="text-faint">· 95% · {ci.n_boot} bootstraps</span>
                      </p>
                    )}
                  </div>
                );
              })()}
              {/* Classement des familles comparées (bouton « Comparer les modèles »).
                  Le rang 1 = modèle actif retenu. Les familles en échec (paquet absent,
                  données insuffisantes) sont listées à part avec leur raison. */}
              {(((run.summary as any)?.leaderboard?.length ?? 0) > 0) && (() => {
                const board: any[] = (run.summary as any).leaderboard;
                // Ranked on the cross-validation score when the run carries it (A6-11);
                // the holdout score, the one reported, is shown beside it.
                const onCv = board.some((e) => typeof e.cv_value === "number");
                const ranked = (e: any) => (onCv ? e.cv_value : e.value) != null;
                const scored = board.filter(ranked);
                const failed = board.filter((e) => !ranked(e));
                const lowerBetter = (run.summary as any).leaderboard_lower_is_better === true;
                return (
                  <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2.5">
                    <span className="text-[10px] text-faint uppercase tracking-wider flex items-center gap-1">
                      <TrendingUp size={11} /> {t("scenarioDetail.model.leaderboardTitle")}
                      <span className="text-faint normal-case tracking-normal">
                        · {run.metric} {lowerBetter ? t("scenarioDetail.model.leaderboardLower") : t("scenarioDetail.model.leaderboardHigher")}
                        {onCv && <> · {t("scenarioDetail.model.leaderboardRankedOnCv")}</>}
                      </span>
                    </span>
                    <div className="mt-2 space-y-1">
                      {scored.map((e) => (
                        <div key={e.family} className={`flex items-center gap-2 text-[11px] rounded-lg px-2 py-1 ${
                          e.rank === 1 ? "bg-brand-500/10 border border-brand-500/25" : ""}`}>
                          <span className="w-4 shrink-0 text-faint font-mono">{e.rank}</span>
                          <span className={`flex-1 truncate ${e.rank === 1 ? "text-brand-200 font-semibold" : "text-white/70"}`}>
                            {e.family}
                            {e.rank === 1 && <span className="ml-1.5 text-[9px] text-brand-300/70">{t("scenarioDetail.model.leaderboardActive")}</span>}
                          </span>
                          {onCv && (
                            <span className="font-mono text-white/70" title={t("scenarioDetail.model.leaderboardCv")}>
                              {typeof e.cv_value === "number" ? e.cv_value.toFixed(3) : "-"}
                            </span>
                          )}
                          <span className={`font-mono ${onCv ? "text-muted" : "text-white/70"}`}
                            title={onCv ? t("scenarioDetail.model.leaderboardHoldout") : undefined}>
                            {typeof e.value === "number" ? e.value.toFixed(3) : "-"}
                          </span>
                        </div>
                      ))}
                      {failed.map((e) => (
                        <div key={e.family} className="flex items-center gap-2 text-[11px] px-2 py-1 opacity-40" title={e.error || ""}>
                          <span aria-hidden="true" className="w-4 shrink-0 text-white/25">·</span>
                          <span className="flex-1 truncate text-white/50">{e.family}</span>
                          <span className="text-[9px] text-muted">{t("scenarioDetail.model.leaderboardUnavailable")}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                );
              })()}
            </div>
          ) : (
            <p className="text-xs text-white/50">
              {hasApiKey() ? (run?.message ?? t("scenarioDetail.model.noTrainedModel")) : t("scenarioDetail.model.needsKey")}
            </p>
          )}
          <div className="flex flex-col gap-2 sm:flex-row">
            <button onClick={doTrain} disabled={busy !== null}
              className="flex-1 flex items-center justify-center gap-1.5 rounded-xl bg-white text-forest-950 font-semibold py-2 text-xs hover:bg-forest-200 transition disabled:opacity-50">
              <RotateCcw size={12} className={busy === "train" ? "animate-spin" : ""} />
              {busy === "train" ? t("scenarioDetail.model.trainingInProgress") : (run?.status === "ready" ? t("scenarioDetail.model.retrainModel") : t("scenarioDetail.model.trainModel"))}
            </button>
            <button onClick={doCompare} disabled={busy !== null} title={t("scenarioDetail.model.compareTooltip")}
              className="flex items-center justify-center gap-1.5 rounded-xl border border-white/15 text-white/70 font-semibold py-2 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">
              <TrendingUp size={12} className={busy === "compare" ? "animate-spin" : ""} />
              {busy === "compare" ? t("scenarioDetail.model.comparingInProgress") : t("scenarioDetail.model.compareModels")}
            </button>
            <button onClick={doSynthetic} disabled={busy !== null} title={t("scenarioDetail.model.syntheticTooltip")}
              className="flex items-center justify-center gap-1.5 rounded-xl border border-white/15 text-white/70 font-semibold py-2 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">
              <Sparkles size={12} className={busy === "synthetic" ? "animate-spin" : ""} />
              {busy === "synthetic" ? t("scenarioDetail.model.demoInProgress") : t("scenarioDetail.model.demoDataTrain")}
            </button>
          </div>
        </div>
      </div>

      {/* La projection SEIR a désormais son propre onglet « SEIR » (modèle, formule,
          paramètres éditables liés aux articles) - plus de doublon ici. */}

      {/* Évolution pilotée par l'évidence (Phase 5) */}
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
        <SectionHeader icon={<Sparkles size={14} className="text-gold-400" />} title={t("scenarioDetail.model.evidenceEvolution")}
          subtitle={t("scenarioDetail.model.evidenceEvolutionSubtitle")} />
        {diff && proposal?.status === "ready" ? (
          diff.has_changes ? (
            <div className="space-y-3">
              <div className="flex flex-wrap gap-2 text-[11px]">
                {diff.outcome_changed && <span className="rounded-lg bg-gold-500/10 border border-gold-500/30 text-gold-300 px-2 py-1">{t("scenarioDetail.model.outcomeChanged")}</span>}
                {diff.summary.added > 0 && <span className="rounded-lg bg-brand-500/10 border border-brand-500/30 text-brand-300 px-2 py-1">+{diff.summary.added} {t("scenarioDetail.model.variablesSuffix")}</span>}
                {diff.summary.removed > 0 && <span className="rounded-lg bg-rose-500/10 border border-rose-500/30 text-rose-300 px-2 py-1">-{diff.summary.removed} {t("scenarioDetail.model.variablesSuffix")}</span>}
                {diff.summary.changed > 0 && <span className="rounded-lg bg-white/5 border border-white/15 text-white/70 px-2 py-1">{diff.summary.changed} {t("scenarioDetail.model.changedSuffix")}</span>}
                {diff.algorithm_changed && <span className="rounded-lg bg-gold-500/10 border border-gold-500/30 text-gold-300 px-2 py-1">{t("scenarioDetail.model.algorithmChangedPrefix")} {String(diff.algorithm_fields.family?.new ?? "")}</span>}
              </div>
              {(diff.features_added.length > 0 || diff.features_removed.length > 0) && (
                <div className="text-[11px] font-mono text-white/50 space-y-0.5">
                  {diff.features_added.map((f) => <p key={f} className="text-brand-300">+ {f}</p>)}
                  {diff.features_removed.map((f) => <p key={f} className="text-rose-300">− {f}</p>)}
                </div>
              )}
              {/* Les ENTRÉES du SEIR. Sans cette section, une régénération pouvait faire
                  passer R0 de 2.1 à 4.8, changer la courbe projetée du tout au tout, et
                  l'écran ne montrer aucune différence. */}
              {diff.epidemic_parameters?.has_changes && (
                <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-2.5 space-y-1">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-gold-300">
                    {t("scenarioDetail.model.epiParamsChanged")}
                  </p>
                  {diff.epidemic_parameters.applicable_changed && (
                    <p className="text-[11px] text-gold-200">
                      {diff.epidemic_parameters.applicable.new
                        ? t("scenarioDetail.model.seirBecomesApplicable")
                        : t("scenarioDetail.model.seirNoLongerApplicable")}
                    </p>
                  )}
                  <div className="text-[11px] font-mono space-y-0.5">
                    {diff.epidemic_parameters.params_shifted.map((s) => (
                      <p key={s.param} className="text-gold-200">
                        {s.param}: {String(s.old ?? "?")} → {String(s.new ?? "?")}
                        {typeof s.relative === "number" && (
                          <span className="text-faint"> ({(s.relative * 100).toFixed(0)}%)</span>
                        )}
                      </p>
                    ))}
                    {diff.epidemic_parameters.params_added.map((p) => (
                      <p key={p} className="text-brand-300">+ {p}</p>
                    ))}
                    {diff.epidemic_parameters.params_removed.map((p) => (
                      <p key={p} className="text-rose-300">− {p}</p>
                    ))}
                  </div>
                </div>
              )}
              <div className="flex gap-2">
                <button onClick={() => doValidate('accept')} disabled={busy !== null}
                  className="flex items-center gap-1.5 rounded-xl bg-brand-500 text-onsolid font-semibold py-2 px-4 text-xs hover:brightness-90 transition disabled:opacity-50">
                  <CheckCircle2 size={13} />{busy === "accept" ? t("scenarioDetail.model.applying") : t("scenarioDetail.model.validateRetrain")}
                </button>
                <button onClick={() => doValidate('reject')} disabled={busy !== null}
                  className="flex items-center gap-1.5 rounded-xl border border-white/15 text-white/70 font-semibold py-2 px-4 text-xs hover:bg-white/5 transition disabled:opacity-50">
                  <X size={13} />{t("scenarioDetail.model.reject")}
                </button>
              </div>
            </div>
          ) : (
            <p className="text-xs text-brand-300 flex items-center gap-1.5"><CheckCircle2 size={13} /> {t("scenarioDetail.model.upToDate")}</p>
          )
        ) : (
          <p className="text-xs text-white/50">{t("scenarioDetail.model.noProposal")}</p>
        )}
        <button onClick={doPropose} disabled={busy !== null}
          className="flex items-center gap-1.5 rounded-xl border border-gold-500/30 bg-gold-500/10 text-gold-300 font-semibold py-2 px-4 text-xs hover:bg-gold-500/20 transition disabled:opacity-50">
          <RefreshCw size={12} className={busy === "propose" ? "animate-spin" : ""} />
          {busy === "propose" ? t("scenarioDetail.model.analyzingEvidence") : t("scenarioDetail.model.checkNewEvidence")}
        </button>
      </div>
    </div>
  );
}

// ─── Main Component ───────────────────────────────────────────────────────────

// ── Rapports de situation (ReliefWeb) - flux SÉPARÉ, littérature GRISE ───────
// Ce que ReliefWeb apporte et que la littérature ne peut pas : la VITESSE (un bulletin
// OMS paraît en jours, l'article correspondant en 6 à 24 mois) et le TERRAIN (ouvertures
// de centres de traitement, doses de vaccin, logistique) - que nulle revue ne publie.
// Ce qu'il n'apporte pas : la relecture par les pairs. L'UI le dit, en toutes lettres.
const SITREP_PAGE = 50;

function SituationReportsSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const [page, setPage] = useState<SituationReportsPage | null>(null);
  const [status, setStatus] = useState<ReliefWebStatus | null>(null);
  const [q, setQ] = useState("");
  // La recherche dont la liste affiche le résultat : « charger plus » la poursuit, même
  // si le champ a changé depuis.
  const [shownQ, setShownQ] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [err, setErr] = useState("");

  const load = React.useCallback((search: string) => {
    setLoading(true);
    setErr("");
    setShownQ(search);
    Promise.all([
      fetchSituationReports({ scenarioId, q: search || undefined, limit: SITREP_PAGE }),
      fetchReliefWebStatus().catch(() => null),
    ]).then(([p, s]) => { setPage(p); setStatus(s); })
      .catch((e: unknown) => setErr(errorText(e)))
      .finally(() => setLoading(false));
  }, [scenarioId]);

  useEffect(() => { load(""); }, [load]);

  // Les rapports au-delà des cinquante premiers étaient inaccessibles sous un compteur
  // qui annonçait le total.
  const loadMore = () => {
    if (!page || loadingMore) return;
    setLoadingMore(true);
    fetchSituationReports({ scenarioId, q: shownQ || undefined, limit: SITREP_PAGE, offset: page.reports.length })
      .then(next => setPage(prev => (prev ? { ...next, reports: [...prev.reports, ...next.reports] } : next)))
      .catch((e: unknown) => setErr(errorText(e)))
      .finally(() => setLoadingMore(false));
  };

  const reports = page?.reports ?? [];
  return (
    <div className="space-y-3">
      <SectionHeader icon={<Radio size={14} className="text-amber-400" />}
        title={t("scenarioDetail.reports.title")} subtitle={t("scenarioDetail.reports.subtitle")} />

      {/* Avertissement PERMANENT : ces sources ne sont pas revues par les pairs. */}
      <div className="flex items-start gap-2 rounded-xl border border-amber-400/25 bg-amber-400/5 px-3 py-2">
        <AlertTriangle size={13} className="mt-0.5 shrink-0 text-amber-300" />
        <p className="text-[11px] text-amber-100/80 leading-relaxed">{t("scenarioDetail.reports.greyWarning")}</p>
      </div>

      {status && !status.configured && (
        <div className="rounded-xl border border-white/10 bg-white/3 px-3 py-2">
          <p className="text-[11px] text-white/55 leading-relaxed">{t("scenarioDetail.reports.notConfigured")}</p>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <input value={q} onChange={e => setQ(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter") load(q); }}
          placeholder={t("scenarioDetail.reports.searchPlaceholder")}
          aria-label={t("scenarioDetail.reports.searchPlaceholder")}
          className="flex-1 min-w-[180px] rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-[12px] text-white/90 outline-none focus:border-brand-400/50" />
        <button onClick={() => load(q)} disabled={loading}
          className="rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-[11px] text-white/80 hover:bg-white/10 disabled:opacity-40">
          {t("scenarioDetail.reports.search")}
        </button>
        {status?.configured && (
          <span className="text-[10px] text-faint font-mono">
            {status.calls_remaining_today}/{status.quota_calls_per_day} {t("scenarioDetail.reports.quotaLeft")}
          </span>
        )}
      </div>

      {err && (
        <div className="flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/5 px-3 py-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-rose-300" />
          <p className="text-[11px] text-rose-100/85">{err}</p>
        </div>
      )}

      {loading && !page && <LoadingSpinner text={t("scenarioDetail.reports.loading")} />}

      {!loading && reports.length === 0 && !err && (
        <div className="rounded-2xl border border-white/8 bg-white/2 px-5 py-10 text-center space-y-2">
          <Radio size={22} aria-hidden="true" className="mx-auto text-white/25" />
          <p className="text-sm font-medium text-white/70">{t("scenarioDetail.reports.emptyTitle")}</p>
          <p className="text-[12px] text-muted max-w-md mx-auto leading-relaxed">{t("scenarioDetail.reports.empty")}</p>
        </div>
      )}

      {reports.length > 0 && (
        <>
          <p className="text-[10px] uppercase tracking-wider text-faint">
            {(page?.total ?? 0) > reports.length
              ? t("scenarioDetail.reports.shownOf")
                  .replace("{shown}", reports.length.toLocaleString())
                  .replace("{total}", (page?.total ?? 0).toLocaleString())
              : `${page?.total} ${t("scenarioDetail.reports.count")}`}
          </p>
          <div className="space-y-2">
            {reports.map((r: SituationReport) => (
              <article key={r.id} className="rounded-xl border border-white/8 bg-white/2 p-3 space-y-1.5">
                <div className="flex items-start justify-between gap-2">
                  <a href={r.url ?? "#"} target="_blank" rel="noopener noreferrer"
                    className="text-[13px] font-medium text-white/85 hover:text-brand-300 leading-snug">
                    {r.title}
                  </a>
                  {/* La crédibilité est affichée, pas cachée : elle plafonne à 0.45. */}
                  <span className="shrink-0 rounded-full border border-amber-400/25 bg-amber-400/5 px-2 py-0.5 text-[9px] font-mono text-amber-200/80">
                    {r.credibility.toFixed(2)}
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[10px] text-muted">
                  {r.published_at && <span className="font-mono">{formatDate(r.published_at, lang, undefined, r.published_at.slice(0, 10))}</span>}
                  {r.sources.length > 0 && (
                    <span title={r.sources.join(", ")}>
                      · {r.sources.slice(0, 2).join(", ")}
                      {r.sources.length > 2 && ` ${t("lists.more").replace("{n}", String(r.sources.length - 2))}`}
                    </span>
                  )}
                  {r.format && <span>· {r.format}</span>}
                  {r.primary_country && <span>· {r.primary_country}</span>}
                  {r.glide && <span className="font-mono text-faint">· {r.glide}</span>}
                </div>
                {r.excerpt && <p className="text-[11px] text-white/50 leading-relaxed line-clamp-2" title={r.excerpt}>{r.excerpt}</p>}
              </article>
            ))}
          </div>
          {(page?.total ?? 0) > reports.length && (
            <button onClick={loadMore} disabled={loadingMore}
              className="flex items-center gap-1.5 rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-[11px] text-white/80 hover:bg-white/10 disabled:opacity-40">
              {loadingMore ? <Loader2 size={11} className="animate-spin" /> : <ChevronDown size={11} />}
              {t("lists.loadMore").replace("{n}",
                String(Math.min(SITREP_PAGE, (page?.total ?? 0) - reports.length)))}
            </button>
          )}
        </>
      )}
    </div>
  );
}

type SectionKey = "review" | "evidence" | "reports" | "assistant" | "viz" | "variables" | "queries" | "enrichment" | "alerts";

// Ce qu'un onglet EXIGE du scénario. Sans entrée ici, il est de tous les scénarios :
// la coupe ne retire que la moitié prédictive, elle n'enlève rien à une prévision.
const SECTION_NEEDS: Partial<Record<SectionKey, ScenarioCapability>> = {
  variables: "model_spec",
};

const SECTIONS: Array<{ key: SectionKey; icon: React.ReactNode }> = [
  { key: "review",      icon: <FileText size={13} /> },
  { key: "evidence",    icon: <BookOpen size={13} /> },
  // Flux SÉPARÉ (littérature grise) : placé APRÈS les preuves scientifiques, jamais
  // fondu dedans - le corpus revu par les pairs et les rapports de terrain ne se
  // lisent pas de la même façon et ne doivent pas se compter ensemble.
  { key: "reports",     icon: <Radio size={13} /> },
  { key: "assistant",   icon: <MessageSquare size={13} /> },
  { key: "viz",         icon: <Layers size={13} /> },
  { key: "variables",   icon: <Database size={13} /> },
  { key: "queries",     icon: <Search size={13} /> },
  // L'enrichissement revient DANS le scénario : il avait été déplacé vers la page
  // Corpus au motif qu'il est automatique et à l'échelle du corpus, mais une
  // extraction se paie par article et c'est ici que l'on sait lesquels comptent.
  { key: "enrichment",  icon: <Zap size={13} /> },
  { key: "alerts",      icon: <Bell size={13} /> },
];

interface ScenarioDetailPageProps {
  scenarioId: string;
  onBack: () => void;
  initialTab?: "model";
}

// The tabs kept on the page once opened, hidden while another one is shown (WP-26, audit
// A8-13). The corpus list, the evidence and the visualisations cost seconds of server time to
// read, and a visit to another tab threw them away, with the search typed, the page loaded and
// the article opened. Every poll they run follows a job of the server and ends with it. The
// other tabs are rendered only while open, as before.
const KEPT_ALIVE: ReadonlySet<SectionKey> = new Set<SectionKey>(["review", "evidence", "viz"]);
const NO_SECTIONS: ReadonlySet<SectionKey> = new Set<SectionKey>();

/** The corpus size of the header: the count of the poll once read, else the detail's. It
 *  subscribes to the counts itself, so that the page does not render again for them. */
function HeaderCorpusSize({ fallback }: { fallback: number }) {
  const { t } = useI18n();
  const { counts } = useScenarioCounts();
  return (
    <span className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-white/50 font-mono">
      {(counts?.counts?.total ?? fallback).toLocaleString()} {t("scenarioDetail.page.articles")}
    </span>
  );
}

/** The pipeline under the header: running (provisional counts), finished with counts that
 *  disagree (the list of the gaps), finished and consistent. Tant qu'un pipeline ou un
 *  populate tourne, les nombres d'articles peuvent différer d'un panneau à l'autre : la liste
 *  lit une copie stockée (mise à jour par étapes), le PRISMA les chiffres figés à la fin de la
 *  recherche, l'étape sémantique la base en direct. On le dit pendant, on recharge tout à la
 *  fin, et on affiche le verdict du serveur (tout concorde, ou la liste des écarts). */
function CountsBanners({ justFinished, onDismiss, onRefreshAll }: {
  justFinished: boolean; onDismiss: () => void; onRefreshAll: () => void;
}) {
  const { t } = useI18n();
  const { counts, refresh } = useScenarioCounts();
  const countFieldLabel = (field: string) =>
    field === "article_count" ? t("scenarioDetail.page.countsFieldList")
      : field === "prisma_screened" ? t("scenarioDetail.page.countsFieldPrisma")
      : field === "above_plus_below" ? t("scenarioDetail.page.countsFieldSemantic")
      : field;
  if (!counts) return null;
  return (
    <>
      {counts.in_progress && (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 text-xs text-amber-200/90">
          <RotateCcw size={13} className="mt-0.5 shrink-0 animate-spin text-amber-300" />
          <span>{t("scenarioDetail.page.pipelineRunning").replace("{step}", counts.current_step ?? "…")}</span>
        </div>
      )}
      {!counts.in_progress && !counts.consistent && (
        <div className="rounded-xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-xs text-rose-200/90 space-y-1.5">
          <div className="flex items-center justify-between gap-3">
            <span className="font-medium">{t("scenarioDetail.page.countsMismatch")}</span>
            <button
              onClick={() => { onRefreshAll(); refresh(); }}
              className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/80 hover:bg-white/10"
            >
              {t("scenarioDetail.page.countsRefresh")}
            </button>
          </div>
          <ul className="space-y-0.5 font-mono text-[11px]">
            {counts.mismatches.map((m) => (
              <li key={m.field}>
                {countFieldLabel(m.field)}: {m.value.toLocaleString()} · {t("scenarioDetail.page.countsExpected")} {m.expected.toLocaleString()}
              </li>
            ))}
          </ul>
          {/* Ce que le relecteur doit en faire. La bannière listait deux nombres sans
              dire lequel croire : « 52 759, attendu 52 765 » pour six articles importés
              à la main, un écart que la lecture répare désormais elle-même. */}
          <p className="text-[11px] text-rose-200/70 leading-relaxed">
            {t("scenarioDetail.page.countsMismatchHelp")}
          </p>
        </div>
      )}
      {!counts.in_progress && counts.consistent && justFinished && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/20 bg-emerald-500/5 px-4 py-3 text-xs text-emerald-200/90">
          <span>{t("scenarioDetail.page.pipelineDoneConsistent").replace("{n}", counts.corpus_links.toLocaleString())}</span>
          <button onClick={onDismiss} className="text-muted hover:text-white/80" aria-label={t("a11y.dismiss")}>×</button>
        </div>
      )}
    </>
  );
}

export function ScenarioDetailPage({ scenarioId, onBack, initialTab }: ScenarioDetailPageProps) {
  const { t, lang } = useI18n();
  const [detail, setDetail] = useState<ScenarioDetail | null>(null);
  // `loading` is the first read of a scenario, the only one that shows the spinner. A change
  // of language read the detail again behind a spinner that replaced the whole page: every tab
  // was unmounted and read everything again, and the page went back to the top (audit A8-11).
  // It now reads behind the page on screen (`refreshing`), which stays as it is meanwhile.
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The scenario whose detail is on screen, and the one the page shows now: an answer for
  // another scenario than the one shown when it lands is dropped.
  const shownFor = useRef<string | null>(null);
  const currentScenario = useRef(scenarioId);
  useEffect(() => { currentScenario.current = scenarioId; }, [scenarioId]);
  // initialTab="model" ouvre directement l'onglet Variables & Modèle (sous-tab Modèle prédictif).
  const [activeSection, setActiveSection] = useState<SectionKey>(initialTab === "model" ? "variables" : "review");
  // Les capacités du scénario. Tant que le détail n'est pas chargé, on ne retire
  // rien : mieux vaut un onglet qui apparaît qu'un onglet qui clignote.
  const caps: ScenarioCapability[] | null = detail?.capabilities ?? null;
  const visibleSections = React.useMemo(
    () => SECTIONS.filter(s => {
      const needed = SECTION_NEEDS[s.key];
      return !needed || !caps || caps.includes(needed);
    }),
    [caps],
  );
  // Si la nature change pendant qu'on est sur un onglet qui disparaît, on revient
  // au corpus plutôt que de laisser une page vide.
  React.useEffect(() => {
    if (!visibleSections.some(s => s.key === activeSection)) setActiveSection("review");
  }, [visibleSections, activeSection]);

  // What the tabs read, kept for the page (lib/scenarioResource.ts). A write the API accepts
  // for this scenario forgets it.
  const resources = useMemo(() => new ResourceCache(scenarioId), [scenarioId]);
  useEffect(() => resources.followWrites(), [resources]);

  // `refreshKey`: bumped at the end of a pipeline (and by "Refresh" under counts that
  // disagree), it mounts the tabs again so that they read what the pipeline wrote, instead of
  // the provisional numbers read while it ran.
  const [justFinished, setJustFinished] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  useEffect(() => { setJustFinished(false); }, [scenarioId]);
  const reloadAll = useCallback(() => {
    resources.forget((key) => !key.startsWith(GLOBAL_KEY));
    setRefreshKey((k) => k + 1);
    const sid = scenarioId;
    fetchScenarioDetail(sid)
      .then((d) => { if (currentScenario.current === sid) setDetail(d); })
      .catch(() => {});
  }, [resources, scenarioId]);
  // The counts: read at once, then every 5 s while a search or a pipeline runs. The poll
  // writes into a store that only the header and the review tab read (audit A8-12).
  const countsStore = useCountsPoll(scenarioId, isUserScenario(scenarioId), () => {
    setJustFinished(true);
    reloadAll();
  });

  // The nature of the question, saved from the header: a refusal was swallowed, and the
  // toggle came back on the old nature without a word.
  const kindAction = useAction(async (k: ScenarioKind) => {
    await patchUserScenario(scenarioId, { kind: k });
    setDetail(await fetchScenarioDetail(scenarioId));
  });
  const savingKind = kindAction.busy;

  // The heavy tabs opened since the last reload of this scenario: they stay mounted.
  const generation = `${scenarioId}:${refreshKey}`;
  const [kept, setKept] = useState<{ for: string; keys: ReadonlySet<SectionKey> }>(
    () => ({ for: "", keys: NO_SECTIONS }));
  useEffect(() => {
    if (!KEPT_ALIVE.has(activeSection)) return;
    setKept((prev) => {
      const keys = prev.for === generation ? prev.keys : NO_SECTIONS;
      if (keys.has(activeSection) && prev.for === generation) return prev;
      return { for: generation, keys: new Set(keys).add(activeSection) };
    });
  }, [activeSection, generation]);
  const keptNow = kept.for === generation ? kept.keys : NO_SECTIONS;

  // Scroll tout en haut à l'ouverture d'un scénario, en garantissant le tout
  // début (en-tête + logos). Un scrollTo(0,0) seul est repoussé par l'inertie
  // (momentum) reportée depuis la liste/recherche. On va donc en haut PUIS on
  // verrouille brièvement le défilement (overflow:hidden) : tant que la page ne
  // peut pas défiler, l'inertie ne peut pas la faire redescendre. On relâche
  // après 500 ms (inertie épuisée). Dépendance `loading` : on rejoue le verrou
  // une fois le vrai contenu monté. A change of language no longer touches `loading`,
  // so it leaves the page where it was.
  useLayoutEffect(() => {
    const root = document.documentElement;
    const body = document.body;
    const prevRoot = root.style.overflow;
    const prevBody = body.style.overflow;
    window.scrollTo(0, 0);
    root.style.overflow = "hidden";
    body.style.overflow = "hidden";
    const release = () => {
      root.style.overflow = prevRoot;
      body.style.overflow = prevBody;
    };
    const timer = window.setTimeout(release, 500);
    return () => {
      window.clearTimeout(timer);
      release();
    };
  }, [scenarioId, loading]);

  useEffect(() => {
    // The answer for the scenario and the language asked last: a slow answer for the
    // previous one landed after it and replaced the page.
    let alive = true;
    const quiet = shownFor.current === scenarioId;
    if (quiet) {
      setRefreshing(true);
    } else {
      setLoading(true);
      setError(null);
    }
    fetchScenarioDetail(scenarioId)
      .then((d) => {
        if (!alive) return;
        setDetail(d);
        setError(null);
        shownFor.current = scenarioId;
      })
      // A failed read again of the page on screen leaves it on screen, in the language it
      // was read in; only a first read that failed says so instead of the page.
      .catch((e) => { if (alive && !quiet) setError(errorText(e)); })
      .finally(() => {
        if (!alive) return;
        setLoading(false);
        setRefreshing(false);
      });
    return () => { alive = false; };
    // `lang` : le catalogue intégré (titre, description, actions) et les libellés par
    // défaut sont rendus par le serveur dans la langue de l'interface.
  }, [scenarioId, lang]);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-24 text-white/50 gap-2">
        <RotateCcw size={18} className="animate-spin" />
        <span>{t("scenarioDetail.page.loading")}</span>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="space-y-4">
        <button onClick={onBack} className="flex items-center gap-2 text-sm text-white/50 hover:text-white transition">
          <ArrowLeft size={14} /> {t("scenarioDetail.page.backToScenarios")}
        </button>
        <ErrorBox message={error ?? t("scenarioDetail.page.scenarioNotFound")} />
      </div>
    );
  }

  const renderSection = (key: SectionKey): React.ReactNode => {
    switch (key) {
      case "review": return <ReviewTab scenarioId={scenarioId} />;
      case "evidence": return <EvidenceTab scenarioId={scenarioId} detail={detail} />;
      case "reports": return <SituationReportsSection scenarioId={scenarioId} />;
      case "assistant": return <RagSection scenarioId={scenarioId} detail={detail} />;
      case "viz": return <VizTab scenarioId={scenarioId} />;
      case "variables": return <VariablesModelTab detail={detail} scenarioId={scenarioId} initialSub={initialTab === "model" ? "monitor" : undefined} />;
      case "queries": return <QueriesSection detail={detail} scenarioId={scenarioId} />;
      case "enrichment": return <EnrichmentSection scenarioId={scenarioId} />;
      case "alerts": return <AlertsSection scenarioId={scenarioId} />;
    }
  };

  return (
    // L'interrupteur du cross-encoder, lu une fois dans le détail du scénario, pour toute la
    // page : éteint, aucune section ne montre rien du rerank (lib/crossEncoder.ts).
    <CrossEncoderContext.Provider value={crossEncoderOnIn(detail)}>
    <ScenarioResourceContext.Provider value={resources}>
    <ScenarioCountsContext.Provider value={countsStore}>
    <div className="space-y-6" aria-busy={refreshing || undefined}>
      {/* En-tête */}
      <div className="flex items-start gap-4">
        <button
          onClick={onBack}
          className="mt-1 flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/50 hover:text-white hover:bg-white/10 transition shrink-0"
        >
          <ArrowLeft size={12} /> {t("scenarioDetail.page.back")}
        </button>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <h2 className="text-xl font-semibold text-white">{detail.title}</h2>
            <span className="rounded-full border border-brand-500/20 bg-brand-500/10 px-2 py-0.5 text-xs text-brand-300">
              {detail.cluster}
            </span>
            <HeaderCorpusSize fallback={detail.corpus_stats.total} />
            {/* La nature de la question se lit avec le nom et la taille du corpus : c'est
                l'identité du scénario, pas un réglage de la rangée d'onglets. */}
            {isUserScenario(scenarioId) && detail && (
              <div className="flex items-center gap-1 rounded-xl border border-white/8 bg-white/3 p-0.5"
                   title={t("scenarioDetail.page.kindHint")}>
                {(["review", "predictive"] as ScenarioKind[]).map(k => (
                  <button
                    key={k}
                    onClick={() => {
                      if (detail.kind === k || savingKind) return;
                      void kindAction.run(k);
                    }}
                    disabled={savingKind}
                    className={`rounded-lg px-2.5 py-1 text-[11px] transition disabled:opacity-50 ${
                      (detail.kind ?? "predictive") === k
                        ? "bg-pill text-onpill font-semibold"
                        : "text-muted hover:text-white hover:bg-white/8"
                    }`}
                  >
                    {t(k === "review"
                      ? "scenarioDetail.page.kindReview"
                      : "scenarioDetail.page.kindPredictive")}
                  </button>
                ))}
              </div>
            )}
            <ActionError error={kindAction.error} />
          </div>
          {/* La requête n'est plus déversée ici. Une stratégie de revue fait des milliers
              de caractères : en tête de page elle poussait tout le reste sous la ligne de
              flottaison et ne se lisait pas. Sa place est l'onglet Stratégie, qui la montre
              en entier avec ce que chaque base en recevra. Ici, de quoi se repérer. */}
          <p className="mt-1 text-sm text-white/50 leading-5">
            {isUserScenario(scenarioId) && detail.query
              ? t("scenarioDetail.page.queryInStrategy")
                  .replace("{chars}", (detail.combined_query || detail.query || "").length.toLocaleString())
              : detail.description}
          </p>

          {/* Mots-clés : sur un scénario utilisateur ils sont découpés dans le booléen et
              donnent des bribes comme « #((("Disease », qui n'aident personne. */}
          {!isUserScenario(scenarioId) && detail.keywords && detail.keywords.length > 0 && (
            <div className="mt-2 flex flex-wrap gap-1.5">
              {detail.keywords.map((kw, i) => (
                <span key={i} className="rounded-md border border-white/5 bg-white/2 px-1.5 py-0.5 text-[10px] text-muted font-medium tracking-wide">
                  #{kw}
                </span>
              ))}
            </div>
          )}

          {/* Contexte Clinique */}
          {detail.clinical_rationale && (
            <div className="mt-3 rounded-xl border border-brand-500/10 bg-brand-500/3 p-3.5 text-xs text-brand-200/90 leading-relaxed flex gap-2.5 items-start">
              <span className="mt-0.5 flex h-4 w-4 items-center justify-center rounded-full bg-brand-500/10 text-brand-400 shrink-0 text-[10px] font-bold">i</span>
              <div>
                <strong className="text-brand-300 font-semibold block mb-0.5">{t("scenarioDetail.page.clinicalStake")}</strong>
                {detail.clinical_rationale}
              </div>
            </div>
          )}

          {/* Actions recommandées */}
          {/* Les deux premières, coupées à 80 caractères pour tenir dans l'en-tête : le
              texte entier en infobulle, et les autres derrière « +N ». */}
          {detail.recommended_actions.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-2">
              <MoreList items={detail.recommended_actions} initial={2}
                buttonClassName="rounded-xl border border-white/5 bg-white/3 px-2.5 py-1 text-xs text-brand-300/80 hover:text-brand-300"
                render={(action, i) => (
                  <span key={i} title={action} className="flex items-center gap-1.5 rounded-xl border border-white/5 bg-white/3 px-2.5 py-1 text-xs text-white/70">
                    <span className="h-1.5 w-1.5 rounded-full bg-brand-400 shrink-0" />
                    {action.length > 80 ? action.slice(0, 80) + "..." : action}
                  </span>
                )} />
            </div>
          )}
        </div>
      </div>

      {/* Pipeline en cours / terminé : compteurs provisoires, puis vérifiés */}
      <CountsBanners justFinished={justFinished} onDismiss={() => setJustFinished(false)} onRefreshAll={reloadAll} />

      {/* Ce que ce scénario devrait contenir, et ce qu'il contient. Au-dessus des
          onglets, parce que c'est la question qu'on se posait en les ouvrant un par un
          pour voir si quelque chose manquait. */}
      <ReadinessStrip scenarioId={scenarioId} onGoTo={(tab) => {
        if (visibleSections.some((s) => s.key === tab)) setActiveSection(tab as SectionKey);
      }} />

      {/* Navigation par onglets - filtrée par la nature de la question. Un onglet
          qu'un scénario n'utilise jamais ne s'affiche pas grisé : il n'est pas là. */}
      <div role="tablist" aria-label={t("a11y.scenarioSections")} className="flex flex-wrap gap-1.5 border-b border-white/5 pb-4">
        {visibleSections.map((section) => (
          <button
            key={section.key}
            type="button"
            role="tab"
            aria-selected={activeSection === section.key}
            tabIndex={activeSection === section.key ? 0 : -1}
            onKeyDown={moveFocusAmongTabs}
            onClick={() => setActiveSection(section.key)}
            className={`flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition ${
              activeSection === section.key
                ? "bg-pill text-onpill font-semibold"
                : "border border-transparent text-white/60 hover:text-white hover:bg-white/8"
            }`}
          >
            {section.icon}
            {t(`scenarioDetail.page.sections.${section.key}`)}
          </button>
        ))}
      </div>

      {/* Contenu de la section active - isolé par une limite d'erreur : un crash
          de rendu (ex. visualisation clustering) n'emporte plus toute la page, et la
          rangée d'onglets reste là pour en sortir. Les onglets lourds déjà ouverts restent
          montés, cachés (KEPT_ALIVE) ; `generation` les remonte tous à la fin d'un
          pipeline, pour qu'ils relisent ce qu'il a écrit. */}
      <React.Fragment key={generation}>
        {visibleSections.map(({ key }) => {
          const open = key === activeSection;
          if (!open && !keptNow.has(key)) return null;
          return (
            <div key={key} hidden={!open} className={open ? "contents" : undefined} data-section={key}>
              {/* Hidden, a kept tab stays in the language it was shown in: it reads nothing
                  again, and pays for no summary, for a change of language nobody sees. */}
              <HoldLanguage hold={!open}>
                <ErrorBoundary resetKey={`${generation}:${open}`} label="scenarioDetail.page.errorBoundaryLabel">
                  {renderSection(key)}
                </ErrorBoundary>
              </HoldLanguage>
            </div>
          );
        })}
      </React.Fragment>
    </div>
    </ScenarioCountsContext.Provider>
    </ScenarioResourceContext.Provider>
    </CrossEncoderContext.Provider>
  );
}
