// Setup: the forecast's name, horizon and status, the two gates of the roadmap (the data
// agreement, the services' confirmation), and each service's capacity and thresholds. The six
// evidence questions (L1 to L6) have their own screen, Evidence.
import { useState } from "react";
import type { ForecastDetail, ForecastStatus, Service } from "../../lib/forecasts";
import { deleteServiceCounts, downloadServiceTemplate, putForecastService, updateForecast,
  uploadServiceCounts } from "../../lib/forecasts";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";
import { useFT } from "../../lib/forecastView";

const STATUSES: readonly ForecastStatus[] = ["development", "shadow", "in_service", "archived"];

function num(v: string): number | null {
  const n = Number(v.replace(",", "."));
  return v.trim() === "" || !Number.isFinite(n) ? null : n;
}

function ServiceCounts({ forecastId, s, agreement, canWrite, onSaved }: { forecastId: string; s: Service;
  agreement: boolean; canWrite: boolean; onSaved: () => void }) {
  const T = useFT();
  const uploaded = s.target?.feed === `service_${s.key}`;
  const [done, setDone] = useState<string | null>(null);
  const upload = useAction(async (file: File) => {
    const r = await uploadServiceCounts(forecastId, s.key, file);
    setDone(T("setup.uploaded", { rows: r.rows, first: r.first_date, last: r.last_date }));
    onSaved();
  });
  const remove = useAction(async () => {
    if (!window.confirm(T("setup.deleteConfirm", { service: s.label }))) return;
    await deleteServiceCounts(forecastId, s.key);
    setDone(null);
    onSaved();
  });
  const template = useAction(() => downloadServiceTemplate(forecastId, s.key));
  if (s.target && !uploaded) return null;
  return (
    <div className="mt-1 space-y-1 border-t border-white/5 pt-1">
      {!agreement ? (
        <p className="text-muted">{T("setup.countsWait")}</p>
      ) : canWrite && (
        <div className="flex flex-wrap items-center gap-2">
          <label className="cursor-pointer rounded border border-white/15 px-2 py-1 hover:bg-white/5">
            {uploaded ? T("setup.uploadAgain") : T("setup.upload")}
            <input type="file" accept=".csv,text/csv" className="sr-only" disabled={upload.busy}
              onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) void upload.run(file); }} />
          </label>
          <button type="button" onClick={() => void template.run()} className="text-brand-300 hover:underline">
            {T("setup.template")}
          </button>
          {uploaded && (
            <button type="button" onClick={() => void remove.run()} disabled={remove.busy}
              className="text-rose-300 hover:underline disabled:opacity-50">{T("setup.deleteCounts")}</button>
          )}
          <ActionError error={upload.error ?? remove.error ?? template.error} />
        </div>
      )}
      {done && <p className="text-emerald-300">{done}</p>}
      <p className="text-[11px] text-muted">{T("setup.countsRule")}</p>
    </div>
  );
}

function ServiceRow({ forecastId, s, onSaved, canWrite, agreement }: { forecastId: string; s: Service; onSaved: () => void;
  canWrite: boolean; agreement: boolean }) {
  const T = useFT();
  const [capacity, setCapacity] = useState(s.capacity?.toString() ?? "");
  const [strained, setStrained] = useState(s.strained?.toString() ?? "");
  const [critical, setCritical] = useState(s.critical?.toString() ?? "");
  const save = useAction(async () => {
    await putForecastService(forecastId, s.key, { label: s.label, unit: s.unit, target: s.target, predictors: s.predictors,
      capacity: num(capacity), strained: num(strained), critical: num(critical), note: s.note });
    onSaved();
  });
  const field = (label: string, value: string, set: (v: string) => void) => (
    <label className="flex flex-col gap-0.5">
      <span className="text-muted">{label}</span>
      <input value={value} onChange={(e) => set(e.target.value)} inputMode="decimal" disabled={!canWrite}
        className="w-24 rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1" />
    </label>
  );
  return (
    <li className="rounded-lg border border-white/10 p-2">
      <div className="font-medium text-white/90">{s.label}</div>
      <div className="text-muted">
        {s.target ? T("setup.series", { feed: s.target.feed, column: s.target.column, n: s.predictors.length })
          : T("setup.awaiting")}
      </div>
      <div className="mt-1 flex flex-wrap items-end gap-2">
        {field(T("setup.capacity"), capacity, setCapacity)}
        {field(T("level.strained"), strained, setStrained)}
        {field(T("level.critical"), critical, setCritical)}
        {canWrite && (
          <button type="button" onClick={() => void save.run()} disabled={save.busy}
            className="rounded border border-white/15 px-2 py-1 hover:bg-white/5 disabled:opacity-50">{T("setup.save")}</button>
        )}
        <ActionError error={save.error} />
      </div>
      <p className="mt-1 text-[11px] text-muted">{T("setup.thresholdsHint")}</p>
      <ServiceCounts forecastId={forecastId} s={s} agreement={agreement} canWrite={canWrite} onSaved={onSaved} />
    </li>
  );
}

export function SetupScreen({ forecast, canWrite, onSaved }: { forecast: ForecastDetail; canWrite: boolean; onSaved: () => void }) {
  const T = useFT();
  const [horizon, setHorizon] = useState(String(forecast.horizon_days));
  const patch = useAction(async (body: Parameters<typeof updateForecast>[1]) => {
    await updateForecast(forecast.id, body);
    onSaved();
  });
  return (
    <div className="space-y-4 text-[12px]">
      <section className="space-y-2 rounded-xl border border-white/10 p-3">
        <h3 className="font-semibold text-white/90">{T("setup.status")}</h3>
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label={T("setup.status")} value={forecast.status} disabled={!canWrite || patch.busy}
            onChange={(e) => void patch.run({ status: e.target.value as ForecastStatus })}
            className="rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1">
            {STATUSES.map((s) => <option key={s} value={s}>{T(`status.${s}`)}</option>)}
          </select>
          <span className="text-muted">{T(`statusHint.${forecast.status}`)}</span>
        </div>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={forecast.data_agreement_signed} disabled={!canWrite || patch.busy}
            onChange={(e) => void patch.run({ data_agreement_signed: e.target.checked })} className="accent-brand-500" />
          {T("setup.agreement")}
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={forecast.services_confirmed} disabled={!canWrite || patch.busy}
            onChange={(e) => void patch.run({ services_confirmed: e.target.checked })} className="accent-brand-500" />
          {T("setup.confirmed")}
        </label>
        <label className="flex items-center gap-2">
          {T("setup.horizon")}
          <input value={horizon} onChange={(e) => setHorizon(e.target.value)} inputMode="numeric" disabled={!canWrite}
            className="w-16 rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1" />
          {canWrite && (
            <button type="button" disabled={patch.busy} onClick={() => void patch.run({ horizon_days: Number(horizon) })}
              className="rounded border border-white/15 px-2 py-1 hover:bg-white/5 disabled:opacity-50">{T("setup.save")}</button>
          )}
        </label>
        <ActionError error={patch.error} />
      </section>
      <section className="space-y-2">
        <h3 className="font-semibold text-white/90">{T("setup.services")}</h3>
        <ul className="space-y-2">
          {forecast.services.map((s) => (
            <ServiceRow key={s.key} forecastId={forecast.id} s={s} onSaved={onSaved} canWrite={canWrite}
              agreement={forecast.data_agreement_signed} />
          ))}
        </ul>
      </section>
    </div>
  );
}
