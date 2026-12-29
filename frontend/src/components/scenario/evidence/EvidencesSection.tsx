// The evidence of a scenario: the corpus figures, the brief written over the whole relevant
// corpus, the levels of evidence and the gaps.
import React from "react";
import { NoticeBadge } from "../review/NoticeBadge";
import { levelBadge, levelText } from "../../../lib/gradeLevels";
import { useI18n } from "../../../i18n/LanguageProvider";
import { DATE_TIME, LONG_DATE, formatDate } from "../../../lib/formatDate";
import { buildBriefHtml } from "../../../lib/briefPdf";
import {
  ChevronDown, ChevronUp, FileText, RefreshCw, Search, Zap, AlertTriangle, CheckCircle2,
  AlertCircle, Loader2, Download, BookOpen, Sparkles,
} from "lucide-react";
import {
  errorText, fetchEvidenceBrief, fetchBriefVersion, fetchBriefVersions, type BriefVersion, getLlmEvidenceBrief, generateEvidenceBrief,
  getBriefGenerationStatus, fetchEvidenceGaps, type EvidenceGaps, fetchStudyDesignVocabulary,
  type StudyDesignVocabulary, downloadEvidenceReport, type ScenarioDetail, type EvidenceBriefData,
  type LlmEvidenceBrief,
} from "../../../lib/api";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { LEVEL_TONE } from "../palettes";
import { ErrorBox, LoadingSpinner, SectionHeader, SubsetNarrowPanel } from "../shared";
import { DEFAULT_SIMILARITY_THRESHOLD } from "../sharedValues";
import { ArticleIdChip } from "../../ArticleIdChip";
import { articleRef } from "../../../lib/articleId";
import { useCanWrite } from "../../../lib/access";
import { CostHint } from "../../CostHint";

/**
 * Which study design is which level of evidence, and why. Served from the same table the
 * charts and the claim grading are computed from (`api/study_design.py`), so there is no
 * second copy to drift. Collapsed by default: it is a reference, not a reading.
 */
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

/**
 * The gap matrix. Counts come from SQL over every relevant article, so an empty cell
 * inside this grid means no article in the corpus pairs those two concepts. The coverage
 * line is mandatory, not decoration: articles whose concepts were never extracted cannot
 * appear here, and a gap figure that hides its denominator is the thing this replaces.
 */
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
  // The empty cells the one gap rule calls gaps (api/concept_gaps.py, `is_gap`): every empty
  // cell was painted as one, a concept of a single paper making a row of them.
  const gapCells = React.useMemo(
    () => new Set((data?.gaps ?? []).map(g => `${g.row}\u0000${g.col}`)), [data]);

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
                      const gap = n === 0 && gapCells.has(`${r.label}\u0000${c.label}`);
                      return (
                        <td
                          key={c.label}
                          title={n > 0
                            ? t("scenarioDetail.evidences.gaps.cellCount").replace("{n}", String(n))
                            : gap ? t("scenarioDetail.evidences.gaps.cellGap")
                              : t("scenarioDetail.evidences.gaps.cellEmpty")}
                          className={`px-1.5 py-1 text-center tabular-nums rounded ${
                            gap
                              ? "bg-rose-500/10 text-rose-300/50"
                              : n === 0 ? "text-faint" : "text-brand-200"}`}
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
            {t("scenarioDetail.evidences.gaps.rule").replace("{min}", String(data.min_support ?? 3))}
            {(data.index_artefacts?.length ?? 0) > 0 &&
              ` ${t("scenarioDetail.evidences.gaps.artefacts").replace("{n}", String(data.index_artefacts?.length ?? 0))}`}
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

/** EvidencesSection : Stats corpus + 5 articles PICO + Brief narratif LLM fusionnés */
export function EvidencesSection({ scenarioId, detail, unscreened = 0 }: {
  scenarioId: string; detail: ScenarioDetail;
  /** The records above the threshold nobody decided on yet: the brief counts them as relevant. */
  unscreened?: number;
}) {
  const { t, lang } = useI18n();
  const mayWrite = useCanWrite();
  // ── Evidence Brief data ──────────────────────────────────────────────────────
  const [briefData, setBriefData] = React.useState<EvidenceBriefData | null>(null);
  const [briefLoading, setBriefLoading] = React.useState(true);
  const [briefError, setBriefError] = React.useState<string | null>(null);

  // ── LLM Brief data ───────────────────────────────────────────────────────────
  const [current, setCurrent] = React.useState<LlmEvidenceBrief | null>(null);
  // The briefs this one replaced, and the one of them being read in its place.
  const [versions, setVersions] = React.useState<BriefVersion[]>([]);
  const [older, setOlder] = React.useState<(BriefVersion & { brief: LlmEvidenceBrief }) | null>(null);
  const llmData = older ? older.brief : current;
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
    setOlder(null);
    // An aid: the brief is read without it.
    fetchBriefVersions(scenarioId).then(v => { if (llmSeq.current === mine) setVersions(v); }).catch(() => {});
    getLlmEvidenceBrief(scenarioId)
      .then(d => { if (llmSeq.current === mine) { setCurrent(d); setLlmLoading(false); } })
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
    if (!current || current.status !== 'generating') return;
    setGenStatus(t("scenarioDetail.evidences.generatingInProgress"));
    followBrief("scenarioDetail.evidences.genError", false);
    return () => { pollRef.current?.cancel(); };
  }, [current, followBrief, t]);

  const handleRegenerate = async () => {
    // Records left to screen count as relevant: the brief would be written on them.
    if (unscreened > 0 && !window.confirm(t("scenarioDetail.evidences.unscreenedConfirm").replace("{n}", unscreened.toLocaleString(lang)))) return;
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

  const readVersion = async (id: number | null) => {
    setLlmError(null);
    if (id === null) { setOlder(null); return; }
    try { setOlder(await fetchBriefVersion(scenarioId, id)); }
    catch (e) { setLlmError(errorText(e)); }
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
              {/* The recount writes the portrait: not offered to a key that would be refused it
                  (a read-only key). */}
              {mayWrite && (
                <>
                  {" · "}
                  <button type="button" onClick={() => loadBrief(true)} disabled={briefLoading}
                    title={t("scenarioDetail.evidences.recountPortraitHint")}
                    className="inline-flex items-center gap-1 text-brand-300 hover:text-brand-200 disabled:opacity-50">
                    {briefLoading ? <Loader2 size={9} className="animate-spin" /> : <RefreshCw size={9} />}
                    {t("scenarioDetail.evidences.recountPortrait")}
                  </button>
                </>
              )}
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
            {regenerating ? (<Loader2 size={11} className="animate-spin" />) : hasLlmContent ? (<RefreshCw size={11} />) : (<Sparkles size={11} />)}
            {/* « Régénérer » quand rien n'avait jamais été écrit se lisait comme une erreur. */}
            {t(hasLlmContent ? "scenarioDetail.evidences.regenerateBrief" : "scenarioDetail.evidences.generateBrief")}
          </button>
          <CostHint kind="brief" calls={1} />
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

      {/* Le brief d'abord : c'est le livrable de l'étape. Il venait sous les chiffres du corpus,
          tout en bas d'une longue page, et « Brief non généré » s'y lisait en dernier. */}
      {(hasLlmContent || llmLoading) && (
        <div className="border-t border-gold-500/20 pt-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400/60">{t("scenarioDetail.evidences.narrativeBriefLlm")}</p>
        </div>
      )}

      {versions.length > 0 && !llmLoading && (
        <div className={`space-y-1 ${older ? "rounded-2xl border border-gold-500/30 bg-gold-500/5 px-4 py-2.5" : ""}`} data-testid="brief-versions">
          <label className="flex flex-wrap items-center gap-2 text-[11px] text-white/75">
            {t("scenarioDetail.evidences.versionShown")}
            <select value={older?.id ?? ""} onChange={e => void readVersion(e.target.value ? Number(e.target.value) : null)}
              className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/85 focus:outline-none">
              <option value="">{t("scenarioDetail.evidences.versionCurrent")}</option>
              {versions.map(v => (
                <option key={v.id} value={v.id}>
                  {t(v.corpus_n != null ? "scenarioDetail.evidences.versionOf" : "scenarioDetail.evidences.versionOfDate")
                    .replace("{when}", formatDate(v.written_at ?? v.replaced_at, lang, DATE_TIME))
                    .replace("{n}", (v.corpus_n ?? 0).toLocaleString())}
                </option>
              ))}
            </select>
          </label>
          {older && (
            <p className="text-[11px] leading-5 text-gold-300">
              {t("scenarioDetail.evidences.versionOld").replace("{when}", formatDate(older.replaced_at, lang, DATE_TIME))}{" "}
              <button type="button" onClick={() => setOlder(null)} className="underline underline-offset-2 hover:text-white">
                {t("scenarioDetail.evidences.versionBack")}
              </button>
            </p>
          )}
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
      {unscreened > 0 && briefData?.corpus_stats.relevant !== undefined && (
        <p role="note" data-testid="brief-unscreened"
          className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs leading-5 text-amber-200">
          {t("scenarioDetail.evidences.unscreened").replace("{m}", unscreened.toLocaleString(lang))
            .replace("{n}", briefData.corpus_stats.relevant.toLocaleString(lang))}
        </p>
      )}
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
                {llmData._map_moved && " " + t("scenarioDetail.evidences.briefMapMoved")}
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
                          <li key={a.id} className="flex items-start gap-1.5 text-[10px] text-muted leading-snug">
                            {/* The ID of every LiteRev export, and of the report's references. */}
                            <ArticleIdChip id={a.id} />
                            <span>
                              {a.title}{a.year ? ` (${a.year})` : ""}
                              {a.study_design ? ` · ${a.study_design}` : ""}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    {c.unverified_ids && c.unverified_ids.length > 0 && (
                      <p className="text-[10px] text-rose-300/70 pl-1">
                        {t("scenarioDetail.evidences.claims.unverified")
                          .replace("{ids}", c.unverified_ids.map((x) => articleRef(x)).join(", "))}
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
                      {r.journal ? `. ${r.journal}` : ""}{r.year ? `. ${r.year}` : ""}.{" "}
                      <NoticeBadge notice={r.notice} />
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
      {briefData && (
        <div className="border-t border-white/10 pt-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.evidences.corpusFigures")}</p>
        </div>
      )}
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

    </div>
  );
}
