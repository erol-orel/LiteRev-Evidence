// Data: every feed with its freshness (how late its last value is against its usual delay),
// its gaps over the last year, and its fetches, each kept as a version when its content changed.
import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { errorText } from "../../lib/api";
import type { AccessEntry, FeedStatus } from "../../lib/forecasts";
import { fetchAccessLog, fetchForecastFeeds, refreshForecastFeeds } from "../../lib/forecasts";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";
import { useFT } from "../../lib/forecastView";
import { DATE_TIME, formatDate } from "../../lib/formatDate";
import { useI18n } from "../../i18n/LanguageProvider";

const STATE_CLASS: Record<string, string> = {
  new: "text-emerald-300", unchanged: "text-white/70", empty: "text-amber-300", error: "text-rose-300",
};

export function DataScreen({ forecastId, canWrite, onWork }: { forecastId: string; canWrite: boolean; onWork?: () => void }) {
  const T = useFT();
  const { lang } = useI18n();
  const [feeds, setFeeds] = useState<FeedStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    fetchForecastFeeds(forecastId).then((r) => setFeeds(r.feeds), (e) => setError(errorText(e)));
  }, [forecastId]);
  useEffect(load, [load]);
  const refresh = useAction(async () => { await refreshForecastFeeds(forecastId); onWork?.(); });
  const [log, setLog] = useState<AccessEntry[] | null>(null);
  useEffect(() => { fetchAccessLog(forecastId).then((r) => setLog(r.entries), () => setLog(null)); }, [forecastId]);
  return (
    <div className="space-y-3">
      {canWrite && (
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => void refresh.run()} disabled={refresh.busy}
            className="inline-flex items-center gap-1 rounded border border-white/15 px-2 py-1 text-[12px] hover:bg-white/5 disabled:opacity-50">
            <RefreshCw size={12} /> {T("data.refresh")}
          </button>
          <span className="text-[11px] text-muted">{T("data.refreshHint")}</span>
          <ActionError error={refresh.error} />
        </div>
      )}
      {error && <p className="text-sm text-rose-300">{error}</p>}
      {!feeds && !error && <p className="text-sm text-muted">{T("loading")}</p>}
      {feeds?.map((f) => (
        <section key={f.key} className="rounded-xl border border-white/10 p-3 text-[12px]">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="mr-auto font-semibold text-white/90">{f.label}</h3>
            {f.late && <span className="rounded border border-amber-500/50 bg-amber-500/15 px-2 text-amber-300">{T("data.late")}</span>}
            <span className="text-muted">{f.connector}</span>
          </div>
          {f.current ? (
            <p className="mt-1 text-white/75">
              {T("data.current", { last: f.current.last_date ?? "-", rows: f.current.rows ?? 0,
                delay: f.delay_days ?? "-", usual: f.lag_days ?? "-", versions: f.versions })}
              {f.gaps_last_year?.missing !== null && f.gaps_last_year?.missing !== undefined && (
                <>{" · "}{T("data.gaps", { n: f.gaps_last_year.missing })}</>
              )}
            </p>
          ) : (
            <p className="mt-1 text-amber-300">{T("data.never")}</p>
          )}
          {f.fetches.length > 0 && (
            <details className="mt-1">
              <summary className="cursor-pointer text-brand-300">{T("data.fetches", { n: f.fetches.length })}</summary>
              <ul className="mt-1 space-y-0.5">
                {f.fetches.map((x) => (
                  <li key={x.fetch_id}>
                    <span className="text-muted">{x.fetch_day}</span>{" "}
                    <span className={STATE_CLASS[x.state] ?? ""}>{T(`data.state.${x.state}`)}</span>
                    {x.version_id ? ` · ${T("data.version", { id: x.version_id })}` : ""}
                    {x.last_date ? ` · ${T("data.until", { last: x.last_date })}` : ""}
                    {x.error ? ` · ${x.error}` : ""}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      ))}
      {log && log.length > 0 && (
        <section className="rounded-xl border border-white/10 p-3 text-[12px]">
          <h3 className="font-semibold text-white/90">{T("data.accessLog")}</h3>
          <p className="text-muted">{T("data.accessLogHint")}</p>
          <ul className="mt-1 max-h-64 space-y-0.5 overflow-y-auto">
            {log.map((e) => (
              <li key={e.id} className="text-white/75">
                <span className="text-muted">{formatDate(e.at, lang, DATE_TIME, "-")}</span>{" "}
                {T(`data.access.${e.action}`)} · {e.by === "master" ? T("decisions.master") : e.by === "schedule" ? T("data.schedule") : e.by ?? "-"}
                {e.service ? ` · ${e.service}` : ""}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
