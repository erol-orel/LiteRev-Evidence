/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
import type { SearchResult } from "../types/search";
import type { Eligibility } from "./eligibility";
import { currentLang, tStandalone } from "../i18n/LanguageProvider";
import { pollJob } from "./poll";
import { scenarioQueryText } from "./searchText";
import { noteApiWrite } from "./scenarioResource";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api";

// Clé d'écriture (X-API-Key) jointe aux mutations (endpoints protégés côté serveur
// par require_api_key). Source UNIQUEMENT depuis le stockage navigateur de l'admin :
// sessionStorage -> localStorage. On NE lit PLUS import.meta.env.VITE_API_KEY : Vite
// « inline » les variables VITE_* dans le bundle JS *public*, ce qui exposerait le
// secret à tout visiteur du site. L'admin saisit la clé une seule fois (setApiKey) ;
// elle reste sur son appareil. Sans clé, l'accès est en lecture seule (mutations 401).
const API_KEY_STORAGE = "api_key";

export function getApiKey(): string {
  try {
    return (
      sessionStorage.getItem(API_KEY_STORAGE) ||
      localStorage.getItem(API_KEY_STORAGE) ||
      ""
    );
  } catch {
    return "";
  }
}

export function hasApiKey(): boolean {
  return getApiKey().length > 0;
}

export function clearApiKey(): void {
  try {
    sessionStorage.removeItem(API_KEY_STORAGE);
    localStorage.removeItem(API_KEY_STORAGE);
  } catch {
    /* stockage indisponible : rien à faire */
  }
}

export function setApiKey(key: string, persist = true): void {
  const trimmed = (key ?? "").trim();
  if (!trimmed) {
    clearApiKey();
    return;
  }
  // The new key replaces the stored one wherever it was kept: `getApiKey` reads the tab's
  // store first, so an older key left there would still be sent.
  clearApiKey();
  try {
    (persist ? localStorage : sessionStorage).setItem(API_KEY_STORAGE, trimmed);
  } catch {
    /* stockage indisponible (navigation privée) : on ignore silencieusement */
  }
}

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = getApiKey();
  return token ? { "X-API-Key": token, ...extra } : { ...extra };
}

// ─── Résilience réseau : retries + messages d'erreur lisibles ────────────────
// Le frontend affiche le message d'erreur tel quel (cf. ErrorBox). Avant, chaque
// hoquet transitoire (429 sous charge, 502/503 pendant un déploiement) remontait
// un « HTTP 429 » brut. On (1) réessaie automatiquement les statuts transitoires
// avec back-off, et (2) traduit les statuts en messages compréhensibles.

const _RETRYABLE_5XX = new Set([502, 503, 504]);

function _isGet(init?: RequestInit): boolean {
  const m = (init?.method ?? "GET").toUpperCase();
  return m === "GET" || m === "HEAD";
}

function _sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function _backoffMs(resp: Response, attempt: number): number {
  // Respecte Retry-After mais le plafonne : inutile de figer l'UI 60 s - mieux
  // vaut quelques tentatives courtes puis un message clair.
  const ra = Number(resp.headers.get("Retry-After"));
  if (Number.isFinite(ra) && ra > 0) return Math.min(ra * 1000, 4000);
  return Math.min(500 * 2 ** attempt, 4000) + Math.floor(Math.random() * 250);
}

/**
 * fetch() avec retries sur statuts transitoires. Un 429 est toujours réessayé
 * (la requête a été rejetée AVANT traitement) ; les 502/503/504 ne sont réessayés
 * que pour les requêtes idempotentes (GET/HEAD) afin de ne pas rejouer un POST.
 * Les erreurs réseau / abort se propagent à l'identique (pas de changement de
 * comportement par rapport à fetch()).
 */
export async function safeFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
  opts: { retries?: number; retryOn5xx?: boolean; timeoutMs?: number; withKey?: boolean } = {},
): Promise<Response> {
  const retries = opts.retries ?? 2;
  const allow5xx = opts.retryOn5xx ?? _isGet(init);
  const keyed = _withAccessKey(input, init, opts.withKey ?? true);
  const keySent = _sendsKey(keyed);
  // A read that hangs (an API that never answers, a connection the network dropped without
  // saying) left its spinner turning for ever. It now gives up after READ_TIMEOUT_MS and says
  // so. A caller with its own signal (the assistant's stream, a cancellable read) keeps it;
  // a write never times out here: cut on the client, it would still run on the server, and
  // the screen would only lose its outcome. A file download passes `timeoutMs: 0`.
  const timeoutMs = opts.timeoutMs ?? (_isGet(init) && !init?.signal ? READ_TIMEOUT_MS : 0);
  for (let attempt = 0; ; attempt++) {
    let resp: Response;
    try {
      resp = await globalThis.fetch(input, _withTimeout(keyed, timeoutMs));
    } catch (e) {
      if (_isTimeout(e)) throw new ApiError(tStandalone("errors.timeout"), 0);
      throw e;
    }
    const retryable =
      resp.status === 429 || (allow5xx && _RETRYABLE_5XX.has(resp.status));
    if (!retryable || attempt >= retries) {
      if (resp.status === 401 && keySent && _isOwnApi(input) && !_urlOf(input).includes("/admin/")) {
        // Every API route needs a key since 31 October 2026 (api/core.py, `access_refusal`):
        // a 401 on a call that sent one means the key is wrong or revoked, and the app asks
        // for another. A call sent without a key says nothing of a key: the access screen
        // already stands in front when none is stored.
        globalThis.dispatchEvent?.(new CustomEvent(ACCESS_KEY_REFUSED_EVENT));
      }
      // A write the API accepted: the scenario page forgets what it kept for the scenario
      // it names, so that no copy from before the write is shown again (WP-26).
      if (resp.ok && !_isGet(init) && _isOwnApi(input)) noteApiWrite(_urlOf(input));
      return resp;
    }
    await _sleep(_backoffMs(resp, attempt));
  }
}

/** Raised on a 401 from the API: `App` shows the access key screen. */
export const ACCESS_KEY_REFUSED_EVENT = "literev:access-key-refused";

/** How long a read waits for the API before the screen says it did not answer. Two minutes:
 * the heavy reads of a 41,000-article scenario (the corpus overview, PRISMA, the clustering)
 * have taken tens of seconds and still answered, and the point is to tell a hung read from a
 * slow one, not to cut the slow ones. A timed-out read is not retried. */
export const READ_TIMEOUT_MS = 120_000;

/** The request with a timeout of its own, one per attempt: a retry gets its full time. */
function _withTimeout(init: RequestInit | undefined, ms: number): RequestInit | undefined {
  if (ms <= 0 || init?.signal || typeof AbortSignal?.timeout !== "function") return init;
  return { ...(init ?? {}), signal: AbortSignal.timeout(ms) };
}

function _isTimeout(e: unknown): boolean {
  return (e as { name?: string } | null)?.name === "TimeoutError";
}

function _urlOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  if (input instanceof URL) return input.href;
  return (input as Request).url ?? "";
}

/** A call to this application's API (never a third-party URL, which must not see the key). */
function _isOwnApi(input: RequestInfo | URL): boolean {
  const url = _urlOf(input);
  if (url.startsWith(API_BASE_URL)) return true;
  try {
    const parsed = new URL(url, globalThis.location?.href);
    return parsed.origin === globalThis.location?.origin && parsed.pathname.startsWith(API_BASE_URL);
  } catch {
    return false;
  }
}

/** The header that tells the API the interface's language (api/messages.py): its refusals
 *  and status messages come back in it. */
const LANG_HEADER = "X-LiteRev-Lang";

/** Two headers on every call to the API. The stored key: reads need it too since 31 October
 *  2026, and each user has its own (one key per user, scenarios not shared). The interface's
 *  language: the API wrote its refusals in French whatever the toggle said. A call that
 *  already sets a header keeps its own. */
function _withAccessKey(input: RequestInfo | URL, init?: RequestInit, withKey = true): RequestInit | undefined {
  if (!_isOwnApi(input)) return init;
  const added: Record<string, string> = { [LANG_HEADER]: currentLang() };
  const key = withKey ? getApiKey() : "";
  if (key) added["X-API-Key"] = key;
  const given = init?.headers ?? (input instanceof Request ? input.headers : undefined);
  // The headers keep the shape the caller gave them (a plain object stays one).
  if (given instanceof Headers) {
    const headers = new Headers(given);
    for (const [name, value] of Object.entries(added)) if (!headers.has(name)) headers.set(name, value);
    return { ...(init ?? {}), headers };
  }
  const entries: Record<string, string> = Array.isArray(given) ? Object.fromEntries(given) : { ...(given ?? {}) };
  const present = new Set(Object.keys(entries).map((k) => k.toLowerCase()));
  const missing = Object.fromEntries(Object.entries(added).filter(([name]) => !present.has(name.toLowerCase())));
  return { ...(init ?? {}), headers: { ...entries, ...missing } };
}

/** Does this request carry an access key (`X-API-Key`, not empty)? */
function _sendsKey(init: RequestInit | undefined): boolean {
  const h = init?.headers;
  if (!h) return false;
  if (h instanceof Headers) return !!h.get("X-API-Key");
  const entries: [string, string][] = Array.isArray(h) ? (h as [string, string][]) : Object.entries(h);
  return entries.some(([name, value]) => name.toLowerCase() === "x-api-key" && !!value);
}

/** A GET export, downloaded with the key: a plain link cannot send it, and the export routes
 *  need it like every other. The file keeps the name the server gives it. */
export async function downloadUrl(url: string, fallback = "export"): Promise<void> {
  const r = await safeFetch(url, undefined, { timeoutMs: 0 });   // a file takes the time it takes
  if (!r.ok) throw await fail(r);
  await downloadResponse(r, fallback);
}

/** Traduit un statut HTTP en message utilisateur (langue courante). */
export function httpMessage(status: number): string {
  if (status === 429) return tStandalone("errors.tooManyRequests");
  // 413 comes from the proxy in front of the API, as an HTML page the API never sees and
  // cannot explain: say what happened in one sentence of our own.
  if (status === 413) return tStandalone("errors.fileTooLarge");
  if (status === 401 || status === 403) return tStandalone("errors.unauthorized");
  if (status === 404) return tStandalone("errors.notFound");
  if (status === 502 || status === 503 || status === 504)
    return tStandalone("errors.serviceUnavailable");
  if (status >= 500) return tStandalone("errors.serverError");
  return `${tStandalone("errors.genericPrefix")} ${status}.`;
}

/** A failed model call reaches the assistant's stream as a fixed code, never as the
 *  provider's text (it carried request ids and the budget line): the sentence is ours. */
function assistantErrorMessage(code: string): string {
  switch (code) {
    case "embedding_unavailable": return tStandalone("errors.assistantEmbedding");
    case "budget_exhausted": return tStandalone("errors.assistantBudget");
    case "llm_disabled": return tStandalone("errors.assistantOff");
    case "model_unavailable": return tStandalone("errors.assistantModel");
    case "declined": return tStandalone("errors.assistantDeclined");
    default: return code;
  }
}

/** A call the API refused, with its status: the message is the API's own reason, or our
 *  sentence for the status. */
export class ApiError extends Error {
  readonly status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** A refusal the API names by a code (`api/core.py`, `coded`): our sentence for it from
 *  `errors.api.<code>`, its `{placeholders}` filled from `params`, or "" for a code this
 *  interface does not know yet (the API's own `message` then speaks). The predictive routes
 *  answered French sentences to the English interface (audit A6-26). */
export function codedReason(detail: unknown): string {
  const d = detail as { code?: unknown; params?: unknown } | null;
  if (!d || typeof d !== "object" || typeof d.code !== "string") return "";
  const key = `errors.api.${d.code}`;
  let text = tStandalone(key);
  if (text === key) return "";
  const params = (d.params && typeof d.params === "object" ? d.params : {}) as Record<string, unknown>;
  for (const [name, value] of Object.entries(params)) {
    text = text.split(`{${name}}`).join(String(value));
  }
  return text;
}

/** The API's own reason, or "" when it gave none worth showing. FastAPI answers JSON with a
 *  `detail`: a sentence, a validation list (its first message says enough), or an object
 *  with a `code` (translated here) or a `message`. A proxy that refuses the request answers
 *  its own HTML page, and a body that is not JSON carries nothing worth showing: the status
 *  speaks instead. */
async function _apiReason(response: Response): Promise<string> {
  let body: unknown;
  try {
    // The body stays readable for a caller that wants it after the reason.
    const source = typeof response.clone === "function" ? response.clone() : response;
    body = await source.json();
  } catch {
    return "";
  }
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string") return detail.trim();
  if (Array.isArray(detail)) {
    const first = detail[0] as { msg?: unknown } | undefined;
    return typeof first?.msg === "string" ? first.msg : "";
  }
  const ours = codedReason(detail);
  if (ours) return ours;
  const message = (detail as { message?: unknown } | null)?.message;
  return typeof message === "string" ? message : "";
}

/** Why a call failed, in one readable sentence: the API's own reason, or the status in
 *  words. Never a raw body. */
async function apiError(response: Response): Promise<string> {
  return (await _apiReason(response)) || httpMessage(response.status);
}

/** The error every failed call of this file throws, as `throw await fail(r)`: the screen
 *  reads the API's own reason or a sentence for the status, never a raw body (a proxy's
 *  HTML page, a stack trace, a status in English). One helper, so no call can forget it. */
export async function fail(response: Response): Promise<ApiError> {
  return new ApiError(await apiError(response), response.status);
}

/** What an error caught on the screen says: its message, or a sentence of ours when it has
 *  none worth showing (`fallback`, the screen's own, else "unknown error"). The one way a
 *  screen reads a caught error: `catch (e)` keeps `e` as `unknown`, never `any`. */
export function errorText(e: unknown, fallback?: string): string {
  if (e instanceof Error && e.message) return e.message;
  if (typeof e === "string" && e) return e;
  return fallback || tStandalone("common.unknownError");
}

export interface FilterOption {
  value: string | number;
  label: string;
}

/** What the search page reads to frame its year slider: the years of the library, as
 *  the oldest and the newest one (`/corpus/year-bounds`). The six other lists of the old
 *  `/filters-options` (sources, types, diseases, scenarios, places, categories) were
 *  computed by seven scans of the library on every page open, and no screen read them. */
export interface FilterOptions {
  year?: FilterOption[];
}

/** `GET /corpus/year-bounds`: null on an empty library. */
export interface ApiYearBounds {
  year_min: number | null;
  year_max: number | null;
}

export interface DocumentChunk {
  id?: number;
  chunkIndex: number;
  content: string;
  chunkType?: string | null;
  sectionLabel?: string | null;
  charStart?: number | null;
  charEnd?: number | null;
  tokenCount?: number | null;
  chunkWeight?: number | null;
  metadataJson?: Record<string, unknown> | null;
}

export interface ApiDocumentChunk {
  id?: number;
  chunk_index: number;
  content: string;
  chunk_type?: string | null;
  section_label?: string | null;
  char_start?: number | null;
  char_end?: number | null;
  token_count?: number | null;
  chunk_weight?: number | null;
  metadata_json?: Record<string, unknown> | null;
}

export interface DocumentDetail {
  id: number;
  source?: string | null;
  title?: string | null;
  abstract?: string | null;
  year?: number | null;
  url?: string | null;
  externalId?: string | null;
  projectContext?: string | null;
  sourceType?: string | null;
  diseaseOrCondition?: string | null;
  scenarioType?: string | null;
  geographicScope?: string | null;
  evidenceCategory?: string | null;
  // Métadonnées « santé publique » + types normalisés (vocabulaire contrôlé côté backend).
  authors?: string | null;
  journal?: string | null;
  doi?: string | null;
  country?: string | null;
  studyDesign?: string | null;   // devis normalisé (_STUDY_DESIGN_CASE)
  articleType?: string | null;   // type d'article normalisé (_PUB_TYPE_CASE)
}

export interface ApiDocumentDetail {
  id: number;
  source?: string | null;
  title?: string | null;
  abstract?: string | null;
  year?: number | null;
  url?: string | null;
  external_id?: string | null;
  project_context?: string | null;
  source_type?: string | null;
  disease_or_condition?: string | null;
  scenario_type?: string | null;
  geographic_scope?: string | null;
  evidence_category?: string | null;
  authors?: string | null;
  journal?: string | null;
  doi?: string | null;
  country?: string | null;
  study_design?: string | null;
  article_type?: string | null;
}

export interface DocumentDetailResponse {
  document: DocumentDetail;
  chunks: DocumentChunk[];
}

export interface ApiDocumentDetailResponse {
  document: ApiDocumentDetail;
  chunks: ApiDocumentChunk[];
}

// --- MAPPER FUNCTIONS ---

function mapYearBoundsFromApi(bounds: ApiYearBounds): FilterOptions {
  const years = [bounds.year_min, bounds.year_max]
    .filter((y): y is number => typeof y === "number" && Number.isFinite(y));
  return { year: Array.from(new Set(years)).map((y) => ({ value: y, label: String(y) })) };
}

function mapDocumentDetailFromApi(apiDoc: ApiDocumentDetail): DocumentDetail {
  return {
    id: apiDoc.id,
    source: apiDoc.source,
    title: apiDoc.title,
    abstract: apiDoc.abstract,
    year: apiDoc.year,
    url: apiDoc.url,
    externalId: apiDoc.external_id,
    projectContext: apiDoc.project_context,
    sourceType: apiDoc.source_type,
    diseaseOrCondition: apiDoc.disease_or_condition,
    scenarioType: apiDoc.scenario_type,
    geographicScope: apiDoc.geographic_scope,
    evidenceCategory: apiDoc.evidence_category,
    authors: apiDoc.authors,
    journal: apiDoc.journal,
    doi: apiDoc.doi,
    country: apiDoc.country,
    studyDesign: apiDoc.study_design,
    articleType: apiDoc.article_type,
  };
}

function mapDocumentChunkFromApi(apiChunk: ApiDocumentChunk): DocumentChunk {
  return {
    id: apiChunk.id,
    chunkIndex: apiChunk.chunk_index,
    content: apiChunk.content,
    chunkType: apiChunk.chunk_type,
    sectionLabel: apiChunk.section_label,
    charStart: apiChunk.char_start,
    charEnd: apiChunk.char_end,
    tokenCount: apiChunk.token_count,
    chunkWeight: apiChunk.chunk_weight,
    metadataJson: apiChunk.metadata_json,
  };
}

// --- API FUNCTIONS ---

export async function getYearBounds(): Promise<FilterOptions> {
  const response = await safeFetch(`${API_BASE_URL}/corpus/year-bounds`);
  if (!response.ok) throw await fail(response);
  const apiData: ApiYearBounds = await response.json();
  return mapYearBoundsFromApi(apiData);
}

export async function fetchDocumentDetail(
  documentId: number,
): Promise<DocumentDetailResponse> {
  const response = await safeFetch(`${API_BASE_URL}/documents/${documentId}`);

  if (!response.ok) {
    throw await fail(response);
  }

  const apiData: ApiDocumentDetailResponse = await response.json();
  return {
    document: mapDocumentDetailFromApi(apiData.document),
    chunks: (apiData.chunks || []).map(mapDocumentChunkFromApi),
  };
}

// --- STATS TYPES ---

export interface CorpusStats {
  totalDocuments: number;
  totalChunks: number;
  byProject: Record<string, number>;
  bySource: Record<string, number>;
  byYear: Record<string, number>;
}

/** The fields of a scenario's card on the dashboard that every card has (`UserScenario` adds
 *  the rest). It was `GesicaScenario`, the card of a built-in scenario of the GESICA
 *  catalogue, whose fields the user scenario's card copied; the built-in scenarios were
 *  removed on 7 November 2026, and with them the catalogue's own fields (the short label, the
 *  living-evidence note, the cached actions, the article list, the hidden flag, the kappa). */
export interface ScenarioCard {
  id: string;
  title: string;
  description: string;
  query?: string;   // requête d'origine - pour un libellé localisé
  cluster: string;
  articleCount: number;
  model?: { has_model: boolean; family?: string; metric?: string; metric_value?: number | null };
  included_count?: number;
  excluded_count?: number;
}

// ─── The owner's overview of the library (GET /library/overview, master key) ──
/** The relevant papers of the reviews, counted once however many reviews share them. */
export interface LibraryRelevantCounts {
  relevant: number;
  card_done: number;
  card_todo: number;
  ft_held: number;
  ft_none: number;
  ft_never: number;
  ft_retry: number;
}

export interface LibraryOverview {
  relevant: LibraryRelevantCounts & { card_unreadable: number };
  /** The reviews where something still waits, the most full texts never looked for first. */
  reviews: Array<LibraryRelevantCounts & { scenario_id: string; name: string; threshold_chosen: boolean }>;
  library: {
    documents: number;
    in_a_review: number;
    in_no_review: number;
    links_to_no_review: number;
    reviews: number;
    chunks_pending_embedding: number;
  };
  fulltext_worker: {
    last_pass: { at: string; asked: number; rechecked: number; fetched: number; reviews: number; left: number } | null;
    every_s: number;
    per_pass: number;
    recheck_after_days: number;
  };
  computed_at: string;
}

export async function fetchLibraryOverview(signal?: AbortSignal): Promise<LibraryOverview> {
  const response = await safeFetch(`${API_BASE_URL}/library/overview`, { signal });
  if (!response.ok) throw await fail(response);
  return response.json();
}

// ─── Fulltext Stats ───────────────────────────────────────────────────────────
export interface FulltextStats {
  corpus: {
    total_documents: number;
    docs_with_fulltext: number;
    docs_abstract_only: number;
    fulltext_coverage_pct: number;
    duplicates?: number;
    unique_documents?: number;
  };
  chunks?: {
    total: number;
    fulltext: number;
    abstract: number;
    other: number;
  };
  embeddings: {
    total_chunks: number;
    chunks_with_embedding: number;
    chunks_pending?: number;
    embedding_coverage_pct: number;
  };
  hybrid_search: {
    active: boolean;
    openai_key_present: boolean;
    embeddings_available: boolean;
    mode: string;
    note: string;
  };
  by_source: Array<{
    source: string;
    total: number;
    with_fulltext: number;
    abstract_only: number;
    fulltext_pct: number;
  }>;
  // No per-document list any more: the sample of up to 100,000 documents (29 MB, read by
  // no screen) left the payload (WP-16). When the server computed it: it keeps it ten
  // minutes.
  computed_at?: string;
}
export async function fetchFulltextStats(): Promise<FulltextStats> {
  const response = await safeFetch(`${API_BASE_URL}/corpus/fulltext-stats`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

// ─── Maintenance corpus (admin) : purge doublons + normalisation chunks ──────
export interface CorpusMaintenanceReport {
  dry_run: boolean;
  duplicates: {
    documents: number;
    chunks_cascade: number;
    article_scenarios: number;
    deleted_documents?: number;
  };
  legacy_chunks: {
    breakdown: Array<{ chunk_type: string; count: number; embedded: number }>;
    junk_to_delete: number;
    redundant_to_delete: number;
    unique_to_reclassify: number;
    deleted_junk?: number;
    deleted_redundant?: number;
    reclassified?: number;
  };
  backups: string[];
}
export async function corpusMaintenance(dryRun: boolean): Promise<CorpusMaintenanceReport> {
  const response = await safeFetch(`${API_BASE_URL}/admin/corpus-maintenance`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ dry_run: dryRun }),
  });
  if (!response.ok) throw await fail(response);
  return response.json();
}

// Force l'indexation (embedding) des chunks « en attente » à la demande (admin).
export interface EmbedPendingResult {
  embedded: number;
  remaining: number | null;
  cooldown?: boolean;
  // Quelle pause : un quota, une clé refusée, un modèle d'embedding refusé (404)...
  reason?: string;
  // La cause d'un arrêt en cours de route (rien n'est compté aux chunks).
  error?: string;
}
export async function embedPending(limit = 200): Promise<EmbedPendingResult> {
  const r = await safeFetch(`${API_BASE_URL}/admin/embed-pending?limit=${limit}`, {
    method: "POST",
    headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchCorpusStats(): Promise<CorpusStats> {
  const response = await safeFetch(`${API_BASE_URL}/corpus/stats`);
  if (!response.ok) throw await fail(response);
  const data = await response.json();
  return {
    totalDocuments: data.total_documents,
    totalChunks: data.total_chunks,
    byProject: data.by_project,
    bySource: data.by_source,
    byYear: data.by_year,
  };
}

// Actions recommandées (génération LLM paresseuse + cache côté serveur).
export async function getRecommendedActions(
  scenarioId: string,
): Promise<{ status: string; actions: string[]; generated_at?: string;
            stale?: boolean; corpus_moved_at?: string | null }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/recommended-actions?lang=${currentLang()}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export function getReadableExcerpt(
  result: SearchResult,
  detail: DocumentDetailResponse | null,
): string {
  if (result.highlight?.trim()) return result.highlight;
  if (result.content?.trim()) return result.content;
  if (detail?.document?.abstract?.trim()) return detail.document.abstract;
  if (detail?.chunks?.length) return detail.chunks[0]?.content ?? "";
  return "";
}

// ─── P5 TERRAIN DATA TYPES ───────────────────────────────────────────────────
// A demonstration connected to no operational feed (api/terrain.py): a source that did not
// answer gives null fields and `data_status: "unavailable"`, never example values, and the
// screen reads codes, not the API's French sentences (kept beside them for one release).

/** live, live_fr, live_partial, unavailable, not_connected, illustrative, static_reference */
export type TerrainDataStatus = string;

export interface TerrainMeteo {
  source: string;
  data_status?: TerrainDataStatus;
  coordinates: { latitude: number; longitude: number };
  station: string;
  temperature: number | null;
  apparent_temperature: number | null;
  humidity: number | null;
  wind_speed: number | null;
  precipitation: number | null;
  alert_level: "none" | "warning" | "danger" | "unknown";
  /** heat_extreme, heat, frost, wind: what the measure triggers. */
  alert_codes?: string[];
  alert_description: string;
  impact_on_ems: string;
  architecture_note: string;
}

export interface TerrainGeo {
  source: string;
  data_status?: TerrainDataStatus;
  origin: { latitude: number; longitude: number; label: string };
  destination: { latitude: number; longitude: number; label: string };
  distance_km: number | null;
  base_duration_min: number | null;
  /** Assumed constants, not measured (`assumed` names them). */
  traffic_congestion_factor: number | null;
  cross_border_delay_min: number | null;
  total_estimated_response_time_min: number | null;
  assumed?: string[];
  routing_status: string;
  /** estimate_only or unavailable: nothing is ever sent to anyone. */
  coordination_action_code?: string;
  coordination_action: string;
  architecture_note: string;
}

export interface TerrainEpidemicDisease {
  name: string;
  incidence_per_100k_france: number | null;
  incidence_per_100k_switzerland: number | null;
  epidemic_threshold: number;
  /** The demonstration's own threshold, not the Sentinelles network's. */
  threshold_status?: "illustrative";
  status: "under_threshold" | "warning" | "epidemic";
  /** From the last two published weeks; null without them. */
  trend: "increasing" | "stable" | "decreasing" | null;
  data_status?: TerrainDataStatus;
}

export interface TerrainEpidemic {
  source: string;
  data_status?: TerrainDataStatus;
  region: string;
  diseases: TerrainEpidemicDisease[];
  global_ems_impact_risk: "low" | "moderate" | "high" | "unknown";
  /** joint_watch, heightened_watch, routine, no_data */
  recommended_action_code?: string;
  recommended_action: string;
  architecture_note: string;
}

// ─── P5 TERRAIN API FUNCTIONS ────────────────────────────────────────────────

export async function fetchTerrainMeteo(lat = 46.2044, lon = 6.1432): Promise<TerrainMeteo> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/meteo?lat=${lat}&lon=${lon}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchTerrainGeo(
  origLat = 46.2044, origLon = 6.1432,
  destLat = 46.1925, destLon = 6.2388
): Promise<TerrainGeo> {
  const url = `${API_BASE_URL}/terrain/geo?orig_lat=${origLat}&orig_lon=${origLon}&dest_lat=${destLat}&dest_lon=${destLon}`;
  const response = await safeFetch(url);
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchTerrainEpidemic(region = "transborder"): Promise<TerrainEpidemic> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/epidemic?region=${region}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

// ─── P5 TERRAIN EXTENDED TYPES ────────────────────────────────────────────────

export interface TerrainDemographics {
  data_status?: TerrainDataStatus;
  postal_code: string;
  commune: string;
  country: string;
  population: number;
  density_per_km2: number;
  age_over_65_pct: number;
  ems_risk_multiplier: number;
  source: string;
  architecture_note: string;
}

export interface TerrainPharmacy {
  name: string;
  street: string;
  city: string;
  is_dispensary: boolean;
  opening_hours: string;
  coordinates: { latitude: number | null; longitude: number | null };
}

export interface TerrainMedicationAlert {
  medication: string;
  status: "normal" | "tension" | "rupture";
  country_affected: string;
  recommendation: string;
  source: string;
}

export interface TerrainPharmacies {
  source: string;
  data_status?: TerrainDataStatus;
  pharmacies_nearby: TerrainPharmacy[];
  /** Empty: no shortage feed is connected (`medication_alerts_status`). */
  critical_medication_alerts: TerrainMedicationAlert[];
  medication_alerts_status?: TerrainDataStatus;
  architecture_note: string;
}

export interface TerrainSignal {
  id: string;
  source: string;
  title: string;
  content: string;
  date: string;
  reliability_score: number;
  severity: "low" | "moderate" | "high";
  geo_scope: string;
  impact_on_ems?: string;
  impact_on_hospital?: string;
  impact_on_gesica?: string;  // legacy
  impact_on_geoai4ei?: string;  // legacy
}

export interface TerrainInformalSignals {
  source: string;
  /** not_connected: no ProMED or GDELT feed, so no signal. */
  data_status?: TerrainDataStatus;
  active_signals: TerrainSignal[];
  architecture_note: string;
}

// ─── P5 TERRAIN EXTENDED API FUNCTIONS ────────────────────────────────────────

export async function fetchTerrainDemographics(postalCode = "74100"): Promise<TerrainDemographics> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/demographics?postal_code=${postalCode}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchTerrainPharmacies(lat = 46.2044, lon = 6.1432): Promise<TerrainPharmacies> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/pharmacies?lat=${lat}&lon=${lon}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchTerrainInformalSignals(): Promise<TerrainInformalSignals> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/informal-signals`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

// ─── P5 TERRAIN CLIMATE (COPERNICUS CDS) ──────────────────────────────────────

export interface TerrainClimate {
  source: string;
  data_status?: TerrainDataStatus;
  region: string;
  coordinates: { latitude: number; longitude: number };
  climatology: {
    historical_mean_temp_may_c: number;
    current_anomaly_c: number;
    heatwave_hazard_index: "low" | "moderate" | "high" | "critical";
    soil_moisture_deficit_percent: number;
    extreme_precipitation_risk: "low" | "moderate" | "high";
  };
  projections_2030: {
    expected_heatwave_days_increase_per_year: number;
    expected_heavy_precipitation_increase_percent: number;
    ems_vulnerability_factor: string;
  };
  api_status: string;
  message?: string;
}

export async function fetchTerrainClimate(lat = 46.2044, lon = 6.1432): Promise<TerrainClimate> {
  const response = await safeFetch(`${API_BASE_URL}/terrain/climate?lat=${lat}&lon=${lon}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

// ─────────────────────────────────────────────────────────────────────────────
// LiteRev Scenario Detail : Phase 2 Enrichissement
// ─────────────────────────────────────────────────────────────────────────────

export interface AlertThreshold {
  label: string;
  condition: string;
}

export interface ModelInfo {
  algorithm: string;
  variables: string[];
  output: string;
  update_frequency: string;
}

export interface VariableDetail {
  definition: string;
  plugged: boolean;
  source: string;
}

/** La nature d'une question : une revue de littérature, ou un scénario qui se
 *  termine par un modèle. Absente d'une ancienne réponse, elle vaut "predictive",
 *  c'est-a-dire tout, comme avant. */
export type ScenarioKind = 'review' | 'predictive';

/** Ce qu'un scénario fait. `model_spec` : la moitié modèle, que seule la nature prédictive
 *  porte ; tout le reste, y compris la littérature grise des rapports de situation, est une
 *  source de littérature que les deux natures lisent. `one_health` : la revue extrait avec le
 *  gabarit One Health des revues T2.4 / T4.5 (api/scenario_store.py, PROFILES) ; sans elle,
 *  avec la fiche d'étude commune et sa propre grille. */
export type ScenarioCapability = 'model_spec' | 'one_health';

/** Whether a review extracts with the One Health template. A detail from a server older than
 *  the profiles carries no `extraction_profile`: its reviews are all One Health. */
export function hasOneHealth(detail: Pick<ScenarioDetail, 'extraction_profile'> | null | undefined): boolean {
  return (detail?.extraction_profile ?? 'one_health') === 'one_health';
}

export interface ScenarioDetail {
  id: string;
  title: string;
  kind?: ScenarioKind;
  capabilities?: ScenarioCapability[];
  /** How the review extracts (api/scenario_store.py, PROFILES); absent from an older server. */
  extraction_profile?: 'one_health' | 'generic';
  /** This key's role in the review (api/core.py, `scenario_role`); absent from an older
   *  server: the owner. */
  my_role?: ScenarioRole;
  description: string;
  cluster: string;
  query?: string;   // requête d'origine (user scenarios) - pour un libellé localisé
  /** The criteria the screening judges by, or null (api/eligibility.py). */
  eligibility?: Eligibility | null;
  filters?: Record<string, unknown>;
  // Multi-facet search (user scenarios): the WHOLE expression "(A) AND (B)" and the
  // ordered facets with the operator actually applied to each one (none on the main
  // query). `query` alone is only the main facet, which hid the AND/OR.
  combined_query?: string;
  facets?: ScenarioFacet[];
  combinator?: "union" | "intersection" | null;
  recommended_actions: string[];
  boolean_queries: string[];
  nl_queries: string[];
  evidence_extraction_prompt: string;
  model_info: ModelInfo;
  alert_thresholds: {
    green: AlertThreshold;
    orange: AlertThreshold;
    red: AlertThreshold;
  };
  databases?: string[];
  outcome_definition?: string;
  variables_detail?: Record<string, VariableDetail>;
  keywords?: string[];
  clinical_rationale?: string;
  corpus_stats: {
    total: number;
    with_fulltext: number;
    years_covered: number;
    journals_count: number;
    year_min: number | null;
    year_max: number | null;
  };
  /** Le jeu de compteurs commun, d'un seul instantané (cf. CorpusCounts). */
  counts?: CorpusCounts;
  /** The server's cross-encoder switch, read when the detail is served. The scenario page
   *  shows nothing of a rerank while it is off (lib/crossEncoder.ts). */
  cross_encoder_enabled?: boolean;
}

/** The most serious notice published against an article (api/notices.py). */
export interface ArticleNotice {
  kind: "retracted" | "concern" | "corrected";
  /** The DOI of the notice, and its day. */
  doi: string | null;
  date: string | null;
}

/** The articles a review keeps that carry a notice, the most serious first. */
export interface ScenarioNotices {
  /** When Crossref's list was last copied; null before the first copy. */
  checked_at: string | null;
  articles: Array<{ id: number; title: string; year: number | null; screening_status: string | null; notice: ArticleNotice }>;
  counts: Record<ArticleNotice["kind"], number>;
}

export async function fetchScenarioNotices(scenarioId: string): Promise<ScenarioNotices> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/notices`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface CorpusArticle {
  id: number;
  title: string;
  abstract: string | null;
  year: number | null;
  source: string;
  url: string | null;
  authors: string | null;
  doi: string | null;
  journal: string | null;
  keywords: string | null;
  language: string | null;
  /** The language as ISO 639-1 (api/languages.py), null when unknown. */
  language_iso?: string | null;
  /** How it is known: "source" (given by the source), "detected" (read in the title and
   *  abstract), "none" (neither says), null (not classified yet). */
  language_source?: "source" | "detected" | "none" | null;
  study_design: string | null;
  sample_size: number | null;
  country: string | null;
  citation_count: number | null;
  open_access: boolean | null;
  has_fulltext: boolean;
  is_new?: boolean | null;
  similarity_score?: number | null;
  rerank_score?: number | null;
  screening_status?: string | null;
  pmid?: string | null;
  publication_type?: string | null;
  quality_score?: number | null;
  /** False for a record kept without an abstract: screened on its title, by hand. */
  has_abstract?: boolean;
  notice?: ArticleNotice | null;
  /** True when `abstract` is an excerpt (the list asked for `abstract_chars`): the full
   *  text is read through /documents/{id} when the row is expanded. */
  abstract_cut?: boolean;
  /** The record against the review's criteria (the eligibility pre-screen, api/eligibility.py),
   *  null for a review created without criteria. */
  eligibility?: RecordEligibility | null;
}

/** A check of the eligibility pre-screen: the period, the language, the study design. */
export type EligibilityCheck = "period" | "language" | "design";
export const ELIGIBILITY_CHECKS: readonly EligibilityCheck[] = ["period", "language", "design"];

/** One record against the review's criteria: each criterion the review set passes, fails, or
 *  cannot be read ("unknown": a year, a language or a design nobody stated, never a failure). */
export interface RecordEligibility {
  verdict: "meets" | "fails" | "uncertain" | null;
  checks: Partial<Record<EligibilityCheck, "pass" | "fail" | "unknown" | null>>;
  /** The design's key in the vocabulary (api/study_design.py), when the review sets designs. */
  design: string | null;
}

/** The records still to decide (and those of the screening queue) counted by verdict and by
 *  check: `GET .../eligibility-prescreen`. */
export interface EligibilityTally {
  total: number;
  meets: number;
  fails: number;
  uncertain: number;
  by_check: Partial<Record<EligibilityCheck, { fail: number; unknown: number }>>;
}

export interface EligibilityPrescreen {
  scenario_id: string;
  criteria: Eligibility | null;
  checks: EligibilityCheck[];
  undecided?: EligibilityTally;
  queue?: EligibilityTally;
  /** Records whose language is still being classified: unknown until then. */
  languages_pending?: number;
  languages_classifying?: boolean;
}

export async function fetchEligibilityPrescreen(scenarioId: string, signal?: AbortSignal): Promise<EligibilityPrescreen> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/eligibility-prescreen`, { signal });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface ScenarioCorpus {
  scenario_id: string;
  total: number;
  above_threshold?: number;
  /** What the extractions actually read: the shared relevance gate, counted. Distinct
   *  from `above_threshold`, which is only a split by score: a narrowing can put
   *  above-threshold articles out of scope, and a reviewer can rescue articles below it.
   *  Never derive one from the other. */
  relevant?: number;
  below_threshold?: number;
  unscored?: number;
  /** Records kept without an abstract (listed by `noAbstract`): above + below + unscored
   *  + no_abstract = total. */
  no_abstract?: number;
  from_local?: number | null;
  newly_fetched?: number | null;
  docs_with_fulltext?: number;
  docs_abstract_only?: number;
  source_breakdown?: Record<string, number>;
  rerank_running?: boolean;
  threshold?: number;
  /** Taille de la VUE quand elle est filtrée (année, source, texte intégral) ; null
   *  sinon. `total` reste la taille du corpus : une vue filtrée ne le rétrécit pas. */
  filtered_total?: number | null;
  /** Le jeu de compteurs commun, d'un seul instantané (cf. CorpusCounts). */
  counts?: CorpusCounts;
  offset: number;
  limit: number;
  articles: CorpusArticle[];
  year_distribution: Array<{ year: number; count: number }>;
  source_distribution: Array<{ source: string; count: number }>;
  is_user_scenario?: boolean;
  scenario_title?: string;
  /** A later page asked with `pageOnly` (the pager, `offset > 0`): it carries its
   *  articles only. The counters, the filtered total and the distributions are the first
   *  page's, absent here, and kept by `replaceCorpusPage`. */
  page_only?: boolean;
  /** The screening queue's read (`toScreen`): its records and `filtered_total`, how many are
   *  left, without the counts or the distributions of the whole corpus. */
  queue_only?: boolean;
  /** With a concept filter: the corpus's records whose concepts the background worker has
   *  still to index (never a relevant one: those are indexed before the list is read). */
  concepts_pending?: number;
}

/** Another page of the list, in place of the one shown. A later page omits what it shares
 *  with the first (counters, filtered total, distributions: `page_only`), so the first
 *  page's values stay; what it does carry (its articles, the scoring flag, the page bounds)
 *  replaces the old. */
export function replaceCorpusPage(prev: ScenarioCorpus, next: ScenarioCorpus): ScenarioCorpus {
  return { ...prev, ...next, articles: next.articles };
}

export interface ClusterTopic {
  topic_id: number;
  top_words: string[];
  weight: number;
}

export interface ClusterPoint {
  id: number;
  title: string;
  year: number | null;
  x: number;
  y: number;
}

/** One facet of a saved multi-query search as returned by the detail endpoint. */
export interface ScenarioFacet {
  kind: "boolean" | "natural";
  text: string;
  op: "and" | "or" | null;   // operator applied vs the running result; null on the main facet
}

export interface ClusterResult {
  cluster_id: number;
  cluster_name: string;
  is_noise: boolean;
  n_docs: number;
  center_x: number;
  center_y: number;
  top_words: string[];
  summary: string;
  // LLM summaries per language ("fr"/"en"); `summary` is the one for the requested lang.
  summaries?: Record<string, string>;
  points_total?: number;   // all points of the cluster (points[] may be a sample)
  representative_doc: {
    id: number;
    title: string;
    year: number | null;
    journal: string | null;
  };
  points?: ClusterPoint[];
}

export interface ScenarioClustering {
  scenario_id: string;
  n_docs: number;
  // Eligible documents; > n_docs when the clustering was capped to the most
  // relevant CLUSTER_MAX_DOCS articles (the caption says so).
  n_docs_total?: number;
  n_clusters?: number;
  clusters: ClusterResult[];
  topics: ClusterTopic[];
  message?: string;
  message_code?: string;
  status?: "running" | "done" | "error" | "not_started" | string;
  lang?: string;          // language of the served summaries
  from_cache?: boolean;
  /** Quand ce résultat a été construit, et si le corpus a bougé depuis. Un résultat payé
   *  n'est plus effacé par un mouvement du corpus : il est servi, daté, et l'écran dit
   *  qu'il décrit l'ensemble d'avant. */
  built_at?: string | null;
  stale?: boolean;
  corpus_moved_at?: string | null;
  // UMAP points are capped per response (sampled evenly per cluster); the cache
  // keeps them all. points_shown < points_total ⇒ the plot is a sample.
  points_total?: number;
  points_shown?: number;
  /** Relevant articles without a stored vector, left out of a map drawn from the vectors. */
  n_docs_no_vector?: number;
  /** How the map was drawn: UMAP, or PCA when UMAP was stopped at its timeout, not started
   *  above `max_docs` articles, or unavailable. */
  projection?: ClusterProjection;
}

export interface ClusterProjection {
  method: "umap" | "pca";
  umap?: { status: "done" | "timeout" | "skipped" | "unavailable" | "error"; timeout_s?: number; max_docs?: number; seconds?: number };
}

/** What the map's caption says of how it was drawn, as a locale key and its values, or null for
 *  a UMAP map. Pure. */
export function projectionNote(p: ClusterProjection | undefined): { key: string; vars: Record<string, number> } | null {
  if (!p || p.method !== "pca") return null;
  const u = p.umap;
  if (u?.status === "timeout") return { key: "umapTimedOut", vars: { s: Math.round(u.timeout_s ?? 60) } };
  if (u?.status === "skipped") return { key: "umapSkipped", vars: { max: u.max_docs ?? 0 } };
  return { key: "umapUnavailable", vars: {} };
}

export interface ScenarioRagResponse {
  answer: string;
  sources: Array<{
    document_id: number;
    title: string;
    year: number | null;
    url: string | null;
    source: string;
    authors: string | null;
    journal: string | null;
    doi: string | null;
    score: number;
  }>;
  scenario_id: string;
  model?: string;
  /** The answer reached its length limit and was cut. */
  cut?: boolean;
}

export type ScenarioRagSource = ScenarioRagResponse['sources'][number];

export interface ScenarioPrisma {
  scenario_id: string;
  scenario_title: string;
  identification: {
    total_records: number;
    by_source: Record<string, number>;
    duplicates_removed: number;
    embedded: number;
    // Chiffres de la RECHERCHE (populate/rebuild) quand ils existent : enregistrements
    // ramenés par source (recoupements compris), doublons, uniques, retirés pour
    // d'autres raisons. figures_from="corpus" = scénario antérieur à cette
    // comptabilité : les nombres viennent du corpus déjà dédupliqué.
    unique_records?: number;
    // Retraits avant screening, ventilés : sans résumé (ancienne règle, 0 depuis qu'elles
    // sont gardées), hors requête (source par mots-clés ne correspondant pas au booléen
    // en local), résiduel.
    removed_no_abstract?: number;
    /** Records kept WITHOUT an abstract: they enter screening but no queue shows them, and
     *  they are never relevant on a score; only a reviewer who includes one by hand keeps it.
     *  Counted in records_screened. */
    kept_no_abstract?: number;
    /** Trial registers (ClinicalTrials.gov) apart from the databases, as PRISMA 2020 counts
     *  them: the records of each, and which registers answered. */
    records_from_databases?: number;
    records_from_registers?: number;
    register_sources?: string[];
    /** The publication period the search asked for, when it has one. */
    period?: { year_min: number | null; year_max: number | null } | null;
    /** OR facets of a multi-facet search too long to be federated: matched in the local
     *  library only, no database received them. */
    facets_skipped?: string[];
    /** The local library match reached its row limit: the corpus may miss matches. */
    local_match_capped?: boolean;
    /** Records of the corpus as it stood before the search, kept although the search did
     *  not match them, because its federation did not complete (a source failed or was cut
     *  off by the time budget): a re-search used to drop what only that source brings.
     *  Counted in records_screened. Absent on figures stored before it existed. */
    kept_previous_links?: number;
    /** The sources whose incomplete answer kept the previous records. */
    kept_previous_failed_sources?: string[];
    /** Records the search did not match, kept because a reviewer decided on them (included,
     *  excluded, a double-blind vote, an arbitration): a search never deletes that work.
     *  Counted in records_screened. */
    kept_reviewed_links?: number;
    /** Records the search did not match, kept because a reviewer added them by hand (an
     *  uploaded file, or the live search panel's add button). Counted in records_screened. */
    kept_added_links?: number;
    removed_not_matching?: number;
    /** Out of the publication period, apart; absent from a search that did not tell it from
     *  what does not match the strategy. */
    removed_out_of_period?: number;
    /** The files a reviewer imported and declared, counted in `total_records`. */
    imported_records?: number;
    imported_by_source?: Array<{ origin: "database" | "other"; name: string; records: number }>;
    /** Of `duplicates_removed`, those a reviewer named. */
    duplicates_confirmed_by_reviewer?: number;
    removed_other_reasons?: number;
    /** A search without preprints: the preprints other databases returned, removed before
     *  screening (an eligibility criterion applied by the tool). */
    removed_preprints?: number;
    preprints_excluded?: boolean;
    /** Databases that excluded preprints in the query itself (PubMed, Europe PMC). */
    preprints_excluded_at_source?: string[];
    /** Preprint servers not searched at all (Europe PMC preprints, arXiv). */
    preprint_sources_not_searched?: string[];
    // Corpus changes since the search that produced the figures (their own lines in the panel).
    added_after_search?: number;
    removed_after_search?: number;
    records_screened_at_search?: number;
    removed_before_screening?: number;
    records_screened?: number;
    duplicate_records_across_sources?: number;
    duplicate_rows_in_database?: number;
    figures_from?: "search_run" | "corpus";
    computed_at?: string | null;
    federation_incomplete?: boolean;
    /** What each launched source actually did: ok, empty, cached, skipped, error,
     *  cut_by_budget. A source that failed is not a source that was searched, and the
     *  table used to show neither its row nor its status while still counting it. */
    source_outcomes?: Record<string, string>;
    sources_launched?: number;
    sources_searched?: number;
    sources_failed?: string[];
    sources_skipped?: string[];
    sources_cut_off?: string[];
    /** PRISMA 2020 splits identification: databases searched, and other methods. The
     *  local library belongs to the second, and counting it in the first inflated both
     *  the identified total and the duplicates. */
    records_identified_databases?: number;
    records_identified_library?: number;
    /** The SEARCHES, oldest first, each with its date and what each database supplied.
     *  PRISMA asks for the records identified over the whole review, and a living review
     *  is searched more than once: `by_source` above is the LAST search only. */
    rounds?: Array<{
      computed_at?: string | null;
      records_identified_databases: number;
      records_identified_library: number;
      by_source: Record<string, number>;
      /** The sources this search replayed from the source cache (no call, the answer of
       *  an earlier search), and among them what the sum below did not count again,
       *  per source: an earlier search of the same query had counted it. */
      replayed_sources?: string[];
      replayed_not_counted?: Record<string, number>;
    }>;
    rounds_count?: number;
    /** The sums over every stored search. Served only past one known search: with a
     *  single one they would repeat the figures above and read as a total they are not.
     *  A source replayed from the cache counts once per query, so the searches can add up
     *  to more than the sum: `records_replayed_not_counted` is the difference. */
    by_source_all?: Record<string, number>;
    records_identified_databases_all?: number;
    records_identified_library_all?: number;
    records_replayed_not_counted?: number;
    /** A review searched before the searches were kept has no recoverable history. What
     *  remains of its earlier searches is the records kept from them, so this is a FLOOR
     *  for what the databases returned, never a total. */
    records_identified_floor?: number | null;
    per_source_cap?: number | null;
    /** The sources that received KEYWORDS instead of the boolean query, and the keywords
     *  they received. Past 1200 characters of portable boolean, five of the twelve fall
     *  back (OpenAlex's URL limit) and nothing said so, while PRISMA-S requires the
     *  strategy actually submitted to each database. */
    keyword_fallback_sources?: string[];
    keyword_fallback_query?: string | null;
    /** The query each reduced-strategy source ACTUALLY received: the sources at the URL
     *  limit share one reduction, arXiv has its own syntax, OpenAIRE its own four-operator
     *  form. Absent on figures stored before it existed (one query for all, above). */
    keyword_fallback_queries?: Record<string, string>;
    /** WHY a source failed, by source. The `error` outcome was served bare, so the card
     *  said "openalex: failed" and diagnosing it meant reading the server's logs. */
    source_error_reasons?: Record<string, string>;
    /** The TRUE total each API announced, and the sources that kept fewer than it. At the
     *  per-source cap, "pubmed 2000" read as a total; it is a floor. PubMed, OpenAlex and
     *  Europe PMC are now queried by relevance, so what is kept is each source's most
     *  relevant records (PubMed used to sort by date and keep the newest). Five sources
     *  were capped on a production run and nothing said so. */
    source_totals?: Record<string, number>;
    sources_capped?: string[];
    /** "exhaustive": every record each database applying the boolean returned, the only
     *  search since 13 October 2026. "standard": at most `per_source_cap` records per
     *  source, in each source's relevance order, on figures of earlier searches (absent on
     *  figures stored before the modes existed, which are standard too). */
    search_mode?: "standard" | "exhaustive";
    /** The cap actually applied to a source when it differs from `per_source_cap`: the
     *  relevance-ranked passes keep their own (RANKED_PASS_MAX, 2,000 by default): Crossref,
     *  and OpenAlex in an earlier standard search. PubMed has none of its own: past the
     *  10,000 records eutils returns per query, it is read in year slices (`year_slices`). */
    source_caps?: Record<string, number>;
    /** Sources searched in titles and abstracts only (OpenAlex in an exhaustive search). */
    title_abstract_sources?: string[];
    /** Sources whose order is not relevance (Semantic Scholar's bulk endpoint): when they
     *  are capped, what was kept is an arbitrary subset, not the most relevant. */
    unranked_sources?: string[];
    /** Sources that received the whole boolean split into several short queries. */
    split_queries?: Record<string, string[]>;
    /** Sources whose query announced more than the 10,000 records eutils returns per
     *  query (PubMed), read whole in publication-year slices ("≤1962", "1963-1994",
     *  "2021", "≥2023"). Each record counted once; the source's total stays the whole
     *  query's. */
    year_slices?: Record<string, string[]>;
    /** Among those slices, the single years still over 10,000, with what they announced:
     *  only their 10,000 most relevant could be read. */
    year_slices_capped?: Record<string, Record<string, number>>;
    /** The sources searched with the general strategy because the one the model wrote for
     *  them found fewer records (PubMed): what that one found (`first_found`), what PubMed
     *  said of it (`detail`), and what was sent instead (`sent`, `found`). */
    query_fallbacks?: Record<string, {
      why: string; detail?: string; first?: string; first_found?: number; sent: string; found: number;
    }>;
    /** "populate" = sources were searched; "rebuild" = the boolean query was replayed
     *  over the local library and nothing was searched. The panel called both a search. */
    method?: string;
    /** What the last real search had established, kept when a rebuild replaces the
     *  figures, so the record of what was searched is not lost. */
    last_search?: {
      computed_at?: string | null;
      records_identified?: number;
      records_identified_databases?: number;
      records_by_source?: Record<string, number>;
      source_outcomes?: Record<string, string>;
      sources_searched?: number;
      sources_launched?: number;
      sources_failed?: string[];
      federation_incomplete?: boolean;
      per_source_cap?: number | null;
    } | null;
    // legacy
    total_records_identified?: number;
  };
  semantic_screening: {
    threshold: number;
    above_threshold: number;
    below_threshold: number;
    method: string;
    /** The second threshold of the relevance gate (cross-encoder score), 0 when unset,
     *  and how many articles above the similarity threshold it removes. It shaped the
     *  evidence set without appearing anywhere on the card. */
    rerank_threshold?: number;
    below_rerank_threshold?: number;
    /** Records without an abstract: not scored against the threshold, screened by title. */
    no_abstract?: number;
  };
  full_text: {
    with_fulltext: number;
    without_fulltext: number;
    pct: number;
    note: string;
  };
  manual_curation: {
    included: number;
    excluded: number;
    pending: number;
    screening_complete: boolean;
    /** What "complete" means, in figures: a single decision used to flip
     *  screening_complete to true on a corpus of 6 564 articles. */
    screening_started?: boolean;
    screened?: number;
    to_screen?: number;
    /** The threshold declared the screening: complete, by the threshold, since that date. */
    screening_by_threshold?: boolean;
    screening_by_threshold_at?: string | null;
    manually_rescued: number;
    manually_vetoed: number;
    /** Of `excluded`, those a bulk rule excluded before screening (no abstract, a language:
     *  api/bulk_screening.py); PRISMA counts them as removed before screening, with their
     *  reasons in `title_abstract.removed_by_rule_reasons`. Absent from older answers. */
    excluded_by_rule?: number;
    /** Of `excluded`, those a reviewer excluded: `excluded_by_reason` sums to it. */
    excluded_by_reviewer?: number;
    /** Why the excluded were excluded. One scope narrowing can account for most of the
     *  total, and a total alone cannot be written into a methods section. The twelve most
     *  frequent reasons, then, when more exist, one `other` row grouping `reasons` reasons,
     *  so the rows add up to the exclusion total. */
    excluded_by_reason?: Array<{ reason: string; articles: number; other?: boolean; reasons?: number }>;
  };
  evidence: {
    /** The relevant subset through the shared gate, so equal to counts.relevant,
     *  rerank threshold included. It used to be arithmetic over a similarity-only
     *  counter, which diverged the moment a rerank threshold was set. */
    total: number;
    ai_auto_selected: number;
    manually_rescued: number;
    with_fulltext: number;
    screening_complete: boolean;
    screening_started?: boolean;
    screened?: number;
    to_screen?: number;
  };
  // legacy fields kept for backward compat
  screening?: {
    records_screened: number;
    records_excluded_title_abstract: number;
    records_included_screening: number;
    records_awaiting_screening: number;
  };
  /** The title and abstract stage as PRISMA 2020 reports it (api/review.py,
   *  `_title_abstract_flow`). It closes: records_screened = retained + excluded +
   *  not_yet_screened. Absent from older answers. */
  title_abstract?: PrismaTitleAbstract;
  /** The full-text stage. Before any full-text decision (`fulltext_stage` false) it carries no
   *  number: no eligibility stage happened. Once it has one, sought = not retrieved + assessed
   *  + awaiting, and assessed = excluded + included; "full text not available" is a report not
   *  retrieved, never an exclusion. */
  eligibility?: {
    fulltext_stage?: boolean;
    eligibility_assessed?: boolean;
    reports_sought?: number;
    reports_not_retrieved?: number;
    fulltext_assessed?: number;
    fulltext_excluded?: number;
    fulltext_included?: number;
    fulltext_awaiting?: number;
    /** The records the full-text stage holds (retained at title and abstract, or voted on). */
    fulltext_in_stage?: number;
    fulltext_conflicts_open?: number;
    fulltext_excluded_by_reason?: { reason: string; articles: number }[];
  };
  included?: {
    /** The studies included once the full-text stage has decisions; before, the records
     *  retained at title and abstract (`stage` "title_abstract"). The card and the exported
     *  diagram both read this number. */
    total_included: number;
    stage?: "title_abstract" | "full_text";
    retained_title_abstract?: number;
    awaiting_assessment: number;
    screening_complete: boolean;
    note: string;
  };
}

/** `title_abstract` of the PRISMA answer (api/review.py, `_title_abstract_flow`). */
export interface PrismaTitleAbstract {
  complete: boolean;
  /** Why it is complete: the queue above the threshold finished, or the threshold declared. */
  basis: "queue_finished" | "threshold" | null;
  records_entering: number;
  removed_by_rule: number;
  removed_by_automation_rules: number;
  removed_by_other_rules: number;
  removed_by_rule_reasons: { reason: string; articles: number; automation: boolean }[];
  records_screened: number;
  above_threshold: number;
  below_threshold: number;
  no_abstract: number;
  retained: number;
  included_by_reviewer: number;
  kept_by_threshold: number;
  excluded: number;
  excluded_by_reviewer: number;
  excluded_by_automation_tool: number;
  excluded_below_rerank: number;
  /** Left out when the reviewer stopped on the learned ranking; absent from an old answer. */
  excluded_by_learned_ranking?: number;
  no_abstract_not_screened: number;
  not_yet_screened: number;
  awaiting_in_queue: number;
  below_threshold_not_yet_screened: number;
  no_abstract_not_yet_screened: number;
  not_scored: number;
  excluded_by_reason?: Array<{ reason: string; articles: number; other?: boolean; reasons?: number }>;
  automation: {
    method: string;
    model: string | null;
    threshold: number;
    rerank_threshold: number;
    threshold_chosen: boolean;
    threshold_set_at: string | null;
    /** The user's name, or "master" for the master key; null when not recorded. */
    threshold_set_by: string | null;
    declared_at: string | null;
    declared_by: string | null;
  };
}

/** The framing of the question a paper answers (api/pico_map.py `FRAMINGS`): the P/I/C/O keys
 *  stay the same, the framing says how to label them. */
export type Framing = "pico" | "peco" | "spider";

/** One paper's study card (api/pico_map.py `normalise_card`): where, when and on how many units
 *  its data were collected; since version 2 its setting, its funding and its risk of bias. */
export interface PaperStudyCard {
  countries: string[];
  region: string;
  period_start: number | null;
  period_end: number | null;
  sample_size: number | null;
  sample_unit: SampleUnit;
  setting?: string;
  funding?: string;
  bias_risk?: string;
  v?: number;
}

export interface PicoData {
  P: string | null;
  I: string | null;
  C: string | null;
  O: string | null;
  study_design: string | null;
  pico_confidence: number | null;
  pico_notes: string | null;
  framing?: Framing;
  key_finding?: string;
  finding_direction?: string;
  study_card?: PaperStudyCard;
}

/** Where the design a reading card shows comes from: the type an indexer curated, that type
 *  refined by the card within its family, or the card alone. */
export type DesignSource = "curated" | "refined" | "read";

export async function fetchScenarioDetail(scenarioId: string): Promise<ScenarioDetail> {
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(`${base}/${scenarioId}/detail?lang=${currentLang()}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchScenarioCorpus(
  scenarioId: string,
  options?: {
    limit?: number;
    offset?: number;
    yearFrom?: number;
    yearTo?: number;
    fulltextOnly?: boolean;
    source?: string;
    threshold?: number;
    /** Chercher DANS le corpus (titre, résumé, auteurs, revue, mots-clés, DOI, PMID).
     *  La liste est paginée côté serveur : filtrer la page affichée ne chercherait
     *  que dans les cent premiers articles d'un corpus qui en compte des milliers. */
    q?: string;
    /** Restreindre au sous-ensemble pertinent (porte commune : seuil ou inclusion par
     *  un relecteur, jamais un exclu). */
    relevantOnly?: boolean;
    /** Ne lister que les notices sans résumé, à juger sur leur titre. */
    noAbstract?: boolean;
    /** Only the records with an abstract. */
    withAbstract?: boolean;
    /** Only the records in English, in another language, or of an unknown language. */
    language?: CorpusLanguageFilter;
    /** Only the records whose full text is NOT held (`fulltextOnly` for the others). */
    noFulltext?: boolean;
    abstractChars?: number;   // truncate abstracts server-side (excerpt-only views)
    /** Order of the WHOLE corpus, on the server: a page sorted by year in the browser
     *  only re-sorted the rows it had downloaded. */
    sort?: "relevance" | "year_desc" | "year_asc";
    /** A later page (`offset > 0`) without what it shares with the first: counters,
     *  filtered total, distributions. Asked for, never assumed, so that a screen loaded
     *  before the server learned it still gets whole pages. Merge the answer over the
     *  first page with `replaceCorpusPage`. */
    pageOnly?: boolean;
    /** Only the records carrying these concepts (`type:label`, the label the map's
     *  canonical English one), any of them or all (`conceptMode`): api/concept_table.py. */
    concepts?: string[];
    conceptMode?: ConceptMode;
    /** Only the records left to screen: above the threshold of the view and decided by
     *  nobody in this review, in the queue's order (the likeliest first once the model has
     *  learned). With `noAbstract`, the undecided records without an abstract instead. */
    toScreen?: boolean;
    /** Only the records that fail this criterion of the review (the eligibility pre-screen). */
    eligibility?: EligibilityCheck;
  }
): Promise<ScenarioCorpus> {
  const base = scenarioBase(scenarioId);
  const url = `${base}/${scenarioId}/corpus?${corpusParams(options)}`;
  const response = await safeFetch(url);
  if (!response.ok) throw await fail(response);
  return response.json();
}

/** The query string of a corpus view: the list's, and the ids' of the whole view. */
function corpusParams(options?: Parameters<typeof fetchScenarioCorpus>[1]): URLSearchParams {
  const params = new URLSearchParams();
  if (options?.limit) params.set('limit', String(options.limit));
  if (options?.sort && options.sort !== "relevance") params.set('sort', options.sort);
  if (options?.offset) params.set('offset', String(options.offset));
  if (options?.pageOnly && options?.offset) params.set('page_only', 'true');
  if (options?.yearFrom) params.set('year_from', String(options.yearFrom));
  if (options?.yearTo) params.set('year_to', String(options.yearTo));
  if (options?.fulltextOnly) params.set('fulltext_only', 'true');
  if (options?.source) params.set('source', options.source);
  if (options?.threshold != null) params.set('threshold', String(options.threshold));
  if (options?.q && options.q.trim()) params.set('q', options.q.trim());
  if (options?.relevantOnly) params.set('relevant_only', 'true');
  if (options?.noAbstract) params.set('no_abstract', 'true');
  if (options?.withAbstract) params.set('with_abstract', 'true');
  if (options?.language) params.set('language', options.language);
  if (options?.noFulltext) params.set('no_fulltext', 'true');
  // Truncate abstracts server-side when only an excerpt is displayed (search results
  // page): 10,000 full abstracts weighed tens of MB for a 600-character snippet.
  if (options?.abstractChars != null) params.set('abstract_chars', String(options.abstractChars));
  if (options?.concepts?.length) params.set('concepts', options.concepts.join('|'));
  if (options?.concepts?.length && options.conceptMode === 'all') params.set('concept_mode', 'all');
  if (options?.toScreen) params.set('to_screen', 'true');
  if (options?.eligibility) params.set('eligibility', options.eligibility);
  return params;
}

/** The ids of the WHOLE corpus view these options describe, in its order: the records the
 *  list shows, every page of them, for an export of exactly that set. At most `max`
 *  (the export by ids' own bound), `truncated` beyond. */
export async function fetchCorpusIds(
  scenarioId: string, options: Omit<NonNullable<Parameters<typeof fetchScenarioCorpus>[1]>,
                                     "limit" | "offset" | "pageOnly" | "abstractChars">,
): Promise<{ ids: number[]; truncated: boolean; max: number }> {
  const params = corpusParams(options);
  params.set('ids_only', 'true');
  const response = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/corpus?${params}`);
  if (!response.ok) throw await fail(response);
  const body = await response.json();
  return { ids: Array.isArray(body?.ids) ? body.ids : [], truncated: body?.truncated === true,
           max: Number(body?.max) || 0 };
}

// ─── The concepts of a scenario's relevant papers (api/concept_table.py) ─────

/** How a concept filter combines its concepts: the papers carrying any of them, or all. */
export type ConceptMode = "any" | "all";

/** A concept as a filter names it: its type and its canonical labels; the server reads the
 *  English one (`type:label`), a place being its ISO2 code. */
export interface ConceptRef {
  type: string;
  label: { en: string; fr: string };
}

/** The concept filter of the corpus list: the concepts picked and how they combine. */
export interface CorpusConceptFilter {
  concepts: ConceptRef[];
  mode: ConceptMode;
}

/** One concept of the relevant papers, with the number of relevant papers carrying it. */
export interface ScenarioConcept extends ConceptRef {
  key: string;
  n: number;
  /** The keys a reviewer merged into this concept, for this scenario (api/concept_table.py). */
  merged?: string[];
  /** Its relevant papers per year ({year: n}), when asked (`years`). */
  years?: Record<string, number>;
}

export interface ScenarioConcepts {
  scenario_id: string;
  threshold: number;
  /** The relevant papers the counts are over. */
  n_relevant: number;
  /** How many concepts match the search (the list stops at `limit`). */
  total: number;
  /** The concepts before this page. */
  offset?: number;
  concepts: ScenarioConcept[];
  /** The relevant papers per year, the trend's denominator, when asked (`years`). */
  relevant_by_year?: Record<string, number>;
  /** The corpus's other records the background worker has still to index. */
  pending: number;
  pending_relevant: number;
}

/** The concepts of the scenario's relevant papers, most frequent first, searched by `q`
 *  (a label, or a country's English name), of one `type` or all; `offset` pages through
 *  every concept, `years` adds each one's papers per year. */
export async function fetchScenarioConcepts(
  scenarioId: string,
  opts: { q?: string; type?: string; limit?: number; threshold?: number; offset?: number; years?: boolean } = {},
): Promise<ScenarioConcepts> {
  const params = new URLSearchParams();
  if (opts.q && opts.q.trim()) params.set("q", opts.q.trim());
  if (opts.type) params.set("type", opts.type);
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.offset) params.set("offset", String(opts.offset));
  if (opts.years) params.set("years", "true");
  if (opts.threshold != null) params.set("threshold", String(opts.threshold));
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/concepts?${params}`);
  if (!r.ok) throw await fail(r);
  const body = await r.json();
  if (!Array.isArray(body?.concepts)) throw new ApiError(httpMessage(502), 502);
  return body as ScenarioConcepts;
}

// ─── The evidence gap map, the company of a concept, the synonyms (api/concept_gaps.py) ──

/** A concept on an axis of the gap map: its key, labels, and the relevant papers carrying it. */
export interface GapAxisConcept {
  key: string;
  label: { en: string; fr: string };
  n: number;
}

/** A cell with papers: `r` and `c` index the axes; its study designs by design key ("" for
 *  papers without a known design). */
export interface GapCell {
  r: number;
  c: number;
  n: number;
  designs: { key: string; n: number }[];
}

export interface GapMapData {
  scenario_id: string;
  threshold: number;
  n_relevant: number;
  row_type: string;
  col_type: string;
  /** The concept types the relevant papers carry: the axes on offer. */
  types: { type: string; concepts: number; papers: number }[];
  /** The one gap rule: both concepts carried by `min_support` relevant papers at least, at
   *  most `max_shared` carrying both, and no title or abstract naming both. */
  rule: { min_support: number; max_shared: number };
  rows: GapAxisConcept[];
  cols: GapAxisConcept[];
  rows_total: number;
  cols_total: number;
  rows_supported: number;
  cols_supported: number;
  /** The cells with papers; every other cell of the grid is empty. */
  cells: GapCell[];
  /** The gaps of the grid shown, the most surprising first (`expected`: the papers
   *  independence would put in the cell). */
  gaps: { r: number; c: number; expected: number | null }[];
  /** Empty cells whose two concepts a relevant title or abstract names together. */
  index_artefacts: { r: number; c: number; mentioned: number }[];
  /** Gaps by the rule (before its text check) beyond the axes drawn. */
  gaps_beyond: number;
  text_checked: boolean;
  /** The designs of the cells drawn, most papers first. */
  designs: { key: string; label: { en: string; fr: string }; n: number }[];
  pending: number;
  pending_relevant: number;
}

/** The evidence gap map: `rows` x `cols` concept types (intervention x outcome by default),
 *  `rowsLimit` / `colsLimit` concepts drawn per axis. */
export async function fetchGapMap(
  scenarioId: string,
  opts: { rows?: string; cols?: string; rowsLimit?: number; colsLimit?: number; minSupport?: number } = {},
): Promise<GapMapData> {
  const params = new URLSearchParams();
  if (opts.rows) params.set("rows", opts.rows);
  if (opts.cols) params.set("cols", opts.cols);
  if (opts.rowsLimit) params.set("rows_limit", String(opts.rowsLimit));
  if (opts.colsLimit) params.set("cols_limit", String(opts.colsLimit));
  if (opts.minSupport) params.set("min_support", String(opts.minSupport));
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/gap-map?${params}`);
  if (!r.ok) throw await fail(r);
  const body = await r.json();
  if (!Array.isArray(body?.cells)) throw new ApiError(httpMessage(502), 502);
  return body as GapMapData;
}

export interface GapCellPaper {
  id: number;
  title: string;
  year: number | null;
  doi: string | null;
  pmid: string | null;
  design: { en: string; fr: string } | null;
}

export interface GapCellPapers {
  /** Every relevant paper carrying both concepts; `papers` is one page of them. */
  n: number;
  offset: number;
  papers: GapCellPaper[];
}

/** The relevant papers behind a cell of the gap map. */
export async function fetchGapCellPapers(
  scenarioId: string, row: ConceptRef, col: ConceptRef, opts: { limit?: number; offset?: number } = {},
): Promise<GapCellPapers> {
  const params = new URLSearchParams({ row: `${row.type}:${row.label.en}`, col: `${col.type}:${col.label.en}` });
  if (opts.limit) params.set("limit", String(opts.limit));
  if (opts.offset) params.set("offset", String(opts.offset));
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/gap-map/papers?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface ConceptNeighbour {
  type: string;
  key: string;
  label: { en: string; fr: string };
  /** Relevant papers carrying the neighbour, and carrying both. */
  n: number;
  n_ab: number;
  /** P(A and B) / (P(A) P(B)) over the relevant papers. */
  lift: number | null;
}

export interface ConceptCooccurrence {
  n_relevant: number;
  concept: { type: string; key: string; n: number; label: { en: string; fr: string } };
  min_support: number;
  n_neighbours: number;
  /** Neighbours left out because they share fewer than `min_support` papers. */
  below_support: number;
  neighbours: ConceptNeighbour[];
}

/** The concepts keeping company with one concept, by lift, with a minimum support. */
export async function fetchConceptCooccurring(
  scenarioId: string, concept: ConceptRef, opts: { minSupport?: number; limit?: number } = {},
): Promise<ConceptCooccurrence> {
  const params = new URLSearchParams({ concept: `${concept.type}:${concept.label.en}` });
  if (opts.minSupport) params.set("min_support", String(opts.minSupport));
  if (opts.limit) params.set("limit", String(opts.limit));
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/concepts/cooccurring?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** A synonym merge of one scenario: `from_key` is read as `to_key`. */
export interface ConceptSynonym {
  type: string;
  from_key: string;
  to_key: string;
  from_label: string;
  to_label: string;
  created_at: string | null;
  created_by: string | null;
}

export interface ConceptSynonyms {
  scenario_id: string;
  synonyms: ConceptSynonym[];
}

/** Merges `source` into `target`, two concepts of `type`, for this scenario only (a key needed). */
export async function mergeConcepts(
  scenarioId: string, type: string, source: string, target: string,
): Promise<ConceptSynonyms> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/concept-synonyms`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ type, source, target }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Undoes the merge of `source`: it is read as itself again. */
export async function unmergeConcept(scenarioId: string, type: string, source: string): Promise<ConceptSynonyms> {
  const params = new URLSearchParams({ type, source });
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/concept-synonyms?${params}`, {
    method: "DELETE", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The scenario's clustering, from the cache when there is one. `forceRefresh` computes it
 *  again (UMAP, HDBSCAN and the paid summaries): the server asks the key for it
 *  (`require_api_key_if_forced`). The "Recompute" button sent nothing, and only read the
 *  cache again. */
export async function fetchScenarioClustering(
  scenarioId: string,
  nClusters?: number,
  opts: { forceRefresh?: boolean } = {},
): Promise<ScenarioClustering> {
  const params = new URLSearchParams();
  if (nClusters) params.set("n_clusters", String(nClusters));
  if (opts.forceRefresh) params.set("force_refresh", "true");
  params.set("lang", currentLang());
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(`${base}/${scenarioId}/clustering?${params}`,
    opts.forceRefresh ? { headers: authHeaders() } : undefined);
  if (!response.ok) throw await fail(response);
  return response.json();
}

/** Poll a background clustering job; the result comes back in the current UI language.
 *  `poll=true` only reads: it never starts or restarts a computation. It was a second
 *  route, the status one, which served the same bytes once done (audit A0-13). */
export async function fetchScenarioClusteringStatus(scenarioId: string): Promise<ScenarioClustering & { error?: string }> {
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(`${base}/${scenarioId}/clustering?poll=true&lang=${currentLang()}`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

/** The PRISMA 2020 diagram as a file, drawn from the same answer as the card. Its route lives
 *  with the PRISMA route of every scenario (api/review.py). */
export function prismaExportUrl(scenarioId: string, format: "svg" | "png" | "docx", lang: string): string {
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/prisma/export?format=${format}&lang=${lang.toLowerCase().startsWith("fr") ? "fr" : "en"}`;
}

/** What one database received and returned in one search (api/search_history.py). */
export interface SearchRunSource {
  source: string;
  outcome: string;
  records: number;
  /** What the database announced, when it did. */
  total?: number;
  /** The exact texts, the field they were searched in, the period sent beside the query. */
  sent: Array<{ q: string; in?: string; limits?: string }>;
  /** The answer of an earlier search, used again: when the database gave it. */
  answered_at?: string;
  resumed?: boolean;
  reason?: string;
}

export interface SearchRun {
  id: string | null;
  ran_at: string;
  kind: "search" | "weekly" | "library";
  /** A name, "master" for the master key, null when nobody asked for it. */
  by: string | null;
  /** False: a search made before its text was kept; only its figures are known. */
  text_kept: boolean;
  sources: SearchRunSource[];
}

export interface ImportRecord {
  id: string;
  filename: string | null;
  origin: "database" | "other" | null;
  name: string | null;
  platform: string | null;
  searched_on: string | null;
  strategy: string | null;
  records: number;
  added: number;
  already: number;
  failed: number;
  imported_at: string;
  by: string | null;
}

export interface SearchHistory {
  searches: SearchRun[];
  imports: ImportRecord[];
  duplicates: { removed: number; undone: number };
}

export async function fetchSearchHistory(scenarioId: string): Promise<SearchHistory> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/search-history`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The search report of a methods section (PRISMA-S), as a Word file. */
export function searchReportUrl(scenarioId: string, format: "docx" | "md", lang: string): string {
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/search-history/export?format=${format}&lang=${lang.toLowerCase().startsWith("fr") ? "fr" : "en"}`;
}

/** Where an imported file comes from; `origin` null takes the declaration back. */
export interface ImportSourceInput {
  origin: "database" | "other" | null; name: string; platform: string; searched_on: string; strategy: string;
}

export async function declareImport(scenarioId: string, importId: string, source: ImportSourceInput): Promise<void> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/imports/${importId}`, {
    method: "PATCH",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ ...source, searched_on: source.searched_on || null }),
  });
  if (!r.ok) throw await fail(r);
}

export interface RemovedDuplicate {
  removed_id: number; removed_title: string | null; removed_year: number | null; removed_doi: string | null;
  removed_source: string | null;
  kept_id: number; kept_title: string | null; kept_year: number | null; kept_doi: string | null;
  kept_source: string | null;
  rule: "doi" | "pmid" | "version" | "title";
  undone_at: string | null;
}

export interface RemovedDuplicates { removed: number; undone: number; pairs: RemovedDuplicate[] }

export async function fetchRemovedDuplicates(scenarioId: string, limit: number, offset: number): Promise<RemovedDuplicates> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/duplicates-removed?limit=${limit}&offset=${offset}`,
                            { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export function duplicatesExportUrl(scenarioId: string): string {
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/duplicates-removed/export`;
}

/** Not a duplicate: back in the review, and never joined again by a later search. */
export async function undoRemovedDuplicate(scenarioId: string, documentId: number): Promise<void> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/duplicates-removed/${documentId}/undo`,
                            { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
}

export async function fetchScenarioPrisma(scenarioId: string): Promise<ScenarioPrisma> {
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(`${base}/${scenarioId}/prisma`);
  if (!response.ok) throw await fail(response);
  return response.json();
}

/** One paper of an upload, as the server reports it (api/additions.py). */
export interface UploadedPaper {
  id?: number;
  title: string;
  year?: number | null;
  doi?: string | null;
  pmid?: string | null;
  /** added: linked to the corpus by this upload; already_in_corpus: it was there; failed: not ingested. */
  status: "added" | "already_in_corpus" | "failed";
  /** The library had no such record before. */
  new_document?: boolean;
  /** Marked as included by hand by this upload. */
  included?: boolean;
  /** A reviewer had already decided on it: the decision was kept. */
  kept_decision?: boolean;
  fulltext_stored?: boolean;
  /** The library's record is read by another review too: this file's abstract and full
   *  text were not written on it. */
  shared_text_kept?: boolean;
  /** For a PDF: where its title and abstract come from. */
  metadata_from?: "crossref" | "text" | null;
  error?: string | null;
  file: string;
}

export interface UploadPapersReport {
  scenario_id: string;
  include: boolean;
  files: Array<{ name: string; kind: string | null; records: number; added: number;
                 already_in_corpus: number; skipped: number; error?: string | null }>;
  totals: { records: number; added: number; new_documents: number; already_in_corpus: number;
            skipped: number; included: number; kept_decision: number; fulltext_stored: number;
            files_failed: number; shared_text_kept?: number };
  /** The cosine scoring of the new links was started (false: a scoring already runs, or
   *  OpenAI is not configured; the corpus page triggers the next pass). */
  scoring_started: boolean;
  articles: UploadedPaper[];
}

/** Outside papers into a scenario's corpus: PDFs, or RIS, BibTeX, nbib, CSV, Excel files.
 *  `include` marks them as included by hand (relevant whatever their score). */
export async function uploadScenarioPapers(
  scenarioId: string,
  files: File[],
  include: boolean,
  source?: ImportSourceInput,
): Promise<UploadPapersReport> {
  const formData = new FormData();
  for (const f of files) formData.append("files", f);
  if (source?.origin) {
    formData.append("origin", source.origin);
    formData.append("source_name", source.name);
    for (const k of ["platform", "searched_on", "strategy"] as const) if (source[k]) formData.append(k, source[k]);
  }
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(`${base}/${scenarioId}/articles/upload?include=${include ? "true" : "false"}`, {
    method: "POST",
    headers: authHeaders(),
    body: formData,
  });
  if (!response.ok) throw await fail(response);
  return response.json();
}

/** One record of a review being imported, and what the import would do with it
 *  (api/review_import.py). */
export interface ImportPlanRow {
  title: string;
  doi?: string | null;
  pmid?: string | null;
  year?: number | null;
  /** What the file says, once read: included, excluded, or nothing. */
  decision: "included" | "excluded" | null;
  /** The cell as it was written, when it decided nothing. */
  decision_raw?: string | null;
  reason?: string | null;
  id?: number | null;
  matched_by?: "doi" | "pmid" | "title" | null;
  current_status?: string | null;
  action: "apply" | "already" | "conflict" | "overwrite_conflict" | "add_and_include"
        | "not_in_corpus" | "no_decision";
}

export interface ImportDecisionsReport {
  scenario_id: string;
  filename: string;
  kind: string;
  header: string[];
  /** Which column was read as which field. */
  mapping: Record<string, string>;
  /** What a model proposes when the header is not recognised: a person confirms it. */
  suggested_mapping?: Record<string, string>;
  /** Set when nothing could be read: the reason, with the header above to map from. */
  unreadable?: string | null;
  counts: Record<string, number>;
  plan: ImportPlanRow[];
}

export interface ImportDecisionsResult {
  import_id: number | null;
  counts: Record<string, number>;
  applied: number;
  added: number;
  filename: string;
  mapping: Record<string, string>;
  conflicts: ImportPlanRow[];
}

/** What importing this review's decisions would do. Writes nothing. */
export async function previewDecisions(
  scenarioId: string, file: File, mapping?: Record<string, string>,
): Promise<ImportDecisionsReport> {
  const body = new FormData();
  body.append("file", file);
  if (mapping) body.append("mapping", JSON.stringify(mapping));
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/decisions/preview`, {
    method: "POST", headers: authHeaders(), body,
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Apply the decisions. `overwrite` lets the file win over a decision made here. */
export async function importDecisions(
  scenarioId: string, file: File, opts: { mapping?: Record<string, string>; overwrite?: boolean;
                                          addMissing?: boolean } = {},
): Promise<ImportDecisionsResult> {
  const body = new FormData();
  body.append("file", file);
  if (opts.mapping) body.append("mapping", JSON.stringify(opts.mapping));
  const q = new URLSearchParams({
    overwrite: opts.overwrite ? "true" : "false",
    add_missing: opts.addMissing === false ? "false" : "true",
  });
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/decisions/import?${q}`, {
    method: "POST", headers: authHeaders(), body,
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Put back what the last import changed. */
export async function undoDecisionImport(
  scenarioId: string,
): Promise<{ import_id: number; restored: number; kept?: number }> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/decisions/undo`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Corpus filters and bulk exclusion by a rule (api/bulk_screening.py) ──────

/** A value of the language filter: English, another language, or unknown. */
export type CorpusLanguageFilter = "en" | "other" | "unknown";

/** The corpus filters on a record's own properties; null leaves a property free. */
export interface CorpusFilterState {
  /** true: with an abstract; false: without one. */
  abstract: boolean | null;
  language: CorpusLanguageFilter | null;
  /** true: a full text is held; false: none is. */
  fulltext: boolean | null;
  /** The records that fail this criterion of the review (the eligibility pre-screen). */
  eligibility?: EligibilityCheck | null;
}

export const NO_CORPUS_FILTER: CorpusFilterState = { abstract: null, language: null, fulltext: null };

/** The counts beside each filter value, and what the relevant subset is made of, at the
 *  threshold they were counted at (`GET .../corpus/facets`). */
export interface CorpusFacets {
  scenario_id: string;
  threshold: number;
  total: number;
  abstract: { yes: number; no: number };
  language: {
    en: number; other: number; unknown: number;
    /** Of `unknown`, the records not classified yet, and whether a pass classifies them. */
    unclassified: number; classifying: boolean;
    /** Of `en` and `other`, those read in the title and abstract, not given by the source. */
    detected: number;
  };
  fulltext: { yes: number; no: number };
  /** The relevant subset: above the threshold or included by hand, never an excluded
   *  record; read from the full text, else the abstract, else the title. */
  relevant: { total: number; by_hand: number; by_threshold: number; fulltext: number;
              abstract_only: number; title_only: number };
  excluded: number;
  excluded_by_rule: number;
  double_blind: boolean;
}

export async function fetchCorpusFacets(scenarioId: string, threshold?: number): Promise<CorpusFacets> {
  const q = threshold != null ? `?threshold=${encodeURIComponent(String(threshold))}` : "";
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/corpus/facets${q}`);
  if (!r.ok) throw await fail(r);
  const body = await r.json();
  // An answer without its three filters is no count (an older server, a proxy's page).
  if (!body?.abstract || !body?.language || !body?.fulltext || !body?.relevant) {
    throw new ApiError(httpMessage(502), 502);
  }
  return body as CorpusFacets;
}

/** What excluding the records the filters hold would do (writes nothing). */
export interface BulkExclusionPreview {
  /** `concept` when the concepts picked are the criterion (no other filter makes one). */
  criteria: string[];
  /** The PRISMA reason recorded, in English as PRISMA reports it. */
  reason: string;
  matching: number;
  /** The number the exclusion writes: matching records no reviewer has decided. */
  excludable: number;
  kept_included: number;
  already_excluded: number;
  /** A double-blind vote or an arbitration without a final decision: left alone. */
  kept_votes: number;
  relevant_now: number;
  language_detected: number;
  double_blind: boolean;
  languages_pending: number;
  ready: boolean;
  blocked: "no_criterion" | "languages_pending" | null;
  /** The concepts the preview is scoped to, by their English labels. */
  concept_labels?: string[];
}

export interface BulkExclusionResult {
  batch_id: number;
  excluded: number;
  was_relevant: number;
  reason: string;
  criteria: string[];
  double_blind: boolean;
}

export interface BulkExclusionAction {
  id: number;
  criteria: string[];
  reason: string;
  excluded: number;
  created_at: string | null;
  created_by: string | null;
  created_by_name: string | null;
  undone_at: string | null;
  restored: number | null;
  still_excluded: number;
  /** The concepts the exclusion was scoped to, or excluded by, by their English labels. */
  concept_labels?: string[];
}

/** The `type:label` items a concept filter sends. */
export function conceptRefs(f: CorpusConceptFilter | null | undefined): string[] {
  return (f?.concepts ?? []).map(c => `${c.type}:${c.label.en}`);
}

function bulkParams(f: CorpusFilterState, concepts?: CorpusConceptFilter | null): URLSearchParams {
  const p = new URLSearchParams();
  if (f.abstract != null) p.set("abstract", String(f.abstract));
  if (f.language) p.set("language", f.language);
  if (f.fulltext != null) p.set("fulltext", String(f.fulltext));
  if (f.eligibility) p.set("eligibility", f.eligibility);
  const refs = conceptRefs(concepts);
  if (refs.length) {
    p.set("concepts", refs.join("|"));
    if (concepts?.mode === "all") p.set("concept_mode", "all");
  }
  return p;
}

/** What excluding the records the filters hold would do (writes nothing). `concepts`: only
 *  the records carrying them; alone, they are the criterion. */
export async function previewBulkExclusion(
  scenarioId: string, filters: CorpusFilterState, concepts?: CorpusConceptFilter | null,
): Promise<BulkExclusionPreview> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/bulk-exclusions/preview?${bulkParams(filters, concepts)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Exclude the records the filters hold. `expected` is the number the confirmation stated:
 *  when the corpus moved meanwhile, nothing is written and the API answers 409. */
export async function applyBulkExclusion(
  scenarioId: string, filters: CorpusFilterState, expected: number, concepts?: CorpusConceptFilter | null,
): Promise<BulkExclusionResult> {
  const refs = conceptRefs(concepts);
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/bulk-exclusions`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ ...filters, expected,
                           ...(refs.length ? { concepts: refs, concept_mode: concepts?.mode ?? "any" } : {}) }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function listBulkExclusions(scenarioId: string): Promise<BulkExclusionAction[]> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/bulk-exclusions`);
  if (!r.ok) throw await fail(r);
  const actions = (await r.json())?.actions;
  return Array.isArray(actions) ? actions : [];
}

/** Put back exactly the records a bulk exclusion excluded; a decision made since is kept. */
export async function undoBulkExclusion(
  scenarioId: string, batchId: number,
): Promise<{ restored: number; kept: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/bulk-exclusions/${batchId}/undo`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Query the failing sources of the last search again, and only those: the ones that
 *  answered are replayed from the cache (api/scenarios.py). */
export async function retryFailedSources(
  scenarioId: string,
): Promise<{ status: string; retrying: string[]; replayed_from_cache: string[]; message: string }> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/sources/retry-failed`, {
    method: "POST",
    headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface ModelDataUploadResponse {
  status: string;
  dataset_id?: number;
  n_rows?: number;
  n_cols?: number;
  validation?: ModelDataset['validation'];
  training_started?: boolean;
}

/** The blank data template of the scenario's model, to fill and upload: the exact headers the
 *  upload expects, and what each column is (api/model_data.py). */
export function modelDataTemplateUrl(scenarioId: string, format: "csv" | "xlsx", lang: string): string {
  return `${API_BASE_URL}/scenarios/${scenarioId}/model/data/template?format=${format}&lang=${lang.toLowerCase().startsWith("fr") ? "fr" : "en"}`;
}

// Branche les données sur le pipeline modèle (valide vs data_template, stocke,
// et déclenche l'entraînement automatiquement si les données suffisent).
export async function uploadModelData(scenarioId: string, file: File): Promise<ModelDataUploadResponse> {
  const formData = new FormData();
  formData.append('file', file);
  // The server's own sentence, in the interface's language: the raw JSON body used to be
  // thrown as the message, in French whatever the interface said.
  const response = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/data?lang=${currentLang()}`, {
    method: 'POST',
    headers: authHeaders(),
    body: formData,
  });
  if (!response.ok) {
    throw await fail(response);
  }
  return response.json();
}

export async function screenArticle(
  scenarioId: string,
  articleId: number,
  status: 'included' | 'excluded' | 'pending',
  reason?: string,
  notes?: string,
  /** The decision the screen showed: the server refuses (409) when another was written since. */
  expected?: 'included' | 'excluded' | 'pending',
): Promise<{ id: number; status: string; updated: boolean }> {
  const params = new URLSearchParams({ status });
  if (expected) params.set('expected', expected);
  if (reason) params.set('reason', reason);
  if (notes) params.set('notes', notes);
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(
    `${base}/${scenarioId}/articles/${articleId}/screen?${params}`,
    { method: 'POST', headers: authHeaders() }
  );
  if (!response.ok) throw await fail(response);
  return response.json();
}

export async function fetchArticlePico(
  scenarioId: string,
  articleId: number
): Promise<{ article_id: number; pico: PicoData | null; extracted_at: string | null;
              design?: string | null; design_source?: DesignSource | null }> {
  const base = scenarioBase(scenarioId);
  const response = await safeFetch(
    `${base}/${scenarioId}/articles/${articleId}/pico`
  );
  if (!response.ok) throw await fail(response);
  return response.json();
}

// (Le lot PICO se lance par `startEnrichmentBatch("pico", ...)` : la requête rend la
// main tout de suite et le lot tourne sur le serveur.)

// ─── PICO Bulk ────────────────────────────────────────────────────────────────
export interface PicoBulkArticle {
  id: number;
  title: string;
  year: number | null;
  source: string;
  authors: string | null;
  doi: string | null;
  journal: string | null;
  study_design: string | null;
  pico_confidence: number | null;
  P: string | null;
  I: string | null;
  C: string | null;
  O: string | null;
  pico_notes: string | null;
  has_pico: boolean;
  pico_extracted_at: string | null;
  screening_status: string | null;
}

/** The two scopes the PICO list accepts. "relevant" is the default on both sides. */
export type PicoScope = "relevant" | "all";

export interface PicoBulkResponse {
  scenario_id: string;
  total: number;
  with_pico: number;
  /** What the rows cover: the relevant subset (the default, and the only articles a PICO
   *  is ever extracted for) or the whole scenario. */
  scope?: PicoScope;
  /** The whole scenario, always, so the tab can say "the 1,011 relevant of 52,765". */
  corpus_total?: number;
  offset: number;
  limit: number;
  /** Rows in this page, and whether more remain (the endpoint pages, it never truncates silently). */
  returned?: number;
  truncated?: boolean;
  next_offset?: number | null;
  page_max?: number;
  articles: PicoBulkArticle[];
}

/** Every article OF THE SCOPE with its PICO, by following the pages to the end.
 *
 *  The scope is what keeps this finite. Asked for the whole corpus it walked forty pages
 *  of five thousand articles: 66 MB of JSON on the ISS strategy, over 100 MB on the COVID
 *  exposure review, and a tab that never stopped loading. The PICO only exists for the
 *  relevant articles, so that is the default, and the rest is one explicit choice away. */
export async function fetchAllScenarioPico(
  scenarioId: string,
  maxPages = 40,
  scope: PicoScope = "relevant",
): Promise<PicoBulkResponse> {
  const first = await fetchScenarioPicoBulk(scenarioId, 5000, 0, scope);
  const all = [...first.articles];
  let next = first.truncated ? first.next_offset ?? null : null;
  for (let page = 1; next !== null && page < maxPages; page++) {
    const chunk = await fetchScenarioPicoBulk(scenarioId, 5000, next, scope);
    all.push(...chunk.articles);
    next = chunk.truncated ? chunk.next_offset ?? null : null;
  }
  return { ...first, articles: all, returned: all.length, offset: 0,
           truncated: next !== null, next_offset: next };
}

async function fetchScenarioPicoBulk(
  scenarioId: string,
  limit = 100000,
  offset = 0,
  scope: PicoScope = "relevant",
): Promise<PicoBulkResponse> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/pico-bulk?limit=${limit}&offset=${offset}&scope=${scope}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Structured extraction (template shaped, one row per observation) ─────────
export interface ExtractionStatus {
  scenario_id: string;
  n_relevant: number;
  n_extracted: number;
  n_from_fulltext: number;
  n_from_abstract: number;
  n_pending: number;
  n_observations: number;
  n_given_up: number;
  /** Of `n_given_up`: never extracted (`unread`), or extracted from the abstract and not from the
   *  full text that arrived since (`reread`). */
  n_given_up_unread?: number;
  n_given_up_reread?: number;
  /** Read through the condensed retry: the answer was cut off, so fewer rows were kept. */
  n_condensed?: number;
  /** Answer cut at the model's ceiling, its complete rows kept from that one call. */
  n_salvaged?: number;
  /** Read from a text cut at `max_chars` characters: the end of the paper was not read. */
  n_truncated?: number;
  max_chars?: number;
  /** Of `n_pending`, the extracted ones the next run reads again (cut under a smaller limit, or a new extraction version). */
  n_to_reread?: number;
  /** Read once: relevant articles whose full text is not settled yet, waiting for it instead of being read twice. */
  n_waiting_fulltext?: number;
  /** Of the waiting, those whose last full-text attempt ended in an error (a source that did not
   *  answer): asked again by the background worker after `fulltext_retry_hours`, then read once. */
  n_waiting_fulltext_error?: number;
  fulltext_retry_hours?: number;
  /** Read from their abstract, a full text stored since: read again only on demand, at about `upgrade_estimate_usd`. */
  n_upgradable?: number;
  upgrade_estimate_usd?: number;
  /** Given up because their calls timed out twice in a row (a timed-out answer is paid). */
  n_given_up_timeout?: number;
  /** Of `n_pending`, those whose last call failed: the next run tries them again (three attempts in all). */
  n_failing?: number;
  /** Every failed paper, given up or not, by the kind of its last failure (api/extraction.FAILURE_KINDS). */
  failure_kinds?: Partial<Record<ExtractionFailureKind, number>>;
  /** Given up before the reason of a failure was recorded. */
  n_given_up_unrecorded?: number;
  /** The request someone made and that is not finished: carried to its end by the server,
   *  which resumes it by itself when its cause lifts. Null when there is none. */
  request?: ExtractionRequest | null;
  /** The scoring question changed at this time and the corpus is not scored on it yet: nothing is paid. */
  scores_stale_since?: string | null;
  /** Rows of the answers that named no sheet of the template, or no covariate. */
  n_rows_dropped?: number;
  running: boolean;
  /** `transient`: failures that cost no attempt (an outage); `skipped`: not tried once the run paused;
   *  `paused`: why the run stopped early (the provider looked down), or null. */
  job: {
    total: number; done: number; failed: number; transient?: number; skipped?: number; paused?: string | null;
    /** Answers paid: divided by `done`, the calls per article. */
    calls?: number;
    /** No call paid: left the relevant subset or no longer needed a read (`stale`), read by another run (`busy`). */
    stale?: number; busy?: number;
    /** The relevant subset moved during the run: each move starts a generation over the new one. */
    generation?: number; stopped?: string | null;
    /** `fulltext` while a run started by hand fetches the full texts it waits for. */
    phase?: string | null; fulltext_done?: number; fulltext_total?: number;
  } | null;
  /** A run whose start is recorded and whose end never was, with no job in memory: an API
   *  restart cut it. */
  interrupted?: boolean;
  started_at?: string | null;
  finished_at?: string | null;
  version: number;
}

/** Why an article's last extraction call failed (api/extraction.failure_kind). */
export type ExtractionFailureKind =
  "timeout" | "cut_off" | "unavailable" | "declined" | "cut_twice" | "unreadable" | "error";

/** An extraction someone asked for, carried to its end (api/extraction.request_view). `stop`:
 *  why its last run stopped with articles left (null while a run goes, or after a restart cut
 *  it); `resume_at`: when the server starts it again by itself (null: at its next look, every
 *  minute); `gave_up`: it stopped resuming after `max_resumes` resumes that extracted nothing. */
export interface ExtractionRequest {
  requested_at: string | null;
  stop: "ceiling" | "brake" | "provider" | "scores_stale" | "error" | "corpus_moved" | "failures" | null;
  reason: string | null;
  resume_at: string | null;
  remaining: number | null;
  resumes: number;
  max_resumes: number;
  gave_up: boolean;
  reread_fulltext?: boolean;
  new_variables?: boolean;
}

export interface ExtractionDigest {
  complete?: boolean;
  error?: string;
  n_relevant: number;
  n_extracted: number;
  n_fulltext: number;
  n_abstract: number;
  n_unread: number;
  /** Why a relevant paper is not extracted: nothing to read (a title alone), or waiting
   *  its turn. The two split `n_unread`, so the tiles add up. */
  n_title_only?: number;
  n_waiting?: number;
  coverage: Record<string, number>;
  coverage_fulltext: Record<string, number>;
  by_sheet: { sheet: string; n_rows: number; n_articles: number; n_quote_found: number }[];
  top_groups: { sheet: string; value: string; n: number }[];
  crude_counts: { sheet: string; covariate: string; n_studies: number; n_cases: number; pop_risk: number }[];
  crude_counts_note?: string;
}

export interface ExtractionArticle {
  id: number;
  title: string;
  year: number | null;
  doi: string | null;
  journal: string | null;
  has_extraction: boolean;
  source: "fulltext" | "abstract" | null;
  text_truncated: boolean;
  /** The paper held more data than one answer carries: a condensed answer was kept. */
  condensed?: boolean;
  coverage: Record<string, boolean> | null;
  n_observations: number;
  n_quote_found: number;
  attempts: number;
  /** Why its last call failed, when it did (the kind, and the provider's words). */
  error_kind?: ExtractionFailureKind | string | null;
  error?: string | null;
  n_reviewed: number;
  n_rejected: number;
  n_conflict: number;
}

export interface ExtractionArticlesResponse {
  scenario_id: string;
  total: number;
  extracted: number;
  offset: number;
  limit: number;
  returned: number;
  truncated: boolean;
  next_offset: number | null;
  articles: ExtractionArticle[];
}

export interface ExtractionObservation {
  sheet: string;
  transmission_mode: string | null;
  disease: string | null;
  group: string | null;
  covariate: string;
  value: number | null;
  descr: string | null;
  notes: string | null;
  n_cases: number | null;
  pop_risk: number | null;
  original_name: string | null;
  page_section: string | null;
  source_kind: string | null;
  quote: string | null;
  quote_verified: boolean;
  /** Where the labels sit in the codebook (added when read; the stored words are untouched). */
  l1?: string | null;
  l2?: string | null;
  label_path?: string | null;
  matched?: boolean;
  /** The review state over all reviewers, and the fields after their corrections. */
  obs_key?: string;
  review_status?: ReviewStatus;
  /** `by_name`: the user whose key wrote the decision, or "master" (WP-39); null before. */
  reviews?: { reviewer: string; status: string; edits: Record<string, unknown> | null; note: string | null;
              by_name?: string | null }[];
  effective?: Partial<ExtractionObservation>;
}

export type ReviewStatus = "unreviewed" | "accepted" | "edited" | "rejected" | "conflict";

export interface ArticleExtraction {
  id: number;
  title: string;
  extracted_at: string | null;
  extraction: {
    source: string;
    truncated: boolean;
    /** The reproducibility record: which model and prompt made this, and when. */
    model?: string;
    prompt_sha?: string;
    extracted_at?: string;
    ref: { description?: string | null; article_type?: string | null; location?: string | null };
    observations: ExtractionObservation[];
  } | null;
  /** Decisions whose observation the extraction no longer has (a re-extraction read the paper differently). */
  stale_reviews?: { obs_key: string; reviewer: string; status: string }[];
}

export async function fetchExtractionStatus(scenarioId: string): Promise<ExtractionStatus> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchExtractionDigest(scenarioId: string): Promise<ExtractionDigest> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/coverage`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** EVERY relevant article, page by page: the screen says "all", so it loads all. */
export async function fetchAllExtractionArticles(scenarioId: string, maxPages = 20): Promise<ExtractionArticlesResponse> {
  const base = `${scenarioBase(scenarioId)}/${scenarioId}/extraction/articles`;
  let offset: number | null = 0;
  let first: ExtractionArticlesResponse | null = null;
  const all: ExtractionArticle[] = [];
  for (let page = 0; offset !== null && page < maxPages; page++) {
    const r = await safeFetch(`${base}?limit=5000&offset=${offset}`);
    if (!r.ok) throw await fail(r);
    const chunk: ExtractionArticlesResponse = await r.json();
    first = first ?? chunk;
    all.push(...chunk.articles);
    offset = chunk.truncated ? chunk.next_offset : null;
  }
  if (!first) throw new Error(httpMessage(500));
  return { ...first, articles: all, returned: all.length, offset: 0, truncated: offset !== null, next_offset: offset };
}

export async function fetchArticleExtraction(scenarioId: string, articleId: number): Promise<ArticleExtraction> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/extraction`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Starts the background extraction (needs the admin key). `status` is started, running, no_llm,
 *  paused (no call can be made: the master switch, the budget, the quota breaker; `reason` says which),
 *  or scores_stale (the scoring question changed and the corpus is not scored on it yet; `since`).
 *  `retryGivenUp` first gives back their attempts to the articles left alone after three failures. */
export async function startExtraction(scenarioId: string, retryGivenUp = false, rereadFulltext = false): Promise<{
  status: string; n_reset?: number; reason?: string; n_reread?: number; estimate_usd?: number; since?: string;
  /** Set when the request is kept and carried to its end although nothing could start now. */
  request?: ExtractionRequest | null;
}> {
  const q = rereadFulltext ? "?reread_fulltext=true" : retryGivenUp ? "?retry_given_up=true" : "";
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/run${q}`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Stops the scenario's extraction (needs the admin key): it is no longer resumed by itself, and
 *  a running job claims no further article. `status` is stopping (calls in flight end) or stopped. */
export async function stopExtraction(scenarioId: string): Promise<{ status: string }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/stop`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface QuoteRecheck {
  n_articles: number;
  n_articles_changed: number;
  n_observations: number;
  verified_before: number;
  verified_after: number;
  newly_found: number;
  no_longer_found: number;
}

/** Checks the stored quotes again against each paper's whole text, with no AI call (needs the admin key). */
export async function reverifyExtractionQuotes(scenarioId: string): Promise<QuoteRecheck> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/reverify`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) {
    throw await fail(r);
  }
  return r.json();
}

/** Every below-threshold article the learned model would include, as a CSV. The card
 *  lists five of them and the count can run to a hundred, so the rest needs a file. */
export function learnedSuggestionsExportUrl(scenarioId: string): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/learned-ranking/export`;
}

/** Each reviewer's screening decisions, side by side (every double-blind vote, the final
 *  decision and who made it, the kappa), reviewers coded "Reviewer 1, 2..." for a public
 *  deposit, no abstracts. Under /user-scenarios only, the one prefix the route has. */
export function screeningDecisionsExportUrl(scenarioId: string, format: "xlsx" | "csv"): string {
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/screening-decisions/export?format=${format}`;
}

/** The studies included in the review, at the last screening stage reached (full text once it
 *  has a vote, else title and abstract), in one of the six formats: the table of included
 *  studies, which the relevant set (the evidence the analyses read) is not. */
export function includedStudiesExportUrl(scenarioId: string, format: RelevantExportFormat): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/included/export?format=${format}`;
}

/** `includedOnly` keeps the studies included at the last screening stage reached, leaving out
 *  the papers above the threshold that nobody has screened: the table of an extraction as a
 *  report gives it. Omitted, the file holds every relevant article, as before. */
export function extractionExportUrl(scenarioId: string, format: "xlsx" | "csv",
                                    includedOnly = false): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/extraction/export?format=${format}`
    + (includedOnly ? "&included_only=true" : "");
}

/** Which papers of an item a file lists: those that report it, those that do not, or every
 *  extracted paper with a Y/N column. */
export type ItemExportWhich = "reports" | "missing" | "both";

/** The papers behind a card of "What the papers report" (`item`: a coverage key, or `all` for
 *  one sheet per item), over every relevant extracted paper, never the page on screen. */
export function extractionItemExportUrl(
  scenarioId: string, item: string, which: ItemExportWhich, format: "xlsx" | "csv",
): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/extraction/coverage/export`
    + `?item=${encodeURIComponent(item)}&which=${which}&format=${format}`;
}

export interface ReviewSummary {
  scenario_id: string;
  n_observations: number;
  counts: Record<ReviewStatus, number>;
  n_reviewed: number;
  share_reviewed: number;
  reviewers: { reviewer: string; n_decisions: number }[];
  agreement: { reviewers: [string, string]; n_common: number; observed: number | null; kappa: number | null }[];
  n_stale_decisions: number;
}

export async function fetchReviewSummary(scenarioId: string): Promise<ReviewSummary> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/review/summary`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Accept, edit or reject one observation as `reviewer`; status "clear" removes that reviewer's decision. */
export async function reviewObservation(
  scenarioId: string, articleId: number,
  body: { obs_key: string; reviewer: string; status: "accepted" | "edited" | "rejected" | "clear";
          edits?: Record<string, unknown>; note?: string },
): Promise<{ observation: ExtractionObservation }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/extraction/review`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  if (!r.ok) {
    throw await fail(r);
  }
  return r.json();
}

export async function reviewBulk(
  scenarioId: string, articleId: number, reviewer: string, status: "accepted" | "rejected",
): Promise<{ n_recorded: number; n_skipped: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/extraction/review/bulk`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ reviewer, status, verified_only: true }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export function extractionReportUrl(scenarioId: string, format: "pdf" | "docx" | "md", lang: string): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/extraction/report?format=${format}&lang=${lang.toLowerCase().startsWith("fr") ? "fr" : "en"}`;
}

/** The annotated dataset; `unreviewed` adds the rows nobody has reviewed yet. */
export function extractionDatasetUrl(scenarioId: string, unreviewed = false): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/extraction/dataset${unreviewed ? "?include_unreviewed=true" : ""}`;
}

// ─── The paper's text around a quote ───
export interface TextWindow {
  article_id: number;
  title: string;
  source: "fulltext" | "abstract";
  text_truncated: boolean;
  n_chars: number;
  found: boolean;
  partial: boolean;
  start: number;
  end: number;
  window_start: number;
  window_end: number;
  before: string;
  match: string;
  after: string;
}

export async function fetchTextWindow(scenarioId: string, articleId: number, quote: string, context = 700): Promise<TextWindow> {
  const q = `quote=${encodeURIComponent(quote.slice(0, 600))}&context=${context}`;
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/text?${q}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Where the evidence comes from (country and NUTS region of each study) ───
export interface GeoRegion { code: string; name: string; n_papers: number }
export interface GeoCountry {
  iso2: string;
  name: string;
  nuts0: string | null;
  n_papers: number;
  n_rows: number;
  regions: GeoRegion[];
}
/** Why a place resolves to no country; the last is the one worth fixing in the table. */
export type GeoUnresolvedReason = "no_place" | "several_countries" | "multi_country_area" | "not_recognised";
export interface GeographyResponse {
  scenario_id: string;
  n_papers: number;
  n_resolved: number;
  n_unresolved: number;
  /** En Europe au sens NUTS, pays nommable ou pas (« Europe », plusieurs pays à la fois). */
  n_in_europe?: number;
  n_in_europe_without_country?: number;
  n_several_countries: number;
  unresolved_by_reason: Record<GeoUnresolvedReason, number>;
  nuts_source: "builtin" | "loaded";
  countries: GeoCountry[];
  unresolved: { location: string; n: number; reason: GeoUnresolvedReason }[];
}

export async function fetchGeography(scenarioId: string): Promise<GeographyResponse> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/geography`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchNutsStatus(): Promise<{ source: "builtin" | "loaded"; n_regions: number; note: string }> {
  const r = await safeFetch(`${API_BASE_URL}/geo/nuts/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function importNutsCsv(csv: string): Promise<{ loaded: number; by_level: Record<string, number>; countries: number }> {
  const r = await safeFetch(`${API_BASE_URL}/geo/nuts/import`, {
    method: "POST", headers: authHeaders({ "Content-Type": "text/csv" }), body: csv,
  });
  if (!r.ok) {
    throw await fail(r);
  }
  return r.json();
}

// ─── Pooled estimates (random-effects meta-analysis of what the studies report) ───
export interface PooledStudy {
  article_id: number;
  title: string | null;
  year: number | null;
  first_author: string;
  x: number;
  n: number;
  review_status: string;
  /** Retracted, under an expression of concern or corrected: pooled all the same. */
  notice?: ArticleNotice["kind"] | null;
  p?: number;
  or?: number;
  ci_low?: number;
  ci_high?: number;
  weight_pct?: number;
  x1?: number; n1?: number; x2?: number; n2?: number;
  /** The row gives the composition of the paper's sample (142 men among 225 people), not a
   *  group with its cases: the paper counts the group's other labels out of the same total. */
  composition?: boolean;
}

export interface Heterogeneity {
  Q: number; df: number; p: number; I2: number; tau2: number;
  band: "low" | "moderate" | "substantial" | "considerable";
}

/** One way the papers wrote a disease, and how many studies of a pool wrote it so. */
export interface DiseaseSpelling {
  spelling: string;
  n: number;
}

export interface PooledGroup {
  sheet: string;
  group: string;
  label: string;
  /** The disease the studies are pooled within, one name however the papers spell it
   *  (api/diseases.py): "A(H5N1)", "A(H7N9) LPAI", "covid 19", "(not stated)". Null when
   *  diseases are merged on request. */
  disease: string | null;
  /** The spellings merged under `disease`, most frequent first. */
  disease_spellings?: DiseaseSpelling[];
  label_path: string | null;
  /** WHAT the studies of this pool count (api/codebook.py, the review's outcome
   *  vocabulary): `death`, `seropositive`, a label the model proposed, or null for rows read
   *  before the outcome was asked. Two outcomes are never pooled together. */
  outcome?: string | null;
  outcome_display?: string | null;
  /** The words the papers used for that outcome. */
  outcome_as_written?: string[];
  /** This pool is the make-up of the samples (142 men among 225 people), not a rate: the two
   *  are separate pools. */
  composition?: boolean;
  /** Rows of another report of one of these studies, folded into it (a reviewer marked the
   *  pair a companion report): a study counts once. */
  k_companion_reports?: number;
  /** The codebook's own name for the group and the value ("Sex or gender > Male"),
   *  beside the keys the pooling groups by. Display only. */
  label_display?: string | null;
  group_display?: string | null;
  mapped: boolean;
  k: number;
  n_total: number;
  events_total: number;
  /** How many of the k studies give the composition of their sample. Since the pools are
   *  split by kind, it is either 0 or all of them. */
  k_composition?: number;
  pooled: { p: number; ci_low: number; ci_high: number; pi_low: number | null; pi_high: number | null } | null;
  heterogeneity: Heterogeneity | null;
  reason: string | null;
  studies: PooledStudy[];
}

export interface PooledComparison {
  sheet: string;
  group: string;
  disease: string | null;
  /** The outcome both labels are counted for; null for rows read before it was asked. */
  outcome?: string | null;
  outcome_display?: string | null;
  disease_spellings?: DiseaseSpelling[];
  a: string;
  b: string;
  /** The two labels as the codebook names them. Display only. */
  a_display?: string | null;
  b_display?: string | null;
  group_display?: string | null;
  k: number;
  /** Papers reporting both labels that were left out because a row gives the composition of
   *  their sample: 142 men and 81 women among 225 people are not two groups with cases. */
  excluded_composition?: number;
  pooled: { or: number; ci_low: number; ci_high: number; pi_low: number | null; pi_high: number | null };
  heterogeneity: Heterogeneity;
  studies: PooledStudy[];
}

export interface AnalysisSettings {
  reviewed_only: boolean;
  verified_only: boolean;
  split_disease: boolean;
  min_studies: number;
  /** What the review asks of its studies, which decides the risk-of-bias tool. */
  rob_question_kind?: RobQuestionKind;
  /** The review reports Newcastle-Ottawa on its cohort and case-control studies. */
  rob_prefer_nos?: boolean;
  updated_at?: string | null;
  updated_by?: string | null;
}

export interface PooledResponse {
  scenario_id: string;
  filters: { reviewed_only: boolean; verified_only: boolean; split_disease: boolean; min_studies: number };
  /** The settings stored on the review: what the evidence brief, the extraction report and
   *  the exports compute with. `settings_used` says this reading used them unchanged. */
  settings?: AnalysisSettings;
  settings_used?: boolean;
  /** Pools whose rows were read before the outcome was asked of the extraction. */
  groups_without_outcome?: number;
  /** Pools that give the make-up of the samples rather than a rate. */
  groups_composition?: number;
  /** Rows folded into another report of the same study. */
  companion_rows_dropped?: number;
  n_rows_used: number;
  n_duplicate_rows_dropped: number;
  /** Rows left out of every estimate, by reason; `composition` counts PAIRS of rows left out of
   *  the odds ratios only (their rows still count, marked, in the proportions). */
  excluded: Record<string, number>;
  pooled: PooledGroup[];
  comparisons: PooledComparison[];
  /** What EXISTS, beside what is served. The lists are capped (120 groups, 40
   *  comparisons) and the panel used to count its "too few studies" line on the capped
   *  list: it said 120 where there were 306, and the CSV carried only the 120. */
  groups_total?: number;
  groups_returned?: number;
  groups_truncated?: boolean;
  groups_too_few_studies?: number;
  comparisons_total?: number;
  comparisons_returned?: number;
  comparisons_truncated?: boolean;
  /** Comparisons computed but not listed because their group already lists `caps.pairs_per_group`. */
  comparisons_over_group_cap?: number;
  caps?: { groups: number; comparisons: number; pairs_per_group: number };
}

/** The analysis settings stored on the review (one place for the panel, the brief, the
 *  report and the exports). */
export async function fetchAnalysisSettings(scenarioId: string): Promise<{ settings: AnalysisSettings; defaults: AnalysisSettings }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/analysis/settings`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function saveAnalysisSettings(
  scenarioId: string,
  o: { reviewedOnly: boolean; verifiedOnly: boolean; splitDisease: boolean; minStudies: number;
       robQuestionKind?: RobQuestionKind; robPreferNos?: boolean },
): Promise<{ settings: AnalysisSettings }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/analysis/settings`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      reviewed_only: o.reviewedOnly, verified_only: o.verifiedOnly,
      split_disease: o.splitDisease, min_studies: o.minStudies,
      ...(o.robQuestionKind ? { rob_question_kind: o.robQuestionKind } : {}),
      ...(o.robPreferNos === undefined ? {} : { rob_prefer_nos: o.robPreferNos }),
    }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchPooled(
  scenarioId: string,
  o: { reviewedOnly: boolean; verifiedOnly: boolean; splitDisease: boolean; minStudies?: number },
): Promise<PooledResponse> {
  const q = `reviewed_only=${o.reviewedOnly}&verified_only=${o.verifiedOnly}&split_disease=${o.splitDisease}`
    + (o.minStudies ? `&min_studies=${o.minStudies}` : "");
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/extraction/pooled?${q}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The CSV of EVERY label and EVERY comparison, with the panel's filters (the panel lists a capped page). */
export function pooledExportUrl(
  scenarioId: string,
  o: { reviewedOnly: boolean; verifiedOnly: boolean; splitDisease: boolean; minStudies?: number },
): string {
  const q = `reviewed_only=${o.reviewedOnly}&verified_only=${o.verifiedOnly}&split_disease=${o.splitDisease}`
    + (o.minStudies ? `&min_studies=${o.minStudies}` : "");
  return `${scenarioBase(scenarioId)}/${scenarioId}/extraction/pooled/export?${q}`;
}

// ─── Label codebook (hierarchy per extraction sheet, applied when the labels are read) ───
export interface CodebookNode {
  sheet: string;
  l1: string;
  l2: string | null;
  l3: string | null;
  synonyms: string[];
  label_en: string | null;
  label_fr: string | null;
}

export interface CodebookResponse {
  scenario_id: string;
  source: "default" | "custom";
  n_nodes: number;
  nodes: CodebookNode[];
}

export interface UnmappedLabel {
  sheet: string;
  group: string | null;
  covariate: string | null;
  n_rows: number;
  n_articles: number;
  l1: string | null;
}

export interface UnmappedResponse {
  scenario_id: string;
  rows_mapped: number;
  rows_unmapped: number;
  n_distinct_unmapped: number;
  /** Where this page starts in the full list (most frequent first). */
  offset?: number;
  unmapped: UnmappedLabel[];
}

export async function fetchCodebook(scenarioId: string): Promise<CodebookResponse> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

async function fetchUnmappedLabels(scenarioId: string, top = 50, offset = 0): Promise<UnmappedResponse> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook/unmapped?top=${top}&offset=${offset}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The first `n` unmapped labels, in pages the server accepts (500 at most each), so a
 *  "show more" can reach every one of them. */
export async function fetchUnmappedLabelsUpTo(scenarioId: string, n: number): Promise<UnmappedResponse> {
  const first = await fetchUnmappedLabels(scenarioId, Math.min(500, Math.max(1, n)), 0);
  const all = [...first.unmapped];
  while (all.length < Math.min(n, first.n_distinct_unmapped)) {
    const page = await fetchUnmappedLabels(scenarioId, Math.min(500, n - all.length), all.length);
    if (!page.unmapped.length) break;
    all.push(...page.unmapped);
  }
  return { ...first, unmapped: all };
}

export async function addCodebookSynonym(
  scenarioId: string, body: { sheet: string; l1: string; l2: string | null; label: string },
): Promise<void> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook/synonym`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  if (!r.ok) {
    // A node full of synonyms refuses a new one and says why: the reason is shown, not a bare status.
    throw await fail(r);
  }
}

export async function importCodebookCsv(scenarioId: string, csv: string): Promise<{ n_nodes: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook/import`, {
    method: "POST", headers: authHeaders({ "Content-Type": "text/csv" }), body: csv,
  });
  if (!r.ok) {
    throw await fail(r);
  }
  return r.json();
}

export async function resetCodebook(scenarioId: string): Promise<void> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook`, {
    method: "DELETE", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
}

export function codebookExportUrl(scenarioId: string): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/codebook/export`;
}

// ─── Evidence Brief ───────────────────────────────────────────────────────────
export interface EvidenceBriefData {
  scenario_id: string;
  generated_at: string;
  /** Served from the cache the pipeline fills, rather than recomputed on opening the
   *  tab (six aggregates over the whole corpus: ten to fourteen seconds). */
  cached?: boolean;
  cached_at?: string | null;
  corpus_stats: {
    total: number;
    duplicates: number;
    with_pico: number;
    with_fulltext: number;
    relevant?: number;
    relevant_with_pico?: number;
    relevant_with_fulltext?: number;
    threshold?: number;
    included: number;
    excluded: number;
    pending: number;
    year_min: number | null;
    year_max: number | null;
    avg_citations: number | null;
    max_citations: number | null;
    /** Sur combien d'articles la moyenne porte : peu de sources en renvoient un. */
    citations_known?: number;
    pico_coverage_pct: number;
  };
  double_blind_stats: {
    reviewer_1_done: number;
    reviewer_2_done: number;
    both_done: number;
    agreements: number;
    conflicts: number;
  };
  top_articles: Array<{
    id: number;
    title: string;
    year: number | null;
    journal: string | null;
    authors: string | null;
    doi: string | null;
    study_design: string | null;
    citation_count: number | null;
    screening_status: string | null;
    quality_score: number | null;
    similarity_score: number | null;
    abstract_excerpt: string;
    pico_summary: {
      population: string;
      intervention: string;
      outcome: string;
      key_finding: string;
    } | null;
  }>;
  pico_table: Array<{
    id: number;
    title: string;
    year: number | null;
    journal: string | null;
    citation_count: number | null;
    study_design: string;
    screening_status: string | null;
    similarity_score: number | null;
    pico: {
      population: string;
      intervention: string;
      comparator: string;
      outcome: string;
      study_design: string;
      key_finding: string;
      limitations: string;
      evidence_level: string;
    };
  }>;
  study_design_distribution: Array<{ design: string; design_en?: string; count: number }>;
  year_distribution: Array<{ year: number; count: number }>;
  source_distribution: Array<{ source: string; count: number }>;
  evidence_level_distribution: Array<{ level: string; level_en?: string; count: number }>;
}

/** The corpus portrait, from its cache when its fingerprint still holds. `refresh`
 *  recounts it now: free SQL, a few seconds on the largest corpora. */
export async function fetchEvidenceBrief(scenarioId: string, opts: { refresh?: boolean } = {}): Promise<EvidenceBriefData> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/evidence-brief${opts.refresh ? "?refresh=true" : ""}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Knowledge Graph (co-citations / similarité cosinus) ─────────────────────

export interface KGNode {
  id: number;
  title: string;
  year: number | null;
  journal: string | null;
  design: string;
  quality: number;
  /** The article's cluster in the Clusters tab; -1: in no group (unclustered, not reached
   *  by the clustering, or the only drawn article of its cluster). */
  cluster: number;
  /** Links of the article at the requested k. */
  degree: number;
  /** Weighted degree: the sum of the cosines of its links. */
  strength?: number;
  /** Position in the unit square, from the server's force layout of the links. */
  x?: number;
  y?: number;
  doi?: string | null;
  pmid?: string | null;
  /** The decision in this review, read when the graph is served. */
  screening_status?: string | null;
}

export interface KGEdge {
  source: number;
  target: number;
  weight: number;
}

export interface KGCluster {
  id: number;
  size: number;
  /** The cluster's name in the Clusters tab ("Cluster 3"). */
  name?: string | null;
  /** Its key words in the Clusters tab. */
  label?: string;
  years: number[];
  designs: string[];
  top_articles: string[];
}

export interface KnowledgeGraphData {
  /** Quand ce résultat a été construit, et si le corpus a bougé depuis. Un résultat payé
   *  n'est plus effacé par un mouvement du corpus : il est servi, daté, et l'écran dit
   *  qu'il décrit l'ensemble d'avant. */
  built_at?: string | null;
  stale?: boolean;
  corpus_moved_at?: string | null;
  scenario_id: string;
  n_nodes: number;
  n_edges: number;
  n_clusters: number;
  /** Relevant articles that can be drawn (an abstract and an embedding); n_nodes can be a subset. */
  n_total?: number;
  /** Every relevant article, and those the graph cannot draw (no abstract or no
   *  embedding: `n_included_not_drawable` of them were included by hand), and those the
   *  `max_nodes` cap left out (`n_capped`). Absent from a graph of before. */
  n_relevant?: number;
  n_not_drawable?: number;
  n_included_not_drawable?: number;
  n_capped?: number;
  max_nodes?: number | null;
  /** Links per article: each article is linked to its k nearest neighbours (k_max: the bound). */
  k?: number;
  k_max?: number;
  /** A floor on the links' cosine (0: none). */
  min_similarity: number;
  /** "force" when the positions come from the server's layout. */
  layout?: string;
  n_ungrouped?: number;
  /** The most connected articles by weighted degree, most first. */
  hubs?: number[];
  /** Where the groups come from: the Clusters tab's cache, or nowhere yet. */
  groups?: { source: "clustering" | null; stale: boolean; built_at: string | null };
  nodes: KGNode[];
  edges: KGEdge[];
  clusters: KGCluster[];
}

// ─── Concept map (typed concepts, co-occurrence links, articles behind each) ──

export type ConceptType =
  | "pathogen" | "vector" | "host" | "population" | "exposure" | "intervention"
  | "outcome" | "method" | "place" | "design" | "setting" | "topic";

export interface ConceptNode {
  id: number;
  type: ConceptType;
  /** Canonical labels in both interface languages; a place carries its ISO2 code. */
  label: { en: string; fr: string };
  /** Articles citing the concept (all of them), and those of the corpus's latest year. */
  count: number;
  new_count: number;
  /** Up to 40 article ids, most relevant first (keys of `articles`). */
  articles: number[];
  /** How many `articles` the payload actually carries. Below `count` on a frequent
   *  concept: the panel says so rather than showing 40 under a header announcing 1200. */
  articles_listed?: number;
}

export interface ConceptEdge {
  source: number;
  target: number;
  /** Number of articles citing both concepts. */
  weight: number;
  /** Up to 20 of them; `articles_listed` says how many the payload carries. */
  articles: number[];
  articles_listed?: number;
}

export interface ConceptArticle {
  t: string;
  y: number | null;
  q: number;
  doi: string | null;
  pmid: string | null;
}

export interface ConceptGraphData {
  /** Quand ce résultat a été construit, et si le corpus a bougé depuis. Un résultat payé
   *  n'est plus effacé par un mouvement du corpus : il est servi, daté, et l'écran dit
   *  qu'il décrit l'ensemble d'avant. */
  built_at?: string | null;
  stale?: boolean;
  corpus_moved_at?: string | null;
  kind: "concepts";
  version: number;
  scenario_id: string;
  n_articles: number;
  n_total: number;
  /** What the map does NOT draw: the server's node cap, the minimum number of articles
   *  of a drawn node, the number of distinct concepts in the full index, and per type how
   *  many concepts are cited by how many articles ({type: {articles: concepts}}). Absent
   *  from a map cached before they existed. */
  max_nodes?: number;
  min_count?: number;
  concepts_total?: number;
  concept_counts?: Partial<Record<ConceptType, Record<string, number>>>;
  n_with_concepts: number;
  /** Relevant articles a pass can still annotate. Reading the map never starts the pass. */
  n_missing_concepts: number;
  /** Relevant articles no pass can annotate: given up after three failed attempts
   *  (`n_concepts_given_up`, which can be tried again) or without any text (`n_without_text`). */
  n_unannotatable?: number;
  n_concepts_given_up?: number;
  n_without_text?: number;
  /** The last annotation pass in this server process: paused when the provider was unavailable. */
  annotation?: { status: "done" | "paused"; reason: string | null; annotated: number; charged: number; pending: number } | null;
  /** The annotation someone asked for and that is not finished: it survives a restart and
   *  resumes by itself (`resume_at`, null meaning at the server's next look) until nothing
   *  is left, or gives up after several resumes that annotated nothing (`gave_up`). */
  request?: ConceptRequest | null;
  source: "llm" | "structured";
  /** True while the API normalises the missing concepts with the LLM; re-fetch later. */
  enriching?: boolean;
  latest_year: number | null;
  types: { type: ConceptType; count: number }[];
  nodes: ConceptNode[];
  edges: ConceptEdge[];
  /** Documented chains (subject, exposure or intervention, outcome) and up to 20 of their
   *  papers; absent from a map cached before they carried them. */
  triples: { nodes: number[]; count: number; articles?: number[]; articles_listed?: number }[];
  gaps: { nodes: number[]; expected: number }[];
  articles: Record<string, ConceptArticle>;
}

export interface ConceptRequest {
  requested_at: string | null;
  stop: string | null;
  reason: string | null;
  resume_at: string | null;
  remaining: number | null;
  resumes: number;
  gave_up: boolean;
}

/** What a study card counts: the closed list of api/pico_map.py `SAMPLE_UNITS`. */
export type SampleUnit =
  | "participants" | "patients" | "animals" | "samples" | "households" | "facilities" | "studies"
  | "other" | "not_stated";

/** The study card of a review (api/study_card.py, api/digest.py `study_card_digest`): where, when
 *  and on how many units the data of its relevant papers were collected, counted in SQL over
 *  ALL of them, and how many carry their card. */
export interface StudyCardData {
  scenario_id: string;
  complete: boolean;
  error?: string | null;
  n_relevant: number;
  n_with_pico: number;
  n_with_card: number;
  n_pending: number;
  n_given_up: number;
  n_without_pico: number;
  n_no_country?: number;
  n_multi_country?: number;
  n_with_region?: number;
  n_with_period?: number;
  period_min?: number | null;
  period_max?: number | null;
  n_with_size?: number;
  countries_total?: number;
  by_country?: { value: string; n: number }[];
  regions_total?: number;
  by_region?: { value: string; country: string | null; n: number }[];
  by_decade?: { value: number; n: number }[];
  by_unit?: { value: SampleUnit; n: number; p25: number | null; median: number | null; p75: number | null;
              min: number | null; max: number | null }[];
  /** Since the card's version 2: how many cards carry the setting, the funding and the risk of
   *  bias, and what they say (closed words, api/pico_map.py SETTINGS, FUNDING_SOURCES, BIAS_RISKS). */
  n_with_appraisal?: number;
  by_setting?: { value: string; n: number }[];
  by_funding?: { value: string; n: number }[];
  by_bias_risk?: { value: string; n: number }[];
  running: boolean;
  job: { total: number; done: number; failed: number; transient: number; skipped: number; paused: string | null } | null;
  request: ConceptRequest | null;
  max_articles: number;
}

export async function fetchStudyCard(scenarioId: string): Promise<StudyCardData> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/study-card`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Read the card of every relevant paper whose PICO has none: in the background, the request
 *  kept and carried to its end. */
export async function startStudyCard(scenarioId: string): Promise<{ status: string; n_relevant?: number; n_pending?: number }> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/study-card/run`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchConceptGraph(scenarioId: string, refresh = false): Promise<ConceptGraphData> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/concept-graph${refresh ? "?refresh=true" : ""}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Starts the concept annotation of the relevant articles that have none (needs the admin key).
 *  `status`: started, running, no_llm, or paused with a `reason` (switch, budget, quota breaker).
 *  `retryGivenUp` first gives back their attempts to the articles left alone after three failures. */
export async function startConceptAnnotation(
  scenarioId: string, retryGivenUp = false,
): Promise<{ status: string; reason?: string; n_reset?: number; request?: ConceptRequest | null }> {
  const q = retryGivenUp ? "?retry_given_up=true" : "";
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/concept-graph/annotate${q}`, {
    method: "POST", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The article similarity graph: each article linked to its `k` nearest neighbours. Every k
 *  is served from the same cached graph, so the positions do not move from one to the next. */
export async function fetchKnowledgeGraph(
  scenarioId: string,
  maxNodes = 400,
  k = 5,
): Promise<KnowledgeGraphData> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/knowledge-graph?max_nodes=${maxNodes}&k=${k}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Neighbours (api/neighbours.py) ──────────────────────────────────────────
// The 12 nearest articles of each article of a scenario, computed exactly on the server and
// read four ways: near-duplicates, possibly missed papers, outliers, one article's
// neighbours. The first three answer `{status: "computing"}` while the server computes the
// graph (the screen polls), and say what the graph covers. These routes are registered under
// /user-scenarios, the prefix of every scenario.

/** An article as the neighbour lists show it. */
export interface NeighbourArticle {
  id: number;
  title: string;
  year: number | null;
  journal: string | null;
  doi: string | null;
  pmid: string | null;
  url: string | null;
  /** The review's decision: included, excluded or pending. */
  status: string;
  reason: string | null;
  /** The cosine against the scenario's question. */
  similarity_score: number | null;
  /** Above the threshold or included by hand, never excluded. */
  relevant: boolean;
}

/** What a neighbours graph covers. */
export interface NeighbourGraphInfo {
  scope: "corpus" | "relevant";
  k: number;
  /** Articles per graph (0: no cap). */
  cap: number;
  n_total: number;
  n_without_embedding: number;
  n_articles: number;
  n_beyond_cap: number;
  n_degenerate?: number;
  built_at?: string | null;
  duration_ms?: number | null;
}

/** The answer while the server computes the graph, or when it failed. */
export interface NeighboursPending {
  status: "computing" | "error";
  graph: NeighbourGraphInfo;
  progress: { done: number; total: number | null };
  error?: string;
}

export type DuplicateDecision = "same_record" | "companion" | "distinct";

export interface DuplicatePair {
  a: NeighbourArticle;
  b: NeighbourArticle;
  similarity: number;
  decision: DuplicateDecision | null;
  kept_id: number | null;
  decided_at: string | null;
}

export interface NeighbourDuplicates {
  status: "ready";
  graph: NeighbourGraphInfo;
  min_similarity: number;
  n_pairs: number;
  n_undecided: number;
  /** Pairs judged in this scenario, at any similarity: what the export holds. */
  n_decisions: number;
  limit: number;
  pairs: DuplicatePair[];
}

export interface NeighbourRef { id: number; title: string; status: string; similarity?: number | null }

export interface MissedCandidate extends NeighbourArticle {
  /** The similarity to the nearest included (or relevant) article. */
  similarity: number;
  nearest: NeighbourRef;
}

export interface NeighbourMissed {
  status: "ready";
  graph: NeighbourGraphInfo;
  limit: number;
  targets: { mode: "included" | "relevant"; n: number; n_included: number;
             reason: null | "none_included" | "included_without_embedding" };
  n_candidates: number;
  n_linked: number;
  candidates: MissedCandidate[];
}

export interface OutlierArticle extends NeighbourArticle {
  mean_similarity: number;
  k_used: number;
  nearest: NeighbourRef | null;
}

export interface NeighbourOutliers {
  status: "ready";
  graph: NeighbourGraphInfo;
  limit: number;
  n_scored: number;
  median_mean_similarity: number | null;
  outliers: OutlierArticle[];
}

export interface ArticleNeighbour extends NeighbourArticle { similarity: number; rank: number }

export interface ArticleNeighbours {
  status: "ready";
  k: number;
  article: NeighbourArticle;
  no_embedding: boolean;
  n_compared: number;
  n_without_embedding: number;
  neighbours: ArticleNeighbour[];
}

const neighboursBase = (scenarioId: string) =>
  `${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/neighbours`;

/** The other records of the review with the same title (api/neighbours.py), for the queue. */
export async function fetchSameTitle(
  scenarioId: string, articleId: number,
): Promise<{ total: number; records: Array<NeighbourArticle & { ref: string }> }> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/articles/${articleId}/same-title`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchNeighbourDuplicates(
  scenarioId: string, minSimilarity = 0.95,
): Promise<NeighbourDuplicates | NeighboursPending> {
  const r = await safeFetch(`${neighboursBase(scenarioId)}/duplicates?min_similarity=${minSimilarity}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchNeighbourMissed(
  scenarioId: string, limit = 100,
): Promise<NeighbourMissed | NeighboursPending> {
  const r = await safeFetch(`${neighboursBase(scenarioId)}/missed?limit=${limit}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchNeighbourOutliers(
  scenarioId: string, limit = 100,
): Promise<NeighbourOutliers | NeighboursPending> {
  const r = await safeFetch(`${neighboursBase(scenarioId)}/outliers?limit=${limit}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchArticleNeighbours(scenarioId: string, documentId: number): Promise<ArticleNeighbours> {
  const r = await safeFetch(`${neighboursBase(scenarioId)}/article/${documentId}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** A reviewer's word on a pair of near-duplicates; `undecided` takes it back. "Same record"
 *  excludes the record not kept (`keepId`) with the reason "duplicate". */
export async function decideDuplicatePair(
  scenarioId: string, documentId: number, otherId: number,
  decision: DuplicateDecision | "undecided", keepId?: number,
): Promise<{ decision: DuplicateDecision | null; kept_id: number | null; statuses: Record<string, string> }> {
  const body: Record<string, unknown> = { document_id: documentId, other_id: otherId, decision };
  if (keepId != null) body.keep_id = keepId;
  const r = await safeFetch(`${neighboursBase(scenarioId)}/duplicates/decision`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Every pair a reviewer judged, as CSV. */
export async function exportDuplicateDecisions(scenarioId: string): Promise<{ blob: Blob; filename: string }> {
  const r = await safeFetch(`${neighboursBase(scenarioId)}/duplicates/export`, undefined, { timeoutMs: 0 });
  if (!r.ok) throw await fail(r);
  const m = /filename="?([^";]+)"?/.exec(r.headers.get("Content-Disposition") ?? "");
  return { blob: await r.blob(), filename: m?.[1] ?? "duplicate-pairs.csv" };
}

// ─── Streaming RAG SSE ────────────────────────────────────────────────────────

/** Corpus counts behind an AI answer. `papers_used` is the relevant subset SEARCHED;
 *  `papers_retrieved` is how many of them were pulled in to compose the answer. Neither
 *  is the number of articles the answer QUOTES, which nothing measures: the field used
 *  to be called papers_quoted and the interface, the stored record and the exported
 *  document all presented the retrieval depth as the citation count.
 *  `digest_complete` says whether the answer's figures were backed by the whole-corpus
 *  digest (SQL over every relevant article) rather than by the excerpts alone. */
export interface RagMeta {
  papers_used: number;
  papers_with_fulltext: number;
  /** The two other reading states, exclusive of the first: a full text already carries
   *  the title and the abstract. The three add up to `papers_used`. */
  papers_abstract_only?: number;
  papers_title_only?: number;
  papers_retrieved?: number;
  /** The passages those relevant papers offer to the search (embedded chunks), and the
   *  ones this answer took: one per paper, so `chunks_used` equals `papers_retrieved`. */
  chunks_total?: number;
  chunks_used?: number;
  digest_complete?: boolean;
  threshold: number;
}

export interface RagStreamCallbacks {
  onSources: (sources: ScenarioRagSource[]) => void;
  onToken: (token: string) => void;
  onMeta?: (meta: RagMeta) => void;
  /** The answer reached its length limit and stops mid-way. Sent before `onDone`: the
   *  stream used to end with `done` alone, and a cut answer was archived as complete. */
  onCut?: () => void;
  onDone: () => void;
  onError: (err: string) => void;
}

/** Agreement over one population of double-blind votes, and what that population is. */
export interface KappaStratum {
  n_evaluated: number;
  kappa: number | null;
  po_observed?: number;
  pe_expected?: number;
  /** The Landis and Koch band: almost_perfect, substantial, moderate, fair, slight, none.
   *  Translated by the interface; `interpretation` is the API's French sentence. */
  interpretation_code?: string;
  interpretation: string;
  conflicts: number;
  agreements: Record<string, number>;
  matrix?: Record<string, Record<string, number>>;
  /** What the stratum covers, in words: a kappa must say what it is computed on. */
  covers?: string;
  /** relevant, suggested or audit_sample: the stratum, for the interface to name. */
  covers_code?: string;
}

export interface KappaStats {
  scenario_id: string;
  n_evaluated: number;
  kappa: number | null;
  po_observed: number;
  pe_expected: number;
  interpretation_code?: string;
  interpretation: string;
  conflicts: number;
  agreements: Record<string, number>;
  matrix: Record<string, Record<string, number>>;
  /** The top-level figures are the relevant set's. Each stratum is reported apart: the
   *  relevant set (the machine's selection plus hand inclusions), the model's suggestions
   *  served below the threshold, and the audit sample drawn below the threshold. A pair
   *  belongs to the stratum the queue served it under. */
  covers?: string;
  strata?: { relevant: KappaStratum; suggested?: KappaStratum; audit_sample: KappaStratum };
  /** Size of the below-threshold audit sample (0 = switched off). */
  audit_sample_size?: number;
  /** Pairs left out of the kappa: at least one reviewer said maybe. */
  maybes?: number;
  /** Disagreements still to arbitrate, over every stratum. */
  open_conflicts?: number;
  arbitrated?: number;
  /** Arbitrations made by one of the two reviewers of the pair. */
  arbitrated_by_a_voter?: number;
  /** The two seats, for the review's owner. */
  seats?: { reviewer: 1 | 2; reviewer_code: string | null; released: boolean; held_by_name: string | null }[];
}

/** One event of the screening's journal (api/decision_log.py). */
export interface DecisionEvent {
  id: number;
  document_id: number | null;
  at: string;
  stage: string;
  from_status: string | null;
  to_status: string | null;
  reason: string | null;
  notes: string | null;
  via: string | null;
  by_name: string | null;
}

/** The history of one record's screening, newest first. */
export async function fetchDecisionHistory(scenarioId: string, articleId: number): Promise<DecisionEvent[]> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/decision-log?article_id=${articleId}`);
  if (!r.ok) throw await fail(r);
  return (await r.json()).events;
}

/** What the last search for a full text met. */
export interface FullTextWhy {
  outcome: string | null;
  refused_reason: string | null;
}

/** What LiteRev holds of a record's full text, and what may be supplied (api/fulltext_supply.py). */
export interface FullTextState extends FullTextWhy {
  article_id: number;
  held: boolean;
  source: string | null;
  checked_at: string | null;
  /** Another review holds the article: a text supplied here is theirs too. */
  shared: boolean;
  can_supply: boolean;
  can_replace: boolean;
}

export interface FullTextSupplied {
  stored: boolean;
  /** Why the text does not read as this article: nothing is stored until it is confirmed. */
  to_confirm: string | null;
  replaced?: boolean;
  /** Read from its abstract before: a new reading is offered in the extraction step. */
  reread_offered?: boolean;
}

export async function fetchArticleFullTextState(scenarioId: string, articleId: number): Promise<FullTextState> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/fulltext`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function supplyArticleFullText(scenarioId: string, articleId: number, given: {
  file: File | null; url: string; replace: boolean; confirmed: boolean;
}): Promise<FullTextSupplied> {
  const form = new FormData();
  if (given.file) form.append("file", given.file);
  else form.append("url", given.url);
  form.append("replace", String(given.replace));
  form.append("confirmed", String(given.confirmed));
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/articles/${articleId}/fulltext`, {
    method: "POST", headers: authHeaders(), body: form,
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Frees the seat of a reviewer who no longer screens; their votes stay. */
export async function releaseReviewerSeat(scenarioId: string, reviewer: 1 | 2): Promise<void> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/double-blind/seats/${reviewer}/release`,
                            { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
}

/** A vote. No `reviewer`: the API derives the role from the reviewer code, server side (a
 *  client that picks its own role ends up giving the same one to two people). */
export interface DoubleBlindDecision {
  article_id: number;
  status: "included" | "excluded" | "pending";
  reason?: string;
  reviewer_code: string;
}

export async function submitDoubleBlindDecision(
  scenarioId: string,
  payload: DoubleBlindDecision,
): Promise<{ id: number; agreement: boolean | null; final_status: string | null }> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(
    `${base}/${scenarioId}/double-blind/decision`,
    {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify(payload),
    },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The model trained on this scenario's own decisions (api/learning.py): the queue
 *  follows its `learned_score` once it is trained, and it says what it still expects. */
export interface LearningStatus {
  trained: boolean;
  n_included: number;
  n_excluded: number;
  /** Decisions of each kind needed before the first model is trained. */
  min_per_class?: number;
  n_scored?: number;
  representation?: "embeddings" | "tfidf" | null;
  trained_at?: string | null;
  /** Cross-validated AUC, once there are enough decisions to measure it. */
  cv_auc?: number | null;
  /** Undecided articles of the relevant set, and an ESTIMATE of how many of them would be
   *  included: the scores corrected for the balanced class weights, summed. */
  remaining_relevant?: number;
  expected_relevant_left?: number | null;
  expected_relevant_left_basis?: "estimate_prior_corrected";
  /** Undecided articles below the threshold the model would include, and the first of them. */
  below_threshold_suggested?: number;
  /** Au-dessus du seuil : ce que le modèle garderait, ce qu'il écarterait. */
  above_threshold_suggested?: number;
  above_threshold_rejected?: number;
  /** How many of those the screening queue carries. The rest are in the export: the
   *  model offers 97 suggestions on one corpus and 1,442 on another, and a queue of
   *  1,442 articles the search did not retain is a different review. */
  suggested_in_queue?: number;
  suggested?: Array<{ id: number; title: string; year?: number | null; learned_score?: number | null }>;
}

/** Where the screening of the queue stands, and whether it can stop (api/screening_stop.py). */
export interface ScreeningStop {
  /** `learned`: the queue follows what the decisions taught; `relevance` before that. */
  ordering: "learned" | "relevance";
  min_per_class: number;
  decided: number;
  included: number;
  excluded: number;
  left: number;
  /** The undecided records without an abstract, in a queue of their own. */
  titles_left: number;
  since_last_inclusion: number;
  /** An ESTIMATE of the studies still among the records left. */
  expected_left: number | null;
  recall_target: number;
  confidence: number;
  /** `run`: a long run of exclusions; `statistical`: the recall target held as reached. */
  level: "run" | "statistical" | null;
  one_reviewer: boolean;
}

export async function fetchScreeningStop(scenarioId: string): Promise<ScreeningStop> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/screening-stop`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Stop here: the records left are excluded by the learned ranking, as one batch that
 *  `undoBulkExclusion` puts back. `expected`: the number of records left that was confirmed. */
export async function stopScreening(
  scenarioId: string, expected: number,
): Promise<{ batch_id: number; excluded: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/screening-stop`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ expected }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface DoubleBlindQueue {
  scenario_id: string;
  reviewer: 1 | 2;
  reviewer_code: string;
  remaining: number;
  /** `remaining` split between the relevant set and the below-threshold audit sample. */
  remaining_relevant?: number;
  remaining_audit?: number;
  audit_sample_size?: number;
  /** Of `remaining`, how many came in below the threshold on the model's suggestion. */
  remaining_suggested?: number;
  returned: number;
  /** "learned" once a model trained on this scenario's decisions orders the list. */
  ordering?: "learned" | "relevance";
  learning?: LearningStatus | null;
  articles: Array<{
    id: number;
    title: string;
    abstract?: string | null;
    year?: number | null;
    journal?: string | null;
    doi?: string | null;
    similarity_score?: number | null;
    rerank_score?: number | null;
    /** Probability of inclusion, from the model trained on this scenario's decisions. */
    learned_score?: number | null;
    reviewer_1_status?: string | null;
    reviewer_2_status?: string | null;
    /** Drawn below the threshold to audit the automatic exclusion. */
    audit_sample?: boolean;
    /** Came in from below the relevance threshold because the learned model would include
     *  it: part of the list to screen, marked so a reviewer knows what they are judging. */
    below_threshold?: boolean;
    notice?: ArticleNotice | null;
  }>;
}

/** The articles THIS reviewer has not voted on yet. Until now there was no way to cast
 *  a double-blind vote at all: the panel's only buttons were the arbitration ones, and
 *  the conflicts list can only fill once both reviewers have voted. */
/** Ce que CE relecteur a déjà décidé, du plus récent au plus ancien. */
export interface MyDecision {
  id: number; title: string; year?: number | null; journal?: string | null; doi?: string | null;
  similarity_score?: number | null; rerank_score?: number | null; learned_score?: number | null;
  my_status: string; my_reason?: string | null; kappa_final_status?: string | null;
  decided_at?: string | null; changes?: number; above_threshold?: boolean;
}

export interface MyDecisions {
  scenario_id: string; reviewer: number; reviewer_code: string;
  included: number; excluded: number; total: number; decisions: MyDecision[];
}

export async function fetchMyDoubleBlindDecisions(
  scenarioId: string,
  reviewerCode: string,
  limit = 200,
): Promise<MyDecisions> {
  const base = scenarioBase(scenarioId);
  const qs = new URLSearchParams({ reviewer_code: reviewerCode, limit: String(limit) });
  const r = await safeFetch(`${base}/${scenarioId}/double-blind/decisions?${qs}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Revenir sur sa propre décision. `undecided` la retire et remet l'article dans la file.
 *  La paire est réglée de nouveau aussitôt : `agreement` et `final_status` disent ce
 *  qu'elle décide maintenant (null tant qu'il manque un vote), `screening_status` le
 *  statut de la revue qui en découle (`pending` pour un conflit à arbitrer). */
export async function changeDoubleBlindDecision(
  scenarioId: string,
  payload: { article_id: number; status: "included" | "excluded" | "pending" | "undecided";
             reason?: string | null; reviewer_code: string },
): Promise<{ was: string | null; now: string | null; changes: number;
             arbitration_cleared: boolean; agreement_recomputed: boolean;
             agreement?: boolean | null; final_status?: string | null;
             screening_status?: string | null }> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(`${base}/${scenarioId}/double-blind/decision/change`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchDoubleBlindQueue(
  scenarioId: string,
  reviewerCode: string,
  limit = 25,
): Promise<DoubleBlindQueue> {
  const base = scenarioBase(scenarioId);
  const qs = new URLSearchParams({ reviewer_code: reviewerCode, limit: String(limit) });
  const r = await safeFetch(`${base}/${scenarioId}/double-blind/queue?${qs}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Register a reviewer code on a scenario and get back THE role the server assigns:
 *  first code registered is reviewer 1, second is reviewer 2, a third is refused (409).
 *  The role used to be decided by the browser from a per-tab sessionStorage, so two
 *  reviewers on two machines both became reviewer 1 and the second overwrote the first.
 *  The seat is the key's that registers it; `registered` names the other reviewer's code to
 *  the review's owner only. */
export async function registerDoubleBlindReviewer(
  scenarioId: string,
  reviewerCode: string,
): Promise<{ reviewer: 1 | 2; reviewer_code: string; registered: Record<string, string> }> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(
    `${base}/${scenarioId}/double-blind/register?reviewer_code=${encodeURIComponent(reviewerCode)}`,
    { method: "POST", headers: authHeaders() },
  );
  if (!r.ok) {
    throw await fail(r);
  }
  return r.json();
}

/** Arbitrate a disagreement. This is NOT the decision endpoint: pressing the
 *  arbitration buttons used to rewrite a reviewer's own vote, which manufactured the
 *  agreement the kappa then counted. */
// ─── The full-text stage of the double blind (api/fulltext_stage.py) ─────────
// The records retained at title and abstract, read in full by the same two reviewers, who
// vote again; an exclusion names its reason from a closed list, in the order of the usual
// hierarchy (two exclusions for different reasons keep the first one).
export const FULLTEXT_REASONS = ["wrong_population", "wrong_exposure", "wrong_outcome", "wrong_design",
  "no_full_text", "retracted", "duplicate", "other"] as const;
export type FullTextReason = typeof FULLTEXT_REASONS[number];

/** A record of the full-text queue, with what it takes to read it. Never the other vote. */
export interface FullTextQueueItem {
  id: number;
  title: string;
  abstract: string | null;
  year: number | null;
  journal: string | null;
  doi: string | null;
  pmid: string | null;
  url: string | null;
  oa_url: string | null;
  pmcid: string | null;
  /** LiteRev holds its full text (read from /documents/{id}). */
  fulltext_held: boolean;
  fulltext_outcome?: string | null;
  fulltext_refused_reason?: string | null;
  notice?: ArticleNotice | null;
}

/** A decision taken by a review's only reviewer, which they can correct or withdraw. */
export interface FullTextDecided {
  id: number;
  title: string;
  year: number | null;
  final_status: "included" | "excluded";
  final_reason: string | null;
  final_notes: string | null;
  final_at: string | null;
  final_by_name: string | null;
}

export interface FullTextQueue {
  reviewer: 1 | 2 | null;
  remaining: number;
  articles: FullTextQueueItem[];
  /** Taken while one reviewer screens the review; empty with two. */
  decided?: FullTextDecided[];
}

export interface FullTextKappa extends Omit<KappaStats, "strata" | "audit_sample_size" | "covers"> {
  started: boolean;
  /** No second seat is registered: who reads decides alone, without a code. */
  one_reviewer?: boolean;
  counts: { decided_alone?: number; assessed: number; included: number; excluded: number; awaiting: number; conflicts_open: number;
            excluded_by_reason: { reason: string; articles: number }[] };
}

export interface FullTextConflict {
  id: number;
  title: string;
  reviewer_1_status: string; reviewer_1_reason: string | null; reviewer_1_code: string | null;
  reviewer_1_by_name: string | null;
  reviewer_2_status: string; reviewer_2_reason: string | null; reviewer_2_code: string | null;
  reviewer_2_by_name: string | null;
  final_status: "included" | "excluded" | null;
  final_reason: string | null;
  final_notes?: string | null;
}

const fullTextBase = (scenarioId: string) => `${API_BASE_URL}/user-scenarios/${scenarioId}/double-blind/fulltext`;

/** Without a code: the queue of a review screened by one reviewer. */
export async function fetchFullTextQueue(scenarioId: string, reviewerCode: string, limit = 25): Promise<FullTextQueue> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (reviewerCode) qs.set("reviewer_code", reviewerCode);
  const r = await safeFetch(`${fullTextBase(scenarioId)}/queue?${qs}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchFullTextKappa(scenarioId: string): Promise<FullTextKappa> {
  const r = await safeFetch(`${fullTextBase(scenarioId)}/kappa`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The records both reviewers voted on at full text, for the owner: the disagreements, and the
 *  agreements, whose decision the owner may correct. */
export async function fetchFullTextConflicts(scenarioId: string): Promise<FullTextConflict[]> {
  const r = await safeFetch(`${fullTextBase(scenarioId)}/conflicts?agreed=true`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** A full-text vote, once per reviewer, or a lone reviewer's decision (no code; sent again it
 *  corrects the first, and `undecided` withdraws it); an exclusion names its reason (`reason_text` for "other"). */
export async function submitFullTextVote(scenarioId: string, payload: {
  article_id: number; status: "included" | "excluded" | "undecided"; reviewer_code?: string;
  reason?: FullTextReason; reason_text?: string; notes?: string;
}): Promise<{ agreement: boolean | null; final_status: string | null }> {
  const r = await safeFetch(`${fullTextBase(scenarioId)}/decision`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The arbitration of a full-text conflict, or the correction of what two votes decided; an
 *  exclusion names its reason. */
export async function resolveFullTextConflict(scenarioId: string, articleId: number,
  finalStatus: "included" | "excluded", reason?: FullTextReason, reasonText?: string, notes?: string,
): Promise<{ final_status: string; reason: string | null }> {
  const qs = new URLSearchParams({ article_id: String(articleId), final_status: finalStatus });
  if (reason) qs.set("reason", reason);
  if (reasonText) qs.set("reason_text", reasonText);
  if (notes) qs.set("arbitrator_notes", notes);
  const r = await safeFetch(`${fullTextBase(scenarioId)}/resolve?${qs}`, { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function resolveDoubleBlindConflict(
  scenarioId: string,
  articleId: number,
  finalStatus: "included" | "excluded",
  arbitratorNotes?: string,
): Promise<{ id: number; final_status: string; resolved: boolean }> {
  const base = scenarioBase(scenarioId);
  const qs = new URLSearchParams({ article_id: String(articleId), final_status: finalStatus });
  if (arbitratorNotes) qs.set("arbitrator_notes", arbitratorNotes);
  const r = await safeFetch(`${base}/${scenarioId}/double-blind/resolve?${qs}`,
                            { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchKappaStats(scenarioId: string): Promise<KappaStats> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(
    `${base}/${scenarioId}/double-blind/kappa`,
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchDoubleBlindConflicts(
  scenarioId: string,
): Promise<any[]> {
  const base = scenarioBase(scenarioId);
  const r = await safeFetch(
    `${base}/${scenarioId}/double-blind/conflicts`,
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─────────────────────────────────────────────────────────────────────────────
// USER SCENARIOS : Helpers de routage et CRUD
// ─────────────────────────────────────────────────────────────────────────────

/**
 * The URL prefix of a scenario's routes: `/user-scenarios`, for every scenario. Every scenario
 * is a user scenario: the built-in scenarios of the GESICA catalogue, and the `/gesica` prefix
 * of their routes, were removed on 7 November 2026, and no code tells two kinds of scenario
 * apart by the prefix of an id any more. The argument stays so that each call names the
 * scenario it builds a URL for.
 */
// ─── Risque de biais ──────────────────────────────────────────────────────────

/** What the review asks of its studies: an intervention, an exposure, a prevalence. It
 *  decides which tool appraises each study (`api/rob_tools.choose_tool`). */
export type RobQuestionKind = "intervention" | "exposure" | "prevalence";

export interface RobQuestion { key: string; label: string }
export interface RobDomain { key: string; label: string; questions: RobQuestion[] }
export interface RobTool {
  key: string; name: string; source: string;
  /** Who gives the overall judgement: the tool's algorithm, a count of stars, or the reviewer. */
  overall: "algorithm" | "stars" | "reviewer";
  answers: { key: string; label: string }[];
  judgements: { key: string; label: string }[];
  domains: RobDomain[];
}

/** One answer to one signalling question: what was answered, why, the sentence of the
 *  article behind it, whether that sentence is really in the text, and who answered. */
export interface RobAnswer {
  answer: string; justification?: string; quote?: string;
  quote_verified?: boolean | null; by?: string; was?: string | null;
}
export interface RobDomainJudgement {
  judgement: string; justification?: string; by?: string; validated?: boolean; was?: string | null;
}

export interface RobAssessment {
  article_id: number; tool: string; design?: string | null; status: string;
  answers: Record<string, Record<string, RobAnswer>>;
  domains: Record<string, RobDomainJudgement>;
  /** What the tool's own algorithm gives for the domains as they stand, and the rule it applied. */
  computed: { overall: string | null; complete: boolean; missing: string[]; rule: string;
              stars?: number; max_stars?: number };
  override?: string | null; override_reason?: string | null;
  /** The judgement that stands: the reviewer's override when there is one, else the computed one. */
  overall: string | null; overall_is_override: boolean;
  proposed_by?: string | null; reviewed_by?: string | null; reviewed_at?: string | null;
}

export interface RobStudy {
  article_id: number; title?: string | null; design?: string | null;
  tool: string | null; why: string; status: string; attempts: number;
  assessment: RobAssessment | null;
}

export interface RobView {
  scenario_id: string;
  settings: { question_kind: RobQuestionKind; prefer_nos: boolean };
  studies: RobStudy[];
  tools: RobTool[];
  n_studies?: number; n_with_tool?: number; n_no_tool?: number;
  n_proposed?: number; n_validated?: number; n_pending?: number; n_given_up?: number;
  by_tool?: Record<string, number>;
  running?: boolean;
  job?: { total: number; done: number; failed: number; paused?: string | null } | null;
  request?: { stop?: string | null; reason?: string | null; resume_at?: string | null;
              remaining?: number | null; gave_up?: boolean } | null;
  error?: string | null;
}

export async function fetchRiskOfBias(scenarioId: string): Promise<RobView> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/risk-of-bias`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Reads, in the background, every included study a tool covers and that has no appraisal
 *  yet. A row a reviewer validated is never read again. */
export async function runRiskOfBias(scenarioId: string): Promise<{ status: string; n_pending?: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/risk-of-bias/run`, { method: "POST" });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The reviewer's judgement on one study: answers, domains, an override with its reason, a
 *  change of tool, or `reset` to let the model read it again. */
export async function saveRiskOfBias(
  scenarioId: string, articleId: number,
  body: { tool?: string; answers?: Record<string, Record<string, Partial<RobAnswer>>>;
          domains?: Record<string, { judgement: string; justification?: string }>;
          override?: string | null; override_reason?: string; reset?: boolean },
): Promise<{ article_id: number; assessment: RobAssessment | null }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/risk-of-bias/${articleId}`, {
    method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The whole appraisal as one CSV: every study, every domain, every answer with its quote. */
export function riskOfBiasExportUrl(scenarioId: string): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/risk-of-bias/export`;
}

function scenarioBase(_scenarioId: string): string {
  return `${API_BASE_URL}/user-scenarios`;
}

// ─── Types user-scenarios ─────────────────────────────────────────────────────

export interface UserScenario extends ScenarioCard {
  query: string;
  /** The eligibility criteria the creation wizard asked (api/eligibility.py), or null. */
  eligibility?: Eligibility | null;
  // Multi-facet search: the saved facets and combinator, so that a replay can restore
  // them; absent on single-query searches. The full expression "(A) AND (B)" shown on the
  // card is composed from them (`scenarioQueryText`): the list no longer sends it.
  sub_queries?: SubQuery[] | null;
  combinator?: "union" | "intersection" | null;
  mode: string;
  /** La nature de la question ; absente d'une ancienne réponse, elle vaut tout. */
  kind?: ScenarioKind;
  filters: Record<string, any>;
  result_count: number;
  resultCount: number;           // alias camelCase de result_count
  pinned: boolean;
  created_at: string | null;
  // No `created_ip`: the creator's address is served through the admin key only (the admin
  // monitor, lib/adminMonitor.ts), never with the public scenario.
  is_user_scenario: true;
  populate_status?: string;
  pipeline_status?: string;
  /** Its pipeline or search was cut by a server restart and not relaunched (an existing
   *  scenario): "Rebuild everything" runs it again. */
  pipeline_interrupted?: boolean;
  /** Its paid steps were refused by the daily OpenAI cost ceiling. `pipeline_budget_resume`:
   *  "auto", a new scenario's pipeline resumes on its own the next day; "manual", an existing
   *  one waits to be relaunched. Set by the list of scenarios only. */
  pipeline_budget_paused_at?: string | null;
  pipeline_budget_paused_by?: "ceiling" | "brake" | null;
  pipeline_budget_resume?: "auto" | "manual" | null;
  /** The AI provider refused paid steps of its last pipeline (credit, quota, outage): it resumes
   *  by itself from `pipeline_resume_from` once the provider answers again. List only. */
  pipeline_waiting_provider?: boolean;
  pipeline_resume_from?: string | null;
  /** The folder it is filed in on the dashboard; absent or null outside any folder. */
  folder_id?: string | null;
  /** The scenario this one is a copy of (`duplicateUserScenario`), or null. */
  duplicated_from?: string | null;
  /** Only in the answer of a patch that made a review predictive: what became of the two
   *  steps its pipeline skipped (api/scenarios.py, `start_predictive_steps`). */
  predictive_steps?: PredictiveSteps;
  /** This key's role in the review (api/core.py, `scenario_role`): `owner` for the key that
   *  made it and the master key, `reviewer` or `viewer` for a review shared by invitation.
   *  Absent from a server older than roles: the owner. */
  my_role?: ScenarioRole;
  /** How many people it is shared with (its members, the owner apart). */
  members?: number;
  /** For a review shared with this key: its owner's name. */
  owner_name?: string | null;
}

/** A key's role in one review (api/members.py). */
export type ScenarioRole = "owner" | "reviewer" | "viewer";
export type MemberRole = Exclude<ScenarioRole, "owner">;

/** What a switch from review to predictive did about the variables and model spec and the
 *  recommended actions: each `started`, `already_running`, `present` or `not_started`, or the
 *  whole held (`in_pipeline`, `waiting` for a chosen threshold, `empty`, `error`). */
export interface PredictiveSteps {
  status: "started" | "present" | "in_pipeline" | "waiting" | "empty" | "not_started" | "error";
  variables: string | null;
  actions: string | null;
  reason: string | null;
}

/** A copy, or a scenario a copy was made from: they share their query by design, and neither
 *  stands for the other as the same search run twice. */
export function isCopyRelated(s: UserScenario, all: readonly UserScenario[]): boolean {
  return !!s.duplicated_from || all.some((o) => o.duplicated_from === s.id);
}

/** A scenario the list never hides nor replaces as a repeat of the same search: a copy or its
 *  original, or a search with screening decisions, someone's work. The server keeps both from
 *  its purge of repeated searches (`human_work_sql`). */
export function isKeptApart(s: UserScenario, all: readonly UserScenario[]): boolean {
  return isCopyRelated(s, all) || (s.included_count ?? 0) + (s.excluded_count ?? 0) > 0;
}

/** One facet of a multi-query search: a boolean or natural-language sub-query. */
export interface SubQuery {
  // "auto" = let the backend detect boolean vs natural from syntax (default);
  // "boolean"/"natural" = explicit user override.
  kind: "boolean" | "natural" | "auto";
  text: string;
  // Per-facet combine operator vs the running result, folded LEFT-TO-RIGHT:
  // "or" = union, "and" = intersection. Omitted ⇒ the backend uses the global
  // `combinator` for this facet. The main query (facet 0) is the base, no op.
  op?: "and" | "or";
}

export interface FacetPreview {
  kind: "boolean" | "natural";   // resolved kind (auto → detected)
  text: string;
  boolean: string;               // the boolean actually matched (natural → translated)
  count: number;                 // lexical matches in the indexed library
  op?: "and" | "or" | null;      // per-facet operator echoed back (null for the main facet / unset)
}

export interface FacetPreviewResponse {
  facets: FacetPreview[];
  union: number;
  intersection: number;
  combined: number;
  combinator: "union" | "intersection";
}

export interface UserScenarioCreatePayload {
  name: string;
  query: string;
  mode: string;
  filters: Record<string, any>;
  result_count?: number;
  pinned?: boolean;
  search_strategy?: SearchStrategy | null;
  // Multi-sub-query search: ≥2 facets combined by `combinator` (union = OR,
  // intersection = AND). Omitted for a normal single-query search.
  sub_queries?: SubQuery[];
  combinator?: "union" | "intersection";
  /** The sentence the two relevance scores will judge on, as the search screen proposed
   *  it and as the user may have rewritten it. Set only on a NEW scenario: an existing one
   *  returned by the upsert keeps its own, which is what protects a review under way. */
  scoring_question?: string | null;
  scoring_question_by?: "model" | "reviewer";
  /** The nature of a NEW scenario; absent, the server makes it a literature review (since
   *  6 November 2026). A scenario the creation finds and returns keeps its own. */
  kind?: ScenarioKind;
  /** The eligibility criteria of the creation wizard (lib/eligibility.ts), or null. */
  eligibility?: Eligibility | null;
}

/** What the search of a review not yet created would find in PubMed (`POST /search/estimate`):
 *  `pubmed` is null, with `pubmed_error` saying why, when PubMed did not answer. */
export interface SearchEstimate {
  pubmed: number | null;
  pubmed_error: string | null;
  /** What Europe PMC, its preprints and OpenAlex announce for the query the search sends
   *  them. `count` null: `parts` (the search sends several queries) or `failed`. */
  others?: { source: "EuropePMC" | "Preprints" | "OpenAlex"; count: number | null; reason: "parts" | "failed" | null }[];
  per_source: number;
  budget_s: number;
  /** The relevant articles to expect, all databases together: 8 past searches in 10 fell in
   *  such a range. `complete` false: a database could not be counted. Null: nothing to go by. */
  relevant: { low: number; high: number; complete: boolean } | null;
  /** How many relevant articles a pipeline gets through a minute, their full texts included. */
  read_per_minute: number;
  /** Above this many relevant articles, nothing is read before a threshold is chosen. */
  auto_read_max: number;
}

/** The PubMed count of a strategy, the very term the search will send (years and preprints
 *  included), for the summary of the creation wizard. */
export async function estimateSearch(body: {
  general: string; pubmed?: string | null; input_kind?: string | null; pubmed_by?: string | null;
  year_min?: number | null; year_max?: number | null; exclude_preprints?: boolean;
  europepmc_full_text?: boolean;
}, signal?: AbortSignal): Promise<SearchEstimate> {
  const r = await safeFetch(`${API_BASE_URL}/search/estimate`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The terms of a strategy that bring the most PubMed records on their own (title and
 *  abstract): `only`, the records the strategy would no longer find without the term. */
export interface WidestTerms {
  total: number | null;
  terms: { term: string; only: number }[];
  skipped: boolean;
  failed: boolean;
}

export async function fetchWidestTerms(body: {
  general: string; year_min?: number | null; year_max?: number | null;
}, signal?: AbortSignal): Promise<WidestTerms> {
  const r = await safeFetch(`${API_BASE_URL}/search/widest-terms`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
    signal,
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface PipelineStepStatus {
  status: 'pending' | 'running' | 'done' | 'error' | 'skipped';
  ingested?: number;
  api_results_raw?: number;
  extracted?: number;
  extracted_this_run?: number;
  fetched?: number;
  n_clusters?: number;
  n_docs?: number;
  found?: number;
  errors?: number;
  reason?: string;
  error?: string;
  // embed step (docs and chunks)
  docs_done?: number;
  docs_total?: number;
  docs_embedded?: number;
  chunks_done?: number;
  chunks_total?: number;
  chunks_embedded?: number;
  pct?: number;
  // pico/metadata coverage
  total_with_pico?: number;
  total_with_metadata?: number;
  total_articles?: number;
  // rerank step
  updated?: number;
  // clustering step
  method?: string;
}

export interface UserScenarioPipelineStatus {
  scenario_id: string;
  overall_status: 'not_started' | 'starting' | 'running' | 'done' | 'error';
  current_step?: string;
  // Le texte intégral, le PICO et les métadonnées attendent qu'une personne choisisse le seuil.
  waiting_threshold?: boolean;
  /** How many articles the default threshold keeps, over `auto_enrich_max`: above it the paid
   *  steps wait for a chosen threshold; at or under it they run alone. */
  waiting_threshold_articles?: number;
  auto_enrich_max?: number;
  /** No article could be scored (the embeddings were refused): nothing is relevant yet, and
   *  a threshold cannot help. A new scenario's pipeline runs again once they work. */
  unranked?: boolean;
  // Des étapes payantes ont été refusées par le plafond quotidien de dépense OpenAI : « auto »,
  // le pipeline d'un scénario neuf reprend seul le lendemain ; « manual », on le relance.
  waiting_budget?: "auto" | "manual" | null;
  /** What refused the paid steps: the daily ceiling (resumes after midnight) or the admin
   *  panel's emergency brake (resumes once it is released). */
  waiting_for?: "ceiling" | "brake" | null;
  // Coupé par un redémarrage du serveur et non relancé (scénario existant).
  interrupted?: boolean;
  /** The AI provider refused paid steps (credit, quota, outage): the pipeline resumes by itself
   *  from `resume_from` once it answers again, paying only what is left. */
  waiting_provider?: boolean;
  resume_from?: string | null;
  /** This pass resumes one a restart cut ("restart", "crash") or the provider cut ("provider"),
   *  from `resumed_from` ("end": it had finished its steps). */
  resume_why?: "restart" | "crash" | "provider" | null;
  resumed_from?: string | null;
  message?: string;
  error?: string;
  steps: {
    ingest?: PipelineStepStatus;
    fulltext?: PipelineStepStatus;
    embed?: PipelineStepStatus;
    rerank?: PipelineStepStatus;
    pico?: PipelineStepStatus;
    metadata?: PipelineStepStatus;
    clustering?: PipelineStepStatus;
  };
}

export interface EmbeddingStatus {
  scenario_id: string;
  status: 'none' | 'partial' | 'complete';
  status_label: string;
  corpus_total?: number;
  /** Every document without a chunk: `chunkless_pending` plus `chunkless_uncuttable`. */
  chunkless?: number;
  /** The documents without a chunk that the chunker will still cut: pending. */
  chunkless_pending?: number;
  /** The documents without a chunk that the chunker never will (too little text, or
   *  outside the library's context): neither indexed nor in progress. */
  chunkless_uncuttable?: number;
  abstract_only: {
    total_docs: number;
    embedded_docs: number;
    pending_docs: number;
  };
  title_abstract_chunks: {
    total_docs: number;
    embedded_docs: number;
    pending_docs: number;
  };
  fulltext: {
    total_docs: number;
    docs_fully_embedded: number;
    docs_pending: number;
    total_chunks: number;
    embedded_chunks: number;
    pending_chunks: number;
  };
  total_pending_chunks: number;
  /** The documents with at least one chunk the worker will still embed, each once. */
  docs_pending?: number;
  /** The chunks the worker gave up on (refused three times, or too short): never pending. */
  given_up_chunks?: number;
  /** The documents those leave with no vector and nothing pending: neither indexed nor
   *  in progress, since the Assistant's search cannot reach them. */
  given_up_docs?: number;
  /** Le jeu de compteurs commun, d'un seul instantané (cf. CorpusCounts). */
  counts?: CorpusCounts;
  // Pertinence (ranking) - scores réellement présents sur le corpus (≠ indexation RAG).
  ranking?: {
    /** Les notices qui ONT un résumé : celles sans résumé ne se classent pas. */
    total: number;
    scored: number;
    reranked: number;
    /** Les notices sans résumé, hors classement (jugées sur leur titre). */
    no_abstract?: number;
    complete: boolean;
    /** Le dénominateur du rerank : les articles qui ont un résumé exploitable. */
    rerank_scorable?: number;
    rerank_missing?: number;
    rerank_complete?: boolean;
    /** Les articles qu'un passage de plus ne sauvera pas : l'API d'embedding les refuse
     *  ou les omet depuis plusieurs essais. Les compter à part évite d'afficher « en
     *  cours » pour un travail qui ne se fera jamais. */
    failed?: number;
    failed_reason?: string | null;
  };
  score_availability: {
    semantic: boolean;            // vert seulement quand TOUT le corpus est scoré
    cohere: boolean;              // vert seulement quand tout ce qui peut être reranké l'est
    cohere_partial?: boolean;     // une partie seulement : ambre, avec le compte
    cohere_configured?: boolean;  // clé présente (distingue "pas de clé" de "pas encore")
  };
}

// ─── CRUD user-scenarios ──────────────────────────────────────────────────────

// One row of `GET /user-scenarios` (or the card a creation or a patch answers) as the
// dashboard reads it. The row carries what the card shows and nothing twice (WP-14): the
// title is the name, a scenario's cluster is "user", its description is its query text; the
// card reads the recommended actions from their own route.
function _mapUserScenario(u: any): UserScenario {
  // article_count = articles réellement en DB après ingestion + nettoyage
  // result_count  = snapshot du nombre de résultats au moment de la recherche
  // On ne fait PLUS de fallback result_count → articleCount pour éviter
  // la confusion 129 (recherche) → 75 (corpus réel après rerank)
  const articleCount = u.article_count ?? u.articleCount ?? 0;
  return {
    ...u,
    articleCount,
    resultCount: u.result_count ?? u.resultCount ?? 0,
    cluster: 'user',
    title: u.name ?? '',
    description: scenarioQueryText(u),
    is_user_scenario: true,
    populate_status: u.populate_status ?? 'idle',
    pipeline_status: u.pipeline_status ?? 'idle',
    kind: (u.kind === 'review' ? 'review' : 'predictive') as ScenarioKind,
  };
}

export async function fetchUserScenarios(): Promise<UserScenario[]> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios`);
  if (!r.ok) throw await fail(r);
  const data: any[] = await r.json();
  return data.map(_mapUserScenario);
}

export async function createUserScenario(
  payload: UserScenarioCreatePayload,
): Promise<UserScenario> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios?lang=${currentLang()}`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return _mapUserScenario(await r.json());
}

export async function deleteUserScenario(scenarioId: string): Promise<{ deleted: boolean; id: string }> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}`, { method: 'DELETE', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function patchUserScenario(
  scenarioId: string,
  patch: { name?: string; pinned?: boolean; mode?: string; kind?: ScenarioKind; filters?: Record<string, any>; folder_id?: string | null;
           eligibility?: Eligibility | null },
): Promise<UserScenario> {
  // `lang`: pinning starts the full pipeline; everything it caches is produced in the
  // interface language, so no tab has to generate at its first opening.
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}?lang=${currentLang()}`, {
    method: 'PATCH',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(patch),
  });
  if (!r.ok) throw await fail(r);
  return _mapUserScenario(await r.json());
}

/** A copy of the scenario, the caller's own, with the same article set and scores: nothing is
 *  searched or paid again. `copyDecisions`: the screening decisions, double-blind votes and
 *  extraction reviews come with it; off, its reviewer screens from scratch. Without a name, the
 *  server names it "<name> (copy)" in the interface language. */
export async function duplicateUserScenario(
  scenarioId: string,
  opts: { name?: string; copyDecisions?: boolean } = {},
): Promise<UserScenario> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/duplicate?lang=${currentLang()}`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ ...(opts.name ? { name: opts.name } : {}), copy_decisions: !!opts.copyDecisions }),
  });
  if (!r.ok) throw await fail(r);
  return _mapUserScenario(await r.json());
}

/** What the key in hand may do (`GET /access/me`): a read-only key, the public demo tour's,
 *  is refused every write by the server. `role` names the three kinds of key at once (absent
 *  from a server older than it: lib/access.ts reads `kind` and `read_only` then). */
export interface KeyAccess {
  role?: "master" | "user" | "read_only";
  kind: "master" | "user";
  read_only: boolean;
  name: string | null;
  /** The parts of the interface this key tries before everyone (`caller_previews`): every one
   *  for the master key, those the admin panel switched on for a user key. Absent from a
   *  server older than them: none. */
  previews?: string[];
  /** A key made by accepting an invitation: it works inside the reviews it was invited to and
   *  starts none of its own (api/core.py, `_GUEST_REFUSED`). */
  guest?: boolean;
}

export async function fetchKeyAccess(): Promise<KeyAccess> {
  const r = await safeFetch(`${API_BASE_URL}/access/me`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Lance le pipeline complet. `maxResults` absent : le serveur applique son plafond par
 *  source (LIVE_MAX_PER_SOURCE), le même que la recherche, toujours exhaustive. */
export async function startUserScenarioPipeline(
  scenarioId: string,
  maxResults?: number,
): Promise<{ scenario_id: string; status: string; message: string; steps: string[] }> {
  const params = new URLSearchParams();
  if (maxResults !== undefined) params.set('max_results', String(maxResults));
  params.set('lang', currentLang());
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/pipeline?${params}`,
    { method: 'POST', headers: authHeaders() },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchUserScenarioPipelineStatus(
  scenarioId: string,
): Promise<UserScenarioPipelineStatus> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/pipeline/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** LE jeu de compteurs du corpus, compté par une seule instruction SQL donc un seul
 *  instantané (api/scenario_store.py : scenario_counts). Tout panneau qui affiche un
 *  nombre d'articles lit cet objet ; aucun ne compte pour son compte, sinon deux
 *  nombres du même écran se remettent à diverger - l'en-tête annonçait 433 articles
 *  pendant que le titre du corpus en annonçait 449 et le voyant « 441 scorés sur 433 ».
 *  Renvoyé à l'identique par /counts, /detail, /corpus et /embedding-status. */
export interface CorpusCounts {
  threshold: number;
  total: number;
  above_threshold: number;
  /** Scorés ET sous le seuil. Les non scorés et les notices sans résumé sont à part :
   *  les quatre font le total. */
  below_threshold: number;
  unscored: number;
  /** Notices sans résumé : gardées au corpus, jamais pertinentes sur leur score, jugées
   *  sur leur titre par un relecteur. Absent des réponses antérieures. */
  no_abstract?: number;
  /** Notices sans année connue : gardées par un filtre d'années, et comptées ici. */
  year_unknown?: number;
  scored: number;
  reranked: number;
  /** Ce que les extractions lisent vraiment (porte commune), pas un partage par le score. */
  relevant: number;
  /** The terms from `above_threshold` to `relevant` (api/scenario_store.scenario_counts_sql):
   *  relevant = above_threshold - above_excluded - above_rerank_cut + included_below. Absent
   *  from older answers. */
  above_excluded?: number;
  above_rerank_cut?: number;
  included_below?: number;
  included: number;
  excluded: number;
  pending: number;
  with_fulltext: number;
  chunkless: number;
  /** Those of `chunkless` the chunker never cuts. Counted for /embedding-status only:
   *  absent from /counts, from the corpus answer and from older answers. */
  chunkless_uncuttable?: number;
  newly_fetched: number;
  from_local: number;
  years_covered: number;
  journals_count: number;
  year_min: number | null;
  year_max: number | null;
}

/** Les nombres d'articles affichés pour un scénario (liste, en-tête, PRISMA, étape
 *  sémantique) comparés entre eux, et si un pipeline/populate tourne encore. */
export interface ScenarioCounts {
  scenario_id: string;
  in_progress: boolean;
  pipeline_status?: string | null;
  populate_status?: string | null;
  current_step?: string | null;
  threshold: number;
  /** Copie stockée, écrite par la recherche (mise à jour par étapes pendant celle-ci). */
  article_count: number;
  /** Vrai quand cette lecture a remis la copie stockée au compte réel du corpus. */
  stored_count_healed?: boolean;
  /** Référence : liens en base hors doublons (onglet Corpus). */
  corpus_links: number;
  /** « Passés au screening » du PRISMA, figé à la fin de la dernière recherche ; null avant. */
  prisma_screened: number | null;
  above_threshold: number;
  below_threshold: number;
  embedded: number;
  /** Le jeu complet, d'un seul instantané : ce que TOUS les panneaux affichent. */
  counts: CorpusCounts;
  /** What is left to read in full (api/fulltext_stage.py); null when it could not be told. */
  fulltext_stage?: { awaiting: number; assessed: number; included: number; excluded: number;
                     started: boolean; one_reviewer: boolean } | null;
  consistent: boolean;
  mismatches: Array<{ field: string; value: number; expected: number }>;
  checked_at: string;
}

export async function fetchScenarioCounts(scenarioId: string): Promise<ScenarioCounts> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/counts`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Recherche ou pipeline en cours, tous scénarios confondus (indicateur global de
 *  l'en-tête) : une recherche continue côté serveur quand on change de page. */
export interface ActivityItem {
  scenario_id: string;
  name: string;
  query: string;
  pinned: boolean;
  kind: "search" | "pipeline";
  step?: string | null;
  article_count: number;
}

export async function fetchActivity(): Promise<{ running: ActivityItem[]; count: number; checked_at: string }> {
  const r = await safeFetch(`${API_BASE_URL}/activity`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The per-source caps and the time budget this server applies to a search launched from
 *  the screen: they come from its environment (production sets the cap to 100,000), so the
 *  screen reads them instead of writing 2,000 and 20,000. Every search is exhaustive. */
export interface SearchLimits {
  /** Every record each database matches, up to this guard rail. */
  per_source: number;
  /** Crossref and OpenAlex's full-text pass, which rank by relevance and never run dry. */
  ranked_per_source: number;
  /** How long the databases are given to return everything, in seconds. */
  budget_s: number;
  /** The server's cross-encoder switch: while it is off the search page shows no rerank
   *  step, notice or score (lib/crossEncoder.ts). */
  cross_encoder_enabled?: boolean;
  /** The Terrain tab, the owner's choice (TERRAIN_TAB on the server): `banner` shows it under
   *  an "illustrative data, no live feed" banner, `hidden` takes it out of the tab bar. An
   *  older API that does not say means `banner`. */
  terrain_tab?: "banner" | "hidden";
}

/** null when the server cannot say (older API, network): the screen keeps its defaults. */
export async function fetchSearchLimits(): Promise<SearchLimits | null> {
  try {
    const r = await safeFetch(`${API_BASE_URL}/search/limits`);
    if (!r.ok) return null;
    const j = await r.json();
    const ok = (v: unknown) => typeof v === 'number' && Number.isFinite(v) && v > 0;
    if (!ok(j?.per_source) || !ok(j?.ranked_per_source) || !ok(j?.budget_s)) {
      return null;
    }
    return j as SearchLimits;
  } catch {
    return null;
  }
}

/** Construit le corpus (= requête booléenne sur base locale ∪ live) en arrière-plan, par
 *  une recherche exhaustive : toutes les notices que chaque base apparie, jusqu'au plafond
 *  de `fetchSearchLimits`. `maxResults` absent : le serveur applique son plafond par source
 *  (LIVE_MAX_PER_SOURCE). */
export async function populateUserScenario(
  scenarioId: string,
  opts?: {
    includeLive?: boolean; maxResults?: number; excludePreprints?: boolean;
    includeLibrary?: boolean; epmcFullText?: boolean;
  },
): Promise<{ scenario_id: string; status: string; message?: string }> {
  const params = new URLSearchParams();
  if (opts?.maxResults !== undefined) params.set('max_results', String(opts.maxResults));
  params.set('include_live', String(opts?.includeLive ?? true));
  params.set('lang', currentLang());          // cluster summaries precomputed in this language
  // Saved on the scenario by the server, so a pinned scenario searched again with the
  // toggle changed is rebuilt with it. Absent: the scenario keeps its recorded choice.
  if (opts?.excludePreprints !== undefined) {
    params.set('exclude_preprints', String(opts.excludePreprints));
  }
  if (opts?.includeLibrary !== undefined) params.set('include_library', String(opts.includeLibrary));
  if (opts?.epmcFullText !== undefined) params.set('europepmc_full_text', String(opts.epmcFullText));
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/populate?${params}`,
    { method: 'POST', headers: authHeaders() },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Why a search's semantic scoring produced no score (api/relevance.empty_scoring_reason).
 *  `reason_code`: `nothing_to_embed` (no article has an abstract), `no_openai_key`, `brake` (the
 *  admin panel's emergency brake, which refuses the embeddings too), `cost_ceiling` (only on a
 *  reason recorded before #422, when the daily ceiling still refused the embeddings, with its
 *  figures and `resumes_at`), `openai_paused` (another pause: `pause_kind` names it,
 *  `detail` is its raw English reason), or `no_scores` (no known fact names it, `detail`
 *  carries the pass's error when there is one). */
export interface UnrankedScoring {
  ok: boolean;
  reason_code: 'nothing_to_embed' | 'no_openai_key' | 'brake' | 'cost_ceiling' | 'openai_paused' | 'no_scores' | string;
  reason: string;
  /** With `openai_paused` (api/relevance.OPENAI_PAUSE_KINDS): `quota` (the quota breaker),
   *  `disabled` (OPENAI_ENABLED=0), `token_budget` (LLM_DAILY_TOKEN_BUDGET), `refused` (a key or
   *  model refused by the provider), `other`. */
  pause_kind?: 'quota' | 'disabled' | 'token_budget' | 'refused' | 'other' | string | null;
  detail?: string | null;
  resumes_at?: string | null;
  spent?: number | null;
  ceiling?: number | null;
  retry_after_s?: number | null;
}

export async function fetchUserScenarioPopulateStatus(
  scenarioId: string,
): Promise<{
  scenario_id: string;
  /** 'not_started' | 'running' | 'done' | 'unranked' | 'error'. `unranked` = the corpus
   *  IS built but the semantic scoring produced no score: the articles are real and
   *  readable, their ORDER and the similarity threshold are not. Not an error. */
  status: string;
  ingested?: number;
  // Phase RÉELLE du backend (et non un minuteur côté client).
  phase?: 'local' | 'federation' | 'scoring' | 'done';
  // Statut du cross-encoder Cohere qui réordonne en arrière-plan après l'affichage.
  rerank_status?: 'idle' | 'running' | 'done' | 'skipped';
  /** Present only when `status === 'unranked'`: why no score was produced. The interface
   *  says it from `reason_code` (lib/unranked.ts); `reason` is the server's own sentence. */
  scoring?: UnrankedScoring;
  sources?: Record<string, number>;
  /** Sources replayed from the cache of the last identical search (no network call). */
  cached_sources?: string[];
}> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/populate/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Alertes email ────────────────────────────────────────────────────────────

export async function subscribeAlerts(
  email: string,
  scenarioId: string,
  frequency: "daily" | "weekly" | "immediate" = "weekly",
): Promise<{ status: string; message: string; owner_set?: boolean }> {
  const r = await safeFetch(`${API_BASE_URL}/alerts/subscribe`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    // The language of the interface is the subscriber's: the digests are written in it.
    body: JSON.stringify({ email, scenario_id: scenarioId, frequency, lang: currentLang() }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Stops the alerts of one address for this scenario: the way out a digest names when it
 *  carries no unsubscribe link (the server has no signing secret). 404 when the address
 *  holds no subscription here. */
export async function unsubscribeAlerts(
  email: string,
  scenarioId: string,
): Promise<{ status: string; email: string; scenario_id: string }> {
  const params = new URLSearchParams({ email, scenario_id: scenarioId, lang: currentLang() });
  const r = await safeFetch(`${API_BASE_URL}/alerts/unsubscribe?${params}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Living Review ────────────────────────────────────────────────────────────

export async function triggerLivingReview(
  scenarioId?: string,
  dryRun = true,
): Promise<{ status: string; message: string; scenarios: any[] }> {
  const params = new URLSearchParams({ dry_run: String(dryRun), lang: currentLang() });
  if (scenarioId) params.set("scenario_id", scenarioId);
  const r = await safeFetch(`${API_BASE_URL}/living-review/trigger?${params}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Who ran a daily job: the API's schedule, the server's old crontab, or someone by hand. */
export type ScheduledTrigger = "worker" | "cron" | "manual";
/** `partial`: it ended, with some of its work failed, said in `error`. */
export type ScheduledState = "running" | "done" | "partial" | "error" | "interrupted";

/** One run of a daily job (`scheduled_job_run`). */
export interface ScheduledRun {
  id: number;
  job: string;
  scenario_id: string;
  run_day: string;
  scheduled: boolean;
  triggered_by: ScheduledTrigger;
  state: ScheduledState;
  started_at: string | null;
  finished_at: string | null;
  new_papers: number | null;
  linked: number | null;
  error: string | null;
  attempts: number | null;
}

export interface JobSchedule {
  job: string;
  /** "HH:MM" in Geneva, or null when the job is off. */
  at: string | null;
  timezone: string;
  /** False when this server does not run the schedule (worker off, schedule off). */
  enabled: boolean;
}

/** The daily watch of one scenario, as its Alerts tab shows it. */
export interface LivingReviewStatus {
  scenario_id: string;
  covered: boolean;
  reason: "no_owner" | "no_query" | null;
  reason_text: string | null;
  /** `full_search_day`: the weekday ("sun") of the weekly full search, null when it is off. */
  schedule: JobSchedule & { days: number; full_search_day?: string | null };
  next_run_at: string | null;
  last_run: ScheduledRun | null;
  runs: ScheduledRun[];
  alerts: { schedule: JobSchedule; last_run: ScheduledRun | null; next_run_at: string | null };
  /** The owner's switch "Watch this review every day" (no e-mail needed). */
  living_watch?: boolean;
  /** An address is subscribed to the alerts, which keeps the review in the watch by itself. */
  email_subscribed?: boolean;
  /** When the review's last full search ran (a relaunch by hand or the weekly watch). */
  last_full_search_at?: string | null;
  /** The next run of the watch sends the review's full search, not the PubMed pass. */
  full_search_due?: boolean;
}

/** The owner puts the review in the living review, or takes it out, without an e-mail address.
 *  Answers the watch's status. */
export async function setLivingWatch(scenarioId: string, enabled: boolean): Promise<LivingReviewStatus> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/living-watch?lang=${currentLang()}`, {
    method: "PUT",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ enabled }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getLivingReviewStatus(scenarioId: string): Promise<LivingReviewStatus> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/living-review/status?lang=${currentLang()}`,
    { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** A frozen version of a living review (`review_version`): what it was when its owner froze it. */
export interface ReviewVersion {
  id: number;
  scenario_id: string;
  created_at: string | null;
  created_by: string | null;
  /** The user's name, "master" for the master key, null when no one is recorded. */
  created_by_name: string | null;
  label: string | null;
  threshold: number | null;
  n_included: number;
  n_relevant: number;
  has_brief: boolean;
}

export async function listReviewVersions(scenarioId: string): Promise<ReviewVersion[]> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/versions`,
    { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  const body = await r.json();
  return Array.isArray(body?.versions) ? body.versions : [];
}

/** One line of a box of the update's diagram, as the exported file draws it. */
export interface PrismaFlowLine { text: string; n: number | null; level: number; bold: boolean }

/** The PRISMA 2020 flow of the review's update since a frozen version (api/prisma_update.py). */
export interface PrismaUpdate {
  flow: { title: string; stages: Array<{ label: string; main: PrismaFlowLine[]; side: PrismaFlowLine[] }>; notes: string[] };
}

const prismaUpdateUrl = (scenarioId: string, versionId: number) =>
  `${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/versions/${versionId}/prisma-update`;

export async function fetchPrismaUpdate(scenarioId: string, versionId: number, lang: string): Promise<PrismaUpdate> {
  const r = await safeFetch(`${prismaUpdateUrl(scenarioId, versionId)}?lang=${lang}`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export const prismaUpdateExportUrl = (scenarioId: string, versionId: number, format: "svg" | "png" | "docx", lang: string) =>
  `${prismaUpdateUrl(scenarioId, versionId)}/export?format=${format}&lang=${lang}`;

/** The owner freezes the review as it is now (its PRISMA answer, its ids, its brief, its threshold). */
export async function freezeReviewVersion(scenarioId: string, label?: string): Promise<ReviewVersion> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/versions`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ label: label?.trim() || null }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Enrichissement LLM Batch ─────────────────────────────────────────────────

export interface EnrichmentBatchResult {
  extracted: number;
  skipped: number;
  errors: number;
  message: string;
}

/** La portée d'un lot d'enrichissement sur un scénario. */
export type EnrichmentScope = 'all' | 'relevant';

export interface EnrichmentJobStatus {
  count: number;
  pct: number;
  /** Ce qu'une exécution traiterait réellement, donc ce qu'elle coûterait. */
  todo: number;
  /** Reading cards only: of `todo`, the papers that already have a card, to improve (weak, or a
   *  full text arrived since). The brief counts them among the papers with a card. */
  rewrite?: number;
}

export interface EnrichmentScopeStatus {
  total: number;
  pico: EnrichmentJobStatus;
  metadata: EnrichmentJobStatus;
  fulltext: EnrichmentJobStatus;
}

export interface EnrichmentStatus {
  scenario_id: string | null;
  scope: EnrichmentScope;
  total: number;
  pico: EnrichmentJobStatus;
  metadata: EnrichmentJobStatus;
  fulltext: EnrichmentJobStatus;
  /** Les deux portées d'un coup, pour annoncer chaque choix avant de le lancer.
   *  Nul hors scénario : à l'échelle du corpus la question ne se pose pas. */
  by_scope: Record<EnrichmentScope, EnrichmentScopeStatus> | null;
}

export type EnrichmentKind = 'pico' | 'metadata' | 'fulltext';

/** A batch the server runs in the background (GET /enrichment/jobs). The batches used to
 *  run INSIDE the POST, model call after model call: a large one outlived the proxy
 *  timeout and the screen showed an error while the server went on working. */
export interface EnrichmentJob {
  kind: EnrichmentKind;
  scenario_id: string | null;
  scope: EnrichmentScope;
  /** null: every pending article. */
  limit: number | null;
  status: 'running' | 'done' | 'error';
  processed: number;
  total: number | null;
  started_at: string;
  elapsed_s: number;
  /** The batch's own answer, once done: extracted/skipped/errors, or for open-access
   *  links fetched/not_available/errors. */
  result: (Partial<EnrichmentBatchResult> & { fetched?: number; not_available?: number }) | null;
  error: string | null;
}

const ENRICHMENT_PATHS: Record<EnrichmentKind, string> = {
  pico: '/pico/extract', metadata: '/metadata/extract', fulltext: '/fulltext/fetch',
};

/** Starts a batch in the background; `running` when one of the same kind already runs
 *  for this scenario. `limit` null or 0: every pending article. */
export async function startEnrichmentBatch(
  kind: EnrichmentKind,
  scenarioId?: string,
  limit?: number | null,
  scope?: EnrichmentScope,
): Promise<{ status: 'started' | 'running'; job: EnrichmentJob }> {
  const params = new URLSearchParams();
  if (limit && limit > 0) params.set('limit', String(Math.floor(limit)));
  if (scenarioId) params.set('scenario_id', scenarioId);
  if (scope) params.set('scope', scope);
  const r = await safeFetch(`${API_BASE_URL}${ENRICHMENT_PATHS[kind]}?${params}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Where the batches of a scenario (or of the whole corpus) stand. `null`: none started
 *  since the API last started. */
export async function fetchEnrichmentJobs(
  scenarioId?: string,
): Promise<{ scenario_id: string | null; jobs: Record<EnrichmentKind, EnrichmentJob | null> }> {
  const params = new URLSearchParams();
  if (scenarioId) params.set('scenario_id', scenarioId);
  const r = await safeFetch(`${API_BASE_URL}/enrichment/jobs?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchEnrichmentStatus(
  scenarioId?: string,
  scope?: EnrichmentScope,
): Promise<EnrichmentStatus> {
  const params = new URLSearchParams();
  if (scenarioId) params.set('scenario_id', scenarioId);
  if (scope) params.set('scope', scope);
  const r = await safeFetch(`${API_BASE_URL}/enrichment/status?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Dossiers de scénarios ────────────────────────────────────────────────────

export interface ScenarioFolder {
  id: string;
  name: string;
  color: string;
  sort_order: number;
  scenario_count: number;
  created_at: string | null;
}

export async function fetchFolders(): Promise<ScenarioFolder[]> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenario-folders`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function createFolder(
  name: string,
  color = '#6366f1',
  sort_order = 0,
): Promise<ScenarioFolder> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenario-folders`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name, color, sort_order }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function updateFolder(
  folderId: string,
  name: string,
  color: string,
  sort_order: number,
): Promise<ScenarioFolder> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenario-folders/${folderId}`, {
    method: 'PATCH',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ name, color, sort_order }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function deleteFolder(folderId: string): Promise<{ deleted: boolean; id: string }> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenario-folders/${folderId}`, { method: 'DELETE', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function assignScenarioToFolder(
  scenarioId: string,
  folderId: string | null,
): Promise<UserScenario> {
  return patchUserScenario(scenarioId, { folder_id: folderId ?? '' });
}

// ─── Scoring sémantique + Paramètres par scénario ────────────────────────────

export type CurveScore = 'similarity' | 'rerank';

export interface ScenarioSettings {
  scenario_id: string;
  /** The threshold in force: the stored one when a person set it, else the starting value. */
  similarity_threshold: number;
  /** False while nobody has set the threshold: reports then print "default, not chosen". */
  threshold_chosen?: boolean;
  similarity_threshold_set_at?: string | null;
  /** The second gate, on the rerank score. 0 means no filtering, which is the default
   *  and exactly the behaviour that existed before it was added. This is the threshold
   *  IN FORCE, so 0 whenever the cross-encoder is off, whatever the database holds. */
  rerank_threshold: number;
  /** The threshold as STORED, which differs from the one in force only when the
   *  cross-encoder is off and somebody had set one. `dormant` says the two differ: the
   *  screen then names the sleeping setting instead of showing a slider that cuts
   *  nothing, and a save leaves it where it is. */
  rerank_threshold_stored?: number;
  rerank_threshold_dormant?: boolean;
  /** Size of the double-blind audit sample drawn below the threshold (0 = off). */
  double_blind_below_sample?: number;
  /** A reviewer declared that the threshold IS the title and abstract screening, and since
   *  when: the records above it are kept without a manual decision. */
  screening_by_threshold?: boolean;
  screening_by_threshold_at?: string | null;
  brief_generated_at: string | null;
  variables_validated: boolean;
  variables_generated_at: string | null;
  // Presence of the cached artifacts (the artifacts themselves come from their own
  // endpoints; the settings call no longer ships the clustering/graph/brief blobs).
  cached?: Record<string, boolean>;
}

export async function getScenarioSettings(scenarioId: string): Promise<ScenarioSettings> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/settings`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// The threshold picked by NUMBER of articles rather than by feel. `kept` is what the
// threshold really leaves (ties make a round target rarely reachable, hence `exact`),
// and the parameter columns say what that choice costs in articles that report an
// epidemiological measurement.
export interface ThresholdCurvePoint {
  threshold: number;
  kept: number;
  kept_scored: number;
  /** Where the slider stands today. A property of the point, not a row of its own: a
   *  ladder target can land exactly on it, and then there is only one point. */
  is_current: boolean;
  requested: number | null;
  exact: boolean | null;
  with_parameter_kept: number;
  with_parameter_cut: number;
  /** What this cut WOULD HAVE FOUND of the reviewers' own decisions: `found` of
   *  `found_of` included articles clear it on score alone, `found_rejected` of
   *  `found_rejected_of` excluded ones do too. Those articles pass the gate by their
   *  status whatever the threshold, so this is not what the cut removes: it is what the
   *  cut is worth, measured on the only ground truth a review has. Null, not 0, while
   *  nobody has judged: "no decision yet" and "finds nothing" must not read alike. */
  found: number | null;
  found_of: number | null;
  found_rejected: number | null;
  found_rejected_of: number | null;
}

export interface ThresholdCurve {
  scenario_id: string;
  /** Which score the curve is drawn over. The two differ on one point, below. */
  score: CurveScore;
  current_threshold: number;
  candidates: number;
  included: number;
  unscored: number;
  /** The asymmetry, stated rather than implied: an article with no similarity score
   *  counts as 0 and leaves, while an article the rerank has not judged yet stays. */
  unscored_are_kept: boolean;
  /** Everything that passes whatever the threshold: hand-included articles, plus the
   *  not-yet-reranked ones when this is the rerank curve. */
  always_kept: number;
  corpus: number;
  /** What the threshold can actually produce: below `min` the hand-included articles
   *  pass whatever happens, above `max` there is nothing left. Null on an empty corpus. */
  reachable: { min: number; max: number } | null;
  with_parameter_total: number;
  /** This review's ground truth, and the base rate every cut is compared against: with
   *  73 included among 1,467 decided, 11 included above a cut is not a good cut. */
  decided: { included: number; excluded: number; total: number };
  scoring_in_progress: boolean;
  /** A cluster or concept narrowing in force. It only ever judged the articles relevant
   *  at `judged_above_threshold`, so a threshold below that brings back articles it never
   *  saw. Null when nothing is narrowed. */
  scope: { excluded_by_scope: number; judged_above_threshold: number | null } | null;
  curve: ThresholdCurvePoint[];
  suggestion?: ThresholdCurvePoint | null;
}

/**
 * The gap matrix: how many relevant articles pair each row concept with each column
 * concept, counted in SQL over the WHOLE relevant subset with no LLM in the path. An
 * empty cell inside the shown grid is therefore a fact about this corpus.
 *
 * `coverage` is not decoration: articles whose concepts were never extracted are
 * invisible here, and a gap figure that hides its own denominator is worthless.
 */
export interface EvidenceGaps {
  row_type: string;
  col_type: string;
  threshold: number;
  coverage: { relevant: number; with_concepts: number };
  available_types: Array<{ value: string; n: number }>;
  rows: Array<{ label: string; n: number }>;
  cols: Array<{ label: string; n: number }>;
  rows_total: number;
  cols_total: number;
  cells: Array<{ row: string; col: string; n: number }>;
  /** The empty cells of the grid that the one gap rule calls gaps (api/concept_gaps.py). */
  gaps: Array<{ row: string; col: string }>;
  /** Empty cells whose two concepts a relevant title or abstract names together. */
  index_artefacts?: Array<{ row: string; col: string; mentioned: number }>;
  /** The rule's support: the relevant papers each concept needs for its empty cell to be a gap. */
  min_support?: number;
  pairs_observed: number;
  cells_shown: number;
  complete: boolean;
  error?: string;
  note?: string;
}

/**
 * The citable report as a download URL rather than a fetch: the endpoint already returns
 * a markdown attachment with its own filename, and the browser does that better than we
 * would. Built here because every other URL in the app is, and `API_BASE_URL` stays
 * private to this module.
 */
/**
 * Which study design maps to which level of evidence, and why. Served from the same table
 * the distribution charts and the claim grading are computed from, so the legend cannot
 * drift from the behaviour it explains.
 */
export interface StudyDesignVocabulary {
  /** Les niveaux : `value` est celle du serveur, `label` est affichable. */
  levels: Array<{ value: string; label: string }>;
  note: string;
  sources: string[];
  /** Groupé PAR NIVEAU : seize lignes répétaient six explications. */
  groups: Array<{
    level: string | null;          // null pour la synthèse, qui hérite
    label: string;
    why: string;
    designs: Array<{ key: string; label: string; mesh: string }>;
  }>;
}

export async function fetchStudyDesignVocabulary(lang: string): Promise<StudyDesignVocabulary> {
  const r = await safeFetch(`${API_BASE_URL}/study-design-vocabulary?lang=${encodeURIComponent(lang)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The report is written in the interface's language (its headings, notes and claim
 *  strengths); the brief's own prose stays in the language it was generated in. */
function evidenceReportUrl(scenarioId: string, lang?: string): string {
  const qs = lang ? `&lang=${encodeURIComponent(lang)}` : "";
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/evidence-report?download=true${qs}`;
}

/** Downloads the citable report, and REFUSES instead of saving a refusal.
 *
 *  It was a plain `<a download>`: when no brief had been generated the endpoint used to
 *  answer 200 with a JSON error body, so the browser saved a 166-byte file bearing the
 *  report's name. The endpoint now answers 409; this reads it and throws the detail, so
 *  the page can say why. */
export async function downloadEvidenceReport(scenarioId: string, lang?: string): Promise<void> {
  const r = await safeFetch(evidenceReportUrl(scenarioId, lang), undefined, { timeoutMs: 0 });
  if (!r.ok) {
    throw await fail(r);
  }
  const blob = await r.blob();
  const name = (r.headers.get("Content-Disposition") || "")
    .match(/filename="?([^"]+)"?/)?.[1] || `report-${scenarioId}.md`;
  const url = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}

export async function fetchEvidenceGaps(
  scenarioId: string,
  rows?: string,
  cols?: string,
): Promise<EvidenceGaps> {
  const qs = new URLSearchParams();
  if (rows) qs.set('rows', rows);
  if (cols) qs.set('cols', cols);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/evidence-gaps${suffix}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** One record at the edge of the threshold: `moves` when the move from the saved threshold to
 *  the one tried takes it into the screening, or out of it. */
export interface ThresholdEdgeRecord {
  id: number;
  title: string;
  year: number | null;
  similarity_score: number;
  moves: boolean;
}

/** What the similarity threshold `threshold` does to the screening, next to the saved one
 *  (`GET /scenarios/{id}/threshold-edge`): the records left to screen at each, how many the
 *  move adds or takes out, and the records on each side of the edge, nearest first. */
export interface ThresholdEdge {
  scenario_id: string;
  threshold: number;
  saved: number;
  saved_chosen: boolean;
  to_screen: number;
  to_screen_saved: number;
  entering: number;
  leaving: number;
  /** Records between the two thresholds a reviewer has decided on: their decision holds. */
  decided_in_band: number;
  just_above: ThresholdEdgeRecord[];
  just_below: ThresholdEdgeRecord[];
}

export async function fetchThresholdEdge(scenarioId: string, at: number, n = 3): Promise<ThresholdEdge> {
  const p = new URLSearchParams({ at: String(Math.min(1, Math.max(0, at))), n: String(n) });
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/threshold-edge?${p.toString()}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchThresholdCurve(
  scenarioId: string,
  target?: number,
  score: CurveScore = 'similarity',
): Promise<ThresholdCurve> {
  const p = new URLSearchParams();
  if (target && target > 0) p.set('target', String(Math.round(target)));
  if (score !== 'similarity') p.set('score', score);
  const qs = p.toString() ? `?${p.toString()}` : '';
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/threshold-curve${qs}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function patchScenarioSettings(
  scenarioId: string,
  payload: { similarity_threshold?: number; rerank_threshold?: number; variables_json?: Record<string, unknown> | null; variables_validated?: boolean; double_blind_below_sample?: number; screening_by_threshold?: boolean },
): Promise<{ status: string; scenario_id: string; updated: string[]; threshold_chosen?: boolean; double_blind_below_sample?: number; screening_by_threshold?: boolean; screening_by_threshold_at?: string | null }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/settings`, {
    method: 'PATCH',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchUserScenarioEmbeddingStatus(
  scenarioId: string,
): Promise<EmbeddingStatus> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/embedding-status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Un scoring en cours ou terminé, tel que le serveur le décrit. */
export interface RerankJob {
  /** idle | running | done | partial | error | stalled (en cours, mais sans signe de vie). */
  status: string;
  /** cosine (similarité) puis rerank (Cohere), pendant le scoring. */
  phase?: string;
  updated?: number;
  error?: string;
  reranked?: number;
  rerank_candidates?: number;
  rerank_batches_ok?: number;
  rerank_batches_failed?: number;
  rerank_skipped_no_key?: boolean;
  /** L'interrupteur du cross-encoder est éteint : aucun score de rerank n'est attendu, et
   *  le passage finit « done » sur le seul cosinus. */
  rerank_disabled?: boolean;
  /** Le dernier refus du fournisseur, et pourquoi le balayage s'est arrêté avant la fin. */
  rerank_last_error?: string | null;
  rerank_stopped?: string | null;
  /** Le passage cosinus : les articles restés sans score (hors de la porte), ceux qu'un
   *  nouvel essai peut scorer, les échecs, et ce que le re-scoring a changé. Un passage
   *  « partial » s'est arrêté avant la fin (pause OpenAI, lots en échec) et sera repris. */
  unscored?: number | null;
  unscored_retryable?: number | null;
  cosine_failed?: number;
  cosine_changed?: number;
  cosine_newly_scored?: number;
  cosine_cleared?: number;
  cosine_partial?: boolean;
  retry_after_s?: number | null;
  message?: string;
}

export async function triggerRerank(
  scenarioId: string,
  query?: string,
  missingOnly = false,
): Promise<{ status: string; scenario_id: string; query?: string; job?: RerankJob }> {
  const p = new URLSearchParams();
  if (query) p.set('query', query);
  if (missingOnly) p.set('missing_only', 'true');
  const params = p.toString() ? `?${p.toString()}` : '';
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/rerank${params}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getRerankStatus(
  scenarioId: string,
): Promise<RerankJob & {
  /** Read from the database, not from the in-memory job: "idle" used to mean "I have
   *  forgotten", since every deploy wipes the job. These say what is true now.
   *  `disabled`: the cross-encoder is off, so `missing` is 0 because no pass will come;
   *  `missing_if_enabled` is what it would be. Measured against a review team's own
   *  decisions, the paid cross-encoder ranks below the free semantic score. */
  scorable?: number; missing?: number; unscorable?: number;
  disabled?: boolean; missing_if_enabled?: number;
}> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/rerank/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Evidence Brief LLM ──────────────────────────────────────────────────────

export interface BriefReference {
  n: number;
  id: number;
  title?: string | null;
  authors?: string | null;
  year?: number | null;
  journal?: string | null;
  doi?: string | null;
  url?: string | null;
  notice?: ArticleNotice | null;
}

/** A brief written for the review and replaced since (api/decision_log.py). */
export interface BriefVersion {
  id: number;
  written_at: string | null;
  replaced_at: string;
  corpus_n: number | null;
}

export async function fetchBriefVersions(scenarioId: string): Promise<BriefVersion[]> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/evidence-brief/versions`);
  if (!r.ok) throw await fail(r);
  return (await r.json()).versions;
}

export async function fetchBriefVersion(scenarioId: string, id: number): Promise<BriefVersion & { brief: LlmEvidenceBrief }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/evidence-brief/versions/${id}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface LlmEvidenceBrief {
  /** Les citations du texte, résolues en références numérotées et cliquables. */
  references?: BriefReference[];
  /** Les identifiants cités que le corpus ne résout pas : laissés visibles. */
  unresolved_citations?: number[];
  executive_summary?: string;
  clinical_context?: string;
  key_findings?: string[];
  recommended_actions?: string[];
  evidence_synthesis?: string;
  population_summary?: string;
  intervention_summary?: string;
  outcome_summary?: string;
  methodological_quality?: string;
  limitations?: string[];
  research_gaps?: string[];
  clinical_implications?: string;
  implementation_recommendations?: string[];
  evidence_level?: string;
  grade_recommendation?: string;
  future_research?: string;
  /** Le rapport est servi même quand le corpus a bougé depuis son écriture, ou qu'il a
   *  été écrit dans une autre langue : il arrive alors DATÉ plutôt qu'absent. Il n'était
   *  pas servi du tout, et un GET ne dépense pas, donc le panneau restait vide. */
  stale?: boolean;
  /** Les articles sur lesquels il a été écrit, et ceux que le corpus porte aujourd'hui. */
  _corpus_n?: number | null;
  _corpus_now?: number | null;
  _lang_written?: string;
  _lang_asked?: string;
  _lang_mismatch?: boolean;
  /** More of its relevant articles were read since it was written (PICO, findings, concepts,
   *  study cards, full texts): the same articles, a digest that has moved. */
  _map_moved?: boolean;
  key_references?: Array<{ title: string; year: number | null; journal: string; key_contribution: string }>;
  /**
   * One row per claim, with the certainty it is allowed to assert. `strength` is NOT
   * written by the model: it is computed from the study designs of the cited articles and
   * capped by what the corpus as a whole supports, so `basis` carries the inputs and a
   * reader can disagree with the label. `unverified_ids` lists citations that are not in
   * this scenario's corpus, reported rather than hidden.
   */
  claims?: Array<{
    claim: string;
    reasoning?: string;
    strength: string;
    article_ids: number[];
    articles: Array<{ id: number; title: string; year: number | null; study_design: string | null }>;
    basis: {
      n_articles: number;
      designs: Record<string, number>;
      from_designs: string;
      downgraded_single_study: boolean;
      capped_by_corpus: boolean;
      note?: string;
    };
    unverified_ids?: Array<number | string | null>;
  }>;
  _meta?: {
    scenario_id: string;
    scenario_name: string;
    generated_at: string;
    articles_used: number;
    articles_above_threshold: number;
    threshold: number;
    human_validated: number;
    year_range: string;
    study_designs: Record<string, number>;
    auto_generated: boolean;
    model: string;
    reasoning_effort?: string;
    /** The ceiling the claim grading applied, so "Faible" can be told apart from capped. */
    grade_ceiling?: string;
  };
  _cached?: boolean;
  _generated_at?: string | null;
  status?: string;
  message?: string;
  error?: string;
}

export async function getLlmEvidenceBrief(scenarioId: string): Promise<LlmEvidenceBrief> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/evidence-brief/llm?lang=${currentLang()}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function generateEvidenceBrief(
  scenarioId: string,
  force = false,
): Promise<{ status: string; scenario_id: string }> {
  const r = await safeFetch(
    `${API_BASE_URL}/scenarios/${scenarioId}/evidence-brief/generate?force=${force}&lang=${currentLang()}`,
    { method: 'POST', headers: authHeaders() },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getBriefGenerationStatus(
  scenarioId: string,
): Promise<{ status: string; generated_at?: string; error?: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/evidence-brief/generate/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Variables & Modele auto-rempli ──────────────────────────────────────────

export interface ScenarioVariables {
  primary_outcome?: {
    name: string;
    definition: string;
    measurement: string;
    timeframe: string;
    unit?: string;
  };
  secondary_outcomes?: Array<{ name: string; definition: string }>;
  predictor_variables?: Array<{
    name: string;
    type: string;
    definition: string;
    data_source: string;
    importance: 'high' | 'medium' | 'low';
    /** "n/N": relevant articles mentioning the variable, counted by the server over ALL
     *  of them (`_meta.evidence_count_rule`), no longer by the model over 25. */
    evidence_level: string | null;
    evidence_count?: number | null;
    machine_name?: string;
    source?: 'user' | 'public_api' | 'seir';
    // Rôle vis-à-vis du sous-modèle SEIR (annoté côté serveur, scénarios épidémiques) :
    // 'derived' = sortie du modèle remplie automatiquement ; 'parameter' = input de
    // simulation (R0/CFR…), pas une feature du prédicteur.
    _seir_role?: 'derived' | 'parameter';
    _seir_column?: string;
  }>;
  recommended_algorithm?: {
    primary: string;
    alternatives: string[];
    rationale: string;
    validation_method: string;
  };
  required_databases?: string[];
  sample_size_recommendation?: string;
  update_frequency?: string;
  alert_thresholds?: {
    green: { label?: string; range?: string; rationale?: string; description?: string; provenance?: number[] };
    orange: { label?: string; range?: string; rationale?: string; description?: string; provenance?: number[] };
    red: { label?: string; range?: string; rationale?: string; description?: string; provenance?: number[] };
  };
  implementation_notes?: string;
  validation_status?: string;
  _meta?: {
    scenario_id: string;
    generated_at: string;
    pico_articles_used: number;
    relevant_total?: number;
    corpus_total?: number;
    auto_generated: boolean;
    validation_status: string;
  };
  _validated?: boolean;
  _generated_at?: string | null;
  status?: string;
  message?: string;
  error?: string;
}

/** Un paramètre épidémiologique mis en commun sur le corpus pertinent : la valeur,
 *  son intervalle, le nombre d'études. Produit de REVUE
 *  autant que de prévision, d'où un accès qui ne passe pas par le modèle. */
/** How a parameter was pooled (seir_model.normalize_extracted_parameters): a random-effects
 *  meta-analysis, a mean of the studies (fewer than `min_studies` give an uncertainty),
 *  one study, or the model's narrative estimate. Studies weigh the same: the risk of bias
 *  is a sensitivity analysis, never a weight. */
export type EpiPoolingMethod = "random_effects" | "weighted_mean" | "single_study" | "narrative";

export interface EpiPooling {
  method: Exclude<EpiPoolingMethod, "narrative">;
  /** Random effects: the studies pooled, the scale, the heterogeneity (tau2 on that scale). */
  k?: number;
  scale?: "log" | "logit";
  pi_low?: number | null;
  pi_high?: number | null;
  /** What the SEIR projection draws from: mu +/- 1.96 sqrt(tau2 + se^2) on the pool's scale,
   *  never narrower than its interval (the t-based prediction interval is for display). */
  draw_low?: number | null;
  draw_high?: number | null;
  heterogeneity?: { Q: number; df: number; p: number; I2: number; tau2: number; band: string };
  /** The sensitivity analysis beside a random-effects pool: the same pool without the
   *  studies a reviewer judged at high risk of bias. `available` false says why not
   *  (nothing judged, nothing at high risk, too few studies left). */
  risk_of_bias?: { role: "sensitivity"; available?: boolean; reason?: string;
                   value?: number; ci_low?: number; ci_high?: number; shift_pct?: number | null;
                   n_judged?: number; n_studies?: number; n_dropped?: number; dropped?: number[] };
  /** The weights of the mean: equal, except a grey-literature observation, which is capped. */
  weights?: { role?: string; n_unweighted?: number; unweighted?: string } | string;
  /** The mean's interval is the spread of the studies (mean +/- 1.96 SD),
   *  not a 95% CI of the mean. */
  interval?: "study_spread";
  se_from?: Record<string, number>;
  n_interval_assumed?: number;
  n_without_uncertainty?: number;
  /** The fallback: how many studies give an uncertainty, against the minimum. */
  k_with_uncertainty?: number;
  min_studies?: number;
}

export interface PooledEpidemicParameter {
  value: number | null;
  ci_low: number | null;
  ci_high: number | null;
  n_studies: number | null;
  unit: string | null;
  method?: EpiPoolingMethod | null;
  pi_low?: number | null;
  pi_high?: number | null;
  pooling?: EpiPooling | null;
}

export interface EpidemicParameterCandidates {
  scenario_id: string;
  /** Compté sur TOUT le corpus pertinent, jamais sur un échantillon. */
  n_candidates: number;
  by_parameter: Record<string, number>;
  articles_listed: number;
  articles: {
    id: number; title: string; year: number | null; doi: string | null;
    study_design: string | null; quality_score: number | null; parameters: string[];
  }[];
}

export interface EpidemicParameterExtraction {
  status: string;
  scenario_id?: string;
  n_candidates?: number;
  n_articles_with_values?: number;
  disease?: string | null;
  applicable?: boolean;
  parameters?: Record<string, PooledEpidemicParameter>;
  message?: string;
}

/** Lecture seule, sans appel de modèle : ce que la littérature du scénario contient
 *  avant toute extraction. */
export async function fetchEpidemicParameterCandidates(
  scenarioId: string,
  limit = 0,
): Promise<EpidemicParameterCandidates> {
  const r = await safeFetch(
    `${API_BASE_URL}/scenarios/${scenarioId}/epidemic-parameters/candidates?limit=${limit}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Le job d'extraction ciblée tel que le serveur le dit : `running`, `done` (avec
 *  `result`), `error`, `stalled` ou `idle`. */
export interface EpidemicParameterExtractionJob {
  status: string;
  scenario_id?: string;
  result?: EpidemicParameterExtraction;
  error?: string;
  phase?: string;
  batches_done?: number;
  batches?: number;
}

async function getEpidemicParameterExtractionStatus(
  scenarioId: string,
): Promise<EpidemicParameterExtractionJob> {
  const r = await safeFetch(
    `${API_BASE_URL}/scenarios/${scenarioId}/epidemic-parameters/extract/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Lance l'extraction ciblée (le serveur la mène en arrière-plan, une seule à la fois
 *  par scénario) et la suit jusqu'à sa fin : la promesse rend la réponse de la passe,
 *  comme quand elle tournait dans la requête. Elle tournait dans la requête, sans verrou,
 *  et un délai HTTP tuait la lecture sans arrêter la dépense (audit A6-02). */
export async function extractEpidemicParameters(
  scenarioId: string,
  opts: { intervalMs?: number } = {},
): Promise<EpidemicParameterExtraction> {
  const r = await safeFetch(
    `${API_BASE_URL}/scenarios/${scenarioId}/epidemic-parameters/extract`,
    { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  const started: EpidemicParameterExtractionJob = await r.json();
  // Un serveur qui aurait répondu avec le résultat lui-même (ou `wait=true`).
  if (started.status === "done" && started.result) return started.result;
  if (started.status === "error") throw new Error(started.error ?? httpMessage(500));
  const job = pollJob<EpidemicParameterExtractionJob>({
    intervalMs: opts.intervalMs ?? 3000,
    firstDelayMs: opts.intervalMs ?? 3000,
    read: () => getEpidemicParameterExtractionStatus(scenarioId),
    running: (s) => s.status === "running",
  });
  const out = await job.promise;
  // Several reads in a row failed: the pass may still run on the server, the screen lost it.
  if (out.kind !== "done") throw new Error(httpMessage(503));
  if (out.status.status === "done" && out.status.result) return out.status.result;
  if (out.status.status === "error") throw new Error(out.status.error ?? httpMessage(500));
  // `stalled` ou `idle` (serveur redémarré pendant la passe) : la passe n'a pas rendu.
  return { status: out.status.status, scenario_id: scenarioId, message: out.status.error };
}

export async function getScenarioVariables(scenarioId: string): Promise<ScenarioVariables> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/variables?lang=${currentLang()}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function generateScenarioVariables(
  scenarioId: string,
): Promise<{ status: string; scenario_id?: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/variables/generate?lang=${currentLang()}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getVariablesGenerationStatus(
  scenarioId: string,
): Promise<{ status: string; generated_at?: string; variables_count?: number; error?: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/variables/generate/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function validateScenarioVariables(
  scenarioId: string,
  payload: { variables_json?: Record<string, unknown> },
): Promise<{ status: string; scenario_id: string; validated_at: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/variables/validate`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Modèle entraîné : run, monitoring live, évolution (Phases 3-5) ───────────

export interface ModelRun {
  status: string; // ready | empty
  run_id?: number;
  family?: string;
  task_type?: string;
  metric?: string;
  metrics?: Record<string, number>;
  best_params?: Record<string, unknown>;
  feature_importances?: { feature: string; importance: number }[];
  summary?: Record<string, unknown>;
  has_artifact?: boolean;
  created_at?: string;
  message?: string;
}

export interface ModelMonitor {
  status: string; // ready | unavailable | error
  status_color?: 'green' | 'orange' | 'red' | 'unavailable';
  status_label?: string;
  value?: number;
  kind?: string;
  unit?: string | null;
  outcome?: string | null;
  positive_class?: string | null;
  bands?: { orange: number | null; red: number | null };
  n_scored?: number;
  window?: number;
  model?: { run_id: number; family: string; task_type: string; metric: string; metrics: Record<string, number> };
  alert_thresholds?: Record<string, { label?: string; condition?: string }>;
  /** When this monitor was computed (stored runs: by the daily schedule, by hand, or at the
   *  first read of a new model), not when it was read. `generated_at` repeats it. */
  computed_at?: string | null;
  generated_at?: string | null;
  stored?: boolean;
  monitor_run_id?: number | null;
  triggered_by?: "worker" | "manual" | "first_read" | null;
  /** The last stored runs, oldest first. */
  history?: ModelMonitorPoint[];
  schedule?: { at: string | null; timezone: string; enabled: boolean };
  next_run_at?: string | null;
  message?: string;
}

export interface ModelMonitorPoint {
  id: number;
  computed_at: string | null;
  status: string;
  status_color: string | null;
  value: number | null;
  model_run_id: number | null;
  triggered_by: string | null;
}

export interface SpecDiff {
  has_changes: boolean;
  outcome_changed: boolean;
  outcome_fields: Record<string, { old: unknown; new: unknown }>;
  features_added: string[];
  features_removed: string[];
  features_changed: { machine_name: string; fields: Record<string, { old: unknown; new: unknown }> }[];
  algorithm_changed: boolean;
  algorithm_fields: Record<string, { old: unknown; new: unknown }>;
  /** The SEIR inputs. Absent from the diff until now, so a regeneration could take R0
   *  from 2.1 to 4.8 and the screen show no difference. */
  epidemic_parameters?: {
    params_added: string[];
    params_removed: string[];
    params_shifted: { param: string; old: number | null; new: number | null; relative: number | null }[];
    applicable_changed: boolean;
    applicable: { old: boolean; new: boolean };
    has_changes: boolean;
  };
  summary: {
    added: number; removed: number; changed: number;
    outcome_changed: boolean; algorithm_changed: boolean;
    epidemic_parameters_changed?: boolean;
  };
}

export interface SpecProposal {
  status: string; // ready | empty | generating | error
  diff?: SpecDiff;
  proposal_spec?: Record<string, unknown>;
  active_version?: number;
  generated_at?: string;
  message?: string;
  error?: string;
}

export async function getModelRun(scenarioId: string): Promise<ModelRun> {
  // Authentifié, comme getModelDataset : le modèle est entraîné sur les données chargées,
  // et ses importances et son résumé en sont tirés.
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/run`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function trainModel(scenarioId: string): Promise<{ status: string; scenario_id?: string; n_trials?: number }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/train`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// Entraîne plusieurs familles (LightGBM/XGBoost/GB/RF/linéaire) et garde la
// meilleure. Partage le même job + endpoint de statut que trainModel.
export async function compareModels(scenarioId: string): Promise<{ status: string; scenario_id?: string; n_trials?: number; mode?: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/compare`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function generateSyntheticData(
  scenarioId: string,
  nRows = 400,
): Promise<{ status: string; n_rows?: number; n_cols?: number }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/data/synthetic?n_rows=${nRows}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface ModelDataset {
  status: string; // ready | empty
  dataset_id?: number;
  n_rows?: number;
  n_cols?: number;
  validation?: {
    matched_features?: string[];
    missing_user?: string[];
    missing_public?: string[];
    missing_seir?: string[];
    target_present?: boolean;
    readiness?: { can_train: boolean; reasons: string[]; auto_fetchable?: string[] };
  };
  is_synthetic?: boolean;
  created_at?: string;
  message?: string;
}

export async function getModelDataset(scenarioId: string): Promise<ModelDataset> {
  // Authentifié : le schéma des données uploadées n'est pas public.
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/data`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ── Phase 2: public-data connectors + auto-fetch ────────────────────────────
export interface ConnectorVariable { machine_name: string; label: string; unit?: string; dtype?: string; }
export interface DataConnector {
  id: string; name: string; provider: string; license: string; geo: string;
  commercial_ok: boolean; variables: ConnectorVariable[];
  params_schema?: Record<string, string>; notes?: string;
}

/** List the public-data connectors the app can auto-fetch variables from. */
export async function listDataConnectors(): Promise<DataConnector[]> {
  const r = await safeFetch(`${API_BASE_URL}/model/connectors`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return (await r.json()).connectors ?? [];
}

export interface AutoFetchMapping { template_column: string; connector_id: string; connector_variable: string; }
export interface AutoFetchResponse {
  status: string; dataset_id?: number; n_rows: number; n_cols: number; frequency: string;
  filled_columns: string[]; still_needed_user_columns: string[];
  fetch_errors: Record<string, string>; validation?: ModelDataset["validation"];
  preview: Array<Record<string, unknown>>; training_started?: boolean;
}

/** Assemble the model dataset from public connectors instead of a CSV upload. */
export async function autoFetchModelData(scenarioId: string, payload: {
  region?: string; lat?: number; lon?: number; start_date: string; end_date: string;
  frequency?: string; mappings: AutoFetchMapping[]; auto_train?: boolean;
}): Promise<AutoFetchResponse> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/data/auto-fetch`, {
    method: 'POST', headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getModelTrainStatus(scenarioId: string): Promise<{ status: string; error?: string; metrics?: Record<string, number> }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/train/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getModelMonitor(scenarioId: string): Promise<ModelMonitor> {
  // Authentifié : la valeur courante est calculée sur les dernières lignes des données chargées.
  // Le dernier calcul STOCKÉ, avec sa date et son historique : la lecture ne recalcule pas.
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/monitor?lang=${currentLang()}`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** "Run now": compute the monitor of the active model and store it (write key). */
export async function runModelMonitor(scenarioId: string): Promise<ModelMonitor> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/monitor/run?lang=${currentLang()}`,
    { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ── SEIR projection (literature-parameterized compartmental model) ──────────
export interface SeirBand { median: number[]; lower: number[]; upper: number[]; }
export interface SeirSummaryBand { median: number; lower: number; upper: number; }
export interface SeirParamValue {
  value: number;
  ci_low: number | null;
  ci_high: number | null;
  unit?: string;
  n_studies?: number;
  provenance?: number[];
  overridden?: boolean;
  method?: EpiPoolingMethod | null;
  pooling?: EpiPooling | null;
  /** The interval the projection draws this parameter from (a random-effects pool only;
   *  a value typed by hand has none). */
  draw_low?: number | null;
  draw_high?: number | null;
}
export interface SeirOverride { value: number; ci_low?: number | null; ci_high?: number | null; }
export interface SeirProjection {
  applicable: boolean;
  scenario_id: string;
  /** Texte français du backend (API / logs). L'UI affiche la traduction de `reason_code`. */
  reason?: string;
  /** Porte fermée, identifiant stable : traduit dans la langue choisie (seirReasonText). */
  reason_code?: "no_parameters" | "not_transmissible" | "no_transmission_parameter" | string;
  model?: string;
  disease?: string | null;
  /** true = projection obtenue via des paramètres SAISIS, pas extraits de la littérature. */
  forced?: boolean;
  /** Provenance du R₀ effectivement simulé - l'UI ne doit pas présenter "assumed"/"user" comme sourcé. */
  r0_source?: "literature" | "user" | "assumed" | "demo";
  /** The parameters of the built-in demonstration scenario: written by hand, not extracted
   *  from a corpus. Their sources read "demo". */
  is_demo?: boolean;
  /** The infectious period decides gamma, hence the peak day, the peak height, the
   *  growth rate and the epidemic duration. It was silently set to 7 days on any corpus
   *  that does not report one, and the resulting curve was labelled "from the
   *  literature". Its provenance now travels with it. */
  infectious_period_days?: number | null;
  infectious_period_source?: "literature" | "user" | "assumed" | "demo";
  parameter_sources?: Record<string, "literature" | "user" | "assumed" | "demo">;
  assumed_parameters?: string[];
  /** Paramètres extraits mais inexploitables (le backend nomme ce qui manque). */
  missing?: string[];
  available_parameters?: string[];
  n_samples?: number;
  /** Tirages écartés de l'ensemble (divergence numérique) - diagnostic d'un IC d'entrée trop large. */
  n_dropped?: number;
  population?: number;
  initial_infected?: number;
  geography?: string | null;
  dates?: (string | number)[];
  series?: {
    incidence: SeirBand;
    prevalence: SeirBand;
    cumulative: SeirBand;
    deaths: SeirBand;
    r_eff: SeirBand;
    vaccinated?: SeirBand;     // présent si le modèle a une vaccination (V)
    quarantined?: SeirBand;    // présent si le modèle a une quarantaine (Q)
  };
  summary?: {
    model: string;
    r0: SeirSummaryBand;
    peak_incidence: SeirSummaryBand;
    peak_incidence_day: SeirSummaryBand;
    peak_prevalence: SeirSummaryBand;
    peak_prevalence_day: SeirSummaryBand;
    attack_rate: SeirSummaryBand;
    total_deaths: SeirSummaryBand;
    total_vaccinated?: SeirSummaryBand;
    peak_quarantine?: SeirSummaryBand;
  };
  parameters?: Record<string, SeirParamValue>;
  effective_parameters?: Record<string, SeirParamValue>;
  overrides_applied?: Record<string, number>;
  observed?: SeirObserved | null;        // série réelle superposée (si attachée)
}

export interface SeirObservedPoint { day: number; value: number; }
export interface SeirObserved {
  column: string; label?: string | null; source?: string | null; n: number;
  start_date?: string | null; scale?: number | null; fit_r2?: number | null;
  shift_days?: number | null;
  points: SeirObservedPoint[];           // en unités MODÈLE, au jour aligné
}
export interface SeirCalibration {
  ok: boolean; fitted_r0?: number; scale?: number; shift_days?: number;
  rmse?: number; r2?: number; n_points?: number; column?: string;
  horizon_days?: number; literature_r0?: number | null; detail?: string;
}

export async function fetchSeirProjection(
  scenarioId: string,
  params: { days?: number; start_date?: string; population?: number; initial_infected?: number; n_samples?: number } = {},
): Promise<SeirProjection> {
  const q = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => { if (v != null) q.set(k, String(v)); });
  const qs = q.toString();
  // A projection other than the default one asks for the key: it is computed on demand.
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/seir/projection${qs ? `?${qs}` : ""}`,
    { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The rows of a model's dataset an export carries, and of how many: the API carries at most
 *  50,000 (`X-Dataset-Rows`, `X-Dataset-Rows-Total`, and `rows_truncated` in the JSON). */
export interface DatasetRows { rows: number; total: number }

/** The counts an export's headers state, or null when it carries no dataset. */
export function datasetRowsOf(headers: Headers): DatasetRows | null {
  const rows = Number(headers.get("X-Dataset-Rows"));
  const total = Number(headers.get("X-Dataset-Rows-Total"));
  return headers.get("X-Dataset-Rows") !== null && Number.isFinite(rows) && Number.isFinite(total)
    ? { rows, total } : null;
}

/** The counts when the export was cut short of the whole dataset, else null: what the screen says. */
export function datasetCut(d: DatasetRows | null): DatasetRows | null {
  return d && d.rows < d.total ? d : null;
}

// Bundle de reproductibilité d'un modèle (spec + runs + hyperparamètres + dataset, au plus
// 50 000 lignes + prédiction) - authentifié (expose le schéma/les données du scénario).
export async function exportModelBundle(
  scenarioId: string, includeData = true, lang?: string,
): Promise<{ bundle: Record<string, unknown>; rows: DatasetRows | null }> {
  const q = new URLSearchParams({ include_data: String(includeData) });
  if (lang) q.set("lang", lang);
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/export?${q}`,
    { headers: authHeaders() }, { timeoutMs: 0 });
  if (!r.ok) throw await fail(r);
  return { rows: datasetRowsOf(r.headers), bundle: await r.json() };
}

// ─── Relevant articles export (csv, xlsx, ris, bibtex, json, md) ─────────────
export const RELEVANT_EXPORT_FORMATS = ["csv", "xlsx", "ris", "bibtex", "json", "md"] as const;
export type RelevantExportFormat = typeof RELEVANT_EXPORT_FORMATS[number];

/** The relevant articles of a scenario as a file; the filename comes from the API. */
export async function exportRelevantArticles(
  scenarioId: string,
  format: RelevantExportFormat,
  opts: { includeAbstract?: boolean; threshold?: number } = {},
): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams({ format });
  if (opts.includeAbstract === false) params.set("include_abstract", "false");
  // The threshold currently shown, so the file matches the count next to the button.
  if (typeof opts.threshold === "number") params.set("threshold", String(opts.threshold));
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/relevant/export?${params}`, undefined, { timeoutMs: 0 });
  if (!r.ok) throw await fail(r);
  const disposition = r.headers.get("Content-Disposition") ?? "";
  const m = /filename="?([^";]+)"?/.exec(disposition);
  return { blob: await r.blob(), filename: m?.[1] ?? `relevant-articles.${format === "bibtex" ? "bib" : format}` };
}

/** Every article the search found, relevant or not (below the threshold and excluded
 *  included), in the same formats and columns; `exportRelevantArticles` is the subset the
 *  analyses read. */
export async function exportScenarioCorpus(
  scenarioId: string,
  format: RelevantExportFormat,
  opts: { includeAbstract?: boolean } = {},
): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams({ format });
  if (opts.includeAbstract === false) params.set("include_abstract", "false");
  return _exportResponse(`${scenarioBase(scenarioId)}/${scenarioId}/corpus/export?${params}`,
    format, "whole-corpus");
}

/** Shared tail of every subset export: read the server's filename, hand back the blob. */
async function _exportResponse(
  url: string, format: RelevantExportFormat, fallback: string, init?: RequestInit,
): Promise<{ blob: Blob; filename: string }> {
  // A read, even as a POST: a 502/503/504 is retried like a GET's.
  const r = await safeFetch(url, init, { timeoutMs: 0, ...(init ? { retryOn5xx: true } : {}) });
  if (!r.ok) throw await fail(r);
  const m = /filename="?([^";]+)"?/.exec(r.headers.get("Content-Disposition") ?? "");
  const ext = format === "bibtex" ? "bib" : format;
  return { blob: await r.blob(), filename: m?.[1] ?? `${fallback}.${ext}` };
}

// ─── Narrowing the corpus by cluster or concept ──────────────────────────────
// The narrowing is a screening decision, written as `excluded` on this scenario's link
// rows, so PRISMA, the extractions, the exports and the threshold curve all pick it up
// without being told. `undecided` is the number to read before applying: articles the
// selection cannot judge (outside the capped clustering, or with no extracted concepts).
// They are kept unless `unassigned: "exclude"` says otherwise.
//
// These four go to /user-scenarios directly, the prefix `scenarioBase` gives every scenario.

export interface SubsetSelection {
  clusters?: number[];
  concepts?: string[];                       // "type:label", the map's canonical English
  concept_mode?: "any" | "all";
  /** The concept map as composed (its filters), resolved on the full concept index:
   *  what the user chose, never what the screen had room to draw. */
  concept_filter?: ConceptMapFilter;
  /** Vocabulary labels from `api/study_design`, as the charts display them. */
  designs?: string[];
  levels?: string[];
  /** ISO2 codes of the countries to keep, as the Geography tab resolves them from each
   *  paper's own text, plus the pseudo-code "EUROPE" for every NUTS country at once
   *  (it also keeps the European papers that name no single country). */
  countries?: string[];
  /** Une condition par variable du registre. Les variables que les cinq dimensions
   *  ci-dessus couvrent déjà y sont redirigées par le serveur, de sorte que « pays Italie »
   *  écrit ici et écrit dans `countries` fasse exactement la même chose. */
  conditions?: SubsetCondition[];
  combine?: "any" | "all";
  unassigned?: "keep" | "exclude";
  reason?: string;
}

export interface SubsetCondition {
  variable: string;
  /** Les modalités gardées. Pour une variable numérique, donner `min` et/ou `max`. */
  values?: string[];
  min?: number | null;
  max?: number | null;
}

export interface SubsetPlan {
  relevant: number;
  keep: number;
  exclude: number;
  undecided: number;
  /** Gardés malgré la condition parce qu'un relecteur les avait inclus à la main. */
  kept_manual?: number;
  by_dimension: Record<string, { in: number; out: number; unknown: number }>;
  combine: string;
  unassigned: string;
  reason: string;
  meta: Record<string, any>;
  exclude_sample: number[];
  undecided_sample: number[];
  applied?: number;
  status?: string;
  caveat?: string;
  message?: string;
}

export interface SubsetState {
  scenario_id: string;
  narrowed: boolean;
  excluded_by_scope: number;
  /** The boundary: the narrowing only judged articles relevant at this threshold. */
  judged_above_threshold: number | null;
  steps: Array<{
    reason: string; articles: number; applied_at: string | null;
    applied_at_threshold: number | null;
  }>;
}

export async function previewScenarioSubset(
  scenarioId: string, selection: SubsetSelection,
): Promise<SubsetPlan> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/subset/preview`, {
    method: 'POST',
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(selection),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function applyScenarioSubset(
  scenarioId: string, selection: SubsetSelection,
): Promise<SubsetPlan> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/subset/apply`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(selection),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Un corps de réponse rendu à l'utilisateur comme fichier, sous le nom que le serveur
 *  donne : lui seul sait combien d'articles il a mis dedans et sous quel format. */
async function downloadResponse(r: Response, fallback: string): Promise<void> {
  if (!r.ok) throw await fail(r);
  const name = (r.headers.get("Content-Disposition") || "")
    .match(/filename="?([^"]+)"?/)?.[1] || fallback;
  const url = URL.createObjectURL(await r.blob());
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = name;
    a.click();
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** Les articles que la sélection GARDE, en fichier. N'applique rien : les conditions
 *  partent en POST, donc le téléchargement passe par un blob et non par un lien. */
export async function downloadScenarioSubset(
  scenarioId: string, selection: SubsetSelection, format = "csv", includeAbstract = true,
): Promise<void> {
  const qs = `format=${encodeURIComponent(format)}&include_abstract=${includeAbstract}`;
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/subset/export?${qs}`,
    { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(selection) });
  await downloadResponse(r, `selection-${scenarioId}.${format === "xlsx" ? "xlsx" : "csv"}`);
}

export async function fetchScenarioSubsetState(scenarioId: string): Promise<SubsetState> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/subset`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function undoScenarioSubset(
  scenarioId: string, reason?: string,
): Promise<{ restored: number; status: string }> {
  const qs = reason ? `?reason=${encodeURIComponent(reason)}` : '';
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/subset/undo${qs}`, {
    method: 'POST', headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}


/** One cluster's articles. Complete for that cluster; the clustering itself is a
 *  projection over the most relevant CLUSTER_MAX_DOCS, which the file states. */
export async function exportClusterArticles(
  scenarioId: string, clusterId: number, format: RelevantExportFormat,
  opts: { includeAbstract?: boolean; lang?: string } = {},
): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams({ format });
  if (opts.includeAbstract === false) params.set("include_abstract", "false");
  if (opts.lang) params.set("lang", opts.lang);
  return _exportResponse(
    `${scenarioBase(scenarioId)}/${scenarioId}/clusters/${clusterId}/export?${params}`,
    format, `cluster-${clusterId}`);
}

/** The concept map as the user composed it: hidden types, minimum number of articles,
 *  concepts removed by hand (`type:label`). The server applies it to the full index. */
export interface ConceptMapFilter {
  exclude_types: string[];
  min_count: number;
  exclude: string[];
}

/** The articles behind one concept, a selection of them, or the composed map. `mode` is
 *  "any" for the union, "all" for the intersection. Everything is resolved server-side
 *  on the FULL concept index of the relevant articles, never on the drawn map: its node
 *  cap, its fourteen concepts per type and its 40 articles per node are display cuts.
 *  `composed` exports the map as composed (its filters) instead of a list of concepts. */
export async function exportConceptArticles(
  scenarioId: string, concepts: Array<{ type: string; label: string }>,
  format: RelevantExportFormat,
  opts: { includeAbstract?: boolean; mode?: "any" | "all"; composed?: ConceptMapFilter } = {},
): Promise<{ blob: Blob; filename: string }> {
  const params = new URLSearchParams({ format });
  if (opts.composed) {
    params.set("composed", "true");
    if (opts.composed.exclude_types.length) params.set("exclude_types", opts.composed.exclude_types.join(","));
    params.set("min_count", String(opts.composed.min_count));
    if (opts.composed.exclude.length) params.set("exclude", opts.composed.exclude.join("|"));
  } else {
    params.set("concepts", concepts.map(c => `${c.type}:${c.label}`).join("|"));
  }
  if (opts.mode) params.set("mode", opts.mode);
  if (opts.includeAbstract === false) params.set("include_abstract", "false");
  return _exportResponse(
    `${scenarioBase(scenarioId)}/${scenarioId}/concepts/export?${params}`, format,
    opts.composed ? "concept-map" : "concepts");
}

/** An explicit list of articles: the RAG sources, a filtered map, a hand-picked set.
 *  Ids outside this scenario are dropped server-side, never exported. The list travels
 *  in the BODY of a POST: in a query string, a few thousand ids exceeded the request
 *  line nginx accepts (414). */
export async function exportArticleIds(
  scenarioId: string, ids: number[], format: RelevantExportFormat,
  opts: { includeAbstract?: boolean; label?: string } = {},
): Promise<{ blob: Blob; filename: string }> {
  const body: Record<string, unknown> = { ids, format };
  if (opts.label) body.label = opts.label;
  if (opts.includeAbstract === false) body.include_abstract = false;
  return _exportResponse(
    `${scenarioBase(scenarioId)}/${scenarioId}/articles/export`, format,
    opts.label ?? "selection",
    { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

/** Hand a blob to the browser as a download. */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Même export, en classeur Excel (.xlsx) : feuilles Variables / Dataset (valeurs +
// issue, au plus 50 000 lignes) / Model runs. Renvoie le binaire à télécharger, et les
// lignes qu'il porte.
export async function exportModelXlsx(
  scenarioId: string, lang?: string,
): Promise<{ blob: Blob; rows: DatasetRows | null }> {
  const q = lang ? `?lang=${encodeURIComponent(lang)}` : "";
  const r = await safeFetch(
    `${API_BASE_URL}/scenarios/${scenarioId}/model/export.xlsx${q}`,
    { headers: authHeaders() }, { timeoutMs: 0 });
  if (!r.ok) throw await fail(r);
  return { rows: datasetRowsOf(r.headers), blob: await r.blob() };
}

// Projection AVEC paramètres modifiés par l'utilisateur (onglet SEIR) - explore des
// variantes sans altérer les paramètres source extraits de la littérature.
export async function postSeirProjection(
  scenarioId: string,
  body: {
    days?: number; start_date?: string; population?: number; initial_infected?: number;
    n_samples?: number; overrides?: Record<string, SeirOverride>;
  } = {},
): Promise<SeirProjection> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/seir/projection`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// Attache une série OBSERVÉE (réelle) au SEIR : upload de points {date|day, value}
// OU tirage d'un connecteur (foph-sentinella-ili, foph-wastewater…). Superposée au
// graphe + base de la calibration. Au moins 3 points.
export async function postSeirObserved(
  scenarioId: string,
  body: {
    points?: { date?: string | number; day?: number; value: number }[];
    connector_id?: string; connector_variable?: string; region?: string;
    start_date?: string; end_date?: string; column?: string; label?: string;
  },
): Promise<{ ok: boolean; n: number; column: string; source: string; label?: string; start_date?: string | null }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/seir/observed`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function deleteSeirObserved(scenarioId: string): Promise<{ ok: boolean }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/seir/observed`, {
    method: "DELETE", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// Calibre R0 (+ échelle + décalage temporel) du SEIR sur la série observée attachée.
export async function calibrateSeir(
  scenarioId: string,
  body: { column?: string; overrides?: Record<string, SeirOverride>; days?: number } = {},
): Promise<SeirCalibration> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/seir/calibrate`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface ProvArticle {
  id: number;
  title: string;
  year?: number | null;
  doi?: string | null;
  citation_count?: number | null;
  url?: string | null;
}

export interface ModelSpecResponse {
  status: string; // ready | empty | legacy
  outcome?: { name?: string; machine_name?: string; task_type?: string; unit?: string; best_article?: ProvArticle | null };
  features?: Array<{ name?: string; machine_name?: string; dtype?: string; source?: string; importance?: string; best_article?: ProvArticle | null }>;
  algorithm?: { family?: string; metric?: string; candidates?: string[]; best_article?: ProvArticle | null };
  // Modalités d'alerte (seuils green/orange/red) enrichies côté serveur : chaque
  // niveau porte l'article source le plus pertinent + la liste résolue, pour lier
  // la modalité aux articles du pool pertinent qui la justifient.
  alert_thresholds?: Record<string, {
    label?: string; range?: string; rationale?: string; description?: string;
    best_article?: ProvArticle | null;
    provenance_articles?: ProvArticle[];
  }>;
  provenance_index?: Record<string, ProvArticle>;
  validated?: boolean;
  message?: string;
  /** Incremented by every change of the spec: the spec editor is keyed on it. */
  version?: number | null;
}

export async function getScenarioModelSpec(scenarioId: string): Promise<ModelSpecResponse> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/spec?lang=${currentLang()}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface EditSpecPayload {
  algorithm_family?: string;
  metric?: string;
  task_type?: string;
  positive_class?: string | null;
  remove_features?: string[];                                  // machine_names to drop
  add_features?: { name: string; dtype?: string; importance?: string }[];
  retrain?: boolean;
}

export interface EditSpecResponse {
  status: string;                                              // updated | unchanged
  new_version?: number;
  outcome?: { machine_name?: string; name?: string; task_type?: string; positive_class?: string | null };
  algorithm?: { family?: string; metric?: string };
  features?: { name: string; machine_name: string; dtype: string; importance?: string }[];
  warnings?: string[];
  retrain_started?: boolean;
}

// Édite directement le spec actif (famille, task_type, ajout/suppression de
// variables) et ré-entraîne si demandé. lang → alertes task↔cible localisées.
export async function editModelSpec(scenarioId: string, payload: EditSpecPayload): Promise<EditSpecResponse> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/spec/edit?lang=${currentLang()}`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(payload),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// Outcomes prêts à l'emploi (GESICA) : surcharge urgences, occupation lits, appels, pic d'appels.
export interface OutcomeTemplate {
  id: string; name: string; description: string;
  outcome: { name: string; machine_name: string; task_type: string; unit?: string; positive_class?: string | null };
  algorithm: { family: string; metric?: string; quantile?: number };
  features: { name: string; machine_name: string; dtype: string }[];
}
export async function listOutcomeTemplates(): Promise<OutcomeTemplate[]> {
  // Names and descriptions in the interface's language.
  const r = await safeFetch(`${API_BASE_URL}/model/outcome-templates?lang=${currentLang()}`);
  if (!r.ok) throw await fail(r);
  return (await r.json()).templates ?? [];
}
export async function applyOutcomeTemplate(scenarioId: string, templateId: string): Promise<{ status: string; model_spec?: unknown }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/outcome-template`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ template_id: templateId }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function proposeSpec(scenarioId: string): Promise<{ status: string; scenario_id?: string }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/spec/propose?lang=${currentLang()}`, { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function getSpecProposal(scenarioId: string): Promise<SpecProposal> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/spec/proposal`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function validateSpecProposal(
  scenarioId: string,
  action: 'accept' | 'reject',
): Promise<{ status: string; new_version?: number; retrain_started?: boolean }> {
  const r = await safeFetch(`${API_BASE_URL}/scenarios/${scenarioId}/model/spec/proposal/validate`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ action }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Assistant IA filtre par seuil ───────────────────────────────────────────

export function askScenarioRagStreamFiltered(
  scenarioId: string,
  question: string,
  callbacks: RagStreamCallbacks,
): () => void {
  let aborted = false;
  const controller = new AbortController();

  (async () => {
    try {
      const resp = await safeFetch(`${API_BASE_URL}/ask/stream/filtered`, {
        method: 'POST',
        headers: authHeaders({ "Content-Type": "application/json" }),
        // No `top_k`: the server's default (24 articles, one excerpt each) applies. This
        // sent 12, half the evidence the server would otherwise put behind each answer.
        body: JSON.stringify({
          question,
          project_context: 'literev',
          scenario_id: scenarioId,
          lang: currentLang(),
        }),
        signal: controller.signal,
      });

      if (!resp.ok) throw await fail(resp);
      if (!resp.body) throw new ApiError(httpMessage(502), 502);

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '';

      while (!aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() ?? '';

        for (const line of lines) {
          if (line.startsWith('event: sources')) continue;
          if (line.startsWith('event: meta')) continue;
          if (line.startsWith('event: error')) continue;
          if (line.startsWith('event: cut')) continue;
          if (line.startsWith('event: done')) {
            callbacks.onDone();
            return;
          }
          if (line.startsWith('data: ')) {
            const raw = line.slice(6).trim();
            if (!raw || raw === '{}') continue;
            try {
              const parsed = JSON.parse(raw);
              if (parsed.token !== undefined) {
                callbacks.onToken(parsed.token);
              } else if (Array.isArray(parsed)) {
                callbacks.onSources(parsed as ScenarioRagSource[]);
              } else if (parsed.papers_used !== undefined) {
                callbacks.onMeta?.(parsed as RagMeta);
              } else if (parsed.cut === true) {
                callbacks.onCut?.();
              } else if (parsed.error) {
                // An error ends the answer: the server sends no `done` after it, and the end of
                // the stream must not call `onDone` either, which archives the text received so
                // far as a finished answer (a declined or failed partial).
                callbacks.onError(assistantErrorMessage(String(parsed.error)));
                return;
              }
            } catch { /* a data line that is not JSON is skipped, and the stream goes on */ }
          }
        }
      }
      callbacks.onDone();
    } catch (e) {
      if (!aborted) callbacks.onError(errorText(e));
    }
  })();

  return () => {
    aborted = true;
    controller.abort();
  };
}

// ─── Live Federated Search ────────────────────────────────────────────────────

export interface LiveSearchResult {
  title: string;
  abstract?: string | null;
  doi?: string | null;
  year?: number | null;
  authors?: string[];
  journal?: string | null;
  url?: string | null;
  external_id?: string | null;
  source_name: string;
  in_local_db: boolean;
  semantic_score?: number | null;
  lexical_score?: number | null;
  hybrid_score?: number | null;
  also_in_sources?: string[];
}

export interface LiveSearchResponse {
  results: LiveSearchResult[];
  total: number;
  new_count: number;
  corpus_total?: number;
  corpus_above_threshold?: number;
  threshold?: number;
  /** Only the sources whose answer is in `results`: a source that failed is no longer
   *  listed here, because the panel printed it among the sources it had searched. */
  sources_queried: string[];
  /** Per source: ok, empty, partial, error, timeout, with its latency and count. Built
   *  and returned by the API since the start, and rendered nowhere until now. */
  source_status?: Record<string, {
    status: string;
    count?: number;
    fetched?: number;
    latency_ms?: number | null;
    error?: string;
    /** The exact query this source received, and how the search derives that source's
     *  query (whole, parts, reduced, keywords, skipped): the panel searches the question
     *  the search sends. `query_note` says what the preview sends when the search sends
     *  something a single query cannot (OpenAlex in parts). */
    query_sent?: string;
    query_how?: string;
    query_note?: string;
  }>;
  source_raw_counts?: Record<string, number>;
  /** Always false now: a preview launches nothing. The new records enter the corpus
   *  through `ingestLiveRecords`, on request. */
  ingesting_background: boolean;
  ingest?: { route: string; new_count: number };
}

export async function searchLive(
  scenarioId: string,
  maxPerSource = 50,
): Promise<LiveSearchResponse> {
  const r = await safeFetch(
    // A preview: it builds nothing and starts nothing, so it carries no language.
    `${API_BASE_URL}/user-scenarios/${scenarioId}/search/live?max_per_source=${maxPerSource}`,
    { method: 'POST', headers: authHeaders() },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface LiveIngestReport {
  scenario_id: string;
  received: number;
  added: number;
  already_in_corpus: number;
  failed: number;
  scoring_started: boolean;
  records: { id?: number; title?: string; status: string; error?: string }[];
}

/** Add the previewed records the reviewer chose to the corpus, and those only: never a
 *  search, never a pipeline. The preview used to start the whole exhaustive search and
 *  the paid pipeline as soon as one record was new (audit A2-05, A8-06). */
export async function ingestLiveRecords(
  scenarioId: string,
  records: LiveSearchResult[],
  include = false,
): Promise<LiveIngestReport> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/search/live/ingest`,
    { method: 'POST', headers: { ...authHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({ records, include }) },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface SearchStrategy {
  general: string;
  pubmed: string;
  /** "reviewer": the PubMed variant was written by hand, and is sent as it is. */
  pubmed_by?: "reviewer";
  explanation: string;
  /** The first strategy found almost nothing in PubMed and was rewritten: its two counts. */
  broadened?: { before: number; after: number };
  synonyms: string[][];
  /** No usable strategy: the search runs on the query as typed. */
  degraded?: boolean;
  /** The model's answer was cut at its token limit (`degraded_reason: "truncated"`),
   *  and `reason` says so in a sentence. */
  truncated?: boolean;
  degraded_reason?: string;
  reason?: string;
  /** The query as the user entered it. A Boolean strategy is used exactly as entered:
   *  `general` and `pubmed` are this text, however long. */
  entered_query?: string;
  /** "boolean": a strategy kept as entered; "natural": a sentence translated. */
  input_kind?: "boolean" | "natural";
  /** A correction PROPOSED for a query used as entered (unbalanced parentheses or quotes,
   *  operators that make no sense, a misused field tag...). Never applied by the server:
   *  the user accepts it, or keeps the query as entered. */
  proposed_query?: string | null;
  /** Why, in one or two sentences, in the interface language. */
  proposal_reason?: string | null;
  proposal_reasons?: Record<string, string> | null;
  /** What was found: "unclosed_parenthesis", "unmatched_closing_parenthesis",
   *  "unpaired_quote", "typographic_quotes", "single_quotes" (Embase's 'phrase'),
   *  "unpaired_single_quote", and "model" when the model proposed it. */
  proposal_issues?: string[];
  /** The sentence the two relevance scores compare each record to. `null` means nobody
   *  asked the question, and both scores read the Boolean strategy, which is what every
   *  scenario did until now: a strategy of 3,000 characters that neither the embedding nor
   *  the cross-encoder reads as a question. */
  scoring_question?: string | null;
  /** Who wrote it: "model", "reviewer", or "query" when the query was already a sentence. */
  scoring_question_by?: string | null;
}

/** What `PUT .../scoring-question` answers. Saving does not rescore: the stored scores
 *  still answer the previous text, which `scores_stale` says. */
export interface SavedScoringQuestion {
  scenario_id: string;
  question: string | null;
  scoring_question_by: string;
  chars: number;
  strategy_chars: number;
  saved: boolean;
  scored_articles: number;
  scores_stale: boolean;
}

/** What each database will receive of a query, before any search runs: whole, in the
 *  request body, split into parts whose union is the query, reduced (the only form that
 *  drops terms), or keywords for an API that reads no boolean. */
export interface SourcePlanRow {
  source: string;
  how: "whole" | "body" | "parts" | "reduced" | "keywords";
  /** The EXACT string, or strings, that database receives, in its own syntax: one entry
   *  normally, one per part when the query is split, the keyword bag when the API cannot
   *  express the boolean. What a reviewer pastes into that database's own site. */
  sent: string[];
  encoded?: number;
  limit?: string | null;
  limit_value?: number;
  parts?: number | null;
  operators?: number;
  /** In English, for the logs; the interface shows `note_code` in the reader's language. */
  note?: string;
  note_code?: "no_boolean" | "free_text" | "core_exclusions" | "pubmed_unreadable"
    | "epmc_too_long" | "url_limit" | "no_syntax";
  note_detail?: string;
  /** The publication period, for a database that takes it beside the query. */
  limits?: string;
}

export interface SourceQueryPlan {
  scenario_id?: string;
  query_chars: number;
  /** The text that was planned: the strategy the federation sends, not necessarily the
   *  question that was typed. */
  query?: string;
  /** `strategy` when the stored boolean was planned, `query` when it fell back. */
  planned_from?: "strategy" | "query";
  pubmed_query?: string;
  plan: SourcePlanRow[];
  whole: string[];
  body: string[];
  parts: Record<string, number | null>;
  reduced: string[];
  keywords: string[];
}

/** What `PUT .../search-strategy` answers: the plan of the saved strategy, plus whether a
 *  real imbalance was found (saved as typed, with a correction PROPOSED). */
export interface SavedSearchStrategy extends SourceQueryPlan {
  saved: boolean;
  corpus_stale: boolean;
  /** The scenario carries a scoring question, and it was written from the PREVIOUS
   *  strategy: it still answers that one until someone asks for another. */
  scoring_question_stale?: boolean;
  forgotten_source_answers: number;
  issues: Array<{ kind: string; count: number }>;
  fixed: string | null;
}

export async function fetchSourceQueryPlan(scenarioId: string): Promise<SourceQueryPlan> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/source-query-plan`,
                            { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Replace a scenario's search strategy with the one the reviewer wrote. Saved AS TYPED:
 *  a real imbalance comes back as `issues` with a PROPOSED `fixed`, never applied. Saving
 *  does not move the corpus (`corpus_stale`), only running the search again does. */
export async function putSearchStrategy(scenarioId: string, general: string,
                                        pubmed?: string): Promise<SavedSearchStrategy> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/search-strategy`, {
    method: 'PUT',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(pubmed ? { general, pubmed } : { general }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Query ONE database again, and only that one: the rest of the federation is replayed
 *  from the cached answers. `resume` keeps the position a cut source stopped at. */
export async function rerunScenarioSource(
  scenarioId: string, source: string, opts?: { resume?: boolean; lang?: string },
): Promise<{ status: string; source: string; forgot_cached_answer: boolean;
             replayed_from_cache: string[]; message: string }> {
  const qs = new URLSearchParams();
  if (opts?.resume === false) qs.set("resume", "false");
  if (opts?.lang) qs.set("lang", opts.lang);
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/sources/${encodeURIComponent(source)}/rerun`
    + (qs.toString() ? `?${qs}` : ""),
    { method: 'POST', headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The same plan for a query that has no scenario yet: the search page composes the
 *  boolean, shows it, and launches. Pure on the server, so it costs nothing. */
export async function fetchSourceQueryPlanFor(query: string): Promise<SourceQueryPlan> {
  const r = await safeFetch(`${API_BASE_URL}/source-query-plan`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ query }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Traduit une requête en langage naturel en stratégie booléenne (LLM), ou garde telle
 *  quelle une stratégie booléenne saisie et la vérifie : une erreur réelle revient en
 *  correction PROPOSÉE (`proposed_query`), jamais appliquée. */
export async function fetchSearchStrategy(query: string): Promise<SearchStrategy> {
  const r = await safeFetch(`${API_BASE_URL}/search-strategy`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    // La langue de l'interface : celle de l'explication d'une correction proposée.
    body: JSON.stringify({ query, lang: currentLang() }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** What a strategy would give as a question, before any scenario exists: the search screen
 *  proposes it while the strategy is still editable, and whatever is on screen then travels
 *  with the scenario. `question` is null when there is nothing to propose: a query that is
 *  already a sentence IS the question, and an unavailable model invents none. `signal`
 *  aborts it, when the text it was asked for has changed (lib/useScoringQuestion.ts). */
export async function fetchScoringQuestionFor(
  query: string,
  signal?: AbortSignal,
): Promise<{ question: string | null; chars: number; strategy_chars: number;
            input_kind: "boolean" | "natural" }> {
  const r = await safeFetch(`${API_BASE_URL}/scoring-question`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ query }),
    ...(signal ? { signal } : {}),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The sentence the two relevance scores judge on. `question` as a string saves it, `""`
 *  removes it (both scores read the strategy again), and `null` asks the model for one.
 *  Saving never rescores: the next scoring pass does, in full.
 *
 *  A scenario that already carries scores refuses the first call with 409 and says how
 *  many, since redoing them passes the whole corpus through the billed cross-encoder:
 *  `confirm` is how a reviewer says they read that. */
export async function putScoringQuestion(
  scenarioId: string, question: string | null, confirm = false,
): Promise<SavedScoringQuestion> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/scoring-question`, {
    method: 'PUT',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ question, confirm }),
  });
  if (!r.ok) {
    const message = await apiError(r);
    throw Object.assign(new Error(message), { needsConfirm: r.status === 409 });
  }
  return r.json();
}

export async function getSearchStrategy(scenarioId: string): Promise<SearchStrategy> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/search-strategy`,
    { headers: authHeaders() },
  );
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Prévisualise (lexical, bibliothèque locale) le compte d'articles par facette et le
 *  total par union (OU) / intersection (ET) - AVANT de lancer la recherche complète. */
export async function previewSearchFacets(
  subQueries: SubQuery[],
  combinator: "union" | "intersection",
  filters: Record<string, any> = {},
): Promise<FacetPreviewResponse> {
  const r = await safeFetch(`${API_BASE_URL}/search-facets`, {
    method: 'POST',
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ sub_queries: subQueries, combinator, filters }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ── ReliefWeb : rapports de situation (flux SÉPARÉ du corpus scientifique) ────
// Littérature GRISE : jamais mélangée à literature_document, jamais comptée dans
// PRISMA, et plafonnée en crédibilité pour ne pas peser comme une étude publiée.
export interface SituationReport {
  id: number;
  rw_id: string;
  title: string;
  url: string | null;
  published_at: string | null;
  sources: string[];
  format: string | null;
  primary_country: string | null;
  primary_iso3: string | null;
  glide: string | null;
  disaster_types: string[];
  themes: string[];
  language: string | null;
  /** 0..1, plafonnée à 0.45 - très en dessous de toute étude revue par les pairs. */
  credibility: number;
  excerpt: string;
}

export interface SituationReportsPage {
  total: number;
  limit: number;
  offset: number;
  reports: SituationReport[];
  grey_literature: boolean;
  max_credibility: number;
}

export interface ReliefWebStatus {
  configured: boolean;
  base_url?: string;
  quota_calls_per_day?: number;
  calls_used_today?: number;
  calls_remaining_today?: number;
  reports?: number;
  countries?: number;
  newest_published_at?: string | null;
  error?: string;
}

export async function fetchSituationReports(
  options?: { scenarioId?: string; iso3?: string; glide?: string; q?: string; limit?: number; offset?: number },
): Promise<SituationReportsPage> {
  const params = new URLSearchParams();
  if (options?.scenarioId) params.set("scenario_id", options.scenarioId);
  if (options?.iso3) params.set("iso3", options.iso3);
  if (options?.glide) params.set("glide", options.glide);
  if (options?.q) params.set("q", options.q);
  if (options?.limit) params.set("limit", String(options.limit));
  if (options?.offset) params.set("offset", String(options.offset));
  const r = await safeFetch(`${API_BASE_URL}/reliefweb/reports?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchReliefWebStatus(): Promise<ReliefWebStatus> {
  const r = await safeFetch(`${API_BASE_URL}/reliefweb/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Questions asked of a scenario ───────────────────────────────────────────
// Une réponse de l'assistant n'est pas un tour de discussion qui défile : elle a
// une PORTÉE (quel scénario, quel seuil, quel resserrement), une DATE et des
// SOURCES. Conservée avec les trois, elle redevient comparable, citable et
// vérifiable, et peut proposer une mise à jour du scénario.

export interface QuestionProposal {
  key: string;
  value: number | null;
  low: number | null;
  high: number | null;
  unit: string | null;
  /** La valeur que le scénario tient aujourd'hui, ou null s'il n'en tient aucune. */
  current: number | null;
  kind: "update" | "new";
  quote?: string;
  decision?: "accepted" | "rejected";
  decided_at?: string;
}

export interface ScenarioQuestion {
  id: number;
  scenario_id: string;
  question: string;
  answer: string;
  lang: string | null;
  threshold: number | null;
  scope: Record<string, unknown> | null;
  /** La portée en une phrase, telle que le serveur la formule. */
  scope_label: string;
  sources: Array<{ document_id?: number; title?: string; authors?: string;
                   year?: number; doi?: string; score?: number }> | null;
  papers_used: number | null;
  /** The number of articles RETRIEVED to compose the answer. The server still stores it
   *  in a column named papers_quoted; nothing measures how many the answer quotes. */
  papers_quoted: number | null;
  digest_complete: boolean;
  proposals: QuestionProposal[] | null;
  created_at: string | null;
  /** Combien de fois ce même libellé apparaît dans la page listée. */
  asked_times_in_page?: number;
}

export interface ScenarioQuestionsPage {
  scenario_id: string;
  total: number;
  items: ScenarioQuestion[];
}

export async function saveScenarioQuestion(
  scenarioId: string,
  body: {
    question: string; answer: string; lang?: string | null; threshold?: number | null;
    scope?: Record<string, unknown>; sources?: unknown[];
    papers_used?: number | null; papers_retrieved?: number | null;
    digest_complete?: boolean;
  },
): Promise<ScenarioQuestion> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${scenarioId}/questions`, {
    method: "POST",
    // La clé, comme pour la suppression de la même ligne : l'écriture dans
    // l'historique ne demandait rien, pendant que le badge disait « lecture seule ».
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(body),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchScenarioQuestions(
  scenarioId: string, options?: { limit?: number; offset?: number },
): Promise<ScenarioQuestionsPage> {
  const params = new URLSearchParams();
  if (options?.limit) params.set("limit", String(options.limit));
  if (options?.offset) params.set("offset", String(options.offset));
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/questions?${params}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** The `n` most recent questions, in pages the server accepts (500 at most each): the
 *  history listed 50 under a header announcing the total, and the rest was unreachable. */
export async function fetchScenarioQuestionsUpTo(scenarioId: string, n: number): Promise<ScenarioQuestionsPage> {
  const first = await fetchScenarioQuestions(scenarioId, { limit: Math.min(500, Math.max(1, n)) });
  const items = [...first.items];
  while (items.length < Math.min(n, first.total)) {
    const next = await fetchScenarioQuestions(scenarioId, { limit: Math.min(500, n - items.length), offset: items.length });
    if (!next.items.length) break;
    items.push(...next.items);
  }
  return { ...first, items };
}

export async function deleteScenarioQuestion(scenarioId: string, questionId: number): Promise<void> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/questions/${questionId}`,
    { method: "DELETE", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
}

export async function decideQuestionProposal(
  scenarioId: string, questionId: number, key: string,
  decision: "accepted" | "rejected",
): Promise<{ proposals: QuestionProposal[] }> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${scenarioId}/questions/${questionId}/proposals`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ key, decision }),
    });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Lien de téléchargement d'une réponse : Markdown, Word ou PDF. */
export function questionExportUrl(
  scenarioId: string, questionId: number, format: "md" | "docx" | "pdf",
): string {
  return `${API_BASE_URL}/user-scenarios/${scenarioId}/questions/${questionId}/export?format=${format}`;
}

// ─── Registre des variables d'intérêt ────────────────────────────────────────
export type VoiCost = "free" | "already_run" | "one_pass";
export type VoiType = "category" | "number" | "boolean" | "date" | "text";
export type VoiDenominator = "relevant" | "extracted" | "corpus";

export interface VoiValue {
  value: string;
  label: string;
  n: number;
}

export interface VoiVariable {
  key: string;
  family: string;
  source: string;
  cost: VoiCost;
  type: VoiType;
  shown_in: string[];
  denominator_of: VoiDenominator;
  filterable: boolean;
  crossable: boolean;
  covers: string[] | null;
  /** Le nom donné par le codebook. `null` pour une variable standard, dont le nom
   *  est une chaîne d'interface et vient donc des locales. */
  name: string | null;
  n_with_value: number | null;
  denominator: number;
  values: VoiValue[];
  n_values: number;
  sheet?: string;
  group?: string;
  unmapped?: boolean;
}

export interface VoiRegister {
  scenario_id: string;
  lang: string;
  threshold: number;
  families: string[];
  variables: VoiVariable[];
  n_standard: number;
  /** Les groupes que le codebook DÉCLARE : les questions de la revue. */
  n_own: number;
  /** Le total VRAI des groupes que le codebook ne sait pas placer, pas le nombre listé. */
  n_unmapped: number;
  n_unmapped_shown: number;
  /** Les articles qui portent au moins un de ces groupes : la mesure du travail restant. */
  n_papers_unmapped: number;
  n_relevant: number;
  n_extracted: number;
  n_corpus: number;
  n_with_place_read: number;
  /** Une famille dont la source n'a pas pu être lue, avec sa raison. */
  incomplete: Record<string, string>;
  /** Une source qui n'existe pas encore (clustering non calculé) : pas une panne. */
  notes: Record<string, string>;
  complete: boolean;
}

export async function fetchVariablesOfInterest(scenarioId: string, lang: string): Promise<VoiRegister> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/variables-of-interest?lang=${encodeURIComponent(lang)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface VoiCrosstab {
  scenario_id: string;
  rows_variable: string;
  cols_variable: string;
  threshold: number;
  rows: Array<{ value: string; label: string; n: number }>;
  cols: Array<{ value: string; label: string; n: number }>;
  rows_total: number;
  cols_total: number;
  cells: Array<{ row: string; col: string; n: number }>;
  /** Les articles que LES DEUX variables savent juger : la population de la grille. */
  n_both: number;
  n_rows_only: number;
  n_cols_only: number;
  pairs_observed: number;
  cells_shown: number;
  complete: boolean;
  note?: string;
  error?: string;
}

export async function fetchVariablesCrosstab(
  scenarioId: string, rows: string, cols: string, lang: string,
): Promise<VoiCrosstab> {
  const qs = `rows=${encodeURIComponent(rows)}&cols=${encodeURIComponent(cols)}&lang=${encodeURIComponent(lang)}`;
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/variables-of-interest/crosstab?${qs}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Le registre en CSV : la carte des manques, une ligne par variable. */
export function variablesOfInterestExportUrl(scenarioId: string, lang: string): string {
  return `${scenarioBase(scenarioId)}/${scenarioId}/variables-of-interest/export?lang=${encodeURIComponent(lang)}`;
}

/** La grille croisée en CSV : la matrice de l'écran, et ses totaux. */
export function variablesCrosstabExportUrl(
  scenarioId: string, rows: string, cols: string, lang: string,
): string {
  const qs = `rows=${encodeURIComponent(rows)}&cols=${encodeURIComponent(cols)}&lang=${encodeURIComponent(lang)}`;
  return `${scenarioBase(scenarioId)}/${scenarioId}/variables-of-interest/crosstab/export?${qs}`;
}

export interface CodebookTemplate {
  key: string;
  name: string;
  note: string;
  n_nodes: number;
  n_groups: number;
  /** Le vocabulaire dont part un scénario créé maintenant. */
  is_default_for_new: boolean;
}

export async function fetchCodebookTemplates(lang: string): Promise<{
  templates: CodebookTemplate[]; default_for_new: string;
}> {
  const r = await safeFetch(`${API_BASE_URL}/codebook/templates?lang=${encodeURIComponent(lang)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Remplace le codebook du scénario par un vocabulaire de départ. */
export async function loadCodebookTemplate(
  scenarioId: string, key: string,
): Promise<{ template: string; n_nodes: number }> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/codebook/template/${encodeURIComponent(key)}`,
    { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface VariableGap {
  scenario_id: string;
  variables_asked_now: string[];
  n_relevant: number;
  n_extracted: number;
  /** Les articles qu'une relecture concernerait vraiment, et son coût : un appel chacun. */
  n_papers_missing_a_variable: number;
  n_calls_estimate: number;
  /** Lus avant qu'on note ce qui leur a été demandé : on ne peut pas savoir. */
  n_papers_unknown: number;
  by_variable: Array<{ key: string; name: string; n_papers: number }>;
  complete: boolean;
  error?: string;
}

export async function fetchVariableGap(scenarioId: string): Promise<VariableGap> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/extraction/variable-gap`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Relire les articles qu'une variable ajoutée n'a jamais atteints. DÉPENSE des appels :
 *  n'appeler qu'après avoir montré la facture que `fetchVariableGap` donne. */
export async function runExtractionForNewVariables(
  scenarioId: string,
): Promise<{ status: string; reason?: string; n_relevant?: number; n_pending?: number }> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/extraction/run?new_variables=true`,
    { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Lire l'annexe d'un partenaire ────────────────────────────────────────────
// A node read from an annex has the shape of a stored one (`CodebookNode`), and is written
// back as such.
export interface CodebookProposal {
  nodes: CodebookNode[];
  n_nodes: number;
  n_groups: number;
  groups: Array<{ sheet: string; group: string }>;
  format: string;
  n_chars_read: number;
  truncated: boolean;
  /** Le début du texte lu : le relecteur voit SUR QUOI porte la proposition. */
  text_preview: string;
  model_note: string | null;
  warnings: string[];
  /** Toujours faux : la lecture propose, seule l'approbation écrit. */
  stored: boolean;
}

/** Lire un document de codebook (docx, xlsx, pdf, csv, txt) et PROPOSER le tableau strict.
 *  N'écrit rien : c'est `writeCodebook` qui écrit, une fois la proposition approuvée. */
export async function readCodebookAnnex(
  scenarioId: string, file: File, lang: string,
): Promise<CodebookProposal> {
  const q = new URLSearchParams({ filename: file.name || "annex.docx", lang });
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook/read?${q}`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/octet-stream" }),
    body: await file.arrayBuffer(),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Écrire des nœuds approuvés. `add` les ajoute au vocabulaire en place (ce que veut une
 *  annexe : elle nomme les covariables d'une revue, à côté du vocabulaire de départ et non
 *  par-dessus) ; sans lui, l'écriture REMPLACE, comme un import. */
export async function writeCodebook(
  scenarioId: string, nodes: CodebookNode[], mode: "add" | "replace",
): Promise<{ n_nodes: number; mode: string; n_added: number; n_merged: number }> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/codebook`, {
    method: "PUT", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ nodes, mode }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Ce que l'extraction a lu des variables du modèle ─────────────────────────
export interface ModelEvidenceRow {
  /** La position dans le spec stocké : c'est par elle qu'on rapproche les deux listes,
   *  le nom affiché pouvant être traduit. */
  index: number;
  machine_name?: string | null;
  name: string | null;
  importance: string | null;
  /** Articles dont le titre/résumé/PICO MENTIONNE le nom de la variable (compte de mots). */
  mentions: number | null;
  mentions_level: string | null;
  /** La variable du codebook que ce nom désigne, quand la jointure a abouti. */
  register_variable: string | null;
  register_name: string | null;
  /** Articles dont l'extraction RAPPORTE cette variable : une lecture, pas une mention. */
  register_count: number | null;
  register_level: string | null;
  register_values: Array<{ value: string; label: string; n: number }>;
  register_n_values: number | null;
  matched_by: "codebook" | null;
}

export interface ModelEvidence {
  scenario_id: string;
  status: "ok" | "no_variables";
  n_variables: number;
  matched: number;
  /** Les articles LUS : le dénominateur de register_count. */
  denominator: number;
  /** Les articles pertinents : le dénominateur de mentions. */
  evidence_count_denominator?: number | null;
  rule: string;
  variables: ModelEvidenceRow[];
}

/** La jointure entre les entrées du modèle et ce que l'extraction a lu. Lecture seule :
 *  aucun appel de modèle, et le spec stocké n'est pas réécrit. */
export async function fetchModelEvidence(scenarioId: string, lang: string): Promise<ModelEvidence> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/variables-of-interest/model-evidence?lang=${encodeURIComponent(lang)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── Ce qu'un scénario devrait contenir, et ce qu'il contient ─────────────────
export interface ScenarioOutput {
  key: string;
  name: string;
  /** `artefact` est construit une fois et rangé ; `coverage` est un fait par article. */
  shape: "artefact" | "coverage";
  /** `unknown` = la mesure a échoué : ce n'est pas un manque, et surtout pas un « prêt ». */
  state: "ready" | "partial" | "stale" | "missing" | "empty" | "not_applicable" | "unknown";
  /** Pour une couverture : n articles sur `of`. Null pour un artefact. */
  n: number | null;
  of: number | null;
  /** Les articles sur qui le TRAVAIL a eu lieu : c'est de LUI que vient l'état, et c'est
   *  lui qui dit ce qui reste à dépenser. Égal à `n` partout sauf là où un article peut
   *  avoir été lu sans porter le fait : il ne mesure aucun paramètre épidémiologique, son
   *  extraction ne nomme aucun lieu. Les compter comme un manque réclamait une passe par
   *  article pour un travail déjà fait, et pour toujours. */
  n_done: number | null;
  over?: "corpus" | "relevant";
  generated_at: string | null;
  /** Un CODE, traduit par l'interface (`readiness.why.*`), jamais une phrase du serveur. */
  why: "corpus_moved" | "no_date" | "date_unreadable" | "not_measured" | "map_moved" | "analysis_moved" | null;
  /** `free` ne dépense rien, `one_call` un appel, `one_pass` un appel PAR ARTICLE. */
  cost: "free" | "one_call" | "one_pass";
  stage: string;
  tab: string;
  needs: string | null;
  rebuild: string | null;
}

export interface ScenarioOutputs {
  scenario_id: string;
  kind: string;
  n_corpus: number;
  n_relevant: number;
  /** Quand le corpus a bougé pour la dernière fois : c'est ce qui périme un artefact. */
  corpus_touched_at: string | null;
  outputs: ScenarioOutput[];
  tally: Record<string, number>;
  /** Les clés qu'une action changerait : ni « sans objet », ni hors nature du scénario. */
  todo: string[];
  complete: boolean;
  /** Ce qui n'a pas pu être lu, par moitié (`coverage`, `artefact`, `threshold`). Non vide
   *  interdit `complete` : un panneau de complétude ne peut pas se taire sur sa panne. */
  errors?: Record<string, string>;
  cost_of_todo: Record<string, number>;
  /** The reviewer's own tasks: pairs of the double blind to arbitrate, observations checked
   *  (accepted, corrected or rejected) over all of them. Null when they could not be read. */
  human?: HumanWork | null;
}
export interface HumanWork { open_conflicts: number; observations: number; checked: number }

/** L'état de complétude d'un scénario. Lecture seule : deux requêtes SQL, aucun appel de
 *  modèle, rien d'écrit. */
export async function fetchScenarioOutputs(
  scenarioId: string, lang: string,
): Promise<ScenarioOutputs> {
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/outputs?lang=${encodeURIComponent(lang)}`);
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** Ce qu'un rebuild a lancé, et ce qu'il a REFUSÉ de lancer faute d'autorisation. */
export interface RebuildStarted {
  status: "started" | "already_running" | "pipeline_running" | "nothing_to_do";
  started?: string[];
  refused?: { key: string; why: string; cost?: string; rebuild?: string | null }[];
  spend: string;
  current?: string | null;
  message?: string;
}

export interface RebuildStatus {
  status: "not_started" | "running" | "done" | "error" | "abandoned";
  current?: string | null;
  steps: Record<string, { status: string; error?: string }>;
}

/** Refaire ce qui manque, et seulement ce que `spend` autorise à dépenser. */
export async function rebuildScenarioOutputs(
  scenarioId: string, spend: "free" | "one_call" | "one_pass", lang: string, keys?: string[],
): Promise<RebuildStarted> {
  const qs = new URLSearchParams({ spend, lang });
  if (keys?.length) qs.set("keys", keys.join(","));
  const r = await safeFetch(
    `${scenarioBase(scenarioId)}/${scenarioId}/outputs/rebuild?${qs}`,
    { method: "POST", headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function fetchRebuildStatus(scenarioId: string): Promise<RebuildStatus> {
  const r = await safeFetch(`${scenarioBase(scenarioId)}/${scenarioId}/outputs/rebuild/status`);
  if (!r.ok) throw await fail(r);
  return r.json();
}


// ─── A review's members and its invitations (api/members.py) ─────────────────────────────

export interface ScenarioMember {
  user_id: string;
  name: string | null;
  role: MemberRole;
  /** A key made by the invitation itself. */
  guest: boolean;
  /** Its key was revoked from the admin panel: it opens nothing any more. */
  revoked: boolean;
  added_at: string | null;
  added_by_name: string | null;
}

export interface ScenarioInvitation {
  id: number;
  role: MemberRole;
  label: string | null;
  created_at: string | null;
  expires_at: string | null;
  created_by_name: string | null;
  state: "open" | "accepted" | "expired" | "revoked";
}

export interface ScenarioMembers {
  scenario_id: string;
  my_role: ScenarioRole;
  owner: { id: string | null; name: string | null };
  members: ScenarioMember[];
  /** The invitations still waiting, for the owner only (never their token). */
  invitations: ScenarioInvitation[];
  roles: MemberRole[];
}

export async function getScenarioMembers(scenarioId: string): Promise<ScenarioMembers> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/members`,
    { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function setScenarioMemberRole(scenarioId: string, userId: string, role: MemberRole): Promise<ScenarioMembers> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/members/${encodeURIComponent(userId)}`, {
      method: "PUT", headers: authHeaders({ "Content-Type": "application/json" }), body: JSON.stringify({ role }),
    });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function removeScenarioMember(scenarioId: string, userId: string): Promise<ScenarioMembers> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/members/${encodeURIComponent(userId)}`, {
      method: "DELETE", headers: authHeaders(),
    });
  if (!r.ok) throw await fail(r);
  return r.json();
}

/** A member leaves the review (the owner cannot: 409). */
export async function leaveScenario(scenarioId: string): Promise<void> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/members/me`, {
    method: "DELETE", headers: authHeaders(),
  });
  if (!r.ok) throw await fail(r);
}

/** The owner invites someone for a role; the answer carries the token this once. */
export async function createScenarioInvitation(
  scenarioId: string, opts: { role: MemberRole; label?: string; days?: number },
): Promise<{ invitation: ScenarioInvitation; token: string }> {
  const r = await safeFetch(`${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/invitations`, {
    method: "POST", headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify({ role: opts.role, ...(opts.label ? { label: opts.label } : {}),
                           ...(opts.days ? { days: opts.days } : {}) }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export async function revokeScenarioInvitation(scenarioId: string, invitationId: number): Promise<void> {
  const r = await safeFetch(
    `${API_BASE_URL}/user-scenarios/${encodeURIComponent(scenarioId)}/invitations/${invitationId}`, {
      method: "DELETE", headers: authHeaders(),
    });
  if (!r.ok) throw await fail(r);
}

/** The link an invitation's token makes: the token in the fragment, which the browser never
 *  sends to a server (no access log keeps it). */
export function invitationLink(token: string, base: string = `${globalThis.location?.origin ?? ""}${globalThis.location?.pathname ?? "/"}`): string {
  return `${base}#invite=${encodeURIComponent(token)}`;
}

/** The token of an invitation link opened in this tab, or null. */
export function invitationTokenFromHash(hash: string = globalThis.location?.hash ?? ""): string | null {
  const m = /^#invite=([^&]+)$/.exec(hash || "");
  if (!m) return null;
  try {
    const t = decodeURIComponent(m[1]);
    // `lri_` a review's invitation, `lrf_` a forecast's (api/forecast_sharing.py).
    return t.startsWith("lri_") || t.startsWith("lrf_") ? t : null;
  } catch {
    return null;
  }
}

export type InvitationPreview =
  | { state: "open"; kind?: "review" | "forecast"; scenario_name: string; forecast_name?: string;
      role: MemberRole | "decider"; invited_by: string | null; expires_at: string | null }
  | { state: "accepted" | "expired" | "revoked"; kind?: "review" | "forecast"; message: string };

/** What an invitation opens, asked without a key (the person may have none yet). */
export async function previewInvitation(token: string): Promise<InvitationPreview> {
  const r = await safeFetch(`${API_BASE_URL}/invitations/preview`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token }),
  });
  if (!r.ok) throw await fail(r);
  return r.json();
}

export interface InvitationAccepted {
  /** `forecast` for a forecast's invitation: it opens on `#ops=<forecast_id>`. */
  kind?: "review" | "forecast";
  scenario_id?: string;
  forecast_id?: string;
  scenario_name: string;
  role: MemberRole | "decider";
  user: { id: string; name: string | null };
  /** The key made for a person who had none, shown this once; null when they had one. */
  key: string | null;
}

/** Accept an invitation: with the key in hand when there is one, otherwise with a name, the
 *  answer then carrying a new key. */
export async function acceptInvitation(token: string, opts: { name?: string; withKey: boolean }): Promise<InvitationAccepted> {
  const headers: Record<string, string> = opts.withKey ? authHeaders({ "Content-Type": "application/json" })
                                                       : { "Content-Type": "application/json" };
  // Joining by name sends no key at all, not even the one stored in this browser: the server
  // would join the review under that key's identity instead (api/members.py, `accepting_caller`).
  const r = await safeFetch(`${API_BASE_URL}/invitations/accept`, {
    method: "POST", headers, body: JSON.stringify({ token, ...(opts.name ? { name: opts.name } : {}) }),
  }, { withKey: opts.withKey });
  if (!r.ok) throw await fail(r);
  return r.json();
}

// ─── What a paid action costs before it runs (api/costs.py) ──────────────────────────────

/** The kinds of paid call the interface prices (api/costs.py, `CALL_KINDS`). */
export type CallKind =
  | "extraction" | "epi_parameters" | "concepts" | "cluster_summary" | "brief" | "actions"
  | "variables" | "assistant" | "search_strategy" | "scoring_question" | "codebook_read" | "pico"
  | "template_extraction" | "study_card";

export interface CallPrice {
  /** One call, in dollars; null when the model's price is unknown. */
  usd: number | null;
  /** `measured`: the average of the calls of that kind over the window on this model;
   *  `typical`: too few were metered, a typical call priced on this model. */
  basis: "measured" | "typical";
  calls_measured: number;
  model: string;
  role: string;
}

export interface CallPrices {
  provider: string;
  window_days: number;
  kinds: Partial<Record<CallKind, CallPrice>>;
}

export async function fetchCallPrices(): Promise<CallPrices> {
  const r = await safeFetch(`${API_BASE_URL}/costs/per-call`, { headers: authHeaders() });
  if (!r.ok) throw await fail(r);
  return r.json();
}
