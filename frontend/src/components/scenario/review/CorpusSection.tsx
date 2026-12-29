// The corpus of a scenario: its list, search, filters and pages, the papers added by hand
// and the decisions imported from another review. The concept filter (ConceptFilter.tsx) can
// be set from the concept map, which asks for it through the page (lib/corpusConcepts.ts).
import { ImportSourceFields } from "../ImportSourceFields";
import { EMPTY_IMPORT_SOURCE, type ImportSource } from "../importSource";
import React, { useState, useEffect, useCallback, useRef, useMemo } from "react";
import { useScoresStatus } from "../../useEmbeddingStatus";
import { pagerItems } from "../../../lib/pager";
import { useI18n } from "../../../i18n/LanguageProvider";
import { useCrossEncoderOn } from "../../../lib/crossEncoder";
import {
  Database, FileText, Search, AlertTriangle, Globe, Upload, CheckCircle2, Loader2,
  Table2, ClipboardList, X, Plus,
} from "lucide-react";
import {
  errorText, fetchScenarioCorpus, replaceCorpusPage, importDecisions, previewDecisions,
  undoDecisionImport, uploadScenarioPapers, type ImportDecisionsReport, type ImportDecisionsResult,
  type UploadPapersReport, getRerankStatus, exportRelevantArticles, type ScenarioCorpus,
  type CorpusCounts, fetchCorpusFacets, listBulkExclusions, NO_CORPUS_FILTER,
  type BulkExclusionAction, type CorpusFacets, type CorpusFilterState, screeningDecisionsExportUrl,
  type CorpusConceptFilter, exportArticleIds, fetchCorpusIds, includedStudiesExportUrl,
  RELEVANT_EXPORT_FORMATS,
} from "../../../lib/api";
import { pollJob } from "../../../lib/poll";
import { relevantFormula } from "../../../lib/extractionProgress";
import { useResourceCache } from "../../../lib/scenarioResource";
import { scoresWrittenMark } from "../../../lib/scoresWritten";
import { ErrorBox, LoadingSpinner, SectionHeader, SubsetExportMenu } from "../shared";
import { corpusKey, DEFAULT_SIMILARITY_THRESHOLD } from "../sharedValues";
import { ArticleRow } from "./ArticleRow";
import { ArticleNeighboursDrawer } from "../NeighbourList";
import { ArticleIdChip } from "../../ArticleIdChip";
import { BulkExclusionBar, CorpusFilterBar, RelevanceExplanation } from "./CorpusFilters";
import { PrescreenPanel } from "./Eligibility";
import { decisionsShownIn, useScreeningMode } from "../../../lib/screeningMode";
import { useExpertMode } from "../../../lib/expertMode";
import { corpusFilterQuery, hasCorpusFilter } from "../../../lib/corpusFilters";
import { NO_CONCEPT_FILTER, conceptFilterQuery, useCorpusNav } from "../../../lib/corpusConcepts";
import { ConceptFilterBar } from "./ConceptFilter";

// ─── Section: Corpus ──────────────────────────────────────────────────────────

// Taille de page de la liste d'articles. Le corpus d'un scénario peut dépasser
// 25 000 articles (avec résumés) : tout charger en UNE requête pesait des dizaines
// de Mo, prenait des secondes côté serveur et se soldait par « Failed to fetch »
// dès que la connexion était coupée (redémarrage de l'API pendant un déploiement,
// délai dépassé). Les compteurs et distributions restent calculés sur le corpus
// ENTIER par le serveur ; seule la liste est paginée.
//
// Pages of 25, one at a time, with a pager (Lot C, 10 December 2026). The list grew by 200
// rows at each "load more": a page of 22,000 px where the decision to take was lost.
const CORPUS_PAGE_SIZE = 25;
// La liste n'affiche qu'un extrait du résumé ; le résumé entier est lu au dépliage
// (/documents/{id}) quand l'extrait a été coupé. 200 résumés entiers pesaient 650 Ko
// à chaque ouverture de la page, pour un texte que personne ne lisait replié.
const ABSTRACT_EXCERPT_CHARS = 600;
/** The read of page `p` (0 first) of the list. */
const pageOpts = (p: number) => ({ limit: CORPUS_PAGE_SIZE, offset: p * CORPUS_PAGE_SIZE });
// While a scoring pass runs, its light status is read this often (`pollJob`).
const CORPUS_SCORING_POLL_MS = 4000;
// The pause in typing (or in moving the threshold slider) after which the list is read.
const CORPUS_SEARCH_DEBOUNCE_MS = 300;
// While the languages of the corpus are being determined, the filters' counts are read this often.
const FACETS_CLASSIFYING_POLL_MS = 10000;

/** "Export…" select: the relevant articles (the evidence set the analyses read, screened or
 *  not) as csv, xlsx, ris, bibtex, json or md; the studies included at the last screening stage
 *  reached, the review's table of included studies, in the same formats; and each reviewer's
 *  decisions (CSV or XLSX, reviewers coded). Each group's label says what its files are. */
export function RelevantExportMenu({ scenarioId, threshold }: { scenarioId: string; threshold?: number }) {
  const { t } = useI18n();
  return (
    <SubsetExportMenu
      title={t("scenarioDetail.corpus.exportRelevant")}
      // Le seuil EN COURS (curseur), pas celui enregistré : sinon le fichier décrivait un
      // autre corpus que le compteur affiché juste à côté.
      run={format => exportRelevantArticles(scenarioId, format, { threshold })}
      formatsLabel={t("scenarioDetail.corpus.exportRelevantGroup")}
      extras={[{
        label: t("scenarioDetail.corpus.exportIncludedGroup"),
        items: RELEVANT_EXPORT_FORMATS.map(f => ({
          key: `included-studies-${f}`, label: t(`scenarioDetail.corpus.exportFormats.${f}`),
          href: includedStudiesExportUrl(scenarioId, f),
        })),
      }, {
        label: t("scenarioDetail.decisionsExport.note"),
        items: (["csv", "xlsx"] as const).map(f => ({
          key: `screening-decisions-${f}`, label: t(`scenarioDetail.decisionsExport.${f}`),
          href: screeningDecisionsExportUrl(scenarioId, f),
        })),
      }]}
    />
  );
}

/** "Export the N papers listed": every record of the filtered view, all its pages, in its
 *  order, read by its ids (`fetchCorpusIds`) and exported by them (POST .../articles/export).
 *  Beyond what one export by ids takes, it says so instead of exporting a part. */
function ListedExportMenu({ scenarioId, n, search, threshold }: {
  scenarioId: string;
  n: number;
  search: Parameters<typeof fetchCorpusIds>[1];
  threshold?: number;
}) {
  const { t } = useI18n();
  const [max, setMax] = useState<number | null>(null);
  const tooMany = max != null && n > max;
  return (
    <span className="flex items-center gap-2">
      <SubsetExportMenu
        title={t("scenarioDetail.corpus.exportListed").replace("{n}", n.toLocaleString())}
        disabled={n === 0 || tooMany}
        run={async (format) => {
          const got = await fetchCorpusIds(scenarioId, { ...search, ...(threshold != null ? { threshold } : {}) });
          if (got.truncated) {
            setMax(got.max);
            throw new Error("too many records listed");
          }
          return exportArticleIds(scenarioId, got.ids, format, { label: "corpus-filtered" });
        }}
      />
      {tooMany && (
        <span className="text-[10px] text-gold-300">
          {t("scenarioDetail.corpus.exportListedTooMany").replace("{max}", (max ?? 0).toLocaleString())}
        </span>
      )}
    </span>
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
  const [source, setSource] = useState<ImportSource>(EMPTY_IMPORT_SOURCE);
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
      const r = await uploadScenarioPapers(scenarioId, files, include, source);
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
        <button type="button" onClick={submit} disabled={busy || files.length === 0 || (source.origin !== null && !source.name.trim())}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/15 px-3 py-1.5 text-[11px] font-semibold text-brand-200 hover:bg-brand-500/25 transition disabled:opacity-50">
          {busy ? <Loader2 size={11} className="animate-spin" /> : <Plus size={11} />}
          {busy ? t("scenarioDetail.corpus.addPapersBusy")
                : fmt("scenarioDetail.corpus.addPapersSubmit", { n: files.length })}
        </button>
      </div>
      <ImportSourceFields value={source} onChange={setSource} />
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
          {(report.totals.shared_text_kept ?? 0) > 0 && (
            <p className="text-white/55">{fmt("scenarioDetail.corpus.addPapersSharedTextKept", { n: report.totals.shared_text_kept ?? 0 })}</p>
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
                  <ArticleIdChip id={a.id} />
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
  const [undone, setUndone] = useState<{ n: number; kept: number } | null>(null);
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
      setUndone({ n: r.restored, kept: r.kept ?? 0 }); setResult(null); onApplied();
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
      {undone != null && <p className="text-[11px] text-brand-300">{fmt("importUndone", { n: undone.n })}</p>}
      {undone != null && undone.kept > 0 && <p className="text-[11px] text-white/55">{fmt("importUndoneKept", { n: undone.kept })}</p>}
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
                <li key={r.id ?? r.title} className="flex items-start gap-1.5">
                  <ArticleIdChip id={r.id} />
                  <span>{r.title} <span className="text-faint">({r.current_status} → {r.decision})</span></span>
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

function Pager({ page, pages, busy, onGo }: { page: number; pages: number; busy: boolean; onGo: (p: number) => void }) {
  const { t } = useI18n();
  const btn = "min-w-7 rounded-lg border px-2 py-1 text-[11px] transition disabled:opacity-40";
  return (
    <nav aria-label={t("scenarioDetail.corpus.pagesLabel")} className="flex flex-wrap items-center gap-1" data-testid="corpus-pager">
      <button type="button" onClick={() => onGo(page - 1)} disabled={busy || page === 0}
        className={`${btn} border-white/10 text-white/70 hover:bg-white/8`}>
        {t("scenarioDetail.corpus.prevPage")}
      </button>
      {pagerItems(page, pages).map((p, i) => p === "gap" ? (
        <span key={`gap-${i}`} aria-hidden className="px-1 text-faint">…</span>
      ) : (
        <button key={p} type="button" onClick={() => onGo(p)} disabled={busy}
          aria-current={p === page ? "page" : undefined}
          aria-label={t("scenarioDetail.corpus.pageN").replace("{n}", String(p + 1))}
          className={`${btn} ${p === page ? "border-transparent bg-pill text-onpill font-semibold" : "border-white/10 text-white/70 hover:bg-white/8"}`}>
          {p + 1}
        </button>
      ))}
      <button type="button" onClick={() => onGo(page + 1)} disabled={busy || page >= pages - 1}
        className={`${btn} border-white/10 text-white/70 hover:bg-white/8`}>
        {busy ? <Loader2 size={11} className="inline animate-spin" /> : t("scenarioDetail.corpus.nextPage")}
      </button>
    </nav>
  );
}

export function CorpusSection({ scenarioId, threshold, counts, onUseAsThreshold, onCorpusChanged, refreshNonce }:
  { scenarioId: string; threshold?: number; counts?: CorpusCounts;
    /** Change quand des scores ont été recalculés : la liste se relit sur place, sans
        remonter la section (ce qui perdait la recherche, la page et l'article déplié). */
    refreshNonce?: number;
    onUseAsThreshold?: (kind: "similarity" | "rerank", value: number) => void;
    onCorpusChanged?: () => void }) {
  const { t } = useI18n();
  // Step 2 of the seven-step review reads the records, step 3 decides on them; the classic
  // tab does both (lib/screeningMode.ts).
  const screening = useScreeningMode();
  const decide = decisionsShownIn(screening.mode);
  // Outside the expert mode (lib/expertMode.ts), the list and what acts on it: the scores
  // card, the warning on the automatic selection, the terms between "above the threshold" and
  // "relevant", and the sources and years of the corpus are the expert's.
  const expert = useExpertMode().on;
  // Éteint, la carte des scores ne parle que du score sémantique : ni ligne de rerank, ni
  // voyant Cohere, ni « non configuré ».
  const ceOn = useCrossEncoderOn();
  // The list kept by the page for this threshold (lib/scenarioResource.ts): back on the corpus
  // within a minute, it is shown as it was left and nothing is read; later, it is shown at
  // once and read again behind it (audit A8-13).
  const resources = useResourceCache();
  // A concept map that asked, before this section was opened, for the corpus filtered by a
  // concept: the section opens on that filter, never on the whole list kept by the page.
  const nav = useCorpusNav();
  const [opened] = useState(() => nav.request);
  const [kept] = useState(() => (opened ? undefined : resources.peek<ScenarioCorpus>(corpusKey(threshold))));
  const [data, setData] = useState<ScenarioCorpus | null>(kept?.value ?? null);
  const [loading, setLoading] = useState(!kept);
  const [loadingMore, setLoadingMore] = useState(false);
  // The page of the list on screen (0 first); the reads again of "the page shown" read it.
  const [page, setPage] = useState(0);
  const pageRef = useRef(0);
  const showPage = useCallback((p: number) => { pageRef.current = p; setPage(p); }, []);
  const [pageError, setPageError] = useState<string | null>(null);
  const listTop = useRef<HTMLDivElement | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  // The article whose nearest neighbours are open in the drawer (api/neighbours.py).
  const [neighboursOf, setNeighboursOf] = useState<number | null>(null);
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
  const [relevantOnly, setRelevantOnly] = useState(opened != null);
  // The filters on a record's own properties (an abstract, its language, a full text held).
  // Les notices SANS résumé y sont une valeur : gardées au corpus, jamais pertinentes sur
  // leur score, elles attendent un relecteur qui les juge sur leur titre.
  const [filters, setFilters] = useState<CorpusFilterState>(NO_CORPUS_FILTER);
  const noAbstractOnly = filters.abstract === false;
  // The concepts the records listed carry (api/concept_table.py); the bulk exclusion and the
  // export of the list act on the same set.
  const [conceptFilter, setConceptFilter] = useState<CorpusConceptFilter>(
    () => (opened ? { concepts: opened.concepts, mode: opened.mode ?? "any" } : NO_CONCEPT_FILTER));
  const [searching, setSearching] = useState(false);
  const search = useMemo(
    () => ({ ...(query.trim() ? { q: query.trim() } : {}), ...(relevantOnly ? { relevantOnly: true } : {}),
             ...corpusFilterQuery(filters), ...conceptFilterQuery(conceptFilter) }),
    [query, relevantOnly, filters, conceptFilter]);

  const onToggleRelevant = useCallback(() => setRelevantOnly((v) => !v), []);
  const onClearSearch = useCallback(() => {
    setQuery(""); setRelevantOnly(false); setFilters(NO_CORPUS_FILTER); setConceptFilter(NO_CONCEPT_FILTER);
  }, []);

  // "Filter the corpus by this concept", asked from the concept map: the relevant papers
  // carrying it, the other filters cleared, the concept bar brought into view. A request the
  // section opened on is already applied; either way it is consumed once.
  const conceptBar = useRef<HTMLDivElement>(null);
  const applied = useRef<number | null>(opened?.nonce ?? null);
  const { request: conceptRequest, consume: consumeRequest } = nav;
  useEffect(() => {
    if (!conceptRequest) return;
    if (applied.current !== conceptRequest.nonce) {
      applied.current = conceptRequest.nonce;
      setQuery("");
      setFilters(NO_CORPUS_FILTER);
      setRelevantOnly(true);
      setConceptFilter({ concepts: conceptRequest.concepts, mode: conceptRequest.mode ?? "any" });
    }
    consumeRequest(conceptRequest.nonce);
    conceptBar.current?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [conceptRequest, consumeRequest]);

  // What each filter value counts, and what "relevant" holds, at the threshold on screen;
  // read again while the languages are being determined, and after a bulk exclusion.
  const [facets, setFacets] = useState<CorpusFacets | null>(null);
  const [facetsNonce, setFacetsNonce] = useState(0);
  useEffect(() => {
    let alive = true;
    const tid = setTimeout(() => {
      fetchCorpusFacets(scenarioId, threshold).then((f) => { if (alive) setFacets(f); }).catch(() => {});
    }, facetsNonce === 0 && facets === null ? 0 : CORPUS_SEARCH_DEBOUNCE_MS);
    return () => { alive = false; clearTimeout(tid); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId, threshold, facetsNonce]);
  const classifying = facets?.language.classifying === true;
  useEffect(() => {
    if (!classifying) return;
    const tid = setTimeout(() => setFacetsNonce((x) => x + 1), FACETS_CLASSIFYING_POLL_MS);
    return () => clearTimeout(tid);
  }, [classifying, facets]);
  // The bulk exclusions of the scenario, newest first: the last one in force can be undone.
  const [bulkActions, setBulkActions] = useState<BulkExclusionAction[]>([]);
  const [bulkNonce, setBulkNonce] = useState(0);
  useEffect(() => {
    let alive = true;
    listBulkExclusions(scenarioId).then((a) => { if (alive) setBulkActions(a); }).catch(() => {});
    return () => { alive = false; };
  }, [scenarioId, bulkNonce]);
  const lastBulk = bulkActions.find((a) => !a.undone_at && a.still_excluded > 0) ?? null;

  // Recharge la PREMIÈRE page quand le seuil (curseur) ou la recherche change, avec un
  // léger debounce pour le curseur - une position par pixel ne doit pas faire une requête
  // par pixel. The text typed is debounced by the search bar itself, which hands it over
  // once typing pauses: it is read at once.
  const firstLoad = useRef(true);
  const lastThreshold = useRef(threshold);
  // Bumped on every change of the filter (threshold, search): a page read for an older one
  // (`goToPage`, `rereadPage`) that lands after it is dropped, never merged into the new list.
  const filterSeq = useRef(0);
  useEffect(() => {
    if (firstLoad.current) { firstLoad.current = false; return; }
    filterSeq.current += 1;
    const sliding = lastThreshold.current !== threshold;
    lastThreshold.current = threshold;
    let cancelled = false;   // évite qu'une réponse lente d'un ancien état écrase un plus récent
    setSearching(true);
    const tid = setTimeout(() => {
      fetchScenarioCorpus(scenarioId, {
        limit: CORPUS_PAGE_SIZE, abstractChars: ABSTRACT_EXCERPT_CHARS,
        ...(threshold != null ? { threshold } : {}), ...search,
      })
        .then(d => { if (!cancelled) { setData(d); showPage(0); } })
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
    // Opened on a concept the map asked for: the filtered list, never the page's whole one.
    if (opening && opened) {
      setLoading(true);
      fetchScenarioCorpus(scenarioId, { ...opts, limit: CORPUS_PAGE_SIZE, ...search })
        .then((d) => { if (alive) setData(d); })
        .catch((e) => { if (alive) setError(errorText(e)); })
        .finally(() => { if (alive) setLoading(false); });
      return () => { alive = false; };
    }
    // Opened again on a list the page kept (its first page): it is on screen already. Past its
    // freshness, it is read again behind it, without a spinner.
    if (opening && kept) {
      if (kept.fresh) return;
      fetchScenarioCorpus(scenarioId, { ...opts, limit: CORPUS_PAGE_SIZE })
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
  // threshold (no search, no threshold being tried) and its first page: a decision made on a
  // row, scores read again are there when one comes back to it. `threshold` and `search` are those
  // of the read that brought `data`: both change before it does.
  useEffect(() => {
    if (!data || threshold != null || Object.keys(search).length > 0 || pageRef.current !== 0) return;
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
  // manuel. On recharge exactement la page affichée.
  // The page shown was downloaded again every 4 s whether or not a score had been
  // written, and the first failed read ended it (audit A8-10). The pass's light status is
  // read every 4 s instead (`pollJob`), and the page only when it has written scores
  // since, then once more at its end.
  const scoringMark = useRef<string | null>(null);
  useEffect(() => {
    if (!data?.rerank_running) { scoringMark.current = null; return; }
    const shown = pageOpts(pageRef.current);
    let alive = true;
    let reading = false;
    const reread = () => {
      if (reading) return;
      reading = true;
      fetchScenarioCorpus(scenarioId, { ...shown, abstractChars: ABSTRACT_EXCERPT_CHARS,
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

  // Un recalcul de scores vient de finir : relire exactement la page affichée (le
  // statut d'embedding, dont vit la carte des scores, suit `refreshNonce` de lui-même).
  // Pas de remontage : ce qui est à l'écran reste à l'écran.
  const firstNonce = useRef(true);
  useEffect(() => {
    if (firstNonce.current) { firstNonce.current = false; return; }
    fetchScenarioCorpus(scenarioId, {
      ...pageOpts(pageRef.current), abstractChars: ABSTRACT_EXCERPT_CHARS,
      ...(threshold != null ? { threshold } : {}), ...search,
    }).then(setData).catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refreshNonce]);

  // Another page of the list, in place of the one shown.
  const goToPage = (p: number) => {
    if (!data || loadingMore) return;
    setLoadingMore(true);
    setPageError(null);
    const seq = filterSeq.current;
    fetchScenarioCorpus(scenarioId, {
      ...pageOpts(p), abstractChars: ABSTRACT_EXCERPT_CHARS, pageOnly: true,
      ...(threshold != null ? { threshold } : {}), ...search,
    })
      // Une page suivante demandée avec `pageOnly` ne porte que ses articles : les
      // compteurs et les répartitions de la première restent.
      .then((next) => {
        // The filter changed while this page was read: it is a page of the old list.
        if (seq !== filterSeq.current) return;
        setData((prev) => (prev ? replaceCorpusPage(prev, next) : next));
        showPage(p);
        setExpandedId(null);
        listTop.current?.scrollIntoView?.({ block: "start" });
      })
      .catch((e) => { if (seq === filterSeq.current) setPageError(errorText(e)); })
      .finally(() => setLoadingMore(false));
  };
  // A change to the corpus (decisions imported, papers added, a bulk exclusion): the page
  // shown is read again, whole; the last one if the list no longer reaches it.
  const rereadPage = () => {
    const p = pageRef.current;
    const seq = filterSeq.current;
    const read = (q: number) => fetchScenarioCorpus(scenarioId, {
      ...pageOpts(q), abstractChars: ABSTRACT_EXCERPT_CHARS, ...(threshold != null ? { threshold } : {}), ...search });
    read(p)
      .then((d) => {
        const last = Math.max(0, Math.ceil((d.filtered_total ?? d.total) / CORPUS_PAGE_SIZE) - 1);
        if (d.articles.length > 0 || p <= last) return d;
        return read(last).then((dl) => { if (seq === filterSeq.current) showPage(last); return dl; });
      })
      .then((d) => { if (seq === filterSeq.current) setData(d); })
      .catch(() => {});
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
  const listed = data.filtered_total ?? data.total;
  const pages = Math.max(1, Math.ceil(listed / CORPUS_PAGE_SIZE));

  return (
    <div className="space-y-4">
      {/* Bannière avertissement sélection automatique */}
      {expert && <div className="rounded-2xl border border-gold-500/20 bg-gold-500/5 px-4 py-3 flex items-start gap-3">
        <AlertTriangle size={14} className="text-gold-400 shrink-0 mt-0.5" />
        <div className="text-xs text-gold-200/80 leading-relaxed">
          <strong className="text-gold-300">{t("scenarioDetail.corpus.autoSelectionTitle")}</strong>{t("scenarioDetail.corpus.autoSelectionBody1")} <strong>{t("scenarioDetail.corpus.autoSelectionBody2")}</strong> {t("scenarioDetail.corpus.autoSelectionBody3")}
        </div>
      </div>}

      {/* Scores de pertinence = le classement AFFICHÉ (calculé en ligne pendant le
          scoring). L'indexation RAG (Assistant) vit désormais dans l'onglet
          « Assistant IA », pas ici : elle n'affecte pas ce classement. Le point d'ancrage
          est toujours rendu : c'est lui qui dit quand la carte entre dans l'écran. */}
      <div ref={scoresAnchorRef} data-testid="scores-card-anchor">
      {expert && embeddingStatus && (() => {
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
    <div className={`grid grid-cols-1 gap-6 ${expert ? "lg:grid-cols-3" : ""}`}>
      {/* Liste des articles.

          `n` : LE jeu de compteurs de la page (api/scenario_store.py : scenario_counts),
          celui qu'affiche aussi le bandeau. Un seul instantané pour tous les panneaux :
          ce titre annonçait 449 articles pendant que le bandeau en annonçait 433, chacun
          ayant interrogé la base à son propre instant. À défaut (corpus ouvert seul), on
          retombe sur les compteurs que /corpus porte lui-même, issus de la même requête. */}
      <div className={`${expert ? "lg:col-span-2 " : ""}space-y-4`}>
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
              <span title={relevantFormula(n, t) ?? undefined}
                className="rounded-full bg-gold-400/10 border border-gold-400/30 px-3 py-1 text-[10px] font-semibold text-gold-300">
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
                onClick={() => setFilters((f) => ({ ...f, abstract: f.abstract === false ? null : false }))}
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
                son export, jamais devinées, et annulables. A decision, so not in step 2 of the
                seven-step review (lib/screeningMode.ts). */}
            {decide && <button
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
            </button>}
          </div>
        </div>
        {/* Step 2 of the seven-step review reads the records; their decisions are step 3's. */}
        {!decide && (
          <p className="flex flex-wrap items-center gap-2 text-[11px] text-muted" data-testid="decisions-in-screening">
            {t("scenarioDetail.steps.decisionsInScreening")}
            {screening.goToScreening && (
              <button type="button" onClick={screening.goToScreening}
                className="rounded-full border border-white/15 px-2 py-0.5 text-[10px] text-white/80 hover:bg-white/8">
                {t("scenarioDetail.steps.goToScreening")}
              </button>
            )}
          </p>
        )}
        {/* "1191 above the threshold" and "414 feed the analyses" side by side read as a
            contradiction (ISS): the terms between them, as the server counts them. */}
        {expert && n.relevant !== n.above_threshold && relevantFormula(n, t) && (
          <p className="text-[10px] text-muted" title={t("scenarioDetail.corpus.relevantFormulaHint")}
            data-testid="relevant-formula">
            {relevantFormula(n, t)}.
          </p>
        )}

        {/* What "relevant" holds: the ISS team read it as "full texts only". */}
        <RelevanceExplanation facets={facets} />

        {decide && showImport && (
          <ImportDecisionsPanel
            scenarioId={scenarioId}
            onClose={() => setShowImport(false)}
            onApplied={() => {
              rereadPage();
              setFacetsNonce((x) => x + 1);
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
              rereadPage();
              setScoresRefresh((n) => n + 1);
              setFacetsNonce((x) => x + 1);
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
          filtersOn={relevantOnly || hasCorpusFilter(filters) || conceptFilter.concepts.length > 0}
          onClear={onClearSearch} />
        {/* The filters on a record's own properties, counted, and the bulk exclusion of the
            records they hold: the same conditions on the server for both. */}
        <CorpusFilterBar facets={facets} value={filters} onChange={setFilters} />
        {/* The review's own criteria (the eligibility pre-screen): the records still to decide
            that fail one, listed by a click, then excluded by the bar below if the reviewer
            wishes. Nothing for a review created without criteria. */}
        <PrescreenPanel scenarioId={scenarioId} value={filters.eligibility ?? null}
          onPick={(c) => setFilters((f) => ({ ...f, eligibility: c }))} refreshNonce={facetsNonce}
          canExclude={decide} />
        {/* The concepts of the relevant papers, counted in SQL over all of them; the list,
            the bulk exclusion and the export below follow the concepts picked. Every scenario
            has them. */}
        <div ref={conceptBar}>
          <ConceptFilterBar scenarioId={scenarioId} threshold={threshold} value={conceptFilter}
            onChange={setConceptFilter} pending={data.concepts_pending} />
        </div>
        {/* Exactly the records listed, every page of them: offered once the list is filtered. */}
        {data.filtered_total != null && Object.keys(search).length > 0 && (
          <ListedExportMenu scenarioId={scenarioId} n={data.filtered_total} search={search} threshold={threshold} />
        )}
        {/* Offered once the counts are read: a scenario whose counts cannot be read has no
            bulk exclusion. */}
        {facets && decide && <BulkExclusionBar
          scenarioId={scenarioId}
          facets={facets}
          filters={filters}
          concepts={conceptFilter}
          last={lastBulk}
          onChanged={() => {
            rereadPage();
            setFacetsNonce((x) => x + 1);
            setBulkNonce((x) => x + 1);
            onCorpusChanged?.();
          }}
        />}
        {expert && typeof data.from_local === "number" && (
          <p className="text-[11px] text-muted"
             title={t("scenarioDetail.corpus.fromLocalTooltip")}>
            {data.from_local.toLocaleString()} {t("scenarioDetail.corpus.alreadyInLocal")} · {(data.newly_fetched ?? 0).toLocaleString()} {t("scenarioDetail.corpus.fetchedForScenario")}
          </p>
        )}
        <div className="space-y-3 scroll-mt-4" ref={listTop}>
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
              onShowNeighbours={setNeighboursOf}
            />
          )) : (
            <p className="text-xs text-faint italic">{t("scenarioDetail.corpus.noArticles")}</p>
          )}
          {data.articles.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 pt-1 text-[11px] text-muted">
              {/* Les nombres comptent la VUE : pendant une recherche dans le corpus, la liste
                  ne retient que ce qu'elle trouve. */}
              <span data-testid="corpus-range">
                {t("scenarioDetail.corpus.showingRange")
                  .replace("{from}", (page * CORPUS_PAGE_SIZE + 1).toLocaleString())
                  .replace("{to}", (page * CORPUS_PAGE_SIZE + data.articles.length).toLocaleString())
                  .replace("{total}", listed.toLocaleString())}
              </span>
              {pages > 1 && <Pager page={page} pages={pages} busy={loadingMore} onGo={goToPage} />}
              {pageError && <span role="alert" className="w-full text-rose-300">{pageError}</span>}
            </div>
          )}
        </div>
      </div>

      {/* Distribution et stats. Les SOURCES d'abord : elles disent d'où vient le
          corpus, c'est la première question posée devant une liste d'articles.
          La distribution par année vient ensuite. */}
      {expert && <div className="space-y-6">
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
      </div>}
    </div>
    {/* The nearest neighbours of a row's article: a decision taken there reaches the list. */}
    {neighboursOf !== null && (
      <ArticleNeighboursDrawer scenarioId={scenarioId} articleId={neighboursOf}
        onClose={() => setNeighboursOf(null)} onScreened={onScreened} />
    )}
    </div>
  );
}
