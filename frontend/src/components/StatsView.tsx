// The Library page (the `stats` tab, `?tab=stats`), the owner's since 10 December 2026 (App.tsx
// shows it to the master key only): what the reviews read, their relevant papers counted once,
// with their reading cards and full texts; what still waits, review by review, and why; the
// automatic work; then the library itself, its sources and its maintenance. It counted the whole
// library before, 2.58 million records of which a quarter belong to a review, and its bars said
// 14 % of reading cards when every relevant paper had its card. Loaded only when opened.
import { useCallback, useEffect, useState } from "react";
import { useI18n } from "../i18n/LanguageProvider";
import { Activity, BarChart2, BookOpen, AlertTriangle, RefreshCw, Lock, Wrench, Trash2, Clock, Library } from "lucide-react";
import {
  corpusMaintenance, embedPending, fetchLibraryOverview, type CorpusStats,
  type ScenarioCard, type FulltextStats, type CorpusMaintenanceReport, type LibraryOverview, errorText,
} from "../lib/api";
import { useIsMaster } from "../lib/access";
import { DATE_TIME, formatDate } from "../lib/formatDate";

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

/** The overview, asked once per opening of the page; `retry` asks again. */
function useLibraryOverview(): { data: LibraryOverview | null; error: string | null; retry: () => void } {
  const [data, setData] = useState<LibraryOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState(0);
  useEffect(() => {
    const ctrl = new AbortController();
    setError(null);
    fetchLibraryOverview(ctrl.signal)
      .then((d) => { if (!ctrl.signal.aborted) setData(d); })
      .catch((e) => { if (!ctrl.signal.aborted) setError(errorText(e)); });
    return () => ctrl.abort();
  }, [asked]);
  const retry = useCallback(() => setAsked((n) => n + 1), []);
  return { data, error, retry };
}

function Tile({ label, value, children }: { label: string; value: string; children?: React.ReactNode }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4">
      <p className="text-xs text-forest-400">{label}</p>
      <p className="mt-1 text-2xl font-bold text-brand-300">{value}</p>
      {children}
    </div>
  );
}

/** One bar in parts, each with its count in the legend below. */
function PartsBar({ parts, total }: { parts: Array<{ label: string; n: number; cls: string }>; total: number }) {
  const of = Math.max(1, total);
  return (
    <div className="mt-2">
      <div className="flex h-2 w-full overflow-hidden rounded-full bg-white/5">
        {parts.map((p) => p.n > 0 && (
          <div key={p.label} className={`h-full ${p.cls}`} style={{ width: `${(p.n / of) * 100}%` }} title={p.label} />
        ))}
      </div>
      <ul className="mt-2 space-y-0.5 text-[11px] text-white/70">
        {parts.map((p) => (
          <li key={p.label} className="flex items-center gap-1.5">
            <span aria-hidden className={`inline-block h-2 w-2 rounded-full ${p.cls}`} />{p.label}
          </li>
        ))}
      </ul>
    </div>
  );
}

function WhatTheReviewsRead({ overview, onRefresh }: { overview: LibraryOverview; onRefresh?: () => void }) {
  const { t, lang } = useI18n();
  const O = (k: string) => t(`stats.overview.${k}`);
  const n = (x: number) => x.toLocaleString(lang);
  const r = overview.relevant;
  const pct = r.relevant > 0 ? Math.floor((r.card_done / r.relevant) * 1000) / 10 : 0;
  const pending = overview.library.chunks_pending_embedding;
  return (
    <section data-testid="library-relevant">
      <h3 className="mb-3 flex items-center gap-1.5 text-sm font-medium text-forest-300">
        <BookOpen size={13} className="text-brand-400" /> {O("title")}
      </h3>
      <div className="grid gap-4 md:grid-cols-3">
        <Tile label={O("relevant")} value={n(r.relevant)}>
          <p className="mt-1 text-[11px] text-white/60">{O("relevantHint").replace("{n}", n(overview.library.reviews))}</p>
        </Tile>
        <Tile label={O("cards")} value={`${pct.toLocaleString(lang)} %`}>
          <PartsBar total={r.relevant} parts={[
            { label: O("cardsDone").replace("{n}", n(r.card_done)), n: r.card_done, cls: "bg-brand-500" },
            { label: O("cardsTodo").replace("{n}", n(r.card_todo)), n: r.card_todo, cls: "bg-gold-500" },
            { label: O("cardsUnreadable").replace("{n}", n(r.card_unreadable)), n: r.card_unreadable, cls: "bg-white/20" },
          ]} />
        </Tile>
        <Tile label={O("fulltexts")} value={n(r.ft_held)}>
          <PartsBar total={r.relevant} parts={[
            { label: O("ftHeld").replace("{n}", n(r.ft_held)), n: r.ft_held, cls: "bg-blue-500" },
            { label: O("ftNone").replace("{n}", n(r.ft_none)), n: r.ft_none, cls: "bg-white/20" },
            { label: O("ftNever").replace("{n}", n(r.ft_never)), n: r.ft_never, cls: "bg-gold-500" },
            { label: O("ftRetry").replace("{n}", n(r.ft_retry)), n: r.ft_retry, cls: "bg-amber-600" },
          ]} />
        </Tile>
      </div>
      <p className="mt-3 text-[11px] text-forest-400">
        {pending > 0 ? O("indexPending").replace("{n}", n(pending)) : O("indexDone")}
      </p>
      {pending > 0 && <ForceIndexButton onDone={onRefresh} />}
    </section>
  );
}

/** At first the reviews with the most waiting; all of them on request. */
const WAITING_SHOWN = 12;

function WhatWaits({ overview }: { overview: LibraryOverview }) {
  const { t, lang } = useI18n();
  const O = (k: string) => t(`stats.overview.${k}`);
  const n = (x: number) => (x > 0 ? x.toLocaleString(lang) : "-");
  const [all, setAll] = useState(false);
  const rows = all ? overview.reviews : overview.reviews.slice(0, WAITING_SHOWN);
  return (
    <section data-testid="library-waiting">
      <h3 className="mb-3 flex items-center gap-1.5 text-sm font-medium text-forest-300">
        <Clock size={13} className="text-brand-400" /> {O("waitingTitle")}
      </h3>
      {overview.reviews.length === 0 ? (
        <p className="text-xs text-forest-400">{O("waitingNone")}</p>
      ) : (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-xs">
              <thead>
                <tr className="text-forest-400">
                  <th className="pb-2 pr-3 text-left font-normal">{O("colReview")}</th>
                  <th className="pb-2 px-2 text-right font-normal">{O("colRelevant")}</th>
                  <th className="pb-2 px-2 text-right font-normal">{O("colCardTodo")}</th>
                  <th className="pb-2 px-2 text-right font-normal">{O("colFtNever")}</th>
                  <th className="pb-2 px-2 text-right font-normal">{O("colFtRetry")}</th>
                  <th className="pb-2 pl-2 text-left font-normal">{O("colThreshold")}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.scenario_id} className="border-t border-white/5">
                    <td className="max-w-[260px] truncate py-1.5 pr-3 text-white/80" title={r.name}>{r.name}</td>
                    <td className="px-2 text-right font-mono text-white/70">{r.relevant.toLocaleString(lang)}</td>
                    <td className="px-2 text-right font-mono text-white/70">{n(r.card_todo)}</td>
                    <td className="px-2 text-right font-mono text-gold-300">{n(r.ft_never)}</td>
                    <td className="px-2 text-right font-mono text-white/70">{n(r.ft_retry)}</td>
                    <td className={`pl-2 ${r.threshold_chosen ? "text-white/60" : "text-gold-300"}`}>
                      {O(r.threshold_chosen ? "thresholdChosen" : "thresholdNotChosen")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {overview.reviews.length > WAITING_SHOWN && (
            <button type="button" onClick={() => setAll(!all)} className="mt-2 text-[11px] text-brand-300 underline hover:text-brand-200">
              {all ? t("lists.showLess") : t("lists.showAll").replace("{n}", String(overview.reviews.length))}
            </button>
          )}
          {overview.reviews.some((r) => !r.threshold_chosen) && (
            <p className="mt-2 text-[11px] text-forest-400">{O("thresholdNote")}</p>
          )}
        </>
      )}
    </section>
  );
}

function AutomaticWork({ overview }: { overview: LibraryOverview }) {
  const { t, lang } = useI18n();
  const O = (k: string) => t(`stats.overview.${k}`);
  const w = overview.fulltext_worker;
  const last = w.last_pass;
  const n = (x: number) => x.toLocaleString(lang);
  return (
    <section data-testid="library-worker">
      <h3 className="mb-2 flex items-center gap-1.5 text-sm font-medium text-forest-300">
        <Activity size={13} className="text-brand-400" /> {O("workerTitle")}
      </h3>
      <ul className="space-y-1 text-xs text-white/70">
        <li>{O("workerPace").replace("{minutes}", n(Math.round(w.every_s / 60))).replace("{n}", n(w.per_pass))
          .replace("{days}", n(w.recheck_after_days))}</li>
        <li>{last
          ? O("workerLast").replace("{time}", formatDate(last.at, lang, DATE_TIME)).replace("{asked}", n(last.asked))
            .replace("{rechecked}", n(last.rechecked)).replace("{fetched}", n(last.fetched)).replace("{left}", n(last.left))
          : O("workerNone")}</li>
        <li>{O("workerCards")}</li>
      </ul>
    </section>
  );
}

function TheLibrary({ overview, fulltextStats }: { overview: LibraryOverview; fulltextStats: FulltextStats | null }) {
  const { t, lang } = useI18n();
  const O = (k: string) => t(`stats.overview.${k}`);
  const L = overview.library;
  const n = (x: number) => x.toLocaleString(lang);
  const dup = fulltextStats?.corpus.duplicates;
  return (
    <section data-testid="library-shape">
      <h3 className="mb-3 flex items-center gap-1.5 text-sm font-medium text-forest-300">
        <Library size={13} className="text-brand-400" /> {O("libraryTitle")}
      </h3>
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Tile label={O("libDocuments")} value={n(L.documents)} />
        <Tile label={O("libInAReview")} value={n(L.in_a_review)} />
        <Tile label={O("libInNoReview")} value={n(L.in_no_review)} />
        <Tile label={O("libDuplicates")} value={typeof dup === "number" ? n(dup) : "-"} />
      </div>
      <p className="mt-2 text-[11px] text-forest-400">{O("libNoReviewNote")}</p>
      {L.links_to_no_review > 0 && (
        <p className="mt-1 text-[11px] text-forest-400">{O("libLinksToNoReview").replace("{n}", n(L.links_to_no_review))}</p>
      )}
    </section>
  );
}

function BySource({ corpusStats, fulltextStats }: { corpusStats: CorpusStats | null; fulltextStats: FulltextStats | null }) {
  const { t } = useI18n();
  // Per source, the full text (blue) over the total (gold).
  const rows = (fulltextStats?.by_source && fulltextStats.by_source.length > 0)
    ? fulltextStats.by_source.map((s) => ({ source: s.source, total: s.total, ft: s.with_fulltext }))
    : Object.entries(corpusStats?.bySource ?? {}).map(([source, total]) => ({ source, total: total as number, ft: 0 }));
  if (rows.length === 0) return null;
  rows.sort((a, b) => b.total - a.total);
  const maxVal = Math.max(1, ...rows.map((r) => r.total));
  return (
    <div>
      <h3 className="mb-3 flex items-center gap-1.5 text-sm font-medium text-forest-300">
        <BarChart2 size={13} className="text-brand-400" /> {t("stats.bySource")}
      </h3>
      <div className="space-y-1.5">
        {rows.map((r) => (
          <div key={r.source}>
            <div className="mb-0.5 flex items-center justify-between text-xs">
              <span className="capitalize text-white/70">{r.source}</span>
              <span className="font-mono"><span className="text-blue-300">{r.ft.toLocaleString()}</span><span className="text-faint"> / {r.total.toLocaleString()}</span></span>
            </div>
            <div className="flex h-1.5 w-full overflow-hidden rounded-full bg-white/5">
              <div className="h-full bg-blue-400 transition-all" style={{ width: `${Math.round((r.ft / maxVal) * 100)}%` }} title={t("stats.fulltextBarTitle")} />
              <div className="h-full bg-gradient-to-r from-gold-500 to-gold-400 transition-all" style={{ width: `${Math.round((Math.max(0, r.total - r.ft) / maxVal) * 100)}%` }} title={t("stats.abstractBarTitle")} />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function StatsView({ corpusStats, fulltextStats, scenarios, onRefresh }: { corpusStats: CorpusStats | null; fulltextStats: FulltextStats | null; scenarios?: ScenarioCard[]; onRefresh?: () => void }) {
  const { t, lang } = useI18n();
  const { data: overview, error, retry } = useLibraryOverview();
  const O = (k: string) => t(`stats.overview.${k}`);

  return (
    <div className="space-y-6">
      <div className="space-y-6 rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="flex items-center gap-2 text-lg font-semibold text-white">
            <BarChart2 size={18} className="text-brand-400" /> {t("stats.corpus")}
          </h2>
          {overview && <p className="text-[11px] text-forest-400">{O("computedAt").replace("{time}", formatDate(overview.computed_at, lang, DATE_TIME))}</p>}
        </div>
        {error ? (
          <p role="alert" className="flex flex-wrap items-center gap-2 text-xs text-red-300">
            <AlertTriangle size={12} /> {O("failed").replace("{error}", error)}
            <button type="button" onClick={retry} className="underline hover:text-red-200">{O("retry")}</button>
          </p>
        ) : !overview ? (
          <p className="text-xs text-forest-400">{O("computing")}</p>
        ) : (
          <>
            <WhatTheReviewsRead overview={overview} onRefresh={() => { retry(); onRefresh?.(); }} />
            <div className="border-t border-white/5 pt-4"><WhatWaits overview={overview} /></div>
            <div className="border-t border-white/5 pt-4"><AutomaticWork overview={overview} /></div>
            <div className="border-t border-white/5 pt-4"><TheLibrary overview={overview} fulltextStats={fulltextStats} /></div>
          </>
        )}
        <div className="border-t border-white/5 pt-4"><BySource corpusStats={corpusStats} fulltextStats={fulltextStats} /></div>
        {/* Maintenance (master key): duplicates and legacy chunks. */}
        <CorpusMaintenancePanel onRefresh={onRefresh} />
      </div>

      {/* Screening progress, review by review. */}
      {scenarios && scenarios.length > 0 && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-6 shadow-2xl">
          <h3 className="mb-4 text-base font-semibold text-white flex items-center gap-2">
            <Activity size={16} className="text-brand-400" />
            {t("stats.screeningProgress")}
          </h3>
          <div className="space-y-2">
            {scenarios.filter(s => s.articleCount > 0).map(s => {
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
