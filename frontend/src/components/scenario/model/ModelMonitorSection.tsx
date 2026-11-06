/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The predictive model of a scenario: its training, its forecast and its live monitor.
import { useState, useEffect, useCallback, useRef } from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { DATE_TIME, SHORT_DAY, formatDate, localeOf } from "../../../lib/formatDate";
import {
  Brain, RefreshCw, RotateCcw, Shield, AlertTriangle, CheckCircle2, Loader2, Download, Table2,
  Sparkles, TrendingUp, X, Activity, Play,
} from "lucide-react";
import {
  errorText, getModelRun, getScenarioModelSpec, trainModel, compareModels, generateSyntheticData,
  getModelTrainStatus, getModelMonitor, runModelMonitor, datasetCut, type DatasetRows, exportModelBundle,
  exportModelXlsx, proposeSpec, getSpecProposal, validateSpecProposal, hasApiKey, type ModelRun,
  type ModelSpecResponse, type ModelMonitor, type ModelMonitorPoint, type SpecProposal,
} from "../../../lib/api";
import { useKeyMayWrite } from "../../../lib/access";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { useResourceCache } from "../../../lib/scenarioResource";
import { MODEL_STATUS, type ModelStatus, modelStatus } from "../palettes";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";
import { specKey } from "../sharedValues";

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
// The stored monitor, read again while the tab is open: the daily schedule or another reader's
// "Run now" may have stored a newer one. A read never computes it again.
const MODEL_MONITOR_POLL_MS = 30_000;

// The last stored monitors, oldest first, as a line: how the value moved day after day.
function MonitorSparkline({ history, kind }: { history: ModelMonitorPoint[]; kind?: string }) {
  const { t, lang } = useI18n();
  const chart = chartColors(useResolvedTheme());
  const pts = history.filter((h) => typeof h.value === "number" && Number.isFinite(h.value));
  if (pts.length < 2) return null;
  const W = 240, H = 40, pad = 4;
  const vals = pts.map((p) => p.value as number);
  const lo = Math.min(...vals), hi = Math.max(...vals);
  const span = hi - lo || 1;
  const x = (i: number) => pad + (i / (pts.length - 1)) * (W - 2 * pad);
  const y = (v: number) => pad + (1 - (v - lo) / span) * (H - 2 * pad);
  const d = pts.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value as number).toFixed(1)}`).join(" ");
  const fmt = (v: number) => (kind === "probability" ? `${(v * 100).toFixed(0)}%`
    : v.toLocaleString(localeOf(lang), { maximumFractionDigits: 2 }));
  const label = t("scenarioDetail.model.dashboard.history").replace("{n}", String(pts.length));
  const lastIdx = pts.length - 1;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-10 w-60 max-w-full" role="img" aria-label={label} data-testid="monitor-sparkline">
      <path d={d} fill="none" stroke={chart.forecast} strokeWidth={1.5} />
      {pts.map((p, i) => (
        <circle key={p.id} cx={x(i)} cy={y(p.value as number)} r={i === lastIdx ? 2.6 : 1.4}
          fill={i === lastIdx ? chart.highlight : chart.forecast}>
          <title>{t("scenarioDetail.model.dashboard.historyPoint")
            .replace("{date}", formatDate(p.computed_at, lang, DATE_TIME, "-")).replace("{value}", fmt(p.value as number))}</title>
        </circle>
      ))}
    </svg>
  );
}

function ModelDashboard({ scenarioId, run, monitor, spec, onMonitor }: {
  scenarioId: string; run: ModelRun; monitor: ModelMonitor | null; spec: ModelSpecResponse | null;
  onMonitor: (m: ModelMonitor) => void;
}) {
  const { t, lang } = useI18n();
  const locale = localeOf(lang);
  const fmtDate = (d?: string | null) => formatDate(d, lang, DATE_TIME, "-");
  // "Run now" for a key that may write: it computes the monitor and stores it.
  const mayWrite = useKeyMayWrite() && hasApiKey();
  const [runningNow, setRunningNow] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const doRunNow = async () => {
    setRunningNow(true);
    setRunError(null);
    try {
      onMonitor(await runModelMonitor(scenarioId));
    } catch (e) { setRunError(errorText(e)); }
    finally { setRunningNow(false); }
  };
  const computedAt = monitor?.computed_at ?? monitor?.generated_at ?? null;
  const computedBy = !computedAt ? t("scenarioDetail.model.dashboard.neverComputed")
    : monitor?.stored === false ? t("scenarioDetail.model.dashboard.notStored")
    : monitor?.triggered_by ? (() => {
        const k = `scenarioDetail.model.dashboard.computedBy.${monitor.triggered_by}`;
        const said = t(k);
        return said === k ? "" : said;
      })() : "";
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
          <p className="text-[11px] text-muted mt-1.5">{monitor?.message || t("scenarioDetail.model.dashboard.awaitingData")}</p>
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
        <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2" data-testid="monitor-computed">
          <div className="text-muted">{t("scenarioDetail.model.dashboard.computedOn")}</div>
          <div className="font-medium text-white/80 mt-0.5">{fmtDate(computedAt)}</div>
          {computedBy && <div className="text-[10px] text-faint mt-0.5">{computedBy}</div>}
        </div>
      </div>

      {/* The stored monitors: how the value moved, when the next is computed, and "Run now". */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/5 bg-white/2 px-4 py-3">
        <div className="min-w-0 space-y-1">
          {(monitor?.history?.length ?? 0) > 0 && (
            <p className="text-[10px] uppercase tracking-wider text-muted">
              {t("scenarioDetail.model.dashboard.history").replace("{n}", String(monitor?.history?.length ?? 0))}
            </p>
          )}
          <MonitorSparkline history={monitor?.history ?? []} kind={monitor?.kind} />
          {monitor?.next_run_at && (
            <p className="text-[10px] text-faint">
              {t("scenarioDetail.model.dashboard.nextRun").replace("{time}", fmtDate(monitor.next_run_at))}
            </p>
          )}
        </div>
        {mayWrite && (
          <button type="button" onClick={doRunNow} disabled={runningNow}
            title={t("scenarioDetail.model.dashboard.runNowTip")} data-testid="monitor-run-now"
            className="flex items-center gap-1.5 rounded-full border border-brand-500/30 bg-brand-500/10 text-brand-300 px-3 py-1 text-[11px] font-semibold hover:bg-brand-500/20 transition disabled:opacity-50">
            {runningNow ? <Loader2 size={11} className="animate-spin" /> : <Play size={11} />}
            {runningNow ? t("scenarioDetail.model.dashboard.runningNow") : t("scenarioDetail.model.dashboard.runNow")}
          </button>
        )}
      </div>
      {runError && (
        <p className="flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/5 px-3 py-2 text-[11px] text-rose-100/85">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-rose-300" />{runError}
        </p>
      )}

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

export function ModelMonitorSection({ scenarioId }: { scenarioId: string }) {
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

      {/* LE statut du modèle, une seule carte dès qu'un modèle est entraîné : prédiction et
          bande d'alerte (couleur), performance, date du calcul STOCKÉ (le planning quotidien,
          « Calculer maintenant », ou la première ouverture d'un modèle neuf), son historique,
          facteurs clés. Une seconde carte « statut live » répétait la même valeur. */}
      {run?.status === "ready" && (
        <ModelDashboard scenarioId={scenarioId} run={run} monitor={monitor} spec={spec} onMonitor={setMonitor} />
      )}

      <div className="grid grid-cols-1 gap-6">
        {/* Modèle entraîné : métriques */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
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
