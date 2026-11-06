// The Library page (the `stats` tab, `?tab=stats`): the figures of the whole library, its
// maintenance and its enrichment. Loaded only when the page is opened. The maintenance, the
// forced indexing and the enrichment batches act on the whole server: the master key's only.
import { useState } from "react";
import { EnrichmentSection } from "./scenario/EnrichmentSection";
import { useI18n } from "../i18n/LanguageProvider";
import { Activity, BarChart2, BookOpen, AlertTriangle, RefreshCw, Lock, Wrench, Trash2 } from "lucide-react";
import {
  corpusMaintenance, embedPending, type CorpusStats, type CorpusStatsByYear, type GesicaScenario,
  type FulltextStats, type CorpusMaintenanceReport, errorText,
} from "../lib/api";
import { useIsMaster } from "../lib/access";

function ForceIndexButton({ onDone }: { onDone?: () => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [warn, setWarn] = useState(false);
  const master = useIsMaster();
  if (!master) return null;
  const run = async () => {
    setBusy(true);
    setMsg(null);
    setWarn(false);
    try {
      const r = await embedPending();
      // Une pause dit laquelle (quota, clé, modèle refusé) : « quota OpenAI » pour toutes
      // faisait attendre un quota qui n'était pas en cause. Un arrêt en cours dit sa cause.
      setWarn(Boolean(r.cooldown || r.error));
      setMsg(
        r.cooldown
          ? t("stats.forceIndexCooldown").replace("{reason}", r.reason || "OpenAI")
          : `${t("stats.forceIndexDone")}: ${r.embedded}${typeof r.remaining === "number" ? ` · ${r.remaining.toLocaleString()} ${t("stats.forceIndexRemaining")}` : ""}${r.error ? ` · ${t("stats.forceIndexStopped").replace("{error}", r.error)}` : ""}`
      );
      onDone?.();
    } catch (e) {
      setWarn(true);
      setMsg(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-1.5 flex flex-wrap items-center gap-2">
      <button
        onClick={run}
        disabled={busy}
        className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/70 hover:bg-white/10 disabled:opacity-50"
      >
        <RefreshCw size={11} className={busy ? "animate-spin" : ""} />
        {busy ? t("stats.forceIndexing") : t("stats.forceIndex")}
      </button>
      {msg && <span className={`text-[11px] ${warn ? "text-gold-300" : "text-forest-400"}`}>{msg}</span>}
    </div>
  );
}

function CorpusMaintenancePanel({ onRefresh }: { onRefresh?: () => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState<false | "preview" | "apply">(false);
  const [report, setReport] = useState<CorpusMaintenanceReport | null>(null);
  const [applied, setApplied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const keyed = useIsMaster();

  const actionable = (r: CorpusMaintenanceReport) =>
    r.duplicates.documents + r.legacy_chunks.junk_to_delete +
    r.legacy_chunks.redundant_to_delete + r.legacy_chunks.unique_to_reclassify;

  async function run(dryRun: boolean) {
    setBusy(dryRun ? "preview" : "apply");
    setError(null);
    try {
      const r = await corpusMaintenance(dryRun);
      setReport(r);
      setApplied(!dryRun);
      if (!dryRun) onRefresh?.();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-5 border-t border-white/5 pt-4">
      <h3 className="mb-1 text-sm font-medium text-forest-300 flex items-center gap-1.5">
        <Wrench size={13} className="text-brand-400" />
        {t("stats.maint.title")}
      </h3>
      <p className="mb-3 text-[11px] text-forest-400">{t("stats.maint.subtitle")}</p>

      {!keyed ? (
        <p className="text-[11px] text-gold-300/80 flex items-center gap-1.5"><Lock size={12} /> {t("stats.maint.needKey")}</p>
      ) : (
        <>
          <div className="flex flex-wrap gap-2">
            <button
              onClick={() => run(true)}
              disabled={busy !== false}
              className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/80 hover:bg-white/10 disabled:opacity-50"
            >
              <RefreshCw size={12} className={busy === "preview" ? "animate-spin" : ""} />
              {busy === "preview" ? t("stats.maint.previewing") : t("stats.maint.preview")}
            </button>
            {report && !applied && actionable(report) > 0 && (
              <button
                onClick={() => { if (window.confirm(t("stats.maint.confirm"))) run(false); }}
                disabled={busy !== false}
                className="inline-flex items-center gap-1.5 rounded-lg border border-red-500/30 bg-red-500/10 px-3 py-1.5 text-xs text-red-200 hover:bg-red-500/20 disabled:opacity-50"
              >
                <Trash2 size={12} className={busy === "apply" ? "animate-spin" : ""} />
                {busy === "apply" ? t("stats.maint.applying") : t("stats.maint.apply")}
              </button>
            )}
          </div>

          {error && (
            <p className="mt-2 text-[11px] text-red-300 flex items-center gap-1.5"><AlertTriangle size={12} /> {t("stats.maint.error")}: {error}</p>
          )}

          {report && (
            <div className="mt-3 rounded-xl border border-white/10 bg-forest-900/40 p-3 text-[11px] text-forest-300 space-y-1">
              {applied ? (
                <p className="text-brand-300 font-medium">{t("stats.maint.done")}</p>
              ) : actionable(report) === 0 ? (
                <p className="text-forest-300">{t("stats.maint.nothingToDo")}</p>
              ) : null}

              {applied ? (
                <ul className="space-y-0.5">
                  {typeof report.duplicates.deleted_documents === "number" && report.duplicates.deleted_documents > 0 && (
                    <li><span className="font-mono text-white/80">{report.duplicates.deleted_documents}</span> {t("stats.maint.deletedDocs")} · <span className="font-mono text-white/60">{report.duplicates.chunks_cascade}</span> {t("stats.maint.dupChunks")} · <span className="font-mono text-white/60">{report.duplicates.article_scenarios}</span> {t("stats.maint.dupArs")}</li>
                  )}
                  {typeof report.legacy_chunks.deleted_redundant === "number" && report.legacy_chunks.deleted_redundant > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.deleted_redundant}</span> {t("stats.maint.deletedRedundant")}</li>
                  )}
                  {typeof report.legacy_chunks.reclassified === "number" && report.legacy_chunks.reclassified > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.reclassified}</span> {t("stats.maint.reclassified")}</li>
                  )}
                  {typeof report.legacy_chunks.deleted_junk === "number" && report.legacy_chunks.deleted_junk > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.deleted_junk}</span> {t("stats.maint.deletedJunk")}</li>
                  )}
                </ul>
              ) : actionable(report) > 0 ? (
                <ul className="space-y-0.5">
                  {report.duplicates.documents > 0 && (
                    <li><span className="font-mono text-white/80">{report.duplicates.documents}</span> {t("stats.maint.dupDocs")} · <span className="font-mono text-white/60">{report.duplicates.chunks_cascade}</span> {t("stats.maint.dupChunks")} · <span className="font-mono text-white/60">{report.duplicates.article_scenarios}</span> {t("stats.maint.dupArs")}</li>
                  )}
                  {report.legacy_chunks.redundant_to_delete > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.redundant_to_delete}</span> {t("stats.maint.redundantLabel")}</li>
                  )}
                  {report.legacy_chunks.unique_to_reclassify > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.unique_to_reclassify}</span> {t("stats.maint.reclassifyLabel")}</li>
                  )}
                  {report.legacy_chunks.junk_to_delete > 0 && (
                    <li><span className="font-mono text-white/80">{report.legacy_chunks.junk_to_delete}</span> {t("stats.maint.junkLabel")}</li>
                  )}
                </ul>
              ) : null}

              {report.legacy_chunks.breakdown.length > 0 && (
                <p className="pt-1 mt-1 border-t border-white/5 text-forest-400 break-words">
                  {t("stats.maint.breakdownTitle")}: {report.legacy_chunks.breakdown.map(b => `${b.chunk_type} (${b.count})`).join(", ")}
                </p>
              )}

              {applied && report.backups.length > 0 && (
                <p className="pt-1 mt-1 border-t border-white/5 text-forest-400 break-words">
                  {t("stats.maint.backups")}: <span className="font-mono">{report.backups.join(", ")}</span>
                </p>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function StatsView({ corpusStats, fulltextStats, scenarios, statsByYear, onRefresh }: { corpusStats: CorpusStats | null; fulltextStats: FulltextStats | null; scenarios?: GesicaScenario[]; statsByYear?: CorpusStatsByYear | null; onRefresh?: () => void }) {
  const { t } = useI18n();
  if (!corpusStats) {
    return <div className="text-sm text-forest-400">{t("stats.loading")}</div>;
  }

  return (
    <div className="space-y-6">
      {corpusStats && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-white">
            <BarChart2 size={18} className="text-brand-400" />
            {t("stats.corpus")}
          </h2>
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4 text-center">
              <p className="text-2xl font-bold text-brand-300">{corpusStats.totalDocuments.toLocaleString()}</p>
              <p className="mt-1 text-xs text-forest-400">{t("stats.documents")}</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4 text-center">
              <p className="text-2xl font-bold text-brand-300">{corpusStats.totalChunks.toLocaleString()}</p>
              <p className="mt-1 text-xs text-forest-400">{t("stats.chunks")}</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4 text-center">
              <p className="text-2xl font-bold text-brand-300">{(scenarios ?? []).filter(s => !s.hidden).length}</p>
              <p className="mt-1 text-xs text-forest-400">{t("stats.scenarios")}</p>
            </div>
            <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4 text-center">
              <p className="text-2xl font-bold text-brand-300">{fulltextStats?.by_source?.length ?? Object.keys(corpusStats.bySource).length}</p>
              <p className="mt-1 text-xs text-forest-400">{t("stats.sources")}</p>
            </div>
          </div>

          {/* Couverture texte intégral (fusion de l'ancien panneau "Couverture textuelle") */}
          {fulltextStats && (
            <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-forest-400">
              <span>{t("stats.fulltextLabel")} <span className="text-blue-300 font-semibold">{fulltextStats.corpus.docs_with_fulltext.toLocaleString()}</span> / {corpusStats.totalDocuments.toLocaleString()} <span className="text-muted">({fulltextStats.corpus.fulltext_coverage_pct.toFixed(1)}%)</span></span>
              <span>{t("stats.abstractOnlyLabel")} <span className="text-white/70 font-semibold">{fulltextStats.corpus.docs_abstract_only.toLocaleString()}</span></span>
              {typeof fulltextStats.corpus.duplicates === "number" && fulltextStats.corpus.duplicates > 0 && (
                <span>{t("stats.duplicatesLabel")} <span className="text-white/70 font-semibold">{fulltextStats.corpus.duplicates.toLocaleString()}</span></span>
              )}
            </div>
          )}

          <div className="mt-4 grid gap-4 sm:grid-cols-2">
            {/* Détail des chunks (remplace "Par scénario" - redondant avec la heatmap) */}
            <div>
              <h3 className="mb-3 text-sm font-medium text-forest-300 flex items-center gap-1.5">
                <BarChart2 size={13} className="text-brand-400" />
                {t("stats.chunkDetail")}
              </h3>
              {fulltextStats?.chunks ? (() => {
                const ch = fulltextStats.chunks!;
                const emb = fulltextStats.embeddings;
                const tot = ch.total || 1;
                const rows = [
                  { label: t("stats.chunkFulltext"), value: ch.fulltext, cls: 'from-blue-500 to-blue-400' },
                  { label: t("stats.chunkAbstract"), value: ch.abstract, cls: 'from-gold-500 to-gold-400' },
                  ...(ch.other > 0 ? [{ label: t("stats.chunkOther"), value: ch.other, cls: 'from-forest-600 to-forest-500' }] : []),
                ];
                return (
                  <div className="space-y-2">
                    {rows.map(r => (
                      <div key={r.label}>
                        <div className="flex items-center justify-between text-xs mb-0.5">
                          <span className="text-white/70">{r.label}</span>
                          <span className="font-mono text-white/60">{r.value.toLocaleString()} <span className="text-faint">({Math.round(r.value / tot * 100)}%)</span></span>
                        </div>
                        <div className="h-1.5 w-full rounded-full bg-white/5 overflow-hidden">
                          <div className={`h-full rounded-full bg-gradient-to-r ${r.cls}`} style={{ width: `${Math.round(r.value / tot * 100)}%` }} />
                        </div>
                      </div>
                    ))}
                    <p className="pt-1.5 mt-1 text-[11px] text-forest-400 border-t border-white/5">
                      <span className="text-white/70 font-semibold">{ch.total.toLocaleString()}</span> {t("stats.chunksTotalSuffix")}
                      {emb && <> · <span className="text-blue-300">{emb.chunks_with_embedding.toLocaleString()}</span> / {ch.total.toLocaleString()} {t("stats.indexedSuffix")} ({(Math.floor(emb.chunks_with_embedding / (ch.total || 1) * 1000) / 10).toFixed(1)}%)</>}
                      {/* Reliquat non embeddé volontairement (résumés de docs à texte intégral,
                          couverts par leurs sections) - affiché pour que total = indexés + couverts + en attente. */}
                      {(() => {
                        const covered = emb ? Math.max(0, ch.total - emb.chunks_with_embedding - (emb.chunks_pending ?? 0)) : 0;
                        return covered > 0 ? <> · <span className="text-forest-300">{covered.toLocaleString()}</span> {t("stats.coveredByFulltext")}</> : null;
                      })()}
                      {emb && typeof emb.chunks_pending === "number" && emb.chunks_pending > 0 && <> · <span className="text-gold-300">{emb.chunks_pending.toLocaleString()}</span> {t("stats.pendingEmbedding")}</>}
                    </p>
                    {emb && typeof emb.chunks_pending === "number" && emb.chunks_pending > 0 && (
                      <ForceIndexButton onDone={onRefresh} />
                    )}
                  </div>
                );
              })() : (
                <p className="text-xs text-forest-400">{t("common.loadingEllipsis")}</p>
              )}
            </div>
            {/* Par source */}
            <div>
              <h3 className="mb-3 text-sm font-medium text-forest-300 flex items-center gap-1.5">
                <BookOpen size={13} className="text-brand-400" />
                {t("stats.bySource")}
              </h3>
              <div className="space-y-1.5">
                {(() => {
                  // Fusion : par source, le texte intégral (bleu) sur le total (or).
                  // Le compte "texte intégral / total" reprend l'ancien panneau
                  // « Full Text par source ».
                  const rows = (fulltextStats?.by_source && fulltextStats.by_source.length > 0)
                    ? fulltextStats.by_source.map(s => ({ source: s.source, total: s.total, ft: s.with_fulltext }))
                    : Object.entries(corpusStats.bySource).map(([source, total]) => ({ source, total: total as number, ft: 0 }));
                  rows.sort((a, b) => b.total - a.total);
                  const maxVal = Math.max(1, ...rows.map(r => r.total));
                  return rows.map(r => (
                    <div key={r.source}>
                      <div className="flex items-center justify-between text-xs mb-0.5">
                        <span className="text-white/70 capitalize">{r.source}</span>
                        <span className="font-mono"><span className="text-blue-300">{r.ft.toLocaleString()}</span><span className="text-faint"> / {r.total.toLocaleString()}</span></span>
                      </div>
                      <div className="h-1.5 w-full rounded-full bg-white/5 overflow-hidden flex">
                        <div className="h-full bg-blue-400 transition-all" style={{ width: `${Math.round((r.ft / maxVal) * 100)}%` }} title={t("stats.fulltextBarTitle")} />
                        <div className="h-full bg-gradient-to-r from-gold-500 to-gold-400 transition-all" style={{ width: `${Math.round((Math.max(0, r.total - r.ft) / maxVal) * 100)}%` }} title={t("stats.abstractBarTitle")} />
                      </div>
                    </div>
                  ));
                })()}
              </div>
            </div>
          </div>

          {/* Maintenance (admin) - purge doublons + normalisation des chunks « Autres » */}
          <CorpusMaintenancePanel onRefresh={onRefresh} />

          {/* Enrichissement LLM - global, corpus-wide (déplacé depuis l'onglet scénario :
              l'enrichissement est automatique et à l'échelle du corpus, pas par scénario). */}
          <div className="mt-5 border-t border-white/5 pt-4">
            <EnrichmentSection />
          </div>

          {/* Évolution temporelle - intégrée au bas du panneau Corpus */}
          {statsByYear && Object.keys(statsByYear.byYear).length > 0 && (
            <div className="mt-5 border-t border-white/5 pt-4">
              <h3 className="mb-3 text-sm font-medium text-forest-300 flex items-center gap-1.5">
                <BarChart2 size={13} className="text-brand-400" />
                {(() => {
                  const yrs = Object.keys(statsByYear.byYear).map((y) => parseInt(y)).filter((y) => !isNaN(y));
                  const lo = yrs.length ? Math.min(...yrs) : new Date().getFullYear();
                  const hi = yrs.length ? Math.max(...yrs) : new Date().getFullYear();
                  return `${t("stats.timeEvolution")} (${lo}–${hi})`;
                })()}
              </h3>
              {(() => {
                const counts: Record<number, number> = {};
                Object.entries(statsByYear.byYear).forEach(([y, c]) => {
                  const yr = parseInt(y);
                  if (!isNaN(yr)) counts[yr] = (counts[yr] ?? 0) + (c as number);
                });
                const years = Object.keys(counts).map(Number).sort((a, b) => a - b);
                if (years.length === 0) return null;
                const minY = years[0], maxY = years[years.length - 1];
                const maxVal = Math.max(...Object.values(counts));
                const peakYear = years.reduce((p, y) => (counts[y] > counts[p] ? y : p), years[0]);
                const allYears: number[] = [];
                for (let y = minY; y <= maxY; y++) allYears.push(y);
                return (
                  <>
                    <div className="flex items-end gap-px h-40 w-full">
                      {allYears.map((y) => {
                        const c = counts[y] ?? 0;
                        const pct = maxVal ? (c / maxVal) * 100 : 0;
                        return (
                          <div
                            key={y}
                            title={`${y} : ${c.toLocaleString()} ${c > 1 ? t("stats.articles") : t("stats.article")}`}
                            className={`flex-1 rounded-t transition-all hover:opacity-80 ${y >= 2020 ? 'bg-gradient-to-t from-brand-600 to-brand-400' : 'bg-forest-500/70'}`}
                            style={{ height: `${c > 0 ? Math.max(2, pct) : 0}%` }}
                          />
                        );
                      })}
                    </div>
                    <div className="mt-1.5 flex justify-between text-[10px] font-mono text-forest-400">
                      <span>{minY}</span>
                      <span>{Math.round((minY + maxY) / 2)}</span>
                      <span>{maxY}</span>
                    </div>
                    <p className="mt-2 text-xs text-forest-400 italic">
                      {t("stats.peak")} <span className="not-italic font-semibold text-brand-300">{peakYear}</span> ({counts[peakYear].toLocaleString()} {t("stats.articles")}) {t("stats.peakSuffix")}
                    </p>
                  </>
                );
              })()}
            </div>
          )}
        </div>
      )}

      {/* Heatmap scénario × source */}
      {statsByYear && Object.keys(statsByYear.heatmapScenarioSource).length > 0 && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h2 className="mb-4 flex items-center gap-2 text-lg font-semibold text-white">
            <Activity size={18} className="text-brand-400" />
            {t("stats.heatmapTitle")}
          </h2>
          {(() => {
            // Nouvelle forme : { scenario_id: { name, sources: { src: {total, fulltext} } } }.
            // Clé par id (plus de fusion de scénarios homonymes) + texte intégral par cellule.
            const entries = Object.entries(statsByYear.heatmapScenarioSource);
            const allSources = Array.from(
              new Set(entries.flatMap(([, v]) => Object.keys(v.sources)))
            ).sort();
            const rows = entries.map(([sid, v]) => {
              const total = Object.values(v.sources).reduce((s, c) => s + c.total, 0);
              const ftTotal = Object.values(v.sources).reduce((s, c) => s + c.fulltext, 0);
              return { sid, name: v.name, sources: v.sources, total, ftTotal };
            }).sort((a, b) => b.total - a.total);
            const globalMax = Math.max(1, ...rows.flatMap(e => Object.values(e.sources).map(c => c.total)));
            return (
              <div className="overflow-x-auto">
                <table className="w-full text-xs">
                  <thead>
                    <tr>
                      <th className="text-left text-forest-400 font-normal pb-2 pr-3 min-w-[160px]">{t("stats.heatmapScenario")} ({rows.length})</th>
                      {allSources.map(src => (
                        <th key={src} className="text-center text-forest-400 font-normal pb-2 px-1 capitalize">{src}</th>
                      ))}
                      <th className="text-right text-forest-400 font-normal pb-2 pl-2">{t("stats.heatmapTotal")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map(e => (
                      <tr key={e.sid} className="border-t border-white/5">
                        <td className="py-1.5 pr-3 text-white/70 truncate max-w-[240px]" title={e.name}>{e.name}</td>
                        {allSources.map(src => {
                          const cell = e.sources[src];
                          const val = cell?.total ?? 0;
                          const ft = cell?.fulltext ?? 0;
                          const intensity = globalMax > 0 ? val / globalMax : 0;
                          // The theme's emerald, not a fixed one: the cell was mint text on
                          // bright green in the dark theme and the same on white in the light
                          // one (audit A9-13). The tint stops at 55 % so that the ink of the
                          // theme, white or near black, reads on the strongest cell too.
                          const bg = val > 0 ? `rgb(var(--c-emerald-400) / ${Math.max(0.08, intensity * 0.55)})` : undefined;
                          return (
                            <td
                              key={src}
                              className={`text-center py-1 px-1 font-mono rounded leading-tight align-middle ${val > 0 ? "text-white" : "text-faint"}`}
                              style={bg ? { backgroundColor: bg } : undefined}
                              title={val > 0 ? `${val} ${t("stats.heatmapCellTooltip")} ${ft} ${t("stats.heatmapFulltextTooltip")}` : undefined}
                            >
                              {val > 0 ? (
                                <>
                                  <div>{val}</div>
                                  {ft > 0 && <div className="text-[9px] text-blue-200/90">{ft} ft</div>}
                                </>
                              ) : '-'}
                            </td>
                          );
                        })}
                        <td className="text-right py-1.5 pl-2 font-mono text-brand-300 font-semibold align-middle">
                          {e.total.toLocaleString()}
                          {e.ftTotal > 0 && <span className="block text-[9px] font-normal text-blue-200/80">{e.ftTotal} ft</span>}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <p className="mt-2 text-[10px] text-forest-400 italic">{t("stats.heatmapLegend")}</p>
              </div>
            );
          })()}
        </div>
      )}

      {/* Progression du Screening par Scénario */}
      {scenarios && scenarios.length > 0 && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-6 shadow-2xl">
          <h3 className="mb-4 text-base font-semibold text-white flex items-center gap-2">
            <Activity size={16} className="text-brand-400" />
            {t("stats.screeningProgress")}
          </h3>
          <div className="space-y-2">
            {scenarios.filter(s => !s.hidden && s.articleCount > 0).map(s => {
              const total = s.articleCount ?? 0;
              const included = s.included_count ?? 0;
              const excluded = s.excluded_count ?? 0;
              const pending = Math.max(0, total - included - excluded);
              const pctIncluded = total > 0 ? Math.round(included / total * 100) : 0;
              const pctExcluded = total > 0 ? Math.round(excluded / total * 100) : 0;
              const pctPending = total > 0 ? Math.round(pending / total * 100) : 0;
              return (
                <div key={s.id} className="rounded-2xl border border-white/5 bg-white/2 p-3">
                  <div className="flex items-center justify-between mb-1.5">
                    <span className="text-xs font-semibold text-white/80 truncate max-w-[220px]">{s.title}</span>
                    <div className="flex items-center gap-3 text-[10px] shrink-0">
                      <span className="text-brand-300">{included} {t("stats.included")}</span>
                      <span className="text-red-400">{excluded} {t("stats.excluded")}</span>
                      <span className="text-faint">{pending} {t("stats.pending")}</span>
                      <span className="text-white/50 font-mono">{total} {t("stats.total")}</span>
                    </div>
                  </div>
                  <div className="h-1.5 bg-white/5 rounded-full overflow-hidden flex">
                    <div className="h-full bg-brand-500 transition-all" style={{width:`${pctIncluded}%`}}/>
                    <div className="h-full bg-red-500/60 transition-all" style={{width:`${pctExcluded}%`}}/>
                    <div className="h-full bg-white/10 transition-all" style={{width:`${pctPending}%`}}/>
                  </div>
                  <div className="flex gap-3 mt-1 text-[9px] text-faint">
                    <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-brand-500 inline-block"/>{t("stats.includedPct")} {pctIncluded}%</span>
                    <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-red-500/60 inline-block"/>{t("stats.excludedPct")} {pctExcluded}%</span>
                    <span className="flex items-center gap-1"><span className="h-1.5 w-1.5 rounded-full bg-white/10 inline-block"/>{t("stats.pendingPct")} {pctPending}%</span>
                    {s.kappa_score != null && <span className="ml-auto text-muted">{t("stats.kappa")} <span className="font-mono">{s.kappa_score.toFixed(2)}</span></span>}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
