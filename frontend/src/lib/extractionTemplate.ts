import { fail, safeFetch } from "./api";

// A review's own Excel extraction template (api/extraction_templates.py): the workbook the
// reviewers upload, what LiteRev read of it (sheets, columns, instructions, allowed values),
// the papers read with it, and their workbook given back filled.

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api";

export type TemplateRole = "extract" | "skip" | `record:${RecordRole}`;
export type RecordRole = "id" | "first_author" | "authors" | "author_year" | "year" | "title" | "journal" | "doi"
  | "pmid" | "reference" | "url";
export const RECORD_ROLES: readonly RecordRole[] = ["id", "first_author", "authors", "author_year", "year", "title",
  "journal", "doi", "pmid", "reference", "url"];
export const TEMPLATE_ROLES: readonly TemplateRole[] = ["extract", "skip", ...RECORD_ROLES.map((r) => `record:${r}` as const)];
export type FieldType = "text" | "number" | "date" | "choice";

export interface TemplateField {
  col: string;
  header: string;
  label: string;
  role: TemplateRole;
  type: FieldType;
  options: string[];
  description: string | null;
}

export interface TemplateSheet {
  name: string;
  include: boolean;
  rows_per_paper: "one" | "many";
  header_row: number;
  first_data_row: number;
  info?: boolean;
  fields: TemplateField[];
}

export interface ExtractionTemplate {
  id: number;
  name: string;
  filename: string | null;
  spec: { sheets: TemplateSheet[] };
  spec_sha: string;
  created_at: string | null;
  updated_at: string | null;
  created_by_name: string | null;
  fields_to_extract: number;
  run_requested_at: string | null;
  run_finished_at: string | null;
}

export type PaperState = "done" | "stale" | "pending" | "waiting_fulltext" | "given_up" | "nothing_to_read";
export const PAPER_STATES: readonly PaperState[] = ["done", "stale", "pending", "waiting_fulltext", "given_up",
  "nothing_to_read"];

export type TemplateCounts = Record<PaperState, number> & { relevant: number };

export interface TemplateJob {
  running: boolean;
  total: number;
  done: number;
  failed: number;
  transient: number;
  skipped: number;
  max_articles: number;
  /** "fulltext" while the run first fetches the full texts its papers wait for. */
  phase?: "fulltext" | "extraction";
  fulltext_done?: number;
  fulltext_total?: number;
  paused: string | null;
  stopped: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

/** What a new version of the review's file kept of the earlier one (the upload's answer). */
export interface TemplateReplaced {
  corrections_carried: number;
  papers_kept: number;
  columns_gone: number;
}

export interface TemplateStatus {
  scenario_id: string;
  template: ExtractionTemplate | null;
  counts: TemplateCounts | null;
  job: TemplateJob | null;
  replaced?: TemplateReplaced;
}

export interface TemplateCell {
  value: string | number;
  quote: string | null;
  quote_found: boolean;
  where: string | null;
  on_list: boolean;
}

export interface TemplatePaper {
  id: number;
  ref: string;
  title: string | null;
  year: number | null;
  state: PaperState;
  source: "fulltext" | "abstract" | null;
  n_values: number | null;
  n_quotes_found: number | null;
  error: string | null;
  sheets: Record<string, Array<Record<string, TemplateCell>>> | null;
}

export interface TemplateEdit {
  name?: string;
  sheets?: Array<{ name: string; include?: boolean; rows_per_paper?: "one" | "many";
    fields?: Array<{ col: string; role?: TemplateRole; description?: string; type?: FieldType; options?: string[] }> }>;
}

const base = (sid: string) => `${API_BASE_URL}/user-scenarios/${encodeURIComponent(sid)}/extraction-template`;

async function json<T>(r: Response): Promise<T> {
  if (!r.ok) throw await fail(r);
  return r.json() as Promise<T>;
}

export const fetchTemplateStatus = async (sid: string) => json<TemplateStatus>(await safeFetch(base(sid)));

export async function uploadExtractionTemplate(sid: string, file: File): Promise<TemplateStatus> {
  const form = new FormData();
  form.append("file", file);
  return json<TemplateStatus>(await safeFetch(base(sid), { method: "POST", body: form }));
}

export const editExtractionTemplate = async (sid: string, edit: TemplateEdit) => json<TemplateStatus>(
  await safeFetch(base(sid), { method: "PATCH", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(edit) }));

export const deleteExtractionTemplate = async (sid: string) =>
  json<{ deleted: boolean }>(await safeFetch(base(sid), { method: "DELETE" }));

export async function runExtractionTemplate(sid: string, opts: { maxArticles?: number; includeStale?: boolean;
  retryGivenUp?: boolean } = {}): Promise<TemplateStatus> {
  const q = new URLSearchParams();
  if (opts.maxArticles) q.set("max_articles", String(opts.maxArticles));
  if (opts.includeStale) q.set("include_stale", "true");
  if (opts.retryGivenUp) q.set("retry_given_up", "true");
  const qs = q.toString();
  return json<TemplateStatus>(await safeFetch(`${base(sid)}/run${qs ? `?${qs}` : ""}`, { method: "POST" }));
}

export const stopExtractionTemplate = async (sid: string) =>
  json<TemplateStatus>(await safeFetch(`${base(sid)}/stop`, { method: "POST" }));

export const fetchTemplatePapers = async (sid: string, opts: { state?: PaperState; limit?: number; offset?: number } = {}) => {
  const q = new URLSearchParams({ limit: String(opts.limit ?? 20), offset: String(opts.offset ?? 0) });
  if (opts.state) q.set("state", opts.state);
  return json<{ total: number; papers: TemplatePaper[] }>(await safeFetch(`${base(sid)}/papers?${q.toString()}`));
};

/** One column of the grid over the papers read with it (api/grid_summary.py). */
export interface GridColumn {
  sheet: string;
  sheet_name: string;
  col: string;
  label: string;
  one_row: boolean;
  papers: number;
  values: number;
  quote_not_found: number;
  /** Only when the column reads as one number per paper, in one unit. Never a pooled estimate. */
  numbers: { papers: number; median: number; min: number; max: number; unit: string | null } | null;
  categories: Array<{ value: string; papers: number }> | null;
  categories_total?: number;
}

export interface GridSummary {
  template: { id: number; name: string } | null;
  relevant: number;
  read: number;
  stale: number;
  columns: GridColumn[];
}

export interface GridValue {
  id: number;
  ref: string;
  title: string | null;
  year: number | null;
  value: string | number;
  quote: string | null;
  quote_found: boolean;
  where: string | null;
}

export const fetchGridSummary = async (sid: string) => json<GridSummary>(await safeFetch(`${base(sid)}/summary`));

export const fetchGridColumn = async (sid: string, sheet: string, col: string, opts: { limit: number; offset: number }) => {
  const q = new URLSearchParams({ sheet, col, limit: String(opts.limit), offset: String(opts.offset) });
  return json<{ total: number; values: GridValue[] }>(await safeFetch(`${base(sid)}/summary/values?${q.toString()}`));
};

export const templateExportUrl = (sid: string) => `${base(sid)}/export`;

/** The papers a run would read: those never read with this template, plus, when asked, those an
 *  earlier version of it read. Pure. */
/** Allowed values typed as "a | b | c": each one trimmed, the empty ones left out. */
export function parseOptions(text: string): string[] {
  return text.split("|").map((o) => o.trim()).filter(Boolean);
}

export function papersToRead(c: TemplateCounts | null, includeStale = false): number {
  if (!c) return 0;
  // A paper waiting for its full text is read in the same run: the run fetches the text first.
  return c.pending + c.waiting_fulltext + (includeStale ? c.stale : 0);
}
