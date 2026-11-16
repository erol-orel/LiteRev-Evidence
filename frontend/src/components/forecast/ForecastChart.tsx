// The forecast of one service as a fan: the weeks (or days) observed, then the periods ahead
// with the 80% band (10th to 90th percentile), the 50% band and the median, against the
// strained and critical lines and the capacity. The Season screen draws the forecasts made
// earlier in the season over the observed curve with the same pieces (`pastPaths`).
//
// Hand-drawn SVG, like every chart of the app; its colours come from `chartColors`, since an
// SVG attribute cannot read a CSS variable (the two themes).
import { useMemo } from "react";
import { chartColors, useResolvedTheme } from "../../theme/ThemeProvider";
import type { Thresholds } from "../../lib/forecasts";
import { formatCount } from "../../lib/forecasts";
import { CHART_H as H, CHART_PAD as PAD, CHART_W as W, chartScales, type FanPoint, type ObservedPoint } from "../../lib/forecastView";




function path(points: Array<[number, number]>): string {
  return points.map(([px, py], i) => `${i ? "L" : "M"}${px.toFixed(1)},${py.toFixed(1)}`).join(" ");
}

function band(fan: FanPoint[], lo: keyof FanPoint, hi: keyof FanPoint, x: (d: string) => number,
  y: (v: number) => number): string | null {
  const pts = fan.filter((p) => typeof p[lo] === "number" && typeof p[hi] === "number");
  if (pts.length === 0) return null;
  const top = pts.map((p) => [x(p.date), y(p[hi] as number)] as [number, number]);
  const bottom = pts.slice().reverse().map((p) => [x(p.date), y(p[lo] as number)] as [number, number]);
  return `${path([...top, ...bottom])} Z`;
}

function ticks(vmax: number): number[] {
  const step = 10 ** Math.floor(Math.log10(vmax / 3 || 1));
  const nice = [1, 2, 5, 10].map((m) => m * step).find((s) => vmax / s <= 5) ?? step * 10;
  const out: number[] = [];
  for (let v = 0; v <= vmax; v += nice) out.push(v);
  return out;
}

export function ForecastChart({ observed, fan, thresholds, capacity, pastPaths = [], label, unit, previous = [], words }: {
  observed: ObservedPoint[];
  fan: FanPoint[];
  thresholds?: Thresholds | null;
  capacity?: number | null;
  /** Medians of forecasts made earlier, drawn thin (the Season screen). */
  pastPaths?: Array<Array<{ date: string; value: number }>>;
  /** The same weeks of the season before, for comparison (the Season screen). */
  previous?: ObservedPoint[];
  label: string;
  unit?: string | null;
  /** The names of the three lines, in the interface's language. */
  words: { strained: string; critical: string; capacity: string };
}) {
  const c = chartColors(useResolvedTheme());
  const s = useMemo(() => {
    const dates = [...observed.map((o) => o.date), ...fan.map((f) => f.date), ...previous.map((o) => o.date),
      ...pastPaths.flat().map((p) => p.date)];
    const values = [...observed.map((o) => o.value ?? 0), ...fan.map((f) => f.q90), ...previous.map((o) => o.value ?? 0),
      ...pastPaths.flat().map((p) => p.value), thresholds?.critical ?? 0, capacity ?? 0];
    return dates.length ? chartScales(dates, values) : null;
  }, [observed, fan, previous, pastPaths, thresholds, capacity]);
  if (!s) return null;
  const { x, y, vmax } = s;
  const obs = observed.filter((o) => o.value !== null) as Array<{ date: string; value: number }>;
  const lastObs = obs[obs.length - 1];
  const median = fan.length && lastObs
    ? path([[x(lastObs.date), y(lastObs.value)], ...fan.map((f) => [x(f.date), y(f.q50)] as [number, number])])
    : null;
  const outer = band(fan, "q10", "q90", x, y);
  const inner = band(fan, "q25", "q75", x, y);
  const prev = previous.filter((o) => o.value !== null) as Array<{ date: string; value: number }>;
  const firstDate = obs[0]?.date ?? fan[0]?.date;
  const lastDate = fan[fan.length - 1]?.date ?? lastObs?.date;
  const hLine = (v: number, color: string, text: string, dash: string) => (
    <g key={text}>
      <line x1={PAD.left} x2={W - PAD.right} y1={y(v)} y2={y(v)} stroke={color} strokeWidth={1.2} strokeDasharray={dash} />
      <text x={W - PAD.right - 2} y={y(v) - 3} textAnchor="end" fontSize={10} fill={color}>{text}</text>
    </g>
  );
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full" role="img" aria-label={label}>
      {ticks(vmax).map((v) => (
        <g key={v}>
          <line x1={PAD.left} x2={W - PAD.right} y1={y(v)} y2={y(v)} stroke={c.ink} strokeOpacity={0.08} />
          <text x={PAD.left - 6} y={y(v) + 3} textAnchor="end" fontSize={10} fill={c.ink} fillOpacity={0.55}>
            {formatCount(v)}
          </text>
        </g>
      ))}
      {unit && (
        <text x={PAD.left} y={PAD.top - 2} fontSize={10} fill={c.ink} fillOpacity={0.55}>{unit}</text>
      )}
      {thresholds && hLine(thresholds.strained, c.holdout, words.strained, "4 3")}
      {thresholds && hLine(thresholds.critical, c.critical, words.critical, "4 3")}
      {capacity ? hLine(capacity, c.ink, words.capacity, "1 3") : null}
      {outer && <path d={outer} fill={c.forecast} fillOpacity={0.14} stroke="none" />}
      {inner && <path d={inner} fill={c.forecast} fillOpacity={0.24} stroke="none" />}
      {prev.length > 1 && (
        <path d={path(prev.map((o) => [x(o.date), y(o.value)]))} fill="none" stroke={c.noise}
          strokeWidth={1.2} strokeDasharray="2 3" />
      )}
      {pastPaths.map((p, i) => p.length > 0 && (
        <path key={i} d={path(p.map((q) => [x(q.date), y(q.value)]))} fill="none" stroke={c.forecast}
          strokeOpacity={0.35} strokeWidth={1} />
      ))}
      {obs.length > 1 && (
        <path d={path(obs.map((o) => [x(o.date), y(o.value)]))} fill="none" stroke={c.ink} strokeWidth={1.8} />
      )}
      {obs.map((o) => <circle key={o.date} cx={x(o.date)} cy={y(o.value)} r={2} fill={c.ink} />)}
      {median && <path d={median} fill="none" stroke={c.forecast} strokeWidth={2} strokeDasharray="5 3" />}
      {firstDate && (
        <text x={PAD.left} y={H - 8} fontSize={10} fill={c.ink} fillOpacity={0.55}>{firstDate}</text>
      )}
      {lastDate && (
        <text x={W - PAD.right} y={H - 8} textAnchor="end" fontSize={10} fill={c.ink} fillOpacity={0.55}>{lastDate}</text>
      )}
      {lastObs && fan.length > 0 && (
        <line x1={x(lastObs.date)} x2={x(lastObs.date)} y1={PAD.top} y2={H - PAD.bottom} stroke={c.ink}
          strokeOpacity={0.2} strokeDasharray="2 2" />
      )}
    </svg>
  );
}
