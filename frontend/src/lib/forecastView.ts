import { useCallback, useEffect, useState } from "react";
import { useI18n } from "../i18n/LanguageProvider";
import { errorText } from "./api";
import { pollJob } from "./poll";
import type { Forecast, ForecastDetail, Run, SeasonView, ServiceForecast } from "./forecasts";
import { fetchForecast, fetchForecastRun, fetchForecasts, quantileAt } from "./forecasts";

// What the forecast screens (components/forecast) share besides components: their strings,
// the geometry of their chart, and the hooks that read a forecast and its last run.

export type ForecastTab = "today" | "season" | "decisions" | "evidence" | "data" | "model" | "setup" | "sharing";
export const WORKBENCH_TABS: readonly ForecastTab[] = ["today", "season", "decisions", "evidence", "data", "model", "setup",
  "sharing"];
export const OPERATIONS_TABS: readonly ForecastTab[] = ["today", "season", "decisions", "sharing"];

/** Today's date in Geneva, YYYY-MM-DD: the day a run belongs to (api/scheduled_jobs.py). */
export function genevaToday(now: Date = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/Zurich", year: "numeric", month: "2-digit", day: "2-digit" })
    .format(now);
}

export interface FanPoint { date: string; q10: number; q25?: number; q50: number; q75?: number; q90: number }
export interface ObservedPoint { date: string; value: number | null }

export const CHART_W = 640;
export const CHART_H = 240;
export const CHART_PAD = { left: 44, right: 12, top: 12, bottom: 28 };

function dayNumber(iso: string): number {
  return Math.round(Date.parse(`${iso.slice(0, 10)}T00:00:00Z`) / 86_400_000);
}

/** The scales of a chart: every date and value it must hold. Pure. */
export function chartScales(dates: string[], values: number[]) {
  const days = dates.map(dayNumber);
  const d0 = Math.min(...days);
  const d1 = Math.max(...days, d0 + 1);
  const vmax = Math.max(1, ...values.filter((v) => Number.isFinite(v))) * 1.08;
  const x = (iso: string) => CHART_PAD.left + ((dayNumber(iso) - d0) / (d1 - d0)) * (CHART_W - CHART_PAD.left - CHART_PAD.right);
  const y = (v: number) => CHART_H - CHART_PAD.bottom - (Math.max(0, v) / vmax) * (CHART_H - CHART_PAD.top - CHART_PAD.bottom);
  return { x, y, vmax, d0, d1 };
}

/** The forecast's strings, with their `{placeholders}` filled. */
export type FT = (key: string, vars?: Record<string, string | number>) => string;

export function useFT(): FT {
  const { t } = useI18n();
  return useCallback((key: string, vars?: Record<string, string | number>) => {
    let s = t(`forecast.${key}`);
    for (const [name, v] of Object.entries(vars ?? {})) s = s.split(`{${name}}`).join(String(v));
    return s;
  }, [t]);
}

/** The fan of a service's forecast, period by period, for the chart. Pure. */
export function fanOf(s: ServiceForecast): FanPoint[] {
  return (s.dates ?? []).map((date, k) => ({
    date,
    q10: quantileAt(s, "0.1", k) ?? 0,
    q25: quantileAt(s, "0.25", k) ?? undefined,
    q50: quantileAt(s, "0.5", k) ?? 0,
    q75: quantileAt(s, "0.75", k) ?? undefined,
    q90: quantileAt(s, "0.9", k) ?? 0,
  }));
}

export function chartWords(T: FT) {
  return { strained: T("level.strained"), critical: T("level.critical"), capacity: T("capacity") };
}

/** Per past run, the mean absolute error of its median on the periods observed since. Pure. */
export function runErrors(view: Pick<SeasonView, "observed" | "runs">): Array<number | null> {
  const seen = new Map(view.observed.filter((o) => o.value !== null).map((o) => [o.date, o.value as number]));
  return view.runs.map((r) => {
    const errs = r.dates.map((d, k) => (seen.has(d) && r.q50?.[k] !== undefined
      ? Math.abs((seen.get(d) as number) - (r.q50?.[k] as number)) : null)).filter((e): e is number => e !== null);
    return errs.length ? errs.reduce((a, b) => a + b, 0) / errs.length : null;
  });
}

/** One forecast and its last run, read again while work is under way. */
export function useForecast(id: string | null) {
  const [detail, setDetail] = useState<ForecastDetail | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => {
    if (!id) return;
    try {
      const d = await fetchForecast(id);
      setDetail(d);
      setRun(d.last_run ? await fetchForecastRun(id, d.last_run.run_day) : null);
      setError(null);
    } catch (e) {
      setError(errorText(e));
    }
  }, [id]);
  useEffect(() => { void load(); }, [load]);
  // While the forecast works (a run, its scores, its feeds), follow it with `pollJob` (every
  // five seconds, slower after five minutes), then read the forecast and its run once more.
  const busy = Boolean(detail?.busy);
  useEffect(() => {
    if (!busy || !id) return;
    const h = pollJob({ read: () => fetchForecast(id), running: (d) => Boolean(d.busy), onStatus: setDetail,
      intervalMs: 5000 });
    void h.promise.then((o) => { if (o.kind === "done") void load(); });
    return () => h.cancel();
  }, [busy, id, load]);
  return { detail, run, error, reload: load };
}

/** The forecasts this key can see; none yet, the Geneva template in one click. */
export function useForecastList() {
  const [list, setList] = useState<Forecast[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    fetchForecasts().then((r) => { setList(r.forecasts); setError(null); }, (e) => setError(errorText(e)));
  }, []);
  useEffect(load, [load]);
  return { list, error, reload: load };
}
