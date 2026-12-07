// Decisions: per alert, who acknowledged it and what was done (staff, beds, escalated...), with
// notes; each entry tied to the run it answered and the levels that run gave. An entry is never
// changed: a correction is a new entry.
import { useCallback, useEffect, useState } from "react";
import { errorText } from "../../lib/api";
import type { Decision, DecisionAction, Run } from "../../lib/forecasts";
import { addForecastDecision, DECISION_ACTIONS, fetchForecastDecisions } from "../../lib/forecasts";
import { DATE_TIME, formatDate } from "../../lib/formatDate";
import { useAction } from "../../lib/useAction";
import { useI18n } from "../../i18n/LanguageProvider";
import { ActionError } from "../ActionError";
import { useFT } from "../../lib/forecastView";
import { LevelBadge } from "./shared";

export function DecisionsScreen({ forecastId, run, canWrite }: { forecastId: string; run: Run | null; canWrite: boolean }) {
  const T = useFT();
  const { lang } = useI18n();
  const [decisions, setDecisions] = useState<Decision[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const services = Object.entries(run?.services ?? {}).filter(([, s]) => s.state === "done");
  const [service, setService] = useState(services[0]?.[0] ?? "");
  const [action, setAction] = useState<DecisionAction>("acknowledged");
  const [note, setNote] = useState("");
  const labels = Object.fromEntries(Object.entries(run?.services ?? {}).map(([k, s]) => [k, s.label]));
  const load = useCallback(() => {
    fetchForecastDecisions(forecastId).then((r) => setDecisions(r.decisions), (e) => setError(errorText(e)));
  }, [forecastId]);
  useEffect(load, [load]);
  const add = useAction(async () => {
    await addForecastDecision(forecastId, { service, action, note: note.trim() || undefined, run_day: run?.run_day });
    setNote("");
    load();
  });
  return (
    <div className="space-y-4">
      {canWrite && run && services.length > 0 && (
        <form className="space-y-2 rounded-xl border border-white/10 p-3"
          onSubmit={(e) => { e.preventDefault(); void add.run(); }}>
          <p className="text-[12px] text-white/70">{T("decisions.forRun", { day: run.run_day })}</p>
          <div className="flex flex-wrap gap-2">
            <select aria-label={T("decisions.service")} value={service} onChange={(e) => setService(e.target.value)}
              className="rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-[12px]">
              {services.map(([k, s]) => <option key={k} value={k}>{s.label}</option>)}
            </select>
            <select aria-label={T("decisions.action")} value={action}
              onChange={(e) => setAction(e.target.value as DecisionAction)}
              className="rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-[12px]">
              {DECISION_ACTIONS.map((a) => <option key={a} value={a}>{T(`decisions.actions.${a}`)}</option>)}
            </select>
          </div>
          <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={2000}
            placeholder={T("decisions.notePlaceholder")} aria-label={T("decisions.note")}
            className="w-full rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-[12px]" />
          <div className="flex items-center gap-2">
            <button type="submit" disabled={add.busy || !service}
              className="rounded bg-brand-500 px-3 py-1 text-[12px] font-medium text-onsolid hover:brightness-90 disabled:opacity-50">
              {T("decisions.record")}
            </button>
            <ActionError error={add.error} />
          </div>
        </form>
      )}
      {error && <p className="text-sm text-rose-300">{error}</p>}
      {decisions && decisions.length === 0 && <p className="text-sm text-muted">{T("decisions.none")}</p>}
      {decisions && decisions.length > 0 && (
        <ul className="space-y-2">
          {decisions.map((d) => (
            <li key={d.id} className="rounded-lg border border-white/10 p-2 text-[12px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-white/90">{T(`decisions.actions.${d.action}`)}</span>
                <span className="text-white/70">{labels[d.service] ?? d.service}</span>
                <LevelBadge level={d.level_now} prefix={T("today.now")} />
                <LevelBadge level={d.level_high_end} prefix={T("today.highEnd")} />
                <span className="ml-auto text-muted">
                  {T("decisions.by", { who: d.by === "master" ? T("decisions.master") : d.by ?? "-",
                    when: d.created_at ? formatDate(d.created_at, lang, DATE_TIME) : "-", day: d.run_day })}
                </span>
              </div>
              {d.note && <p className="mt-1 whitespace-pre-wrap text-white/80">{d.note}</p>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
