import { downloadUrl, fail, safeFetch } from "./api";

// The forecast workspace (api/forecasts.py, forecast phase F2): a place, the services it
// watches and its feeds; a run a day, kept as it was made; the scores of the candidate models
// on past seasons against the seasonal baseline; the decision log. The screens read these
// routes only; every number they show comes from a stored run.

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api";

export type Level = "normal" | "strained" | "critical";
export const LEVELS: readonly Level[] = ["normal", "strained", "critical"];
export type ForecastStatus = "development" | "shadow" | "in_service" | "archived";

export interface Thresholds {
  strained: number;
  critical: number;
  source: "manual" | "capacity" | "history";
  seasons?: [number, number];
}

export interface Phase {
  phase: number;
  name: "before" | "rise" | "peak" | "decline" | "after";
}

export interface FetchView {
  fetch_id: number;
  state: "new" | "unchanged" | "empty" | "error";
  fetched_at: string | null;
  fetch_day: string | null;
  version_id: number | null;
  rows: number | null;
  first_date: string | null;
  last_date: string | null;
  columns: string[] | null;
  error: string | null;
}

export interface SeriesRef {
  feed: string;
  column: string;
  fetch_id?: number;
  version_id?: number;
  last_date?: string | null;
  lag_days?: number | null;
  missing?: boolean;
}

export interface ServiceForecast {
  label: string;
  unit: string | null;
  note?: string | null;
  capacity?: number | null;
  state: "done" | "awaiting_data" | "no_data" | "not_enough_history" | "error";
  step_days?: number;
  last_observed?: { date: string; value: number };
  dates?: string[];
  quantiles?: Record<string, number[]>;
  baseline?: Record<string, number[]> | null;
  observed?: Array<{ date: string; value: number | null }>;
  thresholds?: Thresholds | null;
  level_now?: Level | null;
  level_expected?: Level | null;
  level_high_end?: Level | null;
  strained_from?: string | null;
  phase?: Phase | null;
  model?: {
    candidate: string;
    asked: string;
    why?: string;
    backtest_id?: number | null;
    trained_rows: number;
    trained_from: string;
    trained_to: string;
    n_steps: number;
    horizon_days: number;
    target_lag_days: number;
    features: string[];
  };
  lineage?: { target: SeriesRef | null; predictors: SeriesRef[] };
  error?: string;
  detail?: string;
}

export interface Change {
  kind: "new_data" | "feed_failed" | "feed_late" | "level_changed";
  feed?: string;
  service?: string;
  level?: string;
  from?: string | null;
  to?: string | null;
  last_date?: string | null;
  before?: string | null;
  days_late?: number;
  detail?: string | null;
}

export interface RunSummary {
  run_id: number;
  run_day: string;
  made_at: string | null;
  triggered_by: string;
  state: "done" | "partial";
  level: Level | null;
  services: Record<string, Pick<ServiceForecast, "state" | "level_now" | "level_expected" | "level_high_end"
    | "strained_from" | "phase" | "last_observed">>;
  changes: Change[];
}

export interface Run extends Omit<RunSummary, "services"> {
  forecast_id: string;
  inputs: Record<string, FetchView & { feed_key: string }>;
  services: Record<string, ServiceForecast>;
}

export interface CandidateScores {
  wis: number | null;
  mae: number | null;
  coverage_80: number | null;
  high_end_coverage: number | null;
  lead_time_days: number | null;
  false_alarm_share: number | null;
  seasons: number;
}

export interface GateCheck { model: number | null; baseline: number | null; passed: boolean }

export interface Gate {
  passed: boolean;
  model: string | null;
  reason: string | null;
  checks: Partial<Record<"wis" | "high_end_coverage" | "lead_time_days", GateCheck>>;
  min_seasons?: number;
}

export interface BacktestSummary {
  backtest_id: number;
  made_at: string | null;
  triggered_by: string;
  state: string;
  passed: boolean | null;
  services: Record<string, { best: string | null; gate: Gate | null; summary: Record<string, CandidateScores> | null;
    state: string }>;
}

export interface SeasonScores {
  season: string;
  start: string;
  thresholds: Thresholds | null;
  onset: string | null;
  peak: { date: string; value: number } | null;
  candidates: Record<string, Partial<CandidateScores> & { n: number; error?: string }>;
}

export interface Backtest {
  backtest_id: number;
  made_at: string | null;
  state: string;
  passed: boolean | null;
  services: Record<string, { state: string; label?: string; best?: string | null; gate?: Gate;
    summary?: Record<string, CandidateScores>; seasons?: SeasonScores[]; error?: string }>;
}

export interface Service {
  key: string;
  label: string;
  unit: string | null;
  position: number;
  target: { feed: string; column: string } | null;
  predictors: Array<{ feed: string; column: string }>;
  capacity: number | null;
  strained: number | null;
  critical: number | null;
  note: string | null;
}

export interface FeedSpec {
  key: string;
  connector: string;
  params: Record<string, unknown>;
  columns?: string[] | null;
  label: string;
  lag_days?: number | null;
}

export interface Forecast {
  id: string;
  name: string;
  place: string;
  status: ForecastStatus;
  horizon_days: number;
  template: string | null;
  model: string;
  data_agreement_signed: boolean;
  services_confirmed: boolean;
  created_at: string | null;
  updated_at: string | null;
  last_run?: RunSummary | null;
  /** This key's role in the forecast (api/forecast_sharing.py): its owner, or a member. */
  my_role?: ForecastRole;
}

/** Who may do what with a forecast: its owner everything, a decider reads and logs decisions,
 *  a viewer reads. */
export type ForecastRole = "owner" | "decider" | "viewer";
export type ForecastMemberRole = Exclude<ForecastRole, "owner">;
export const FORECAST_MEMBER_ROLES: readonly ForecastMemberRole[] = ["viewer", "decider"];

export interface ForecastDetail extends Forecast {
  feeds: Array<FeedSpec & { last_fetch: FetchView | null; version: FetchView | null }>;
  services: Service[];
  last_backtest: BacktestSummary | null;
  busy: { kind: string; started_at: string } | null;
  schedule: { job: string; at: string | null; timezone: string; enabled: boolean };
  recent_work: Array<{ id: number; run_day: string; triggered_by: string; state: string; started_at: string | null;
    finished_at: string | null; error: string | null; kind: string | null }>;
}

export interface FeedStatus extends FeedSpec {
  versions: number;
  fetches: FetchView[];
  current: FetchView | null;
  delay_days?: number;
  late?: boolean;
  gaps_last_year?: { missing: number | null; step_days: number | null };
}

export interface SeasonView {
  forecast_id: string;
  service: string;
  label: string | null;
  unit: string | null;
  season: string;
  start: string;
  end: string;
  step_days: number | null;
  thresholds: Thresholds | null;
  observed: Array<{ date: string; value: number | null }>;
  previous_season: Array<{ date: string; value: number | null }>;
  runs: Array<{ run_day: string; dates: string[]; q10: number[] | null; q50: number[] | null; q90: number[] | null;
    level_now: Level | null; level_high_end: Level | null; phase: Phase | null; model: string | null }>;
}

export type DecisionAction = "acknowledged" | "staff" | "beds" | "escalated" | "no_action" | "other";
export const DECISION_ACTIONS: readonly DecisionAction[] = ["acknowledged", "staff", "beds", "escalated", "no_action", "other"];

export interface Decision {
  id: number;
  run_id: number;
  run_day: string;
  service: string;
  level_now: Level | null;
  level_high_end: Level | null;
  action: DecisionAction;
  note: string | null;
  by: string | null;
  created_at: string | null;
}

async function getJson<T>(path: string): Promise<T> {
  const r = await safeFetch(`${API_BASE_URL}${path}`);
  if (!r.ok) throw await fail(r);
  return r.json() as Promise<T>;
}

async function sendJson<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await safeFetch(`${API_BASE_URL}${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json() as Promise<T>;
}

const f = (id: string) => `/forecasts/${encodeURIComponent(id)}`;

export const fetchForecasts = () => getJson<{ forecasts: Forecast[] }>("/forecasts");
export const createForecast = (template = "geneva-respiratory") =>
  sendJson<ForecastDetail>("POST", "/forecasts", { template });
export const fetchForecast = (id: string) => getJson<ForecastDetail>(f(id));
export const updateForecast = (id: string, body: Partial<{ name: string; place: string; horizon_days: number;
  status: ForecastStatus; model: string; data_agreement_signed: boolean; services_confirmed: boolean }>) =>
  sendJson<ForecastDetail>("PATCH", f(id), body);
export const putForecastService = (id: string, key: string, body: Partial<Service> & { label: string }) =>
  sendJson<{ services: Service[] }>("PUT", `${f(id)}/services/${encodeURIComponent(key)}`, body);
export const fetchForecastFeeds = (id: string) => getJson<{ day: string; feeds: FeedStatus[] }>(`${f(id)}/feeds`);
export const refreshForecastFeeds = (id: string) => sendJson<{ started: unknown }>("POST", `${f(id)}/feeds/refresh`);
export const fetchForecastRuns = (id: string, limit = 60) =>
  getJson<{ runs: RunSummary[] }>(`${f(id)}/runs?limit=${limit}`);
export const fetchForecastRun = (id: string, day: string) => getJson<Run>(`${f(id)}/runs/${encodeURIComponent(day)}`);
export const startForecastRun = (id: string) => sendJson<{ run_day: string }>("POST", `${f(id)}/runs`);
export const fetchForecastBacktest = (id: string, bid: number) => getJson<Backtest>(`${f(id)}/backtests/${bid}`);
export const startForecastBacktest = (id: string) => sendJson<{ started: unknown }>("POST", `${f(id)}/backtests`);
export const fetchForecastSeason = (id: string, service: string) =>
  getJson<SeasonView>(`${f(id)}/season?service=${encodeURIComponent(service)}`);
export const fetchForecastDecisions = (id: string) =>
  getJson<{ actions: DecisionAction[]; decisions: Decision[] }>(`${f(id)}/decisions`);
export const addForecastDecision = (id: string, body: { service: string; action: DecisionAction; note?: string;
  run_day?: string }) => sendJson<{ decision_id: number }>("POST", `${f(id)}/decisions`, body);

/** The value of quantile `q` ("0.5", "0.9"...) of a service's forecast at step `k`, or null. Pure. */
export function quantileAt(s: Pick<ServiceForecast, "quantiles">, q: string, k: number): number | null {
  const v = s.quantiles?.[q]?.[k];
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

/** A number as a person on duty reads it: no false precision. Pure. */
export function formatCount(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return "-";
  if (Math.abs(v) >= 100) return Math.round(v).toLocaleString();
  if (Math.abs(v) >= 10) return v.toFixed(0);
  return v.toFixed(1);
}

/** The worst of several levels; null when none is known. Pure. */
export function worstLevel(levels: Array<Level | null | undefined>): Level | null {
  let worst: Level | null = null;
  for (const l of levels) if (l && (worst === null || LEVELS.indexOf(l) > LEVELS.indexOf(worst))) worst = l;
  return worst;
}


// ── The six questions of the evidence (forecast phase F3) ─────────────────────

export type QuestionId = "L1" | "L2" | "L3" | "L4" | "L5" | "L6";

export interface QuestionAnswer {
  question: QuestionId;
  scenario_id: string;
  scenario_name: string | null;
  part: "predictors" | "parameters" | "algorithm" | "outcome" | "alert_thresholds" | "papers";
  body: unknown;
  cited_papers: number[];
  relevant_papers: number;
  last_paper_at: string | null;
  design_generated_at: string | null;
  design_validated: boolean;
  empty: boolean;
}

export interface QuestionVersion {
  version: number;
  state: "in_use" | "proposed" | "superseded" | "rejected";
  scenario_id: string | null;
  answer: QuestionAnswer;
  made_at: string | null;
  made_by: string | null;
  decided_at: string | null;
  decided_by: string | null;
}

export interface Question {
  question: QuestionId;
  title: string;
  part: QuestionAnswer["part"];
  scenario: { id: string; name: string | null } | null;
  in_use: QuestionVersion | null;
  proposal: QuestionVersion | null;
  versions: number;
}

export const fetchForecastQuestions = (id: string) => getJson<{ questions: Question[] }>(`${f(id)}/questions`);
export const linkForecastQuestion = (id: string, q: QuestionId, scenarioId: string | null) =>
  sendJson<{ questions: Question[] }>("PUT", `${f(id)}/questions/${q}`, { scenario_id: scenarioId });
export const decideForecastProposal = (id: string, q: QuestionId, accept: boolean) =>
  sendJson<{ questions: Question[] }>("POST", `${f(id)}/questions/${q}/proposal`, { accept });
export const refreshForecastQuestions = (id: string) =>
  sendJson<{ questions: Question[]; proposed: Record<string, number | null> }>("POST", `${f(id)}/questions/refresh`);

/** The few words that say what an answer holds, for its line on the Evidence screen. Pure. */
export function answerSummary(a: QuestionAnswer): string[] {
  const b = a.body as Record<string, unknown> | Array<Record<string, unknown>> | null;
  switch (a.part) {
    case "predictors":
      return (Array.isArray(b) ? b : []).map((f) => String(f.name ?? f.label ?? f.machine_name ?? "?"));
    case "parameters": {
      const params = ((b as Record<string, unknown>)?.params ?? {}) as Record<string, { value?: unknown; unit?: unknown }>;
      return Object.entries(params).map(([k, v]) => `${k} = ${v?.value ?? "?"}${v?.unit ? ` ${v.unit}` : ""}`);
    }
    case "algorithm":
    case "outcome": {
      const o = (b ?? {}) as Record<string, unknown>;
      return [o.family, o.machine_name, o.task_type, o.name, o.metric].filter((x) => typeof x === "string") as string[];
    }
    case "alert_thresholds":
      return Object.entries((b ?? {}) as Record<string, { value?: unknown; label?: unknown }>)
        .map(([k, v]) => `${k}: ${v?.label ?? v?.value ?? "?"}`);
    default:
      return [];
  }
}


// ── The services' own counts (forecast phase F4) ─────────────────────────────

export interface AccessEntry {
  id: number;
  by: string | null;
  action: "read" | "write" | "upload" | "run" | "delete";
  service: string | null;
  route: string | null;
  at: string | null;
  detail: Record<string, unknown>;
}

/** Uploads a service's aggregated counts (date, value), once the data agreement is signed. */
export async function uploadServiceCounts(id: string, key: string, file: File): Promise<{ rows: number;
  first_date: string; last_date: string }> {
  const form = new FormData();
  form.append("file", file);
  const r = await safeFetch(`${API_BASE_URL}${f(id)}/services/${encodeURIComponent(key)}/data`, { method: "POST", body: form });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export const deleteServiceCounts = (id: string, key: string) =>
  sendJson<{ versions_deleted: number; runs_scrubbed: number }>("DELETE", `${f(id)}/services/${encodeURIComponent(key)}/data`);
export const downloadServiceTemplate = (id: string, key: string) =>
  downloadUrl(`${API_BASE_URL}${f(id)}/services/${encodeURIComponent(key)}/template`, `${key}_counts.csv`);
export const fetchAccessLog = (id: string) => getJson<{ entries: AccessEntry[] }>(`${f(id)}/access-log`);

// ─── Sharing and the emails of a level that changed (api/forecast_sharing.py) ────────────

export interface ForecastMember {
  user_id: string;
  name: string | null;
  role: ForecastMemberRole;
  guest: boolean;
  revoked: boolean;
  added_at: string | null;
  added_by_name: string | null;
}

export interface ForecastInvitation {
  id: number;
  role: ForecastMemberRole;
  label: string | null;
  created_at: string | null;
  expires_at: string | null;
  created_by_name: string | null;
  state: "open" | "accepted" | "revoked" | "expired";
}

export interface ForecastMembers {
  forecast_id: string;
  my_role: ForecastRole;
  owner: { id: string | null; name: string | null; master: boolean };
  members: ForecastMember[];
  invitations: ForecastInvitation[];
  roles: ForecastMemberRole[];
}

export interface ForecastSubscription {
  id: number;
  email: string;
  lang: "fr" | "en";
  mine: boolean;
  by: string | null;
  created_at: string | null;
  last_sent_at: string | null;
}

export interface ForecastSubscriptions {
  forecast_id: string;
  mine: ForecastSubscription[];
  others: ForecastSubscription[];
  others_count: number;
  delivery: { smtp_configured: boolean; unsubscribe_link: boolean };
}

export const fetchForecastMembers = (id: string) => getJson<ForecastMembers>(`${f(id)}/members`);
export const setForecastMemberRole = (id: string, userId: string, role: ForecastMemberRole) =>
  sendJson<ForecastMembers>("PUT", `${f(id)}/members/${encodeURIComponent(userId)}`, { role });
export const removeForecastMember = (id: string, userId: string) =>
  sendJson<ForecastMembers>("DELETE", `${f(id)}/members/${encodeURIComponent(userId)}`);
export const leaveForecast = (id: string) => sendJson<{ left: boolean }>("DELETE", `${f(id)}/members/me`);
export const createForecastInvitation = (id: string, body: { role: ForecastMemberRole; label?: string; days?: number }) =>
  sendJson<{ invitation: ForecastInvitation; token: string }>("POST", `${f(id)}/invitations`, body);
export const revokeForecastInvitation = (id: string, invitationId: number) =>
  sendJson<{ invitation: ForecastInvitation }>("DELETE", `${f(id)}/invitations/${invitationId}`);
export const fetchForecastSubscriptions = (id: string) => getJson<ForecastSubscriptions>(`${f(id)}/subscriptions`);
export const subscribeForecast = (id: string, email: string, lang: "fr" | "en") =>
  sendJson<ForecastSubscriptions>("POST", `${f(id)}/subscriptions`, { email, lang });
export const unsubscribeForecast = (id: string, subscriptionId: number) =>
  sendJson<ForecastSubscriptions>("DELETE", `${f(id)}/subscriptions/${subscriptionId}`);
