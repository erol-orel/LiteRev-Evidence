// Model: the candidates and their scores on past seasons (the interval score, the error of the
// median, the coverage, the high end on the strained weeks, the lead time to the onset, the
// false alarms), the verdict of the gate against the seasonal baseline, and the model in service.
import { useEffect, useState } from "react";
import { errorText } from "../../lib/api";
import type { Backtest, CandidateScores, ForecastDetail } from "../../lib/forecasts";
import { fetchForecastBacktest, formatCount, startForecastBacktest } from "../../lib/forecasts";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";
import { useFT } from "../../lib/forecastView";

const pct = (v: number | null | undefined) => (v === null || v === undefined ? "-" : `${Math.round(v * 100)}%`);
const days = (v: number | null | undefined) => (v === null || v === undefined ? "-" : `${Math.round(v)}`);

const COLUMNS: Array<[keyof CandidateScores, (v: number | null | undefined) => string]> = [
  ["wis", formatCount], ["mae", formatCount], ["coverage_80", pct], ["high_end_coverage", pct],
  ["lead_time_days", days], ["false_alarm_share", pct],
];

export function ModelScreen({ forecast, canWrite, onWork }: { forecast: ForecastDetail; canWrite: boolean; onWork?: () => void }) {
  const T = useFT();
  const bid = forecast.last_backtest?.backtest_id;
  const [bt, setBt] = useState<Backtest | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!bid) return;
    let live = true;
    fetchForecastBacktest(forecast.id, bid).then((b) => { if (live) setBt(b); }, (e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [forecast.id, bid]);
  const again = useAction(async () => { await startForecastBacktest(forecast.id); onWork?.(); });
  return (
    <div className="space-y-4 text-[12px]">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-white/75">{T("model.inService", { model: forecast.model === "auto" ? T("model.auto") : T(`candidate.${forecast.model}`) })}</span>
        {canWrite && (
          <button type="button" onClick={() => void again.run()} disabled={again.busy || !!forecast.busy}
            className="rounded border border-white/15 px-2 py-1 hover:bg-white/5 disabled:opacity-50">
            {T("model.scoreAgain")}
          </button>
        )}
        <ActionError error={again.error} />
      </div>
      <p className="text-muted">{T("model.explain")}</p>
      {!bid && <p className="text-muted">{T("model.none")}</p>}
      {error && <p className="text-rose-300">{error}</p>}
      {bt && Object.entries(bt.services).map(([key, s]) => (
        <section key={key} className="rounded-xl border border-white/10 p-3">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="mr-auto font-semibold text-white/90">{s.label ?? key}</h3>
            {s.gate && (
              <span className={`rounded border px-2 py-0.5 ${s.gate.passed
                ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300"
                : "border-amber-500/50 bg-amber-500/15 text-amber-300"}`}>
                {s.gate.passed ? T("model.gatePassed") : T("model.gateFailed", { check: T(`model.check.${s.gate.reason ?? "no_comparison"}`) })}
              </span>
            )}
          </div>
          {s.error && <p className="mt-1 text-rose-300">{s.error}</p>}
          {s.summary && (
            <div className="mt-2 overflow-x-auto">
              <table className="w-full text-left">
                <thead className="text-muted">
                  <tr>
                    <th className="py-1 pr-3 font-medium">{T("model.col.candidate")}</th>
                    {COLUMNS.map(([c]) => <th key={c} className="py-1 pr-3 font-medium">{T(`model.col.${c}`)}</th>)}
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(s.summary).map(([cand, sc]) => (
                    <tr key={cand} className={`border-t border-white/5 ${cand === s.best ? "text-white" : "text-white/70"}`}>
                      <td className="py-1 pr-3">{T(`candidate.${cand}`)}{cand === s.best ? ` · ${T("model.best")}` : ""}</td>
                      {COLUMNS.map(([c, fmt]) => <td key={c} className="py-1 pr-3">{fmt(sc[c] as number | null)}</td>)}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {s.seasons && s.seasons.length > 0 && (
            <details className="mt-2">
              <summary className="cursor-pointer text-brand-300">{T("model.bySeason", { n: s.seasons.length })}</summary>
              <ul className="mt-1 space-y-0.5 text-white/75">
                {s.seasons.map((ps) => (
                  <li key={ps.season}>
                    {T("model.season", { season: ps.season, onset: ps.onset ?? "-", peak: ps.peak?.date ?? "-",
                      value: formatCount(ps.peak?.value), strained: formatCount(ps.thresholds?.strained) })}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      ))}
    </div>
  );
}
