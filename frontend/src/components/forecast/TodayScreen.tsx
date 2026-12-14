// Today: the screen the person on duty reads. For each service, its alert level now and over
// the next days (the expected value and the high end), the forecast against its thresholds and
// capacity, the phase of the season; what moved since yesterday; and, on every figure, "Why
// this number?". Every number is the stored run's: nothing is computed on view.
import type { Run, ServiceForecast } from "../../lib/forecasts";
import { formatCount, quantileAt } from "../../lib/forecasts";
import { ForecastChart } from "./ForecastChart";
import { chartWords, fanOf, type FT, useFT } from "../../lib/forecastView";
import { LevelBadge, WhyThisNumber } from "./shared";

function changeText(T: FT, c: Run["changes"][number], labels: Record<string, string>): string {
  switch (c.kind) {
    case "new_data":
      return T("changes.newData", { feed: c.feed ?? "-", last: c.last_date ?? "-" });
    case "feed_failed":
      return T("changes.feedFailed", { feed: c.feed ?? "-" });
    case "feed_late":
      return T("changes.feedLate", { feed: c.feed ?? "-", days: c.days_late ?? 0 });
    case "level_changed":
      return T(c.level === "level_high_end" ? "changes.levelHighEnd" : "changes.levelNow", {
        service: labels[c.service ?? ""] ?? c.service ?? "-",
        from: c.from ? T(`level.${c.from}`) : "-", to: c.to ? T(`level.${c.to}`) : "-" });
    default:
      return "";
  }
}

export function ServiceCard({ k, s, runDay, compact = false }: { k: string; s: ServiceForecast; runDay: string;
  compact?: boolean }) {
  const T = useFT();
  if (s.state === "awaiting_data") {
    return (
      <section className="rounded-xl border border-dashed border-white/15 p-4" data-service={k}>
        <h3 className="text-sm font-semibold text-white/80">{s.label}</h3>
        <p className="mt-1 text-[12px] text-muted">{T("today.awaitingData")}</p>
        {s.note && <p className="mt-1 text-[11px] text-muted">{s.note}</p>}
      </section>
    );
  }
  if (s.state !== "done") {
    return (
      <section className="rounded-xl border border-white/10 p-4" data-service={k}>
        <h3 className="text-sm font-semibold text-white/80">{s.label}</h3>
        <p className="mt-1 text-[12px] text-amber-300">{T(`today.state.${s.state}`)}</p>
        {s.error && <p className="mt-1 text-[11px] text-muted">{s.error}</p>}
      </section>
    );
  }
  const n = (s.dates ?? []).length;
  const peakK = Array.from({ length: n }, (_, i) => i)
    .reduce((best, i) => ((quantileAt(s, "0.9", i) ?? 0) > (quantileAt(s, "0.9", best) ?? 0) ? i : best), 0);
  return (
    <section className="rounded-xl border border-white/10 bg-white/[0.02] p-4" data-service={k}>
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="mr-auto text-sm font-semibold text-white/90">{s.label}</h3>
        <LevelBadge level={s.level_now} prefix={T("today.now")} />
        <LevelBadge level={s.level_high_end} prefix={T("today.highEnd")} />
      </div>
      <p className="mt-1 text-[12px] text-white/70">
        {T("today.lastObserved", { value: formatCount(s.last_observed?.value), unit: s.unit ?? "",
          date: s.last_observed?.date ?? "-" })}
        {" · "}
        {T("today.ahead", { date: s.dates?.[n - 1] ?? "-", median: formatCount(quantileAt(s, "0.5", n - 1)),
          high: formatCount(quantileAt(s, "0.9", peakK)) })}
        {s.phase && <>{" · "}{T("today.phase", { n: s.phase.phase, name: T(`phase.${s.phase.name}`) })}</>}
      </p>
      {s.strained_from && (
        <p className="mt-1 text-[12px] text-amber-300">{T("today.strainedFrom", { date: s.strained_from })}</p>
      )}
      <div className="mt-2">
        <ForecastChart observed={(s.observed ?? []).slice(compact ? -12 : 0)} fan={fanOf(s)} thresholds={s.thresholds}
          capacity={s.capacity} label={T("today.chartLabel", { service: s.label })} unit={s.unit} words={chartWords(T)}
          today={runDay} />
        <p className="text-[11px] text-muted">{T("today.legend")}</p>
      </div>
      <WhyThisNumber s={s} runDay={runDay} />
    </section>
  );
}

export function TodayScreen({ run, compact = false }: { run: Run | null; compact?: boolean }) {
  const T = useFT();
  if (!run) {
    return <p className="text-sm text-muted">{T("today.noRun")}</p>;
  }
  const labels = Object.fromEntries(Object.entries(run.services).map(([k, s]) => [k, s.label]));
  const withData = Object.entries(run.services).filter(([, s]) => s.state !== "awaiting_data");
  const waiting = Object.entries(run.services).filter(([, s]) => s.state === "awaiting_data");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-white/70">
        <span>{T("today.runOf", { day: run.run_day })}</span>
        <LevelBadge level={run.level} prefix={T("today.overall")} />
        {run.state === "partial" && <span className="text-amber-300">{T("today.partial")}</span>}
      </div>
      <section aria-labelledby="fc-moved" className="rounded-xl border border-white/10 p-3">
        <h3 id="fc-moved" className="text-[12px] font-semibold uppercase tracking-wide text-muted">{T("today.moved")}</h3>
        {run.changes.length === 0 ? (
          <p className="mt-1 text-[12px] text-white/70">{T("today.nothingMoved")}</p>
        ) : (
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-[12px] text-white/80">
            {run.changes.map((c, i) => <li key={i}>{changeText(T, c, labels)}</li>)}
          </ul>
        )}
      </section>
      <div className={`grid gap-4 ${compact ? "" : "lg:grid-cols-2"}`}>
        {withData.map(([k, s]) => <ServiceCard key={k} k={k} s={s} runDay={run.run_day} compact={compact} />)}
      </div>
      {waiting.length > 0 && (
        <div className="grid gap-3 sm:grid-cols-3">
          {waiting.map(([k, s]) => <ServiceCard key={k} k={k} s={s} runDay={run.run_day} />)}
        </div>
      )}
    </div>
  );
}
