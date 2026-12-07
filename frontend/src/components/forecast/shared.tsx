// What the forecast screens share: the badge of an alert level, the fan of a service's
// forecast as the chart draws it, and "Why this number?" (the lineage a run keeps).
import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import type { Level, ServiceForecast } from "../../lib/forecasts";
import { formatCount } from "../../lib/forecasts";
import { useFT } from "../../lib/forecastView";


const LEVEL_CLASS: Record<Level, string> = {
  normal: "border-emerald-500/40 bg-emerald-500/10 text-emerald-300",
  strained: "border-amber-500/50 bg-amber-500/15 text-amber-300",
  critical: "border-rose-500/50 bg-rose-500/15 text-rose-300",
};

export function LevelBadge({ level, prefix }: { level: Level | null | undefined; prefix?: string }) {
  const T = useFT();
  if (!level) {
    return <span className="rounded border border-white/15 px-2 py-0.5 text-[11px] text-muted">{T("level.unknown")}</span>;
  }
  return (
    <span className={`rounded border px-2 py-0.5 text-[11px] font-medium ${LEVEL_CLASS[level]}`}>
      {prefix ? `${prefix} ` : ""}{T(`level.${level}`)}
    </span>
  );
}



/** "Why this number?": the series the run read, each with its feed, its version and how late
 *  it was, the model and how it was trained, and where its thresholds come from. */
export function WhyThisNumber({ s, runDay }: { s: ServiceForecast; runDay: string }) {
  const T = useFT();
  const [open, setOpen] = useState(false);
  const lin = s.lineage;
  return (
    <div className="mt-2 text-[12px]">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="inline-flex items-center gap-1 text-brand-300 hover:underline">
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        {T("why.title")}
      </button>
      {open && (
        <ul className="mt-1 space-y-1 border-l border-white/10 pl-3 text-white/75">
          <li>{T("why.run", { day: runDay })}</li>
          {lin?.target && (
            <li>
              {T("why.target", { feed: lin.target.feed, column: lin.target.column,
                version: String(lin.target.version_id ?? "-"), last: lin.target.last_date ?? "-",
                lag: String(lin.target.lag_days ?? "-") })}
            </li>
          )}
          {(lin?.predictors ?? []).map((p) => (
            <li key={`${p.feed}.${p.column}`}>
              {p.missing
                ? T("why.predictorMissing", { feed: p.feed, column: p.column })
                : T("why.predictor", { feed: p.feed, column: p.column, version: String(p.version_id ?? "-"),
                  last: p.last_date ?? "-", lag: String(p.lag_days ?? "-") })}
            </li>
          ))}
          {s.model && (
            <li>
              {T("why.model", { model: T(`candidate.${s.model.candidate}`), rows: String(s.model.trained_rows),
                from: s.model.trained_from, to: s.model.trained_to })}
              {" "}
              {s.model.backtest_id ? T("why.modelChosen", { id: s.model.backtest_id }) : T("why.modelDefault")}
            </li>
          )}
          {s.thresholds && (
            <li>
              {T(`why.thresholds.${s.thresholds.source}`, { strained: formatCount(s.thresholds.strained),
                critical: formatCount(s.thresholds.critical) })}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
