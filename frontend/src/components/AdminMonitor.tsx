import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, Gauge, KeyRound, PauseCircle, X } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import {
  AdminKeyRefused,
  AdminNotConfigured,
  SAVE_KEY_BUTTON,
  TONE_BAR,
  TONE_TEXT,
  adminHashRequested,
  barPercent,
  ceilingHint,
  clearAdminKey,
  createAdminPoller,
  fetchAdminLimits,
  fetchAdminMonitor,
  formatAge,
  formatClock,
  formatDay,
  formatUsd,
  groupRolePauses,
  hasAdminKey,
  isRateLimited,
  limitErrors,
  providerCost,
  putAdminLimits,
  resetAdminLimit,
  ripeLookupUrl,
  scheduledSummary,
  setAdminKey,
  shareTone,
  spendLabel,
  type AdminPoller,
  type LimitsContext,
  type LimitsPayload,
  type MonitorPayload,
  type MonitorProcess,
  type ScheduledOverview,
  type SettingValue,
  type WatchedSource,
} from "../lib/adminMonitor";
import { isAdminPause, pauseReasonText } from "../lib/llmPause";
import { LimitsSection, SettingRow } from "./AdminLimits";
import { AdminUsers } from "./AdminUsers";
import { Backdrop } from "./Backdrop";
import { useEscape } from "../lib/useEscape";

/** What the server said of the stored key: fine, refused (401), or no admin key there (404). */
type KeyState = "ok" | "refused" | "absent";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{title}</h3>
      {children}
    </section>
  );
}

function Figure({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1.5">
      <p className="text-[10px] text-white/50">{label}</p>
      <p className="text-sm font-semibold tabular-nums text-white">{value}</p>
      {hint && <p className="text-[10px] text-muted">{hint}</p>}
    </div>
  );
}

/** The address a scenario was created from, small and muted, linked to its RIPE lookup; nothing
 *  at all when it was not recorded. Only here: the public scenario no longer carries it. */
function CreatorAddress({ ip }: { ip: string | null | undefined }) {
  const { t } = useI18n();
  if (!ip) return null;
  const [before, after = ""] = t("admin.processes.createdFrom").split("{ip}");
  return (
    <span className="font-mono text-[10px] text-muted" data-testid="creator-address">
      {before}
      <a href={ripeLookupUrl(ip)} target="_blank" rel="noopener noreferrer" title={t("admin.processes.ripeLookup")}
        className="underline decoration-white/20 underline-offset-2 hover:text-white/70">{ip}</a>
      {after}
    </span>
  );
}

function ProcessLine({ p }: { p: MonitorProcess }) {
  const { t, lang } = useI18n();
  const P = (k: string) => t(`admin.processes.${k}`);
  const kind = t(`admin.processes.kinds.${p.kind}`);
  const pct = p.progress && p.progress.total > 0 ? Math.round((100 * p.progress.done) / p.progress.total) : null;
  // The last error of a job that goes on (a refused Cohere batch in a scoring sweep): muted,
  // never drawn as a pause.
  const lastError = typeof p.detail?.last_error === "string" && p.detail.last_error ? p.detail.last_error : null;
  return (
    <li className="rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1.5 text-[11px]">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium text-white">{kind.startsWith("admin.") ? p.kind : kind}</span>
        <span className="min-w-0 truncate text-white/70" title={p.scenario_id ?? ""}>
          {p.scenario_name ?? p.scenario_id ?? P("corpus")}
        </span>
        {p.scenario_id && <CreatorAddress ip={p.created_ip} />}
        <span className="ml-auto text-muted">{P("age").replace("{age}", formatAge(p.age_s, lang))}</span>
      </div>
      <div className="mt-0.5 flex flex-wrap gap-x-2 text-white/50">
        {p.step && <span>{P("step").replace("{step}", p.step)}</span>}
        {p.progress && <span className="tabular-nums">{p.progress.done.toLocaleString()} / {p.progress.total.toLocaleString()}{pct != null ? ` (${pct} %)` : ""}</span>}
        {p.paused && <span className="text-amber-300">{P("pausedBy").replace("{reason}", pauseReasonText(p.paused, t))}</span>}
        {lastError && <span className="text-muted" data-testid="process-last-error">
          {P("lastError").replace("{error}", pauseReasonText(lastError, t))}</span>}
      </div>
      {p.progress && (
        <div className="mt-1 h-1 overflow-hidden rounded-full bg-white/10">
          <div className="h-full rounded-full bg-brand-400" style={{ width: `${pct ?? 0}%` }} />
        </div>
      )}
    </li>
  );
}

/** The jobs the API runs once a day by itself (the living review, the model monitor, the alert
 *  digests): each job's hour, today's runs, its last and next run, and the recent failures.
 *  Times in Geneva, the schedule's zone. */
/** The sources the worker watches: CORE's state, since when, and what it last said. */
export function WatchedSources({ rows }: { rows: WatchedSource[] }) {
  const { t, lang } = useI18n();
  const W = (k: string) => t(`admin.sources.${k}`);
  const when = (iso: string | null) => (iso ? `${formatDay(iso, lang)} ${formatClock(iso, lang)}` : "-");
  const tone = (state: string) => (state === "up" ? "text-emerald-300" : state === "limited" ? "text-amber-300" : "text-rose-300");
  return (
    <ul className="space-y-1.5 text-[11px]" data-testid="admin-sources">
      {rows.map((r) => (
        <li key={r.source}>
          <span className="font-semibold uppercase text-white/90">{r.source}</span>{" "}
          <span className={tone(r.state)}>{W(`state.${r.state}`)}</span>{" "}
          <span className="text-muted">{W("since").replace("{when}", when(r.since))}</span>
          <span className="text-muted"> · {W("checked").replace("{when}", when(r.checked_at))}</span>
          {r.state !== "up" && r.last_ok_at && (
            <span className="text-muted"> · {W("lastOk").replace("{when}", when(r.last_ok_at))}</span>
          )}
          {r.alerted_at && <span className="text-muted"> · {W("emailed").replace("{when}", when(r.alerted_at))}</span>}
          {r.last_said && <p className="break-words text-white/70">{r.last_said}</p>}
        </li>
      ))}
    </ul>
  );
}

function ScheduledJobs({ s }: { s: ScheduledOverview }) {
  const { t, lang } = useI18n();
  const S = (k: string) => t(`admin.scheduled.${k}`);
  const named = (group: string, key: string) => {
    const said = t(`admin.scheduled.${group}.${key}`);
    return said.startsWith("admin.") ? key : said;
  };
  const when = (iso: string | null | undefined) =>
    iso ? `${formatDay(iso, lang, s.timezone)} ${formatClock(iso, lang, s.timezone)}` : "-";
  return (
    <div className="space-y-1.5 text-[11px]" data-testid="admin-scheduled">
      {!s.enabled && <p className="text-amber-300">{S("off")}</p>}
      {s.error && <p className="text-rose-300">{S("readError").replace("{error}", s.error)}</p>}
      <ul className="space-y-1.5">
        {s.jobs.map((j) => {
          const summary = scheduledSummary(j.today, (state) => named("states", state));
          return (
            <li key={j.job} className="rounded-lg border border-white/10 px-2.5 py-1.5 text-white/65">
              <p className="flex flex-wrap items-baseline justify-between gap-x-2">
                <span className="font-medium text-white">{named("jobs", j.job)}</span>
                <span className="text-white/50">{j.at ? S("at").replace("{time}", j.at) : S("jobOff")}</span>
              </p>
              <p className="text-white/55">
                {summary ? S("today").replace("{summary}", summary) : S("nothingToday")}
                {j.new_papers_today > 0 && ` · ${S("newPapers").replace("{n}", String(j.new_papers_today))}`}
              </p>
              {j.last_run && (
                <p className={j.last_run.state === "done" || j.last_run.state === "running" ? "text-white/50" : "text-amber-300"}>
                  {S("lastRun").replace("{time}", when(j.last_run.finished_at ?? j.last_run.started_at))
                    .replace("{state}", named("states", j.last_run.state))}
                </p>
              )}
              {j.next_run_at && <p className="text-white/50">{S("nextRun").replace("{time}", when(j.next_run_at))}</p>}
            </li>
          );
        })}
      </ul>
      {s.failures.length > 0 && (
        <div>
          <p className="font-medium text-white/80">{S("failures")}</p>
          <ul className="mt-0.5 space-y-0.5 text-rose-300">
            {s.failures.map((f) => (
              <li key={f.id} className="break-words">
                {S("failure").replace("{job}", named("jobs", f.job)).replace("{scenario}", f.scenario_id)
                  .replace("{error}", f.error ?? named("states", f.state))}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The owner's admin monitor. Nothing renders without a stored admin key; the key prompt
 *  appears only when the app is opened with #admin. */
export function AdminMonitor() {
  const { t, lang } = useI18n();
  const A = (k: string) => t(`admin.${k}`);
  const [hasKey, setHasKey] = useState<boolean>(() => hasAdminKey());
  const [prompt, setPrompt] = useState<boolean>(() => adminHashRequested() && !hasAdminKey());
  const [checking, setChecking] = useState(false);
  const [keyDraft, setKeyDraft] = useState("");
  const [keyState, setKeyState] = useState<KeyState>("ok");
  const [open, setOpen] = useState<boolean>(() => adminHashRequested() && hasAdminKey());
  const [data, setData] = useState<MonitorPayload | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  /** The server answers 429: too many refused keys from this address, the right one included. */
  const [limited, setLimited] = useState(false);
  const [limits, setLimits] = useState<LimitsPayload | null>(null);
  const [limitsError, setLimitsError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [busyName, setBusyName] = useState<string | null>(null);
  const openRef = useRef(open);
  const pollerRef = useRef<AdminPoller | null>(null);

  // #admin: the prompt when no key is stored, the panel when one is.
  useEffect(() => {
    const onHash = () => {
      if (!adminHashRequested()) return;
      if (hasAdminKey()) setOpen(true);
      else setPrompt(true);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const failed = useCallback((e: unknown): boolean => {
    if (e instanceof AdminKeyRefused) { setKeyState("refused"); return true; }
    if (e instanceof AdminNotConfigured) { setKeyState("absent"); return true; }
    return false;
  }, []);

  // The poller: every 5 s open, every 30 s collapsed, never while the tab is hidden.
  const blocked = keyState !== "ok";
  useEffect(() => {
    if (!hasKey || blocked) return;
    const poller = createAdminPoller({
      read: async () => {
        try {
          const d = await fetchAdminMonitor();
          setData(d);
          setReadError(null);
          setLimited(false);
          setChecking(false);
          setPrompt(false);
        } catch (e) {
          // Whatever the failure, the check is over: the prompt says why, never "Loading..."
          // for as long as the server refuses.
          setChecking(false);
          if (failed(e)) pollerRef.current?.stop();
          else if (isRateLimited(e)) { setLimited(true); setReadError(null); }
          else { setLimited(false); setReadError(e instanceof Error ? e.message : String(e)); }
          throw e;
        }
      },
      isOpen: () => openRef.current,
    });
    pollerRef.current = poller;
    poller.start();
    return () => { poller.stop(); pollerRef.current = null; };
  }, [hasKey, blocked, failed]);

  const loadLimits = useCallback(async () => {
    try {
      setLimits(await fetchAdminLimits());
      setLimitsError(null);
    } catch (e) {
      // In the interface's language, as the poller says it: the server's 429 is in English.
      if (failed(e)) return;
      setLimitsError(isRateLimited(e) ? t("admin.tooManyRefused")
        : t("admin.readError").replace("{error}", e instanceof Error ? e.message : String(e)));
    }
  }, [failed, t]);

  useEffect(() => {
    openRef.current = open;
    if (!open) return;
    pollerRef.current?.poke();
    // Loaded once the effect has run, not inside it: the limits set state.
    const id = setTimeout(() => { void loadLimits(); }, 0);
    return () => clearTimeout(id);
  }, [open, loadLimits]);

  // Escape closes the key prompt when it is open, the panel otherwise: one dialog at a time.
  useEscape(prompt, () => setPrompt(false));
  useEscape(open && !prompt, () => setOpen(false));

  const saveKey = () => {
    if (!keyDraft.trim()) return;
    setAdminKey(keyDraft);
    setKeyDraft("");
    setKeyState("ok");
    setLimited(false);
    setReadError(null);
    setChecking(true);
    setHasKey(true);
    pollerRef.current?.poke();                       // a poller already running reads the new key now
    try {
      if (adminHashRequested()) history.replaceState(null, "", window.location.pathname + window.location.search);
    } catch { /* no history API: the hash stays */ }
  };

  const forget = () => {
    clearAdminKey();
    setHasKey(false);
    setOpen(false);
    setData(null);
    setLimits(null);
    setKeyState("ok");
  };

  /** True when the server took the change (the row closes its confirmation), false otherwise. */
  const applyLimits = async (call: () => Promise<LimitsPayload>, name: string): Promise<boolean> => {
    setBusyName(name);
    try {
      const r = await call();
      setLimits(r);
      setFieldErrors({});
      setLimitsError(null);
      pollerRef.current?.poke();                     // the spend bar follows the new ceiling now
      return true;
    } catch (e) {
      if (failed(e)) return false;
      const errs = limitErrors(e);
      if (errs) setFieldErrors(errs);
      else setFieldErrors({ [name]: isRateLimited(e) ? A("tooManyRefused")
        : t("admin.limits.unavailable").replace("{error}", e instanceof Error ? e.message : String(e)) });
      return false;
    } finally {
      setBusyName(null);
    }
  };
  const onSave = (name: string, value: SettingValue) => applyLimits(() => putAdminLimits({ [name]: value }), name);
  const onReset = (name: string) => applyLimits(() => resetAdminLimit(name), name);

  // The confirmation reads the live figures when the monitor has them.
  const context: LimitsContext | null = useMemo(() => {
    if (!limits) return null;
    if (!data) return limits.context;
    return { ...limits.context, cost_today_usd: data.spend.cost_today_usd,
             ceiling_refusing: data.pauses.ceiling_refusing, brake_on: data.pauses.brake_on,
             relaunchable: data.processes.relaunchable !== undefined
               ? data.processes.relaunchable : limits.context.relaunchable };
  }, [limits, data]);

  // ── Key prompt ────────────────────────────────────────────────────────────
  const promptView = prompt && (
    <Backdrop onClose={() => setPrompt(false)}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div role="dialog" aria-modal="true" aria-label={A("promptTitle")} className="w-full max-w-sm">
      <form onSubmit={(e) => { e.preventDefault(); saveKey(); }}
        className="w-full space-y-3 rounded-2xl border border-white/10 bg-[rgb(var(--surface))] p-4 shadow-2xl">
        <h2 className="flex items-center gap-2 text-sm font-semibold text-white"><KeyRound size={14} />{A("promptTitle")}</h2>
        <p className="text-[11px] leading-4 text-white/60">{A("promptBody")}</p>
        <input type="password" autoComplete="off" value={keyDraft} onChange={(e) => setKeyDraft(e.target.value)}
          placeholder={A("promptPlaceholder")} aria-label={A("promptPlaceholder")}
          className="w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs text-white" />
        {checking && <p className="text-[11px] text-white/50">{A("loading")}</p>}
        {keyState === "refused" && <p className="text-[11px] text-rose-300">{A("refused")}</p>}
        {keyState === "absent" && <p className="text-[11px] text-amber-300">{A("notConfigured")}</p>}
        {limited && <p role="status" className="text-[11px] text-rose-300">{A("tooManyRefused")}</p>}
        {readError && <p role="status" className="text-[11px] text-rose-300">{A("readError").replace("{error}", readError)}</p>}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={() => setPrompt(false)}
            className="rounded-lg border border-white/15 px-3 py-1.5 text-xs text-white/70 hover:bg-white/10">{A("promptCancel")}</button>
          <button type="submit" disabled={!keyDraft.trim()} data-testid="admin-key-save"
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold disabled:opacity-40 ${SAVE_KEY_BUTTON}`}>{A("promptSave")}</button>
        </div>
      </form>
      </div>
    </Backdrop>
  );

  if (!hasKey || keyState === "absent") return promptView || null;

  // ── Corner rectangle ──────────────────────────────────────────────────────
  const spend = data?.spend;
  const pauses = data?.pauses;
  const tone = shareTone(spend?.share_used);
  const brake = Boolean(pauses?.brake_on);
  const corner = (
    <div className="fixed bottom-4 right-4 z-40 max-w-[calc(100vw-2rem)]" data-testid="admin-corner">
      {keyState === "refused" ? (
        <div className="flex items-center gap-2 rounded-xl border border-rose-500/40 bg-[rgb(var(--surface))] px-3 py-2 text-xs shadow-xl">
          <KeyRound size={13} className="text-rose-300" />
          <span className="text-rose-300">{A("refused")}</span>
          <button type="button" onClick={() => setPrompt(true)}
            className="rounded-lg border border-white/15 px-2 py-0.5 text-[11px] text-white/80 hover:bg-white/10">{A("reenter")}</button>
        </div>
      ) : (
        <button type="button" onClick={() => setOpen(true)} aria-label={A("open")} title={A("open")}
          className={`block w-56 max-w-full rounded-xl border px-3 py-2 text-left shadow-xl transition hover:brightness-110 ${
            brake ? "border-rose-500/60 bg-[rgb(var(--surface))] ring-1 ring-rose-500/40" : "border-white/15 bg-[rgb(var(--surface))]"}`}>
          <div className="flex items-center gap-2 text-xs">
            {brake ? <PauseCircle size={13} className="shrink-0 text-rose-300" /> : <Gauge size={13} className={`shrink-0 ${TONE_TEXT[tone]}`} />}
            <span className="font-semibold tabular-nums text-white">
              {spend ? spendLabel(spend.cost_today_usd, spend.daily_cost_budget_usd) : "…"}
            </span>
            {spend && spend.daily_cost_budget_usd <= 0 && <span className="text-[10px] text-muted">{A("noCeiling")}</span>}
          </div>
          <div className="mt-1.5 h-1 overflow-hidden rounded-full bg-white/10">
            <div className={`h-full rounded-full ${brake ? "bg-rose-500" : TONE_BAR[tone]}`} style={{ width: `${barPercent(spend?.share_used)}%` }} />
          </div>
          <div className="mt-1 flex items-center justify-between gap-2 text-[10px] text-white/55">
            {/* Unknown before the first answer: "…", never "0 running". */}
            <span>{A("running").replace("{n}", data ? String(data.processes.count) : "…")}</span>
            {brake ? <span className="font-semibold text-rose-300">{A("paused")}</span>
              : pauses?.ceiling_refusing ? <span className="font-semibold text-rose-300">{A("ceilingReached")}</span> : null}
          </div>
          {/* The reads fail: the figures above are the last ones read, or none, and say so. */}
          {(limited || readError) && (
            <p data-testid="admin-corner-stale" className="mt-1 flex items-center gap-1 text-[10px] font-medium text-amber-300">
              <AlertTriangle size={10} className="shrink-0" />
              {limited ? A("cornerLimited") : A("cornerReadError")}
            </p>
          )}
        </button>
      )}
    </div>
  );

  // ── Panel ─────────────────────────────────────────────────────────────────
  const brakeSetting = limits?.settings.find((s) => s.name === "OPENAI_PAUSED") ?? null;
  const proc = data?.processes;
  const sys = data?.system;
  const worker = proc?.worker;
  // The recent spend could not be read (a pool or statement timeout): its figures are unknown,
  // not zero, and say so instead of contradicting today's total.
  const spendFailed = Boolean(spend?.error);
  const reachedHint = spend && !spendFailed ? ceilingHint(spend) : null;
  // The budget's times (its reset at midnight, the projection, a pause until midnight) in the
  // budget's own zone, which the tiles name: the browser's zone read 18:00 for a reset at
  // midnight in Geneva from New York.
  const budgetTz = spend?.budget_timezone || undefined;
  const unknown = (v: string) => (spendFailed ? "-" : v);
  const rolePauses = groupRolePauses(pauses?.role_pauses);
  const roleLabel = (role: string) => {
    const said = t(`admin.pauses.roles.${role}`);
    return said.startsWith("admin.") ? role : said;
  };
  // A daily ceiling refuses the chat calls only: when the embeddings still go through (no
  // brake, no common pause, no pause of the embedding role: the server reads all three), the
  // refusal says so (an older server sends no `embeddings_allowed`: the general words).
  const refusingKey = pauses?.embeddings_allowed ? "pauses.refusingChat" : "pauses.refusing";
  const panel = open && (
    <Backdrop onClose={() => setOpen(false)} className="fixed inset-0 z-50 flex justify-end bg-black/50">
      <aside role="dialog" aria-modal="true" aria-label={A("title")}
        className="flex h-full w-full max-w-xl flex-col border-l border-white/10 bg-[rgb(var(--surface))] shadow-2xl">
        <header className="flex items-start justify-between gap-3 border-b border-white/10 px-4 py-3">
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-white">{A("title")}</h2>
            <p className="text-[10px] text-muted">
              {data ? A("updatedAt").replace("{time}", formatClock(data.generated_at, lang, budgetTz)) : A("loading")}
              {/* Every time in the panel is written in the budget's zone, named once here. */}
              {data && budgetTz && ` · ${A("timesIn").replace("{zone}", budgetTz)}`}
            </p>
          </div>
          <div className="flex items-center gap-2">
            <button type="button" onClick={forget}
              className="rounded-lg border border-white/10 px-2 py-1 text-[11px] text-white/60 hover:bg-white/10 hover:text-white">{A("forget")}</button>
            <button type="button" onClick={() => setOpen(false)} aria-label={A("close")}
              className="rounded-lg border border-white/10 p-1.5 text-white/60 hover:bg-white/10 hover:text-white"><X size={14} /></button>
          </div>
        </header>

        <div className="flex-1 space-y-5 overflow-y-auto px-4 py-4">
          {keyState === "refused" && (
            <p className="flex items-center gap-2 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-[11px] text-rose-300">
              {A("refused")}
              <button type="button" onClick={() => setPrompt(true)} className="ml-auto rounded-lg border border-white/15 px-2 py-0.5 text-white/80 hover:bg-white/10">{A("reenter")}</button>
            </p>
          )}
          {limited && <p className="text-[11px] text-rose-300">{A("tooManyRefused")}</p>}
          {readError && <p className="text-[11px] text-rose-300">{A("readError").replace("{error}", readError)}</p>}

          {/* The emergency brake first: visible as soon as the panel opens. */}
          <Section title={t("admin.limits.brakeTitle")}>
            {brakeSetting
              ? <SettingRow setting={brakeSetting} context={context} busy={busyName === "OPENAI_PAUSED"}
                  error={fieldErrors.OPENAI_PAUSED ?? null} onSave={onSave} onReset={onReset} emphasis />
              : <p className="text-[11px] text-muted">{limitsError ?? A("loading")}</p>}
          </Section>

          <Section title={A("spend.title")}>
            {!spend ? <p className="text-[11px] text-muted">{A("loading")}</p> : (
              <>
                <div>
                  <div className="flex items-baseline justify-between gap-2">
                    <span className={`text-lg font-semibold tabular-nums ${TONE_TEXT[tone]}`}>
                      {spendLabel(spend.cost_today_usd, spend.daily_cost_budget_usd)}
                    </span>
                    <span className="text-[10px] text-white/50">
                      {spend.daily_cost_budget_usd > 0 && spend.share_used != null
                        ? A("spend.share").replace("{pct}", String(Math.round(spend.share_used * 100)))
                        : A("noCeiling")}
                      {spend.budget_source === "override" && ` · ${A("spend.sourceOverride")}`}
                    </span>
                  </div>
                  <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-white/10">
                    <div className={`h-full rounded-full ${TONE_BAR[tone]}`} style={{ width: `${barPercent(spend.share_used)}%` }} />
                  </div>
                  {/* The bar is the chat models' spend; the embeddings are outside the ceiling. */}
                  {spend.embedding_cost_today_usd != null && (
                    <p data-testid="spend-embedding" className="mt-1 text-[10px] text-white/50">
                      {A("spend.embeddingNotCapped").replace("{usd}", formatUsd(spend.embedding_cost_today_usd))}
                    </p>
                  )}
                  {/* Today's spend of each provider, the embeddings included: what each account pays. */}
                  {spend.by_provider && spend.by_provider.length > 0 && (
                    <p data-testid="spend-by-provider" className="mt-1 text-[10px] tabular-nums text-white/55">
                      {A("spend.byProvider")
                        .replace("{openai}", unknown(formatUsd(providerCost(spend, "openai"))))
                        .replace("{anthropic}", unknown(formatUsd(providerCost(spend, "anthropic"))))}
                    </p>
                  )}
                </div>
                {spendFailed && (
                  <p role="status" data-testid="spend-unavailable" className="text-[11px] text-rose-300">
                    {A("spend.unavailable").replace("{error}", spend.error ?? "")}
                  </p>
                )}
                <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                  <Figure label={A("spend.last15")} value={unknown(formatUsd(spend.cost_last_15m_usd))} />
                  <Figure label={A("spend.lastHour")} value={unknown(formatUsd(spend.cost_last_hour_usd))} />
                  <Figure label={A("spend.rate")}
                    value={unknown(A("spend.perHour").replace("{usd}", formatUsd(spend.hourly_rate_usd)))}
                    hint={A("spend.rateChat")} />
                  <Figure label={A("spend.reachedAt")}
                    value={!spendFailed && spend.ceiling_reached_at ? formatClock(spend.ceiling_reached_at, lang, budgetTz) : "-"}
                    hint={reachedHint ? A(reachedHint) : (!spendFailed && spend.ceiling_reached_at ? spend.budget_timezone : undefined)} />
                  <Figure label={A("spend.resetsAt")} value={formatClock(spend.budget_resets_at, lang, budgetTz)} hint={spend.budget_timezone} />
                  <Figure label={A("spend.calls5")} value={unknown(String(spend.calls_last_5m))} />
                </div>
                <div className="space-y-1 rounded-lg border border-white/10 px-2.5 py-2 text-[11px]" data-testid="admin-pauses">
                  {!pauses?.openai_pause && !pauses?.refusal && rolePauses.length === 0
                    && <p className="text-white/50">{A("pauses.none")}</p>}
                  {pauses?.brake_on && <p className="font-medium text-rose-300">{A("pauses.brakeOn")}</p>}
                  {pauses?.openai_pause && (
                    <p className="text-amber-300">
                      {A("pauses.pause").replace("{reason}", pauseReasonText(pauses.openai_pause.reason, t))}
                      {/* The brake's own pause lasts as long as the brake, which the line above
                          says: its deadline (the next midnight) would read as the brake's end. */}
                      {pauses.openai_pause.until && !(pauses.brake_on && isAdminPause(pauses.openai_pause.reason))
                        && ` (${A("pauses.until").replace("{time}",
                          `${formatClock(pauses.openai_pause.until, lang, budgetTz)}${budgetTz ? ` ${budgetTz}` : ""}`)})`}
                    </p>
                  )}
                  {rolePauses.map((rp) => (
                    <p key={rp.roles.join("|")} className="text-amber-300" data-testid="admin-role-pause">
                      {A("pauses.role").replace("{role}", rp.roles.map(roleLabel).join(" · "))
                        .replace("{reason}", pauseReasonText(rp.reason, t))}
                      {rp.until && ` (${A("pauses.until").replace("{time}", formatClock(rp.until, lang, budgetTz))})`}
                    </p>
                  ))}
                  {pauses?.refusal && !pauses.brake_on && (
                    <p className="text-rose-300" data-testid="admin-refusal">
                      {A(refusingKey).replace("{reason}", pauseReasonText(pauses.refusal, t))}
                    </p>
                  )}
                </div>
                <div>
                  <h4 className="mb-1 text-[11px] font-medium text-white/70">{A("spend.byPurpose")}</h4>
                  {spendFailed ? <p className="text-[11px] text-muted">{A("spend.byPurposeUnavailable")}</p>
                    : spend.by_purpose.length === 0 ? <p className="text-[11px] text-muted">{A("spend.none")}</p> : (
                    <div className="overflow-x-auto">
                      <table className="w-full text-[11px]">
                        <thead>
                          <tr className="text-left text-muted">
                            <th className="py-0.5 pr-2 font-normal">{A("spend.purpose")}</th>
                            <th className="py-0.5 pr-2 text-right font-normal">{A("spend.calls")}</th>
                            <th className="py-0.5 pr-2 text-right font-normal">{A("spend.cost")}</th>
                            <th className="py-0.5 text-right font-normal">{A("spend.lastCall")}</th>
                          </tr>
                        </thead>
                        <tbody>
                          {spend.by_purpose.map((r) => (
                            <tr key={`${r.purpose}|${r.model}`} className="border-t border-white/5 text-white/75">
                              <td className="max-w-[14rem] truncate py-0.5 pr-2" title={`${r.purpose} (${r.model})`}>{r.purpose}<span className="text-faint"> · {r.model}</span></td>
                              <td className="py-0.5 pr-2 text-right tabular-nums">{r.calls.toLocaleString()}</td>
                              <td className="py-0.5 pr-2 text-right tabular-nums">{formatUsd(r.estimated_usd)}</td>
                              <td className="py-0.5 text-right tabular-nums text-white/50">{formatClock(r.last_call, lang, budgetTz)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              </>
            )}
          </Section>

          <Section title={A("processes.title")}>
            {!proc ? <p className="text-[11px] text-muted">{A("loading")}</p> : (
              <>
                {proc.items.length === 0
                  ? <p className="text-[11px] text-white/50">{A("processes.none")}</p>
                  : <ul className="space-y-1.5">{proc.items.map((p, i) => <ProcessLine key={`${p.kind}-${p.scenario_id}-${i}`} p={p} />)}</ul>}
                {worker && (
                  <div className="rounded-lg border border-white/10 px-2.5 py-1.5 text-[11px] text-white/65">
                    <p className="font-medium text-white">{A("processes.worker")}</p>
                    <p>{A("processes.workerPhase").replace("{phase}", t(`admin.processes.phases.${worker.phase}`).startsWith("admin.") ? worker.phase : t(`admin.processes.phases.${worker.phase}`))}</p>
                    {worker.cycle_started_at && (
                      <p className="text-white/50">{A("processes.currentCycle")
                        .replace("{time}", formatClock(worker.cycle_started_at, lang, budgetTz))}</p>
                    )}
                    {worker.last_cycle_ended_at && (
                      <p className="text-white/50">{A("processes.lastCycle")
                        .replace("{start}", formatClock(worker.last_cycle_started_at, lang, budgetTz))
                        .replace("{end}", formatClock(worker.last_cycle_ended_at, lang, budgetTz))}</p>
                    )}
                    {worker.last_cycle && (
                      <p className="text-white/50">{A("processes.cycleSummary")
                        .replace("{embedded}", String(worker.last_cycle.embedded))
                        .replace("{pico}", String(worker.last_cycle.pico_done))
                        .replace("{abstracts}", String(worker.last_cycle.abstracts_filled))
                        .replace("{relaunched}", String(worker.last_cycle.relaunched))}</p>
                    )}
                    {!!worker.pico_in_flight && <p className="text-white/50">{A("processes.picoInFlight").replace("{n}", String(worker.pico_in_flight))}</p>}
                    {!worker.pico_enabled && <p className="text-amber-300">{A("processes.picoDisabled")}</p>}
                    {worker.pause && <p className="text-amber-300">{pauseReasonText(worker.pause, t)}</p>}
                    {worker.last_cycle?.error && <p className="text-rose-300">{A("processes.workerError").replace("{error}", worker.last_cycle.error)}</p>}
                  </div>
                )}
                {proc.budget_waiting.length > 0 && (
                  <div className="text-[11px]">
                    <p className="font-medium text-white/80">{A("processes.waiting")}</p>
                    <ul className="mt-0.5 space-y-0.5 text-white/65">
                      {proc.budget_waiting.map((w) => (
                        <li key={w.scenario_id}>{w.scenario_name ?? w.scenario_id}
                          <span className="text-muted"> · {w.by === "brake"
                            ? (w.resumes_alone ? A("processes.waitingBrakeAuto") : A("processes.waitingBrakeManual"))
                            : (w.resumes_alone ? A("processes.waitingAuto") : A("processes.waitingManual"))}</span>
                          {w.created_ip && <> · <CreatorAddress ip={w.created_ip} /></>}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {proc.interrupted.length > 0 && (
                  <div className="text-[11px]">
                    <p className="font-medium text-white/80">{A("processes.interrupted")}</p>
                    <ul className="mt-0.5 space-y-0.5 text-white/65">
                      {proc.interrupted.map((w) => (
                        <li key={`${w.scenario_id}-${w.what}`}>{w.scenario_name ?? w.scenario_id}
                          <span className="text-muted"> · {w.what === "pipeline" ? A("processes.interruptedPipeline") : A("processes.interruptedSearch")}</span>
                          {w.created_ip && <> · <CreatorAddress ip={w.created_ip} /></>}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {sys && (
                  <div className="rounded-lg border border-white/10 px-2.5 py-1.5 text-[11px] text-white/60">
                    <p className="font-medium text-white">{A("processes.system")}</p>
                    <p>{A("processes.memory").replace("{rss}", String(sys.rss_mb ?? "-")).replace("{peak}", String(sys.rss_peak_mb ?? "-"))}</p>
                    <p>{A("processes.uptime").replace("{age}", formatAge(sys.uptime_s, lang))}
                      {sys.threads != null && ` · ${A("processes.threads").replace("{n}", String(sys.threads))}`}
                      {sys.commit && ` · ${A("processes.commit").replace("{commit}", sys.commit)}`}</p>
                    {sys.db_pool && <p className="break-words text-muted">{sys.db_pool}</p>}
                  </div>
                )}
              </>
            )}
          </Section>

          {data?.scheduled && (
            <Section title={A("scheduled.title")}>
              <ScheduledJobs s={data.scheduled} />
            </Section>
          )}

          {data?.sources && data.sources.length > 0 && (
            <Section title={A("sources.title")}>
              <WatchedSources rows={data.sources} />
            </Section>
          )}

          <Section title={A("users.title")}>
            <AdminUsers />
          </Section>
          <Section title={t("admin.limits.title")}>
            <LimitsSection data={limits} context={context} busyName={busyName} errors={fieldErrors}
              generalError={limitsError} onSave={onSave} onReset={onReset} timeZone={budgetTz} />
          </Section>
        </div>
      </aside>
    </Backdrop>
  );

  return (
    <>
      {corner}
      {panel}
      {promptView}
    </>
  );
}
