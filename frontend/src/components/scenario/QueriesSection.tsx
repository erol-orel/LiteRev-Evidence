// The strategy tab of the scenario page: the query, what each source received of it, and
// the live search.
import React, { useState, useEffect, useCallback, useMemo } from "react";
import { SourcePlanPanel } from "../SourcePlanPanel";
import { SourceQueryTable } from "../SourceQueryTable";
import { useI18n } from "../../i18n/LanguageProvider";
import { useCrossEncoderOn } from "../../lib/crossEncoder";
import {
  Brain, ChevronDown, ChevronUp, ExternalLink, Layers, MessageSquare, Search, Terminal, Globe,
  Loader2,
} from "lucide-react";
import {
  errorText, searchLive, ingestLiveRecords, getSearchStrategy, type LiveSearchResult,
  type LiveSearchResponse, type SearchStrategy, type ScenarioDetail, isUserScenario,
  fetchSourceQueryPlan, putSearchStrategy, putScoringQuestion, rerunScenarioSource,
  type SourceQueryPlan, type SavedSearchStrategy, type SavedScoringQuestion,
} from "../../lib/api";
import { useCanWrite } from "../../lib/access";
import { SectionHeader } from "./shared";
import { DEFAULT_SIMILARITY_THRESHOLD } from "./sharedValues";

// ─── Section: Queries ─────────────────────────────────────────────────────────

/** Ce que le panneau « recherche en direct » rapatrie de chaque source : un aperçu, pas
 *  le corpus (que la recherche construit, elle, jusqu'au plafond de l'application). */
const LIVE_PANEL_PER_SOURCE = 50;

export function QueriesSection({ detail, scenarioId }: { detail: ScenarioDetail; scenarioId: string }) {
  const { t } = useI18n();
  // Adding the records a live search found writes on this scenario: never for a read-only key.
  const mayWrite = useCanWrite();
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
                {liveData.new_count > 0 && mayWrite && (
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
