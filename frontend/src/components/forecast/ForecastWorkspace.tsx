// The forecast workspace (forecast phase F2), behind the preview `forecast`: one forecast at a
// time, opening on Today, the screen the person on duty reads, with Season, Decisions, Data,
// Model, Setup and Sharing beside it. `OperationsPage` is its light front door for the services
// (#ops): Today, Season, Decisions and Sharing, for a phone, without the review vocabulary;
// it opens for any key a forecast is shared with (api/forecast_sharing.py). What a key may do
// is its role in the forecast: its owner everything, a decider logs decisions, a viewer reads.
import { useState } from "react";
import { Play } from "lucide-react";
import { useCanWrite } from "../../lib/access";
import { createForecast, startForecastRun } from "../../lib/forecasts";
import { type ForecastTab, genevaToday, OPERATIONS_TABS, useFT, useForecast, useForecastList,
  WORKBENCH_TABS } from "../../lib/forecastView";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";
import { DataScreen } from "./DataScreen";
import { DecisionsScreen } from "./DecisionsScreen";
import { EvidenceScreen } from "./EvidenceScreen";
import { ModelScreen } from "./ModelScreen";
import { SeasonScreen } from "./SeasonScreen";
import { SetupScreen } from "./SetupScreen";
import { SharingScreen } from "./SharingScreen";
import { TodayScreen } from "./TodayScreen";

export function ForecastScreens({ id, tabs, compact = false, onGone }: { id: string; tabs: readonly ForecastTab[];
  compact?: boolean;
  /** After this key left the forecast: it no longer exists for it. */
  onGone?: () => void }) {
  const T = useFT();
  const canAct = useCanWrite();
  const { detail, run, error, reload } = useForecast(id);
  const role = detail?.my_role ?? "owner";
  // The owner changes the forecast; a decider logs decisions; anyone who opens it may ask for
  // the emails of its levels, and a member may leave.
  const canWrite = canAct && role === "owner";
  const canDecide = canAct && (role === "owner" || role === "decider");
  const [tab, setTab] = useState<ForecastTab>("today");
  const runNow = useAction(async () => { await startForecastRun(id); await reload(); });
  const today = genevaToday();
  const madeToday = detail?.last_run?.run_day === today;
  if (error) return <p className="text-sm text-rose-300">{error}</p>;
  if (!detail) return <p className="text-sm text-muted">{T("loading")}</p>;
  const services = detail.services.filter((s) => s.target).map((s) => ({ key: s.key, label: s.label }));
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="mr-auto text-lg font-semibold text-white/90">{detail.name}</h2>
        <span className="rounded border border-white/15 px-2 py-0.5 text-[11px] text-white/70">{T(`status.${detail.status}`)}</span>
        {role !== "owner" && (
          <span className="rounded border border-white/15 px-2 py-0.5 text-[11px] text-muted" data-testid="forecast-role">
            {T(`share.role.${role}`)}
          </span>
        )}
        {detail.busy && <span className="text-[11px] text-amber-300">{T("busy", { kind: T(`work.${detail.busy.kind}`) })}</span>}
        {canWrite && !madeToday && !compact && (
          <button type="button" onClick={() => void runNow.run()} disabled={runNow.busy || !!detail.busy}
            className="inline-flex items-center gap-1 rounded border border-white/15 px-2 py-1 text-[12px] hover:bg-white/5 disabled:opacity-50">
            <Play size={12} /> {T("runToday")}
          </button>
        )}
        <ActionError error={runNow.error} />
      </div>
      {detail.status !== "in_service" && (
        <p className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-[12px] text-amber-300">
          {T(`banner.${detail.status}`)}
        </p>
      )}
      <nav className="flex flex-wrap gap-1" aria-label={T("tabsLabel")}>
        {tabs.map((k) => (
          <button key={k} type="button" onClick={() => setTab(k)} aria-current={tab === k ? "page" : undefined}
            className={`rounded-lg px-3 py-1.5 text-[12px] ${tab === k ? "bg-brand-500/20 text-brand-300" : "text-white/70 hover:bg-white/5"}`}>
            {T(`tab.${k}`)}
          </button>
        ))}
      </nav>
      {tab === "today" && <TodayScreen run={run} compact={compact} />}
      {tab === "season" && <SeasonScreen forecastId={id} services={services} />}
      {tab === "decisions" && <DecisionsScreen forecastId={id} run={run} canWrite={canDecide} />}
      {tab === "evidence" && <EvidenceScreen forecastId={id} canWrite={canWrite} />}
      {tab === "data" && <DataScreen forecastId={id} canWrite={canWrite} onWork={() => void reload()} />}
      {tab === "model" && <ModelScreen forecast={detail} canWrite={canWrite} onWork={() => void reload()} />}
      {tab === "setup" && <SetupScreen forecast={detail} canWrite={canWrite} onSaved={() => void reload()} />}
      {tab === "sharing" && (
        <SharingScreen forecastId={id} forecastName={detail.name} canWrite={canAct}
          onLeft={() => (onGone ? onGone() : globalThis.location?.reload())} />
      )}
    </div>
  );
}


export function ForecastWorkspace() {
  const T = useFT();
  const canWrite = useCanWrite();
  const { list, error, reload } = useForecastList();
  const [picked, setPicked] = useState<string | null>(null);
  const create = useAction(async () => {
    const made = await createForecast("geneva-respiratory");
    setPicked(made.id);
    reload();
  });
  const id = picked ?? list?.[0]?.id ?? null;
  return (
    <div className="mx-auto max-w-[1380px] space-y-4 px-6 py-6">
      <p className="text-[12px] text-muted">{T("intro")}</p>
      {error && <p className="text-sm text-rose-300">{error}</p>}
      {list && list.length > 1 && (
        <label className="flex items-center gap-2 text-[12px] text-white/70">
          {T("pick")}
          <select value={id ?? ""} onChange={(e) => setPicked(e.target.value)}
            className="rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1">
            {list.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
          </select>
        </label>
      )}
      {list && list.length === 0 && (
        <div className="space-y-2 rounded-xl border border-white/10 p-4">
          <p className="text-sm text-white/80">{T("none")}</p>
          {canWrite && (
            <button type="button" onClick={() => void create.run()} disabled={create.busy}
              className="rounded bg-brand-500 px-3 py-1.5 text-[12px] font-medium text-onsolid hover:brightness-90 disabled:opacity-50">
              {T("createGeneva")}
            </button>
          )}
          <ActionError error={create.error} />
        </div>
      )}
      {id && <ForecastScreens key={id} id={id} tabs={WORKBENCH_TABS} onGone={() => { setPicked(null); reload(); }} />}
    </div>
  );
}

/** The services' front door (#ops): Today, Season and Decisions of one forecast, readable on a
 *  phone, and nothing of the review workbench. */
export function OperationsPage({ forecastId }: { forecastId: string | null }) {
  const T = useFT();
  const { list, error } = useForecastList();
  const id = forecastId ?? list?.[0]?.id ?? null;
  return (
    <div className="min-h-screen bg-[image:var(--app-shell)] text-white">
      <header className="border-b border-white/8 bg-[rgb(var(--surface)/0.8)] px-4 py-3">
        <div className="mx-auto flex max-w-3xl items-center gap-3">
          <img src="/literev-logo.png" alt="" className="h-8 w-auto" />
          <h1 className="text-base font-semibold">{T("ops.title")}</h1>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-4 py-4">
        {error && <p className="text-sm text-rose-300">{error}</p>}
        {list && !id && <p className="text-sm text-muted">{T("ops.none")}</p>}
        {id && <ForecastScreens key={id} id={id} tabs={OPERATIONS_TABS} compact />}
      </main>
    </div>
  );
}
