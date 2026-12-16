// The owner's admin monitor: the OpenAI spend live, the processes running in the API, and the
// limits that can be changed from it (GET /admin/monitor, GET/PUT/DELETE /admin/limits).
//
// The ADMIN key is not the write key. It lives only in the owner's browser, in its own
// localStorage entry (the write key's is "api_key", see lib/api.ts), set through a prompt that
// appears only when the app is opened with #admin. Without a stored admin key nothing of this
// feature renders, for anyone. The server answers 404 where it has no admin key (the feature
// does not exist there) and 401 for a key it refuses.

import { currentLang } from "../i18n/LanguageProvider";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api";

export const ADMIN_KEY_STORAGE = "literev_admin_key";

export function getAdminKey(): string {
  try {
    return localStorage.getItem(ADMIN_KEY_STORAGE) || "";
  } catch {
    return "";
  }
}

export function hasAdminKey(): boolean {
  return getAdminKey().length > 0;
}

export function clearAdminKey(): void {
  try {
    localStorage.removeItem(ADMIN_KEY_STORAGE);
  } catch {
    /* storage unavailable: nothing to forget */
  }
}

export function setAdminKey(key: string): void {
  const trimmed = (key ?? "").trim();
  if (!trimmed) {
    clearAdminKey();
    return;
  }
  try {
    localStorage.setItem(ADMIN_KEY_STORAGE, trimmed);
  } catch {
    /* storage unavailable (private browsing): the key is not kept */
  }
}

/** True when the page was opened with #admin, the only way to reach the key prompt. */
export function adminHashRequested(hash: string = typeof window !== "undefined" ? window.location.hash : ""): boolean {
  return /^#admin\b/i.test(hash || "");
}

// ─── Requests ────────────────────────────────────────────────────────────────

/** 401: the server refused the stored admin key. */
export class AdminKeyRefused extends Error {
  constructor() { super("admin key refused"); this.name = "AdminKeyRefused"; }
}

/** 404: this server has no admin key; the feature does not exist there. */
export class AdminNotConfigured extends Error {
  constructor() { super("admin monitor not configured"); this.name = "AdminNotConfigured"; }
}

/** Any other failure, with the server's `detail` when it sent one. A 429 is one: past ten
 *  refused keys in ten minutes the server refuses every key from this address, the right one
 *  included, until the window has passed (`isRateLimited`). */
export class AdminRequestError extends Error {
  status: number;
  detail: unknown;
  constructor(status: number, detail: unknown, message: string) {
    super(message);
    this.name = "AdminRequestError";
    this.status = status;
    this.detail = detail;
  }
}

/** True for the server's 429: too many refused admin keys from this address. */
export function isRateLimited(err: unknown): boolean {
  return err instanceof AdminRequestError && err.status === 429;
}

async function adminFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  // The interface's language too: the server's refusals come back in it (api/messages.py).
  const headers: Record<string, string> = { "X-Admin-Key": getAdminKey(), "X-LiteRev-Lang": currentLang() };
  if (init.body) headers["Content-Type"] = "application/json";
  const resp = await fetch(`${API_BASE_URL}${path}`, { ...init, headers });
  if (resp.status === 401) throw new AdminKeyRefused();
  if (resp.status === 404) throw new AdminNotConfigured();
  if (!resp.ok) {
    let detail: unknown = null;
    try { detail = (await resp.json()).detail ?? null; } catch { /* not JSON */ }
    const text = typeof detail === "string" ? detail : `HTTP ${resp.status}`;
    throw new AdminRequestError(resp.status, detail, text);
  }
  return (await resp.json()) as T;
}

export interface PurposeRow {
  purpose: string;
  model: string;
  calls: number;
  estimated_usd: number;
  last_call: string | null;
}

export interface MonitorSpend {
  /** Today's spend of the CHAT models: the figure the ceiling compares (the bar). */
  cost_today_usd: number;
  /** Today's spend of the embeddings, metered and never capped; absent from an older server. */
  embedding_cost_today_usd?: number;
  daily_cost_budget_usd: number;
  budget_source: "override" | "env" | "default";
  share_used: number | null;
  budget_resets_at: string;
  budget_timezone: string;
  /** Every call's, the embeddings included. */
  cost_last_15m_usd: number;
  cost_last_hour_usd: number;
  /** The chat models' last hour, per hour: the rate the projection follows. */
  hourly_rate_usd: number;
  ceiling_reached_at: string | null;
  calls_last_5m: number;
  by_purpose: PurposeRow[];
  /** The provider answering the chat roles now: "openai" or "anthropic". */
  provider?: string;
  /** Today's cost per provider account, embeddings included: what each account pays, not the
   *  ceiling's figure, which counts the chat calls only. */
  by_provider?: Array<{ provider: string; cost_today_usd: number; calls: number }>;
  error?: string;
}

export interface RolePause { role: string; reason: string; until: string | null }

/** The models of one role under each provider; the embedding role has no Claude model. */
export interface RoleModels {
  openai: string;
  anthropic: string | null;
}

/** A model's price in dollars per million tokens, from the server's price table, with its
 *  long-prompt card where it has one (Claude Haiku 5.5: five times the price above 100K tokens). */
export interface PriceCard {
  input: number;
  output: number;
  long_input?: number;
  long_output?: number;
  long_above_tokens?: number;
}

/** What a request to a role's Claude model is sent besides its text: its effort (null: the
 *  model's default) and its thinking ("off", "adaptive", "default"). */
export interface ClaudeSettings {
  effort: string | null;
  thinking: string;
  fallback: boolean;
}

/** What the provider row of the limits shows: the provider in force, whether the server can
 *  switch to Claude (its key by presence only, its SDK), each role's models and what they cost
 *  (absent on an older server). */
export interface ProviderContext {
  current: string;
  anthropic_key: boolean;
  anthropic_sdk: boolean;
  models: Record<string, RoleModels>;
  prices?: Record<string, { openai: PriceCard | null; anthropic: PriceCard | null }> | null;
  /** Each Claude model's effort and thinking, by role (absent on an older server). */
  claude_settings?: Record<string, ClaudeSettings> | null;
  /** The university's server (`local_provider.status`), absent on an older server. */
  local?: LocalContext | null;
}

export interface LocalContext {
  configured: boolean;
  /** Its host alone, never its path nor its key. */
  host: string;
  has_key: boolean;
  models: Record<string, string | null>;
  fallback: boolean;
  down: boolean;
  /** The chat roles it answers now. */
  roles: string[];
}

/** "$0.20 / $1.20": a price card, input then output, per million tokens; with its long-prompt
 *  card where it has one, "$0.10 / $0.50, $0.50 / $2.50 above 100K prompt tokens". */
export function priceCardLabel(card: PriceCard | null | undefined, t: Translate): string {
  if (!card) return "-";
  const short = `${formatUsd(card.input)} / ${formatUsd(card.output)}`;
  if (card.long_input == null || card.long_output == null || !card.long_above_tokens) return short;
  const long = t("admin.limits.provider.longPrompt")
    .replace("{price}", `${formatUsd(card.long_input)} / ${formatUsd(card.long_output)}`)
    .replace("{n}", String(Math.round(card.long_above_tokens / 1000)));
  return `${short}, ${long}`;
}

/** "effort medium, thinking off": what a Claude model is sent, in the interface's words. */
export function claudeSettingsLabel(s: ClaudeSettings | null | undefined, t: Translate): string {
  if (!s) return "";
  const effort = s.effort
    ? t("admin.limits.provider.claudeEffort").replace("{effort}", s.effort)
    : t("admin.limits.provider.effortDefault");
  const thinking = s.thinking === "off" ? t("admin.limits.provider.thinkingOff")
    : s.thinking === "adaptive" ? t("admin.limits.provider.thinkingAdaptive")
      : t("admin.limits.provider.thinkingDefault");
  return `${effort}, ${thinking}`;
}

export interface MonitorPauses {
  /** The common pause, which every call reads. */
  openai_pause: { reason: string; until: string | null } | null;
  /** The pause of one model's role: a 403 or a 404 on one model (bulk, write, chat, embedding),
   *  or a daily ceiling's refusal, which pauses the chat roles (bulk, write, chat) only. */
  role_pauses?: RolePause[];
  ceiling_refusing: boolean;
  brake_on: boolean;
  /** Whether a chat call would go through now; `refusal` says why not. */
  calls_allowed: boolean;
  /** Whether an embedding would go through now: the daily ceilings never refuse one, but the
   *  brake, the common pause (a quota, a refused key) and the embedding role's own pause do. */
  embeddings_allowed?: boolean;
  refusal: string | null;
}

/** The role pauses with the same reason and deadline, together: a daily ceiling's refusal
 *  pauses the three chat roles at once, and reads as one line naming the three. In the order
 *  the server gave. */
export function groupRolePauses(pauses: RolePause[] | null | undefined):
  Array<{ roles: string[]; reason: string; until: string | null }> {
  const groups: Array<{ roles: string[]; reason: string; until: string | null }> = [];
  for (const p of pauses ?? []) {
    const same = groups.find((g) => g.reason === p.reason && g.until === p.until);
    if (same) same.roles.push(p.role);
    else groups.push({ roles: [p.role], reason: p.reason, until: p.until });
  }
  return groups;
}

export interface MonitorProcess {
  kind: string;
  scenario_id: string | null;
  scenario_name: string | null;
  /** The address the scenario was created from, read with its name; null when it was not
   *  recorded (seeding, scripts, older rows). Served through the admin key only. */
  created_ip?: string | null;
  step: string | null;
  progress: { done: number; total: number } | null;
  started_at: string | null;
  age_s: number | null;
  heartbeat: string | null;
  paused: string | null;
  detail: Record<string, unknown> | null;
}

export interface WorkerState {
  running: boolean;
  phase: string;
  /** The cycle running now, or null between two cycles. */
  cycle_started_at: string | null;
  /** The last cycle that ended: its start and its end, never mixed with the running one. */
  last_cycle_started_at: string | null;
  last_cycle_ended_at: string | null;
  cycles: number;
  last_cycle: {
    relaunched: number; abstracts_filled: number; embedded: number; embed_failed: number;
    pico_done: number; pico: string | null; error: string | null;
  } | null;
  pause: string | null;
  pico_enabled: boolean;
  pico_in_flight?: number | null;
}

/** One run of a daily job, as the server records it (`scheduled_job_run`). */
export interface ScheduledRunRow {
  id: number;
  job: string;
  scenario_id: string;
  triggered_by: string;
  state: string;
  started_at: string | null;
  finished_at: string | null;
  new_papers: number | null;
  error: string | null;
}

/** The jobs the API runs once a day by itself (api/scheduled_jobs.py). */
export interface ScheduledOverview {
  enabled: boolean;
  timezone: string;
  day: string;
  jobs: Array<{
    job: string;
    at: string | null;
    enabled: boolean;
    /** Today's runs, counted by state. */
    today: Record<string, number>;
    new_papers_today: number;
    last_run: ScheduledRunRow | null;
    next_run_at: string | null;
  }>;
  failures: ScheduledRunRow[];
  error?: string;
}

/** "3 done · 1 failed", from the counts of today's runs by state. */
export function scheduledSummary(today: Record<string, number> | null | undefined,
                                 stateLabel: (state: string) => string): string {
  return Object.entries(today ?? {})
    .filter(([, n]) => n > 0)
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([state, n]) => `${n} ${stateLabel(state)}`)
    .join(" · ");
}

/** An external source the background worker watches (CORE, and the AI providers' credit): its
 *  state, since when, its own words. */
export interface WatchedSource {
  source: string;
  state: "up" | "limited" | "down" | "no_key" | "no_credit";
  since: string | null;
  checked_at: string | null;
  last_ok_at: string | null;
  last_http: number | null;
  last_said: string | null;
  last_ms: number | null;
  alerted_at: string | null;
}

export interface MonitorPayload {
  generated_at: string;
  /** Absent from a server before 30 November 2026. */
  sources?: WatchedSource[];
  /** Absent from a server before delivery 1. */
  scheduled?: ScheduledOverview;
  spend: MonitorSpend;
  pauses: MonitorPauses;
  processes: {
    count: number;
    items: MonitorProcess[];
    worker: WorkerState;
    /** Pipelines whose paid steps were refused: by the daily ceiling (they resume after midnight)
     *  or by the admin brake (they resume when it is released). */
    budget_waiting: Array<{ scenario_id: string; scenario_name: string | null; created_ip?: string | null;
      paused_at: string | null; resumes_alone: boolean; by?: "ceiling" | "brake" }>;
    /** How many of them a release of the brake (or a raise of the ceiling) relaunches at once,
     *  when calls are allowed then: a new scenario's, not running; null when unreadable. */
    relaunchable?: number | null;
    interrupted: Array<{ scenario_id: string; scenario_name: string | null; created_ip?: string | null;
      what: "pipeline" | "search"; at: string | null }>;
  };
  system: {
    rss_mb?: number; rss_peak_mb?: number; uptime_s?: number; threads?: number;
    db_pool?: string; commit?: string | null; pid?: number;
  };
}

export type SettingValue = number | boolean | string;

export interface LimitSetting {
  name: string;
  kind: "usd" | "int" | "bool" | "choice";
  value: SettingValue;
  source: "override" | "env" | "default";
  updated_at: string | null;
  fallback: { value: SettingValue; source: "env" | "default" };
  default: SettingValue;
  min: number | null;
  max: number | null;
  choices: string[];
  unit: string;
  applies: string;
  effect: string;
}

export interface LimitChange {
  name: string;
  action: "set" | "reset";
  old: SettingValue | null;
  new: SettingValue | null;
  changed_at: string | null;
}

export interface LimitsContext {
  cost_today_usd: number | null;
  daily_cost_budget_usd: number;
  budget_resets_at: string;
  ceiling_refusing: boolean;
  brake_on: boolean;
  /** The waiting pipelines relaunched at once (each runs its paid steps) by a change that leaves
   *  calls allowed: a release of the brake under a ceiling not reached, or a ceiling set above
   *  today's spend, or removed, with the brake off; null when the server could not count. */
  relaunchable?: number | null;
  /** The papers read from a text cut at the size limit, by the limit they were cut at; null
   *  when the server could not count them. Raising EXTRACTION_MAX_CHARS above a limit makes
   *  those papers due again, and paid for, at the next extraction run of their scenario. */
  extraction_cut?: Array<{ max_chars: number; papers: number }> | null;
  /** The provider of the chat roles and each role's models (absent on an older server). */
  provider?: ProviderContext;
}

export interface LimitsPayload {
  settings: LimitSetting[];
  changes: LimitChange[];
  context: LimitsContext;
  changed?: Array<{ name: string; action: string; old: SettingValue; new: SettingValue }>;
  effects?: Record<string, unknown>;
}

export const fetchAdminMonitor = () => adminFetch<MonitorPayload>("/admin/monitor");
export const fetchAdminLimits = () => adminFetch<LimitsPayload>("/admin/limits");
export const putAdminLimits = (changes: Record<string, SettingValue>) =>
  adminFetch<LimitsPayload>("/admin/limits", { method: "PUT", body: JSON.stringify(changes) });
export const resetAdminLimit = (name: string) =>
  adminFetch<LimitsPayload>(`/admin/limits/${encodeURIComponent(name)}`, { method: "DELETE" });

/** A user and its key's first characters: never the key, never its hash (api/admin.py). */
export interface ApiUser {
  id: string;
  name: string;
  email: string | null;
  key_prefix: string;
  /** A key that can only read (the public demo tour's): every other request is refused 403. */
  read_only?: boolean;
  /** The parts of the interface this key tries before everyone (lib/preview.ts). */
  previews?: string[];
  created_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  scenarios: number;
  /** A key made by accepting an invitation to a review (api/members.py): it works inside the
   *  reviews it was invited to. */
  guest?: boolean;
  /** Who invited it, for a key made by an invitation. */
  invited_by_name?: string | null;
  /** The reviews it was invited to. */
  member_of?: number;
}

/** How a review extracts (api/scenario_store.py, PROFILES): the One Health template of the
 *  T2.4 / T4.5 reviews, or the common study card and the review's own grid. */
export type ExtractionProfile = "one_health" | "generic";

export interface ScenarioOwnerRow {
  id: string;
  name: string;
  /** null: the master key alone sees it. */
  owner_user_id: string | null;
  created_at: string | null;
  /** Absent from an older server: One Health, like every review made before the profiles. */
  extraction_profile?: ExtractionProfile;
}

export const fetchApiUsers = () => adminFetch<{ users: ApiUser[]; known_previews?: string[] }>("/admin/users");
/** Switches the previews of a user's key: the list given replaces the one it had. */
export const setApiUserPreviews = (id: string, previews: string[]) =>
  adminFetch<{ user: ApiUser }>(`/admin/users/${encodeURIComponent(id)}/previews`, {
    method: "PUT", body: JSON.stringify({ previews }),
  });
/** The key comes back in this answer only: the server keeps its hash. */
export const createApiUser = (name: string, email: string, readOnly = false) =>
  adminFetch<{ user: ApiUser; key: string }>("/admin/users", {
    method: "POST", body: JSON.stringify({ name, email, read_only: readOnly }),
  });
/** A new key for an existing user, in this answer only; the old one stops working. The server
 *  keeps hashes, so this is the only way to hand someone their key again. */
export const renewApiUserKey = (id: string) =>
  adminFetch<{ user: ApiUser; key: string }>(`/admin/users/${encodeURIComponent(id)}/new-key`, { method: "POST" });
export const revokeApiUser = (id: string) =>
  adminFetch<{ user: ApiUser }>(`/admin/users/${encodeURIComponent(id)}/revoke`, { method: "POST" });
export const fetchScenarioOwners = () => adminFetch<{ scenarios: ScenarioOwnerRow[] }>("/admin/scenario-owners");
export const setScenarioOwner = (scenarioId: string, userId: string | null) =>
  adminFetch<{ scenario_id: string; owner_user_id: string | null }>(
    `/admin/scenario-owners/${encodeURIComponent(scenarioId)}`,
    { method: "PUT", body: JSON.stringify({ user_id: userId }) },
  );

/** Switches how a review extracts. Nothing stored is deleted: its One Health extractions stay
 *  on its articles and show again if it is switched back. */
export const setScenarioProfile = (scenarioId: string, profile: ExtractionProfile) =>
  adminFetch<{ scenario_id: string; extraction_profile: ExtractionProfile }>(
    `/admin/scenario-profiles/${encodeURIComponent(scenarioId)}`,
    { method: "PUT", body: JSON.stringify({ profile }) },
  );

/** The per-setting errors of a refused change (422 `detail.errors`), or null. */
export function limitErrors(err: unknown): Record<string, string> | null {
  if (!(err instanceof AdminRequestError)) return null;
  const d = err.detail as { errors?: Record<string, string> } | null;
  return d && typeof d === "object" && d.errors && typeof d.errors === "object" ? d.errors : null;
}

// ─── Formatting ──────────────────────────────────────────────────────────────

/** Today's cost of one provider's calls, 0 when the server listed none for it. */
export function providerCost(spend: Pick<MonitorSpend, "by_provider">, provider: string): number {
  return spend.by_provider?.find((p) => p.provider === provider)?.cost_today_usd ?? 0;
}

/** Dollars, two decimals; a small non-zero amount says it is below a cent. */
export function formatUsd(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return "-";
  if (v > 0 && v < 0.01) return "<$0.01";
  return `$${v.toFixed(2)}`;
}

/** "$4.20 / $10.00", or the spend alone when there is no ceiling (budget 0). */
export function spendLabel(spent: number | null | undefined, budget: number | null | undefined): string {
  if (!budget || budget <= 0) return formatUsd(spent);
  return `${formatUsd(spent)} / ${formatUsd(budget)}`;
}

export type ShareTone = "none" | "calm" | "warning" | "danger";

/** Where the day's spend stands against the ceiling: calm below 60 %, warning below 85 %,
 *  danger from there (and past it); none without a ceiling. */
export function shareTone(share: number | null | undefined): ShareTone {
  if (share == null || !Number.isFinite(share)) return "none";
  if (share < 0.6) return "calm";
  if (share < 0.85) return "warning";
  return "danger";
}

/** The bar's hue for each tone: theme hues only, so both themes follow. */
export const TONE_BAR: Record<ShareTone, string> = {
  none: "bg-white/25",
  calm: "bg-emerald-400",
  warning: "bg-amber-400",
  danger: "bg-rose-500",
};

export const TONE_TEXT: Record<ShareTone, string> = {
  none: "text-white/70",
  calm: "text-emerald-300",
  warning: "text-amber-300",
  danger: "text-rose-300",
};

/** A switch's hues, on and off. The danger hue only for the emergency brake pulled: the other
 *  switches (the worker's PICO, the pipeline after a search) are on by default, and their
 *  normal state drawn in the same alarm red hid which one was the alarm. The knob moves to the
 *  right end of its track when on. Theme hues only. */
export function switchTone(name: string, on: boolean): { track: string; knob: string } {
  if (!on) return { track: "border-white/15 bg-white/5", knob: "translate-x-0 bg-white/40" };
  return name === "OPENAI_PAUSED"
    ? { track: "border-rose-500/40 bg-rose-500/20", knob: "translate-x-3 bg-rose-400" }
    : { track: "border-emerald-500/40 bg-emerald-500/20", knob: "translate-x-3 bg-emerald-400" };
}

/** The Confirm of a limit's change: a tinted amber with its lightest shade as text, which the
 *  light theme turns into the darkest (amber-100 becomes amber-900). White on a solid
 *  amber-500 read at about 2.1:1 in both themes, since 500 is the one shade the light theme
 *  keeps; a darker solid does not help either, as amber-700 or brand-600 turn into their pale
 *  opposite there. */
export const CONFIRM_BUTTON = "border-amber-500/60 bg-amber-500/25 text-amber-100 hover:bg-amber-500/35";

/** The key prompt's Save, the panel's one solid button: brand-500, the one shade both themes
 *  keep, on which white reads at about 5.2:1. brand-600 turns into its pale opposite in the
 *  light theme (about 3.3:1 for white), and so would a hover on brand-400 in the dark one:
 *  darkened on hover instead, never paler. */
export const SAVE_KEY_BUTTON = "bg-brand-500 text-onsolid hover:brightness-90";

/** The width of the bar, in percent of its track, 0 to 100. */
export function barPercent(share: number | null | undefined): number {
  if (share == null || !Number.isFinite(share)) return 0;
  return Math.max(0, Math.min(100, Math.round(share * 100)));
}

/** An age in seconds as "45 s", "12 min", "3 h 05", "2 d 4 h" ("j" in French). */
export function formatAge(seconds: number | null | undefined, lang: "fr" | "en" = "en"): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return "-";
  const s = Math.floor(seconds);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h} h ${String(m % 60).padStart(2, "0")}`;
  const d = Math.floor(h / 24);
  return `${d} ${lang === "fr" ? "j" : "d"} ${h % 24} h`;
}

/** Why the "ceiling reached around" tile has no time: no ceiling, already reached, no chat spend
 *  in the last hour (nothing at all, or the embeddings alone), or a rate that does not reach it
 *  before the reset. Null when the server gave a time. The key is under `admin.` */
export type CeilingHint = "noCeiling" | "spend.alreadyReached" | "spend.nothingLastHour"
  | "spend.noChatLastHour" | "spend.notBeforeReset";

export function ceilingHint(spend: Pick<MonitorSpend, "ceiling_reached_at" | "daily_cost_budget_usd"
  | "cost_today_usd" | "hourly_rate_usd" | "cost_last_hour_usd">): CeilingHint | null {
  if (spend.ceiling_reached_at) return null;
  if (!(spend.daily_cost_budget_usd > 0)) return "noCeiling";
  if (spend.cost_today_usd >= spend.daily_cost_budget_usd) return "spend.alreadyReached";
  // The rate is the chat models' last hour, the only spend the ceiling counts, while the tiles
  // beside it count every call: an hour of embeddings alone leaves the rate at zero, and
  // "nothing spent" would contradict the last hour's figure next to it.
  if (!(spend.hourly_rate_usd > 0)) {
    return spend.cost_last_hour_usd > 0 ? "spend.noChatLastHour" : "spend.nothingLastHour";
  }
  return "spend.notBeforeReset";
}

/** A time of day in the interface's language, or "-". In `timeZone` when one is given (the
 *  budget's, Europe/Zurich: the reset is midnight THERE, whatever the browser's zone), else in
 *  the browser's own zone; a zone the browser does not know falls back to its own. */
export function formatClock(iso: string | null | undefined, lang: "fr" | "en" = "en", timeZone?: string): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "-";
  const locale = lang === "fr" ? "fr-CH" : "en-GB";
  if (timeZone) {
    try {
      return d.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", timeZone });
    } catch {
      /* an unknown zone: the browser's own below */
    }
  }
  return d.toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
}

/** A date in the interface's language, or "", in `timeZone` when one is given (as `formatClock`). */
export function formatDay(iso: string | null | undefined, lang: "fr" | "en" = "en", timeZone?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const locale = lang === "fr" ? "fr-CH" : "en-GB";
  if (timeZone) {
    try {
      return d.toLocaleDateString(locale, { timeZone });
    } catch {
      /* an unknown zone: the browser's own below */
    }
  }
  return d.toLocaleDateString(locale);
}

/** The RIPE database's lookup of an address (who holds the block it belongs to). */
export function ripeLookupUrl(ip: string): string {
  return `https://apps.db.ripe.net/db-web-ui/query?searchtext=${encodeURIComponent(ip)}`;
}

/** A setting's value as the panel shows it. A choice is named in the interface's words when a
 *  translator is given (`choiceLabel`): the history, the reset button and its confirmation said
 *  "openai -> anthropic" where the select said "OpenAI" and "Claude (Anthropic)". */
export function formatSettingValue(s: Pick<LimitSetting, "kind" | "unit"> & { name?: string },
                                   v: SettingValue | null | undefined,
                                   onOff: { on: string; off: string } = { on: "on", off: "off" },
                                   t?: Translate): string {
  if (v == null) return "-";
  if (s.kind === "bool") return v ? onOff.on : onOff.off;
  if (s.kind === "usd") return formatUsd(Number(v));
  if (s.kind === "int") return Number(v).toLocaleString("en-US").replace(/,/g, " ");
  if (s.kind === "choice" && t && s.name) return choiceLabel(s.name, v, t);
  return String(v);
}

// ─── Polling ─────────────────────────────────────────────────────────────────

/** Every 5 s while the panel is open, every 30 s while collapsed. */
export const ADMIN_POLL_OPEN_MS = 5_000;
export const ADMIN_POLL_CLOSED_MS = 30_000;

export function adminPollDelay(open: boolean): number {
  return open ? ADMIN_POLL_OPEN_MS : ADMIN_POLL_CLOSED_MS;
}

export interface AdminPoller {
  start(): void;
  stop(): void;
  /** Read now, then go on at the current pace (the panel was just opened). */
  poke(): void;
}

/** A poller that reads at `adminPollDelay(isOpen())`, and not at all while the browser tab is
 *  hidden: a hidden tab stops the timer, a visible one reads at once and resumes. `read` may
 *  reject; the next read still comes. `stop` ends everything. */
export function createAdminPoller(o: {
  read: () => Promise<unknown>;
  isOpen: () => boolean;
  doc?: Document;
}): AdminPoller {
  const doc = o.doc ?? document;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let running = false;
  let inFlight = false;

  const clear = () => { if (timer) { clearTimeout(timer); timer = null; } };
  const schedule = () => {
    clear();
    if (!running || doc.hidden) return;
    timer = setTimeout(tick, adminPollDelay(o.isOpen()));
  };
  async function tick() {
    timer = null;
    if (!running || doc.hidden || inFlight) return;
    inFlight = true;
    try {
      await o.read();
    } catch {
      /* the caller shows its own error; the pace does not change */
    } finally {
      inFlight = false;
    }
    schedule();
  }
  const onVisibility = () => {
    if (!running) return;
    if (doc.hidden) clear();
    else void tick();
  };
  return {
    start() {
      if (running) return;
      running = true;
      doc.addEventListener("visibilitychange", onVisibility);
      void tick();
    },
    stop() {
      running = false;
      clear();
      doc.removeEventListener("visibilitychange", onVisibility);
    },
    poke() {
      if (!running) return;
      clear();
      void tick();
    },
  };
}

// ─── The confirmation of a change ────────────────────────────────────────────

export type Translate = (key: string) => string;

/** How many waiting pipelines a lift of the refusals relaunches at once, each with its paid
 *  steps (`_relaunch_today` on the server, after the brake is released or the ceiling raised
 *  or removed, calls allowed): empty when none waits; without the count when the server could
 *  not count them, or empty then when `quietWhenUnknown`. */
function relaunchSentence(ctx: LimitsContext | null, t: Translate, quietWhenUnknown = false): string {
  const n = ctx ? ctx.relaunchable : 0;
  if (n == null) return quietWhenUnknown ? "" : t("admin.limits.confirmRelaunchUnknown");
  return n > 0 ? t("admin.limits.confirmRelaunch").replace("{n}", String(n)) : "";
}

/** A sentence followed by another, when there is one. */
function withSentence(first: string, second: string): string {
  return second ? `${first} ${second}` : first;
}

/** A choice as the panel names it (`admin.limits.choices.NAME.VALUE`), the raw value when the
 *  locales name none. */
export function choiceLabel(name: string, value: SettingValue, t: Translate): string {
  const key = `admin.limits.choices.${name}.${String(value)}`;
  const said = t(key);
  return said === key || said.startsWith("admin.") ? String(value) : said;
}

/** What saving `next` for `s` will do, in one or two sentences: for the ceiling, today's spend,
 *  the old and new ceiling and whether calls resume now; for the brake, what stops (or that
 *  calls resume); otherwise the old and new values and when the change applies. */
export function confirmationText(s: LimitSetting, next: SettingValue, ctx: LimitsContext | null, t: Translate): string {
  const onOff = { on: t("admin.limits.on"), off: t("admin.limits.off") };
  const label = t(`admin.limits.settings.${s.name}.label`);
  const oldText = formatSettingValue(s, s.value, onOff, t);
  const newText = formatSettingValue(s, next, onOff, t);
  if (s.name === "OPENAI_PAUSED") {
    if (next) return t("admin.limits.confirmBrakeOn");
    // Released while the ceiling refuses calls, the brake lets nothing through: the calls stay
    // refused until midnight or a raise of the ceiling, and the waiting pipelines with them.
    if (ctx?.ceiling_refusing) return t("admin.limits.confirmBrakeOffCeilingHolds");
    // Released while the ceiling lets calls through, the brake relaunches at once every
    // waiting pipeline of a new scenario, each with its paid steps: said, with how many.
    return withSentence(t("admin.limits.confirmBrakeOff"), relaunchSentence(ctx, t));
  }
  if (s.name === "LLM_PROVIDER") {
    // Who answers the chat roles from the next call; the ceiling counts the chat calls of both,
    // the brake holds every call. Then what it costs, role by role: the two providers' prices
    // differ several times over, both ways. Then the waiting pipelines the switch relaunches,
    // when calls are allowed (neither the ceiling nor the brake holds them): said, with how many.
    const said = t("admin.limits.confirmProvider").replace("{provider}", choiceLabel(s.name, next, t));
    const prices = providerPriceChanges(ctx?.provider, String(s.value), String(next), t);
    const withPrices = prices ? `${said} ${prices}` : said;
    const relaunches = ctx && !ctx.ceiling_refusing && !ctx.brake_on && String(next) !== String(s.value)
      ? relaunchSentence(ctx, t, true) : "";
    return withSentence(withPrices, relaunches);
  }
  if (s.name === "LLM_REASONING_EFFORT" && ctx?.provider?.current === "anthropic") {
    // Claude answers the chat roles, and since 30 October 2026 the panel's effort is theirs too
    // (claude_provider._effort): say what it does to them, and that their thinking is billed.
    const generic = t("admin.limits.confirmGeneric")
      .replace("{name}", label).replace("{old}", oldText).replace("{new}", newText)
      .replace("{applies}", t(`admin.limits.applies.${s.applies}`));
    return `${generic} ${t("admin.limits.confirmEffortClaude")}`;
  }
  if (s.name === "EXTRACTION_MAX_CHARS" && Number(next) > Number(s.value)) {
    // Raised: every paper cut at a smaller limit is due again, and paid for, at the next
    // extraction run of its scenario (extraction._cut_under_smaller_limit).
    const generic = t("admin.limits.confirmGeneric")
      .replace("{name}", label).replace("{old}", oldText).replace("{new}", newText)
      .replace("{applies}", t(`admin.limits.applies.${s.applies}`));
    const n = papersDueAgain(ctx, Number(s.value), Number(next));
    if (n === 0) return generic;
    const reread = n == null
      ? t("admin.limits.confirmMaxCharsRereadUnknown").replace("{new}", newText)
      : t("admin.limits.confirmMaxCharsReread").replace("{n}", n.toLocaleString("en-US").replace(/,/g, " "))
        .replace("{new}", newText);
    return `${generic} ${reread}`;
  }
  if (s.name === "LLM_DAILY_COST_BUDGET_USD") {
    const spent = ctx?.cost_today_usd ?? null;
    const n = Number(next);
    // The brake holds every call whatever the ceiling: a ceiling raised then lifts nothing
    // until it is released, which relaunches what the ceiling stopped today.
    let outcome: string;
    if (n > 0 && spent != null && spent >= n) outcome = t("admin.limits.budgetRefuses");
    else if (ctx?.brake_on) outcome = t("admin.limits.budgetBrakeHolds");
    else {
      // Calls allowed after the change: the server lifts the ceiling's refusal and relaunches at
      // once every waiting pipeline of a new scenario (`_after_budget_change`), whether the new
      // ceiling is a higher one or none at all (0), each with its paid steps: said, with how
      // many. While the ceiling refuses, even an unknown count is said; otherwise only a known
      // one, since nothing is likely to wait then.
      const refusing = Boolean(ctx?.ceiling_refusing);
      const lifted = n <= 0
        ? t(refusing ? "admin.limits.budgetNoCeilingResumes" : "admin.limits.budgetNoCeiling")
        : t(refusing ? "admin.limits.budgetResumes" : "admin.limits.budgetAllows");
      outcome = withSentence(lifted, relaunchSentence(ctx, t, !refusing));
    }
    return t("admin.limits.confirmBudget")
      .replace("{spent}", formatUsd(spent))
      .replace("{old}", Number(s.value) > 0 ? formatUsd(Number(s.value)) : t("admin.noCeiling"))
      .replace("{new}", n > 0 ? formatUsd(n) : t("admin.noCeiling"))
      .replace("{outcome}", outcome);
  }
  return t("admin.limits.confirmGeneric")
    .replace("{name}", label)
    .replace("{old}", oldText)
    .replace("{new}", newText)
    .replace("{applies}", t(`admin.limits.applies.${s.applies}`));
}

/** The sentence a switch of provider adds to its confirmation: for each role whose model
 *  changes, its price per million tokens from the old provider's to the new one's, and who
 *  bills it. Empty when the server sent no prices (an older one) or nothing changes. */
export function providerPriceChanges(provider: ProviderContext | null | undefined, from: string, to: string,
                                     t: Translate): string {
  const prices = provider?.prices;
  if (!prices || from === to) return "";
  const pick = (row: { openai: PriceCard | null; anthropic: PriceCard | null }, p: string) =>
    p === "anthropic" ? row.anthropic : p === "openai" ? row.openai : null;
  const changes = Object.entries(prices).flatMap(([role, row]) => {
    const before = pick(row, from);
    const after = pick(row, to);
    if (!before || !after) return [];                     // the embedding role: OpenAI's either way
    const roleKey = `admin.pauses.roles.${role}`;
    const roleSaid = t(roleKey);
    return [t("admin.limits.confirmProviderPrice")
      .replace("{role}", roleSaid === roleKey || roleSaid.startsWith("admin.") ? role : roleSaid)
      .replace("{old}", priceCardLabel(before, t))
      .replace("{new}", priceCardLabel(after, t))];
  });
  return changes.length ? t("admin.limits.confirmProviderPrices").replace("{changes}", changes.join("; ")) : "";
}

/** How many papers raising the extraction's text limit from `current` to `next` makes due
 *  again: those cut at a limit from `current` (included) up to `next` (excluded). Those cut
 *  below `current` are due already, whatever the change. Null when the server could not count
 *  them; 0 when the limit is not raised. */
export function papersDueAgain(ctx: Pick<LimitsContext, "extraction_cut"> | null, current: number, next: number): number | null {
  if (!(next > current)) return 0;
  const groups = ctx?.extraction_cut;
  if (!Array.isArray(groups)) return null;
  return groups.filter((g) => g.max_chars >= current && g.max_chars < next).reduce((sum, g) => sum + g.papers, 0);
}

/** What going back to the server value will do: the change it makes, or, when the server value
 *  is the one in force already, that nothing changes but the source. */
export function resetConfirmationText(s: LimitSetting, ctx: LimitsContext | null, t: Translate): string {
  if (s.fallback.value === s.value) {
    const onOff = { on: t("admin.limits.on"), off: t("admin.limits.off") };
    return t("admin.limits.confirmResetSame").replace("{value}", formatSettingValue(s, s.value, onOff, t));
  }
  return confirmationText(s, s.fallback.value, ctx, t);
}

/** The words of a setting's source badge. */
export function sourceBadgeKey(source: LimitSetting["source"]): string {
  return source === "override" ? "admin.limits.sourceOverride"
    : source === "env" ? "admin.limits.sourceEnv" : "admin.limits.sourceDefault";
}

/** A number typed in a field, as the server will take it, or null when it is not one. */
export function parseSettingInput(s: Pick<LimitSetting, "kind" | "min" | "max">, raw: string): number | null {
  const text = raw.trim().replace(",", ".");
  if (!text) return null;
  const n = Number(text);
  if (!Number.isFinite(n)) return null;
  if (s.kind === "int" && !Number.isInteger(n)) return null;
  if (s.min != null && n < s.min) return null;
  if (s.max != null && n > s.max) return null;
  if (s.kind !== "usd") return n;
  // To the cent, as the server stores it. A positive amount below half a cent would become 0,
  // which means NO ceiling: refused, as the server refuses it.
  const cents = Math.round(n * 100) / 100;
  if (n > 0 && cents === 0) return null;
  return cents === 0 ? 0 : cents;
}
