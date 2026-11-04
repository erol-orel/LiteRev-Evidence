/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
import React, { useState, useEffect, useLayoutEffect, useCallback, useRef, useMemo } from "react";
import { ErrorBoundary } from "./ErrorBoundary";
import { ReadinessStrip } from "./ReadinessStrip";
import { useEmbeddingStatus } from "./useEmbeddingStatus";
import { indexingCoverage, indexingPending } from "../lib/embeddingStatus";
import { SourcePlanPanel } from "./SourcePlanPanel";
import { SourceQueryTable } from "./SourceQueryTable";
import { HoldLanguage, useI18n } from "../i18n/LanguageProvider";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { CrossEncoderContext, crossEncoderOnIn, useCrossEncoderOn } from "../lib/crossEncoder";
import { useAction } from "../lib/useAction";
import { moveFocusAmongTabs } from "../lib/a11y";
import { ActionError } from "./ActionError";
import {
  ArrowLeft, Brain, ChevronDown, ChevronUp, Database, ExternalLink, FileText, Layers,
  MessageSquare, Clock, RefreshCw, RotateCcw, Search, Terminal, Zap, AlertTriangle, Radio, Globe,
  CheckCircle2, AlertCircle, Info, Microscope, Loader2, BookOpen, Bell, Rss,
} from "lucide-react";
import {
  fetchScenarioDetail, errorText, patchUserScenario, askScenarioRagStreamFiltered, type RagMeta,
  exportArticleIds, subscribeAlerts, triggerLivingReview, startEnrichmentBatch,
  fetchEnrichmentJobs, type EnrichmentJob, type EnrichmentKind, fetchEnrichmentStatus, hasApiKey,
  searchLive, ingestLiveRecords, getSearchStrategy, type LiveSearchResult, type LiveSearchResponse,
  type SearchStrategy, type EnrichmentStatus, type EnrichmentScope, type ScenarioCapability,
  type ScenarioKind, type ScenarioDetail, type ScenarioRagResponse, isUserScenario,
  fetchSituationReports, fetchReliefWebStatus, type SituationReport, type SituationReportsPage,
  type ReliefWebStatus, fetchScenarioQuestions, fetchScenarioQuestionsUpTo, saveScenarioQuestion,
  deleteScenarioQuestion, decideQuestionProposal, questionExportUrl, type ScenarioQuestionsPage,
  fetchSourceQueryPlan, putSearchStrategy, putScoringQuestion, rerunScenarioSource,
  type SourceQueryPlan, type SavedSearchStrategy, type SavedScoringQuestion,
} from "../lib/api";
import { pollJob, type PollHandle } from "../lib/poll";
import { GLOBAL_KEY, ResourceCache, ScenarioResourceContext } from "../lib/scenarioResource";
import { ScenarioCountsContext, useCountsPoll, useScenarioCounts } from "../lib/scenarioCounts";
import { KeyedDownloadLink } from "./KeyedDownloadLink";
import { ErrorBox, LoadingSpinner, MoreList, SectionHeader, SubsetExportMenu } from "./scenario/shared";
import { DEFAULT_SIMILARITY_THRESHOLD } from "./scenario/sharedValues";
import { ReviewTab } from "./scenario/review/ReviewTab";
import { EvidenceTab } from "./scenario/evidence/EvidenceTab";
import { VizTab } from "./scenario/viz/VizTab";
import { VariablesModelTab } from "./scenario/model/VariablesModelTab";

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
