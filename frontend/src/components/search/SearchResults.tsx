// The list of the search page once a search has answered: its counts and sources, the sort,
// the pages, the save dialog and the article opened beside the list. Cut from App.tsx (WP-37),
// the JSX verbatim; the state stays in App and comes in as props.
import { useState, type Dispatch, type SetStateAction } from "react";
import { AlertTriangle, BookOpen, Download, ExternalLink, RefreshCw } from "lucide-react";
import { ActionError } from "../ActionError";
import { ErrorBoundary } from "../ErrorBoundary";
import { ArticleIdChip } from "../ArticleIdChip";
import { SearchRerankChip, SearchRerankNotice } from "../SearchRerank";
import { useI18n } from "../../i18n/LanguageProvider";
import {
  downloadBlob, exportRelevantArticles, exportScenarioCorpus, RELEVANT_EXPORT_FORMATS,
  type RelevantExportFormat,
} from "../../lib/api";
import { searchScoreTooltip } from "../../lib/crossEncoder";
import type { Action } from "../../lib/useAction";
import type { DetailView, SearchResult, SearchSort } from "../../types/search";

/** L'export de la page de recherche, fait par le SERVEUR : le jeu entier, pas les 200
 *  lignes de l'aperçu (l'ancien CSV/JSON n'exportait qu'elles, avec cinq colonnes héritées
 *  toujours vides). Deux jeux : les pertinents, que lisent les analyses, ou tout le
 *  corpus trouvé. Les six formats et les colonnes des exports du scénario. */
function SearchExportMenu({ scenarioId, relevant, total }: {
  scenarioId: string | null; relevant: number | null; total: number;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const go = async (choice: string) => {
    const [scope, format] = choice.split(":") as ["relevant" | "corpus", RelevantExportFormat];
    if (!scenarioId || !format) return;
    setBusy(true); setFailed(false);
    try {
      const { blob, filename } = scope === "corpus"
        ? await exportScenarioCorpus(scenarioId, format)
        : await exportRelevantArticles(scenarioId, format);
      downloadBlob(blob, filename);
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  const fmt = (n: number | null) => (n == null ? "?" : n.toLocaleString());
  return (
    <span className="flex items-center gap-1.5" title={t("search.exportTitle")}>
      {busy ? <RefreshCw size={12} className="animate-spin text-forest-300" /> : <Download size={12} className="text-forest-300" />}
      <select value="" disabled={busy || !scenarioId} aria-label={t("search.exportTitle")}
        onChange={(e) => { if (e.target.value) void go(e.target.value); }}
        className="rounded-xl border border-white/10 bg-forest-950/80 px-2 py-1.5 text-xs text-forest-300 transition hover:border-white/20 focus:outline-none disabled:opacity-40">
        <option value="">{busy ? t("scenarioDetail.corpus.exporting") : t("search.exportPlaceholder")}</option>
        <optgroup label={t("search.exportRelevantGroup").replace("{n}", fmt(relevant))}>
          {RELEVANT_EXPORT_FORMATS.map((f) => (
            <option key={`relevant-${f}`} value={`relevant:${f}`}>{t(`scenarioDetail.corpus.exportFormats.${f}`)}</option>
          ))}
        </optgroup>
        <optgroup label={t("search.exportCorpusGroup").replace("{n}", fmt(total))}>
          {RELEVANT_EXPORT_FORMATS.map((f) => (
            <option key={`corpus-${f}`} value={`corpus:${f}`}>{t(`scenarioDetail.corpus.exportFormats.${f}`)}</option>
          ))}
        </optgroup>
      </select>
      {failed && <span className="text-[10px] text-rose-300">{t("scenarioDetail.corpus.exportFailed")}</span>}
    </span>
  );
}

export interface SearchResultsProps {
  crossEncoderOn: boolean;
  query: string;
  detailLoading: boolean;
  selectedResult: SearchResult | null;
  page: number;
  setPage: Dispatch<SetStateAction<number>>;
  saveSearchName: string;
  setSaveSearchName: Dispatch<SetStateAction<string>>;
  setShowSaveDialog: Dispatch<SetStateAction<boolean>>;
  showSaveDialog: boolean;
  currentSearchSid: string | null;
  searchSourceBreakdown: Record<string, number> | null;
  searchTotalMatching: number | null;
  searchRelevantCount: number | null;
  searchRerank: "running" | "ready" | "lost" | null;
  setSearchRerank: Dispatch<SetStateAction<"running" | "ready" | "lost" | null>>;
  searchFulltextDocs: number | null;
  searchAbstractDocs: number | null;
  searchLiveNewCount: number | null;
  searchScoreType: string | null;
  liveRefreshing: boolean;
  refreshLabel: string | null;
  searchUnranked: string | null;
  sortBy: SearchSort;
  setSortBy: Dispatch<SetStateAction<SearchSort>>;
  reloadSearchTop: (sid: string) => Promise<void>;
  dedupedResults: SearchResult[];
  uniqueDocCount: number;
  totalPages: number;
  pagedResults: SearchResult[];
  loadDocumentDetail: (result: SearchResult) => Promise<void>;
  saveAction: Action<[], void>;
  closeSaveDialog: () => void;
  detailView: DetailView | null;
}

export function SearchResults(props: SearchResultsProps) {
  const { t } = useI18n();
  const {
    crossEncoderOn, query, detailLoading, selectedResult, page, setPage, saveSearchName,
    setSaveSearchName, setShowSaveDialog, showSaveDialog, currentSearchSid, searchSourceBreakdown,
    searchTotalMatching, searchRelevantCount, searchRerank, setSearchRerank, searchFulltextDocs,
    searchAbstractDocs, searchLiveNewCount, searchScoreType, liveRefreshing, refreshLabel,
    searchUnranked, sortBy, setSortBy, reloadSearchTop, dedupedResults, uniqueDocCount, totalPages,
    pagedResults, loadDocumentDetail, saveAction, closeSaveDialog, detailView,
  } = props;
  return (
                <>
                  <div className="flex items-center justify-between">
                    <div className="space-y-1">
                      <p className="text-sm text-forest-400">
                        {(() => {
                          // corpus.total inclut déjà les références live : pas d'addition.
                          const total = searchTotalMatching ?? uniqueDocCount;
                          return (
                            <>
                              {/* Le corpus ENTIER, sans « pertinents » : ce mot comptait
                                  tout ce que la recherche a trouvé. Les pertinents ont leur
                                  propre ligne, juste dessous. */}
                              <span className="font-semibold text-white">{total.toLocaleString()}</span>{" "}
                              {total > 1 ? t("search.documents") : t("search.document")}
                              {" "}· {totalPages > 1 ? `${t("search.page")} ${page}/${totalPages}` : t("search.onePage")}
                              {/* La liste est un aperçu : les premiers dans l'ordre choisi.
                                  Elle disait aussi que « toutes les analyses » utilisent
                                  les {total} : elles lisent les pertinents (ligne suivante). */}
                              {total > dedupedResults.length && (
                                <span className="text-forest-500"> · {t("search.topShown")
                                  .replace("{n}", dedupedResults.length.toLocaleString())
                                  .replace("{total}", total.toLocaleString())}</span>
                              )}
                            </>
                          );
                        })()}
                      </p>
                      {searchRelevantCount != null && !searchUnranked && (
                        <p className="text-xs text-forest-400">
                          {t("search.relevantCount").replace("{n}", searchRelevantCount.toLocaleString())}
                        </p>
                      )}
                      {/* Le rerank tournait encore à l'affichage : l'ordre est provisoire,
                          et le classement affiné est proposé quand il est prêt. Rien
                          tant que le cross-encoder est éteint. */}
                      <SearchRerankNotice
                        on={crossEncoderOn} state={searchRerank}
                        onReload={currentSearchSid ? () => {
                          reloadSearchTop(currentSearchSid)
                            .then(() => { setSearchRerank(null); setPage(1); })
                            .catch(() => { /* le bouton reste, on peut réessayer */ });
                        } : undefined} />
                      {liveRefreshing && (
                        <p className="flex items-center gap-2 text-xs text-emerald-300/80">
                          <span className="h-3 w-3 animate-spin rounded-full border-2 border-emerald-300/30 border-t-emerald-300" />
                          {refreshLabel ?? t("search.refreshingResults")}
                        </p>
                      )}
                      {/* Corpus construit mais NON classé : dire que l'ordre affiché n'est
                          pas un ordre de pertinence vaut mieux que le laisser croire. */}
                      {searchUnranked && (
                        <p className="flex items-start gap-2 rounded-lg border border-gold-500/30 bg-gold-500/10 px-3 py-2 text-xs text-gold-200">
                          <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                          <span>{searchUnranked}</span>
                        </p>
                      )}
                      {searchSourceBreakdown && Object.keys(searchSourceBreakdown).length > 0 && (() => {
                        const localEntries = Object.entries(searchSourceBreakdown).filter(([k]) => !k.endsWith(" (live)"));
                        const liveEntries = Object.entries(searchSourceBreakdown).filter(([k]) => k.endsWith(" (live)"));
                        return (
                          <>
                            {localEntries.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[10px] text-faint uppercase tracking-wider">{t("search.localBase")}</span>
                                {localEntries.map(([src, count]) => (
                                  <span key={src} className="rounded-lg border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-white/50">
                                    {src}: <span className="font-semibold text-white/70">{count}</span>
                                  </span>
                                ))}
                              </div>
                            )}
                            {liveEntries.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-[10px] text-emerald-500/60 uppercase tracking-wider">{t("search.liveApi")}</span>
                                {liveEntries.map(([src, count]) => (
                                  <span key={src} className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 px-2 py-0.5 text-xs text-emerald-400/70">
                                    {src.replace(" (live)", "")}: <span className="font-semibold text-emerald-300">{count}</span>
                                  </span>
                                ))}
                                {searchLiveNewCount != null && searchLiveNewCount > 0 && (
                                  <span className="text-[10px] text-emerald-500/50">+{searchLiveNewCount} {t("search.newReferences")}</span>
                                )}
                              </div>
                            )}
                          </>
                        );
                      })()}
                      {(searchFulltextDocs != null || searchAbstractDocs != null) && (
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-[10px] text-faint uppercase tracking-wider">{t("search.content")}</span>
                          <span className="rounded-lg border border-brand-500/20 bg-brand-500/10 px-2 py-0.5 text-xs text-brand-300">
                            {t("search.fulltext")} <span className="font-semibold">{(searchFulltextDocs ?? 0).toLocaleString()}</span>
                          </span>
                          <span className="rounded-lg border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-white/50">
                            {t("search.abstractOnly")} <span className="font-semibold text-white/70">{(searchAbstractDocs ?? 0).toLocaleString()}</span>
                          </span>
                        </div>
                      )}
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => setShowSaveDialog(true)}
                        className="flex items-center gap-1.5 rounded-xl border border-gold-400/40 bg-gold-500/10 px-3 py-1.5 text-xs text-gold-300 transition hover:border-gold-400/70 hover:bg-gold-500/20"
                        title={t("search.saveAsScenarioTooltip")}
                      >
                        <BookOpen size={12} />
                        {t("search.saveAsScenario")}
                      </button>
                      <SearchExportMenu scenarioId={currentSearchSid} relevant={searchUnranked ? null : searchRelevantCount}
                        total={searchTotalMatching ?? uniqueDocCount} />
                    </div>
                  </div>

                  {/* Modal de sauvegarde comme scénario */}
                  {showSaveDialog && (
                    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm">
                      <div role="dialog" aria-modal="true" aria-labelledby="save-dialog-title" aria-describedby="save-dialog-desc"
                        className="w-full max-w-md rounded-3xl border border-gold-400/30 bg-[rgb(var(--surface))] p-6 shadow-2xl">
                        <h3 id="save-dialog-title" className="text-lg font-bold text-white mb-1">{t("search.saveAsScenario")}</h3>
                        <p id="save-dialog-desc" className="text-sm text-white/60 mb-4">{t("search.saveDialogDesc")}</p>
                        <input
                          type="text"
                          value={saveSearchName}
                          onChange={e => setSaveSearchName(e.target.value)}
                          onKeyDown={e => { if (e.key === "Enter") void saveAction.run(); }}
                          placeholder={query}
                          aria-labelledby="save-dialog-title"
                          className="w-full rounded-2xl border border-white/10 bg-forest-950/80 px-4 py-3 text-white outline-none placeholder:text-forest-500 focus:border-gold-400 mb-4"
                          // The dialog was just opened to type this name: the focus goes there.
                          // eslint-disable-next-line jsx-a11y/no-autofocus
                          autoFocus
                        />
                        <ActionError error={saveAction.error} className="mb-3 block" />
                        <div className="flex gap-3 justify-end">
                          <button
                            type="button"
                            onClick={closeSaveDialog}
                            className="rounded-xl border border-white/10 px-4 py-2 text-sm text-white/60 hover:text-white transition"
                          >
                            {t("common.cancel")}
                          </button>
                          <button
                            type="button"
                            onClick={() => void saveAction.run()}
                            disabled={saveAction.busy}
                            className="rounded-xl bg-gold-400 px-4 py-2 text-sm font-semibold text-forest-950 hover:bg-gold-300 transition disabled:opacity-60"
                          >
                            {t("search.save")}
                          </button>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Sort controls */}
                  <div className="flex flex-wrap items-center gap-2 mb-2 mt-1">
                    <span className="text-xs text-forest-500">{t("search.sortBy")}</span>
                    {([
                      ["relevance", t("search.sortRelevance")],
                      ["year_desc", t("search.sortYearDesc")],
                      ["year_asc", t("search.sortYearAsc")],
                    ] as [typeof sortBy, string][]).map(([val, label]) => (
                      <button
                        key={val}
                        type="button"
                        onClick={() => { setSortBy(val); setPage(1); }}
                        aria-pressed={sortBy === val}
                        className={`rounded-full border px-2.5 py-1 text-xs transition ${
                          sortBy === val
                            ? "border-brand-400/60 bg-brand-500/20 text-brand-300"
                            : "border-white/10 bg-white/5 text-forest-400 hover:border-white/20 hover:text-white"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>

                  {/* The list of results behind a boundary of its own: one malformed result
                      leaves the search form, the filters and the sort above it in place. */}
                  <ErrorBoundary resetKey={`${currentSearchSid ?? ""}:${page}:${sortBy}`} label="errorBoundary.resultsLabel">
                  <div className="grid gap-6 2xl:grid-cols-[minmax(0,1fr)_380px]">
                    <div className="space-y-4">
                      {pagedResults.map((result) => (
                        <article
                          key={`${result.documentId}-${result.chunkIndex}-${result.content}`}
                          className={`rounded-3xl border bg-white/5 p-5 shadow-2xl transition ${
                            selectedResult?.id === result.id
                              ? "border-brand-400/60"
                              : "border-white/10 hover:border-brand-400/40"
                          }`}
                        >
                          <div className="flex items-start justify-between gap-4">
                            <div className="min-w-0 space-y-1">
                              {/* The ID of every LiteRev export of this corpus. */}
                              <ArticleIdChip id={result.documentId} />
                              <button
                                type="button"
                                onClick={() => loadDocumentDetail(result)}
                                className="block text-left"
                              >
                                <h3 className="text-xl font-semibold text-white hover:text-brand-300">
                                  {result.title}
                                </h3>
                              </button>
                            </div>
                            {result.url && (
                              <a
                                href={result.url}
                                target="_blank"
                                rel="noopener noreferrer"
                                className="inline-flex shrink-0 items-center gap-2 rounded-xl border border-white/10 px-3 py-2 text-sm text-white/80 hover:bg-white/10"
                              >
                                {t("search.source")}
                                <ExternalLink size={14} />
                              </a>
                            )}
                          </div>

                          <div className="mt-3 flex flex-wrap gap-2 text-xs text-forest-400">
                            {/* Score sémantique (cosinus) - calculé pour TOUS les documents
                                affichés (la recherche attend la fin du scoring). */}
                            {searchScoreType && searchScoreType !== 'none' && (
                              <span className={`rounded-full px-2 py-1 ${
                                searchScoreType === 'hybrid' ? 'bg-violet-500/20 text-violet-300' :
                                searchScoreType === 'semantic' ? 'bg-blue-500/20 text-blue-300' :
                                'bg-white/5'
                              }`} title={searchScoreTooltip(crossEncoderOn, t)}>
                                {searchScoreType === 'hybrid' ? '⊕' :
                                 searchScoreType === 'semantic' ? '◎' :
                                 '≡'} {(result.score ?? 0).toFixed(3)}
                              </span>
                            )}
                            {/* Score de reranking (cross-encoder Cohere) quand présent - c'est
                                LUI qui ordonne le sous-ensemble pertinent en tête de liste
                                (échelle distincte du cosinus, d'où l'affichage des deux).
                                Rien tant que le cross-encoder est éteint. */}
                            <SearchRerankChip on={crossEncoderOn} score={result.rerankScore} />
                            {/* Décomposition (hybride uniquement : sinon redondant avec le score global) */}
                            {searchScoreType === 'hybrid' && result.semanticScore != null && (
                              <span className="rounded-full bg-blue-500/10 px-2 py-1 text-blue-300 border border-blue-500/20" title={t("search.semanticTooltip")}>
                                {t("search.semanticShort")} {(result.semanticScore).toFixed(2)}
                              </span>
                            )}
                            {searchScoreType === 'hybrid' && result.lexicalScore != null && (
                              <span className="rounded-full bg-amber-500/10 px-2 py-1 text-amber-300 border border-amber-500/20" title={t("search.lexicalTooltip")}>
                                {t("search.lexicalShort")} {(result.lexicalScore).toFixed(2)}
                              </span>
                            )}
                            {result.source && (
                              <span className="rounded-full bg-white/5 px-2 py-1">
                                {result.source}
                              </span>
                            )}
                            {result.year && (
                              <span className="rounded-full bg-white/5 px-2 py-1">
                                {result.year}
                              </span>
                            )}

                            {result.scenarioType && (
                              <span className="rounded-full bg-violet-500/10 px-2 py-1 text-violet-200">
                                {result.scenarioType}
                              </span>
                            )}
                            {result.evidenceCategory && (
                              <span className="rounded-full bg-forest-700/60 px-2 py-1 text-forest-300">
                                {result.evidenceCategory}
                              </span>
                            )}
                            {/* Badge couverture textuelle - basé sur hasFulltext
                                (présence d'un chunk plein texte), pas sur chunkType
                                qui n'est pas renseigné pour les résultats du corpus. */}
                            <span className={`rounded-full px-2 py-1 border text-[11px] font-semibold ${
                              result.hasFulltext
                                ? 'bg-brand-500/10 border-brand-500/20 text-brand-400'
                                : 'bg-forest-800/50 border-white/5 text-forest-500'
                            }`} title={result.hasFulltext ? t("search.fulltextIndexed") : t("search.titleAbstractOnly")}>
                              {result.hasFulltext ? t("search.fullTextBadge") : t("search.abstractBadge")}
                            </span>
                            {/* Provenance : récupéré en direct / nouvel ajout à ce corpus / déjà en base */}
                            {result.isLive ? (
                              <span className="rounded-full px-2 py-1 border text-[11px] bg-amber-500/10 border-amber-500/30 text-amber-300"
                                    title={t("search.liveApiBadgeTooltip")}>
                                {t("search.liveApiBadge")}
                              </span>
                            ) : result.isNew ? (
                              <span className="rounded-full px-2 py-1 border text-[11px] bg-brand-500/10 border-brand-500/30 text-brand-300"
                                    title={t("search.newBadgeTooltip")}>
                                {t("search.newBadge")}
                              </span>
                            ) : (
                              <span className="rounded-full px-2 py-1 border text-[11px] bg-emerald-500/10 border-emerald-500/20 text-emerald-300"
                                    title={t("search.localBaseBadgeTooltip")}>
                                {t("search.localBaseBadge")}
                              </span>
                            )}
                            {/* Statut d'embedding (vectorisation) */}
                            {result.isEmbedded != null && (
                              <span className={`rounded-full px-2 py-1 border text-[11px] ${
                                result.isEmbedded
                                  ? 'bg-violet-500/10 border-violet-500/20 text-violet-300'
                                  : 'bg-forest-800/50 border-white/5 text-forest-500'
                              }`} title={result.isEmbedded ? t("search.embeddedTooltip") : t("search.notEmbeddedTooltip")}>
                                {result.isEmbedded ? t("search.embedded") : t("search.notEmbedded")}
                              </span>
                            )}
                          </div>

                          <p className="mt-4 text-sm leading-6 text-white/80">
                            {result.highlight || result.content}
                          </p>
                          {/* The "Relevant / Not relevant / Uncertain" tags that stood here saved
                              nothing: a choice held in this page's memory, gone on reload, read
                              by no analysis. An article is judged on the scenario's Review tab,
                              where the decision is saved with its reason (WP-21). */}
                        </article>
                      ))}

                      {totalPages > 1 && (
                        <div className="flex items-center justify-center gap-2 pt-2">
                          <button
                            type="button"
                            disabled={page === 1}
                            onClick={() => setPage((p) => p - 1)}
                            className="rounded-xl border border-white/10 px-4 py-2 text-sm text-forest-300 transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-30"
                          >
                            {t("search.previous")}
                          </button>
                          <span className="text-sm text-forest-400">
                            {page} / {totalPages}
                          </span>
                          <button
                            type="button"
                            disabled={page === totalPages}
                            onClick={() => setPage((p) => p + 1)}
                            className="rounded-xl border border-white/10 px-4 py-2 text-sm text-forest-300 transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-30"
                          >
                            {t("search.next")}
                          </button>
                        </div>
                      )}
                    </div>

                    <aside className="2xl:sticky 2xl:top-8 2xl:self-start">
                      <div className="min-h-[220px] rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
                        {!selectedResult ? (
                          <div className="text-sm leading-6 text-forest-300">
                            {t("search.clickResult")}
                          </div>
                        ) : detailLoading ? (
                          <div className="text-sm leading-6 text-forest-300">
                            {t("search.loadingFullDocument")}
                          </div>
                        ) : (
                          <div className="space-y-5 text-sm text-white/80">
                            <div>
                              <p className="flex items-center gap-2 text-xs uppercase tracking-[0.2em] text-brand-300">
                                {t("search.selectedArticleDetail")}
                                <ArticleIdChip id={selectedResult.documentId} className="normal-case tracking-normal" />
                              </p>
                              <h2 className="mt-2 text-xl font-semibold text-white">
                                {detailView?.title}
                              </h2>
                            </div>

                            {detailView?.url && (
                              <div>
                                <a
                                  href={detailView.url}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="inline-flex items-center gap-2 rounded-xl border border-white/10 px-3 py-2 text-sm text-white/80 hover:bg-white/10"
                                >
                                  {t("search.openSource")}
                                  <ExternalLink size={16} />
                                </a>
                              </div>
                            )}

                            <section>
                              <h3 className="mb-2 font-medium text-white">{t("search.excerpt")}</h3>
                              <p className="rounded-2xl border border-white/10 bg-white/5 p-4 leading-6">
                                {detailView?.excerpt || "-"}
                              </p>
                            </section>

                            <section>
                              <h3 className="mb-2 font-medium text-white">{t("search.abstract")}</h3>
                              <p className="rounded-2xl border border-white/10 bg-white/5 p-4 leading-6">
                                {detailView?.abstract || "-"}
                              </p>
                            </section>

                            <section>
                              <h3 className="mb-2 font-medium text-white">{t("search.metadata")}</h3>
                              <dl className="grid grid-cols-1 gap-3 rounded-2xl border border-white/10 bg-white/5 p-4">
                                {/* Recentré « santé publique » : type d'article + devis
                                    normalisés, condition, zone/pays, niveau de preuve, puis
                                    bibliographie (auteurs, revue, année, source, DOI). Retirés :
                                    ids internes (ID, external id, projet, chunks) et le champ
                                    Scénario (orienté urgence/EMS). */}
                                <div><dt className="text-forest-400">{t("search.metaType")}</dt><dd>{detailView?.articleType}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaStudyDesign")}</dt><dd>{detailView?.studyDesign}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaDisease")}</dt><dd>{detailView?.disease}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaGeography")}</dt><dd>{detailView?.geography}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaCountry")}</dt><dd>{detailView?.country}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaEvidence")}</dt><dd>{detailView?.evidence}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaAuthors")}</dt><dd>{detailView?.authors}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaJournal")}</dt><dd>{detailView?.journal}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaYear")}</dt><dd>{detailView?.year}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaSource")}</dt><dd>{detailView?.source}</dd></div>
                                <div><dt className="text-forest-400">{t("search.metaDoi")}</dt><dd>{detailView?.doi && detailView.doi !== "-" ? <a href={`https://doi.org/${detailView.doi}`} target="_blank" rel="noopener noreferrer" className="text-brand-300 hover:underline">{detailView.doi}</a> : "-"}</dd></div>
                              </dl>
                            </section>
                          </div>
                        )}
                      </div>
                    </aside>
                  </div>
                  </ErrorBoundary>
                </>
  );
}
