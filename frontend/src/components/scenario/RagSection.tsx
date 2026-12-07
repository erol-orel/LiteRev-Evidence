// The assistant tab of the scenario page: questions answered over the corpus, and their history.
import { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { useEmbeddingStatus } from "../useEmbeddingStatus";
import { indexingCoverage, indexingPending } from "../../lib/embeddingStatus";
import { useI18n } from "../../i18n/LanguageProvider";
import { DATE_TIME, formatDate } from "../../lib/formatDate";
import { ChevronDown, ChevronUp, MessageSquare, Clock, CheckCircle2, Loader2 } from "lucide-react";
import {
  askScenarioRagStreamFiltered, type RagMeta, exportArticleIds, type ScenarioDetail,
  type ScenarioRagResponse, fetchScenarioQuestions, fetchScenarioQuestionsUpTo,
  saveScenarioQuestion, deleteScenarioQuestion, decideQuestionProposal, questionExportUrl,
  type ScenarioQuestionsPage,
} from "../../lib/api";
import { KeyedDownloadLink } from "../KeyedDownloadLink";
import { ErrorBox, SectionHeader, SubsetExportMenu } from "./shared";
import { ArticleIdChip } from "../ArticleIdChip";
import { CostHint } from "../CostHint";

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
      {/* One model call per question. */}
      <CostHint kind="assistant" calls={1} className="block text-right" />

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
                      <span className="flex items-center gap-1.5">
                        <span className="rounded bg-brand-500/10 border border-brand-500/20 px-1.5 py-0.5 text-[9px] text-brand-300 font-mono">
                          {t("scenarioDetail.rag.sourceLabel")} {i + 1}
                        </span>
                        <ArticleIdChip id={src.document_id} />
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
