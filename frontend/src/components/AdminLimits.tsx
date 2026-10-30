import { Fragment, useState } from "react";
import { AlertTriangle, RotateCcw } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { ProviderModels } from "./AdminProviderModels";
import {
  CONFIRM_BUTTON,
  choiceLabel,
  confirmationText,
  formatClock,
  formatDay,
  formatSettingValue,
  parseSettingInput,
  resetConfirmationText,
  sourceBadgeKey,
  switchTone,
  type LimitChange,
  type LimitSetting,
  type LimitsContext,
  type LimitsPayload,
  type SettingValue,
} from "../lib/adminMonitor";

const BADGE: Record<LimitSetting["source"], string> = {
  override: "border-gold-400/30 bg-gold-400/10 text-gold-400",
  env: "border-brand-500/30 bg-brand-500/10 text-brand-300",
  default: "border-white/15 bg-white/5 text-white/55",
};

/** Where a setting's value comes from: set here, the server's file, or the code default. */
export function SourceBadge({ source }: { source: LimitSetting["source"] }) {
  const { t } = useI18n();
  return (
    <span data-testid="source-badge" data-source={source}
      className={`shrink-0 rounded-md border px-1.5 py-0.5 text-[10px] font-medium ${BADGE[source]}`}>
      {t(sourceBadgeKey(source))}
    </span>
  );
}

type Pending = { kind: "set"; value: SettingValue } | { kind: "reset" };


/** Saves a change or a reset; false when the server refused it (its error is shown in place),
 *  anything else when it went through. */
export type LimitAction<A extends unknown[]> = (...args: A) => Promise<boolean | void> | boolean | void;

export interface SettingRowProps {
  setting: LimitSetting;
  context: LimitsContext | null;
  busy: boolean;
  error: string | null;
  onSave: LimitAction<[name: string, value: SettingValue]>;
  onReset: LimitAction<[name: string]>;
  /** The emergency brake, drawn larger at the top of the panel. */
  emphasis?: boolean;
}

/** One limit: its value and source, its control, and a Save that opens an inline confirmation
 *  saying what the change will do. Nothing is sent before Confirm. */
export function SettingRow({ setting: s, context, busy, error, onSave, onReset, emphasis }: SettingRowProps) {
  const { t } = useI18n();
  const T = (k: string) => t(`admin.limits.${k}`);
  const onOff = { on: T("on"), off: T("off") };
  const initialDraft = s.kind === "bool" ? "" : String(s.value);
  const [draft, setDraft] = useState<string>(initialDraft);
  const [pending, setPending] = useState<Pending | null>(null);
  const [lastValue, setLastValue] = useState<SettingValue>(s.value);
  if (lastValue !== s.value) {                                   // the server answered a new value
    setLastValue(s.value);
    setDraft(s.kind === "bool" ? "" : String(s.value));
    setPending(null);
  }

  const parsed: SettingValue | null = s.kind === "bool" ? null
    : s.kind === "choice" ? (s.choices.includes(draft) ? draft : null)
      : parseSettingInput(s, draft);
  const changed = parsed !== null && parsed !== s.value;
  const invalid = s.kind !== "bool" && s.kind !== "choice" && draft.trim() !== "" && parsed === null;
  const label = t(`admin.limits.settings.${s.name}.label`);
  const effect = t(`admin.limits.settings.${s.name}.effect`);
  const id = `limit-${s.name}`;
  // The server names the unit in English ("workers", "characters", "hours"): said in the
  // interface's language, the server's word only for a unit the locales do not know.
  const unitText = (unit: string) => {
    const said = t(`admin.limits.units.${unit}`);
    return said.startsWith("admin.") ? unit : said;
  };

  const confirmText = pending == null ? ""
    : pending.kind === "set" ? confirmationText(s, pending.value, context, t)
      : resetConfirmationText(s, context, t);

  return (
    <div data-testid={`setting-${s.name}`}
      className={`rounded-xl border px-3 py-2.5 ${emphasis
        ? (s.value ? "border-rose-500/40 bg-rose-500/10" : "border-white/15 bg-white/5")
        : "border-white/10 bg-white/[0.03]"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <label htmlFor={id} className={`min-w-0 flex-1 font-medium text-white ${emphasis ? "text-sm" : "text-xs"}`}>
          {label}
        </label>
        <SourceBadge source={s.source} />
      </div>
      <p className="mt-0.5 text-[11px] leading-4 text-white/55">{effect}</p>

      <div className="mt-2 flex flex-wrap items-center gap-2">
        {s.kind === "bool" ? (
          <button id={id} type="button" role="switch" aria-checked={Boolean(s.value)} disabled={busy}
            onClick={() => setPending({ kind: "set", value: !s.value })}
            className="flex items-center gap-2 rounded-full py-0.5 pr-1.5 text-[11px] transition disabled:opacity-50">
            {/* The track, and the knob that moves to its right end when the switch is on. */}
            <span data-testid="switch-track" className={`flex h-5 w-8 shrink-0 items-center rounded-full border px-0.5 transition ${
              switchTone(s.name, Boolean(s.value)).track}`}>
              <span data-testid="switch-knob" className={`h-3.5 w-3.5 rounded-full transition-transform ${
                switchTone(s.name, Boolean(s.value)).knob}`} />
            </span>
            <span className="text-white/80">{formatSettingValue(s, s.value, onOff)}</span>
          </button>
        ) : s.kind === "choice" ? (
          <select id={id} value={draft} disabled={busy} onChange={(e) => setDraft(e.target.value)}
            className="rounded-lg border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-xs text-white">
            {s.choices.map((c) => <option key={c} value={c}>{choiceLabel(s.name, c, t)}</option>)}
          </select>
        ) : (
          <span className="flex items-center gap-1.5">
            {s.kind === "usd" && <span className="text-xs text-white/50">$</span>}
            <input id={id} type="number" inputMode="decimal" value={draft} disabled={busy}
              min={s.min ?? undefined} max={s.max ?? undefined} step={s.kind === "usd" ? 0.01 : 1}
              onChange={(e) => setDraft(e.target.value)} aria-invalid={invalid}
              className={`w-32 rounded-lg border bg-[rgb(var(--surface))] px-2 py-1 text-xs text-white ${
                invalid ? "border-rose-500/60" : "border-white/15"}`} />
            {s.unit && s.kind !== "usd" && <span className="text-[11px] text-white/50">{unitText(s.unit)}</span>}
          </span>
        )}
        {s.kind !== "bool" && (
          <button type="button" disabled={busy || !changed} onClick={() => parsed !== null && setPending({ kind: "set", value: parsed })}
            className="rounded-lg border border-brand-500/40 bg-brand-500/15 px-2.5 py-1 text-[11px] font-medium text-brand-200 transition hover:bg-brand-500/25 disabled:opacity-40">
            {T("save")}
          </button>
        )}
        {s.source === "override" && (
          <button type="button" disabled={busy} onClick={() => setPending({ kind: "reset" })}
            className="flex items-center gap-1 rounded-lg border border-white/10 px-2 py-1 text-[11px] text-white/60 transition hover:bg-white/10 hover:text-white disabled:opacity-40">
            <RotateCcw size={11} />
            {T("backToServer").replace("{value}", formatSettingValue(s, s.fallback.value, onOff, t))}
          </button>
        )}
      </div>

      <p className="mt-1 text-[10px] text-white/40">
        {s.min != null && s.max != null && (
          <>{T("bounds").replace("{min}", formatSettingValue(s, s.min, onOff)).replace("{max}", formatSettingValue(s, s.max, onOff))} · </>
        )}
        {T(`applies.${s.applies}`)}
      </p>
      {invalid && <p className="mt-1 text-[11px] text-rose-300">{T("invalid")}</p>}

      {pending && (
        <div role="alert" data-testid="limit-confirmation"
          className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-[11px] leading-4 text-amber-100/90">
          <p className="flex items-start gap-1.5"><AlertTriangle size={12} className="mt-0.5 shrink-0 text-amber-300" />{confirmText}</p>
          <div className="mt-2 flex gap-2">
            <button type="button" disabled={busy}
              onClick={async () => {
                const p = pending;
                const ok = p.kind === "set" ? await onSave(s.name, p.value) : await onReset(s.name);
                // Closed once the server took it, whether or not the value changed: a reset to
                // a server value equal to the override changes only the source, and the
                // confirmation stayed open with a live Confirm for nothing.
                if (ok !== false) setPending(null);
              }}
              data-testid="limit-confirm"
              className={`rounded-lg border px-2.5 py-1 font-semibold transition disabled:opacity-50 ${CONFIRM_BUTTON}`}>
              {busy ? T("saving") : T("confirm")}
            </button>
            <button type="button" disabled={busy} onClick={() => setPending(null)}
              className="rounded-lg border border-white/15 px-2.5 py-1 text-white/70 transition hover:bg-white/10">
              {T("cancel")}
            </button>
          </div>
        </div>
      )}
      {error && <p role="status" className="mt-1.5 text-[11px] text-rose-300">{error}</p>}
    </div>
  );
}

function ChangeLine({ change, settings, timeZone }: { change: LimitChange; settings: LimitSetting[]; timeZone?: string }) {
  const { t, lang } = useI18n();
  const s = settings.find((x) => x.name === change.name);
  const onOff = { on: t("admin.limits.on"), off: t("admin.limits.off") };
  const fmt = (v: SettingValue | null) => (s ? formatSettingValue(s, v, onOff, t) : String(v));
  const label = s ? t(`admin.limits.settings.${change.name}.label`) : change.name;
  const text = change.action === "reset"
    ? t("admin.limits.historyReset").replace("{name}", label).replace("{new}", fmt(change.new))
    : t("admin.limits.historySet").replace("{name}", label).replace("{old}", fmt(change.old)).replace("{new}", fmt(change.new));
  return (
    <li className="flex gap-2 text-[11px] text-white/65">
      <span className="shrink-0 tabular-nums text-white/40">
        {formatDay(change.changed_at, lang, timeZone)} {formatClock(change.changed_at, lang, timeZone)}
      </span>
      <span className="min-w-0 break-words">{text}</span>
    </li>
  );
}

export interface LimitsSectionProps {
  data: LimitsPayload | null;
  context: LimitsContext | null;
  busyName: string | null;
  errors: Record<string, string>;
  generalError: string | null;
  onSave: LimitAction<[name: string, value: SettingValue]>;
  onReset: LimitAction<[name: string]>;
  /** The zone the panel writes its times in (the budget's), the browser's when absent. */
  timeZone?: string;
}

/** Every limit but the brake (drawn at the top of the panel), then the change history,
 *  collapsed. */
export function LimitsSection({ data, context, busyName, errors, generalError, onSave, onReset, timeZone }: LimitsSectionProps) {
  const { t } = useI18n();
  if (!data) return <p className="text-[11px] text-white/40">{generalError ?? t("admin.loading")}</p>;
  const rows = data.settings.filter((s) => s.name !== "OPENAI_PAUSED");
  return (
    <div className="space-y-2">
      <p className="text-[11px] leading-4 text-white/50">{t("admin.limits.intro")}</p>
      {generalError && <p className="text-[11px] text-rose-300">{generalError}</p>}
      {rows.map((s) => (
        <Fragment key={s.name}>
          <SettingRow setting={s} context={context} busy={busyName === s.name}
            error={errors[s.name] ?? null} onSave={onSave} onReset={onReset} />
          {s.name === "LLM_PROVIDER" && <ProviderModels provider={context?.provider ?? data.context?.provider} />}
        </Fragment>
      ))}
      <details className="rounded-xl border border-white/10 bg-white/[0.02] px-3 py-2">
        <summary className="cursor-pointer text-[11px] font-medium text-white/70">{t("admin.limits.history")}</summary>
        {data.changes.length === 0
          ? <p className="mt-2 text-[11px] text-white/40">{t("admin.limits.historyEmpty")}</p>
          : <ul className="mt-2 space-y-1">{data.changes.map((c, i) => (
            <ChangeLine key={`${c.changed_at}-${i}`} change={c} settings={data.settings} timeZone={timeZone} />))}</ul>}
      </details>
    </div>
  );
}
