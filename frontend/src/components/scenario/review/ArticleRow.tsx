// One article of the corpus list, folded or open, with its scores and the reviewer's decision.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { useCanWrite } from "../../../lib/access";
import { decisionsShownIn, useScreeningMode } from "../../../lib/screeningMode";
import { useCrossEncoderOn } from "../../../lib/crossEncoder";
import { useAction } from "../../../lib/useAction";
import { ActionError } from "../../ActionError";
import {
  ChevronDown, ChevronUp, ExternalLink, Globe, CheckCircle2, AlertCircle, Microscope, Loader2, Network,
} from "lucide-react";
import {
  fetchDocumentDetail, screenArticle, fetchArticlePico, type CorpusArticle, type PicoData,
} from "../../../lib/api";
import { MoreList } from "../shared";
import { ArticleIdChip } from "../../ArticleIdChip";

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
  onShowNeighbours,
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
  /** "Neighbours": the nearest articles of this one in the scenario (api/neighbours.py),
      in a drawer the corpus section opens. Receives the article's id. */
  onShowNeighbours?: (articleId: number) => void;
}) {
  const { t } = useI18n();
  // A decision is taken where the review takes them: not in step 2 of the seven-step review,
  // which only reads the records (lib/screeningMode.ts).
  const mayWrite = useCanWrite();
  const { mode } = useScreeningMode();
  const mayDecide = mayWrite && decisionsShownIn(mode);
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
            {/* The ID of every LiteRev export: the row of the cluster or corpus workbook. */}
            <ArticleIdChip id={article.id} />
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
            {/* A language other than English, and how it is known: given by the source, or
                read in the title and abstract (api/languages.py). */}
            {article.language_iso && article.language_iso !== "en" && (
              <span className="rounded-full bg-white/5 border border-white/15 px-2 py-0.5 text-[9px] text-white/60 font-mono uppercase"
                    title={t(article.language_source === "detected"
                      ? "scenarioDetail.articleRow.languageDetected"
                      : "scenarioDetail.articleRow.languageGiven").replace("{lang}", article.language_iso)}>
                {article.language_iso}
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
        {onShowNeighbours && (
          <button type="button" onClick={e => { e.stopPropagation(); onShowNeighbours(article.id); }}
            className="mt-0.5 inline-flex shrink-0 items-center gap-1 rounded-md border border-white/10 px-1.5 py-0.5 text-[10px] text-white/60 hover:bg-white/8 hover:text-white transition"
            title={t("scenarioDetail.neighbours.showNeighboursOf").replace("{title}", article.title)}
            aria-label={t("scenarioDetail.neighbours.showNeighboursOf").replace("{title}", article.title)}>
            <Network size={11} aria-hidden="true" />{t("scenarioDetail.neighbours.showNeighbours")}
          </button>
        )}
        <button type="button" className="text-faint hover:text-white shrink-0 mt-1"
          aria-expanded={isExpanded} aria-controls={isExpanded ? detailsId : undefined}
          aria-label={t(isExpanded ? "a11y.collapseArticle" : "a11y.expandArticle").replace("{title}", article.title)}>
          {isExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
        </button>
      </div>

      {isExpanded && (
        <div id={detailsId} className="border-t border-white/5 bg-white/1 p-4 text-xs space-y-4">
          {/* Screening PRISMA : Interface avancée. A key that only reads does not see the
              decision it would be refused; the status badge above still says where it stands. */}
          {mayDecide && (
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
          )}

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
