// Season: the poster's section 2, live. The observed curve of the season, the same weeks of the
// season before, and every forecast made during the season as it was made, so its accuracy
// shows: each run's median drawn thin, and in the table its error on the weeks now observed.
import { useEffect, useMemo, useState } from "react";
import { errorText } from "../../lib/api";
import type { SeasonView } from "../../lib/forecasts";
import { fetchForecastSeason, formatCount } from "../../lib/forecasts";
import { chartWords, type FanPoint, runErrors, useFT } from "../../lib/forecastView";
import { ForecastChart } from "./ForecastChart";
import { LevelBadge } from "./shared";


export function SeasonScreen({ forecastId, services }: { forecastId: string; services: Array<{ key: string; label: string }> }) {
  const T = useFT();
  const [service, setService] = useState(services[0]?.key ?? "");
  const [view, setView] = useState<SeasonView | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!service) return;
    let live = true;
    setView(null);
    setError(null);
    fetchForecastSeason(forecastId, service).then((v) => { if (live) setView(v); },
      (e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [forecastId, service]);
  const last = view?.runs[view.runs.length - 1];
  const fan: FanPoint[] = useMemo(() => (last?.q50 ? last.dates.map((d, k) => ({
    date: d, q10: last.q10?.[k] ?? 0, q50: last.q50?.[k] ?? 0, q90: last.q90?.[k] ?? 0,
  })) : []), [last]);
  const past = useMemo(() => (view?.runs.slice(0, -1) ?? []).map((r) => r.dates.map((d, k) => ({
    date: d, value: r.q50?.[k] ?? 0 }))), [view]);
  const errors = useMemo(() => (view ? runErrors(view) : []), [view]);
  if (services.length === 0) return <p className="text-sm text-muted">{T("season.noService")}</p>;
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-[12px] text-white/70">
        {T("season.service")}
        <select value={service} onChange={(e) => setService(e.target.value)}
          className="rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-white">
          {services.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select>
      </label>
      {error && <p className="text-sm text-rose-300">{error}</p>}
      {!view && !error && <p className="text-sm text-muted">{T("loading")}</p>}
      {view && (
        <>
          <p className="text-[12px] text-white/70">
            {T("season.title", { season: view.season, runs: view.runs.length })}
          </p>
          <ForecastChart observed={view.observed} fan={fan} thresholds={view.thresholds} pastPaths={past}
            previous={view.previous_season} label={T("season.chartLabel", { service: view.label ?? service })}
            unit={view.unit} words={chartWords(T)} />
          <p className="text-[11px] text-muted">{T("season.legend")}</p>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-[12px]">
              <thead className="text-muted">
                <tr>
                  <th className="py-1 pr-3 font-medium">{T("season.col.day")}</th>
                  <th className="py-1 pr-3 font-medium">{T("season.col.now")}</th>
                  <th className="py-1 pr-3 font-medium">{T("season.col.highEnd")}</th>
                  <th className="py-1 pr-3 font-medium">{T("season.col.phase")}</th>
                  <th className="py-1 pr-3 font-medium">{T("season.col.model")}</th>
                  <th className="py-1 pr-3 font-medium">{T("season.col.error")}</th>
                </tr>
              </thead>
              <tbody>
                {view.runs.slice().reverse().map((r, i) => {
                  const err = errors[view.runs.length - 1 - i];
                  return (
                    <tr key={r.run_day} className="border-t border-white/5">
                      <td className="py-1 pr-3">{r.run_day}</td>
                      <td className="py-1 pr-3"><LevelBadge level={r.level_now} /></td>
                      <td className="py-1 pr-3"><LevelBadge level={r.level_high_end} /></td>
                      <td className="py-1 pr-3">{r.phase ? `${r.phase.phase} · ${T(`phase.${r.phase.name}`)}` : "-"}</td>
                      <td className="py-1 pr-3">{r.model ? T(`candidate.${r.model}`) : "-"}</td>
                      <td className="py-1 pr-3">{err === null || err === undefined ? T("season.notYet") : formatCount(err)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}
