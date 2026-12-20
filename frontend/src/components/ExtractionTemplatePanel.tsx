// A review's own Excel extraction template (api/extraction_templates.py): upload the workbook,
// check what LiteRev read of it (sheets, columns, instructions, allowed values) and correct it,
// try it on a few papers, fill it from every relevant paper, and download the reviewers' own
// file filled, with the quote behind every value.
import React from "react";
import { Download, FileSpreadsheet, Loader2, Play, Square, Trash2, Upload } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { errorText } from "../lib/api";
import { useCanWrite } from "../lib/access";
import type {
  PaperState, TemplateEdit, TemplateField, TemplatePaper, TemplateRole, TemplateSheet, TemplateStatus,
} from "../lib/extractionTemplate";
import {
  deleteExtractionTemplate, editExtractionTemplate, fetchTemplatePapers, fetchTemplateStatus, PAPER_STATES,
  papersToRead, parseOptions, runExtractionTemplate, stopExtractionTemplate, TEMPLATE_ROLES, templateExportUrl,
  uploadExtractionTemplate,
} from "../lib/extractionTemplate";
import type { TemplateReplaced } from "../lib/extractionTemplate";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { pollJob } from "../lib/poll";
import { useAction } from "../lib/useAction";
import { ActionError } from "./ActionError";
import { CostHint } from "./CostHint";
import { useSpendConfirm } from "../lib/spendConfirm";
import { KeyedDownloadLink } from "./KeyedDownloadLink";

/** How many papers the trial reads. */
const TRIAL = 5;

/** `optionsText`: the allowed values as typed ("a | b"), sent as a list. */
type FieldDraft = { role?: TemplateRole; description?: string; optionsText?: string };
type SheetDraft = { include?: boolean; rows_per_paper?: "one" | "many"; fields: Record<string, FieldDraft> };

function draftEdit(drafts: Record<string, SheetDraft>): TemplateEdit {
  return {
    sheets: Object.entries(drafts).map(([name, d]) => ({
      name,
      ...(d.include !== undefined ? { include: d.include } : {}),
      ...(d.rows_per_paper ? { rows_per_paper: d.rows_per_paper } : {}),
      fields: Object.entries(d.fields).map(([col, { optionsText, ...f }]) => ({
        col, ...f, ...(optionsText !== undefined ? { options: parseOptions(optionsText) } : {}),
      })),
    })),
  };
}

function FieldRow({ f, draft, mayWrite, onChange }: { f: TemplateField; draft: FieldDraft | undefined;
  mayWrite: boolean; onChange: (d: FieldDraft) => void }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extractionTemplate.${k}`);
  const role = draft?.role ?? f.role;
  const description = draft?.description ?? f.description ?? "";
  return (
    <tr className="border-t border-white/5 align-top" data-testid="template-field">
      <td className="px-2 py-1 font-mono text-muted">{f.col}</td>
      <td className="px-2 py-1 text-white/85">{f.label}</td>
      <td className="px-2 py-1">
        <select value={role} disabled={!mayWrite} aria-label={T("roleOf").replace("{col}", f.label)}
          onChange={(e) => onChange({ ...draft, role: e.target.value as TemplateRole })}
          className="max-w-[14rem] rounded border border-white/15 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-white">
          {TEMPLATE_ROLES.map((r) => <option key={r} value={r}>{T(`role.${r.replace(":", "_")}`)}</option>)}
        </select>
      </td>
      <td className="px-2 py-1">
        {role === "extract" ? (
          <input type="text" value={description} disabled={!mayWrite} maxLength={600}
            aria-label={T("instructionOf").replace("{col}", f.label)} placeholder={T("instructionPlaceholder")}
            onChange={(e) => onChange({ ...draft, description: e.target.value })}
            className="w-full min-w-[12rem] rounded border border-white/15 bg-white/5 px-1.5 py-0.5 text-white placeholder:text-muted" />
        ) : <span className="text-muted">-</span>}
        {role === "extract" && (
          <input type="text" value={draft?.optionsText ?? f.options.join(" | ")} disabled={!mayWrite} maxLength={4000}
            aria-label={T("allowedOf").replace("{col}", f.label)} placeholder={T("allowedPlaceholder")}
            onChange={(e) => onChange({ ...draft, optionsText: e.target.value })}
            className="mt-1 w-full min-w-[12rem] rounded border border-white/10 bg-white/5 px-1.5 py-0.5 text-[11px] text-white/85 placeholder:text-muted" />
        )}
      </td>
    </tr>
  );
}

function SheetCard({ sh, draft, mayWrite, onChange }: { sh: TemplateSheet; draft: SheetDraft | undefined;
  mayWrite: boolean; onChange: (d: SheetDraft) => void }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extractionTemplate.${k}`);
  const d: SheetDraft = draft ?? { fields: {} };
  const include = d.include ?? sh.include;
  const rows = d.rows_per_paper ?? sh.rows_per_paper;
  return (
    <section className="space-y-1.5 rounded-lg border border-white/10 p-2" data-testid="template-sheet">
      <div className="flex flex-wrap items-center gap-2">
        <label className="flex items-center gap-1.5 font-semibold text-white/90">
          <input type="checkbox" checked={include} disabled={!mayWrite} className="accent-brand-500"
            onChange={(e) => onChange({ ...d, include: e.target.checked })} />
          {sh.name}
        </label>
        {sh.info && <span className="text-[10px] text-muted">{T("infoSheet")}</span>}
        <select value={rows} disabled={!mayWrite || !include} aria-label={T("rowsOf").replace("{sheet}", sh.name)}
          onChange={(e) => onChange({ ...d, rows_per_paper: e.target.value as "one" | "many" })}
          className="ml-auto rounded border border-white/15 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-white">
          <option value="one">{T("rows.one")}</option>
          <option value="many">{T("rows.many")}</option>
        </select>
      </div>
      {include && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[11px]">
            <thead className="text-muted">
              <tr><th className="px-2 py-1">{T("col.col")}</th><th className="px-2 py-1">{T("col.header")}</th>
                <th className="px-2 py-1">{T("col.role")}</th><th className="px-2 py-1">{T("col.instruction")}</th></tr>
            </thead>
            <tbody>
              {sh.fields.map((f) => (
                <FieldRow key={f.col} f={f} draft={d.fields[f.col]} mayWrite={mayWrite}
                  onChange={(fd) => onChange({ ...d, fields: { ...d.fields, [f.col]: fd } })} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function PaperRow({ p, sheets }: { p: TemplatePaper; sheets: TemplateSheet[] }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extractionTemplate.${k}`);
  const [open, setOpen] = React.useState(false);
  return (
    <li className="rounded border border-white/8 px-2 py-1" data-testid="template-paper">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-2 text-left">
        <span className="font-mono text-muted">{p.ref}</span>
        <span className="min-w-0 flex-1 truncate text-white/85">{p.title}</span>
        <span className="text-muted">{T(`state.${p.state}`)}</span>
        {p.n_values !== null && (
          <span className="text-muted">{T("valuesQuotes").replace("{values}", String(p.n_values))
            .replace("{found}", String(p.n_quotes_found ?? 0))}</span>
        )}
      </button>
      {open && p.error && <p className="mt-1 text-rose-300">{p.error}</p>}
      {open && p.sheets && (
        <div className="mt-1 space-y-1">
          {sheets.map((sh, i) => {
            const rows = p.sheets?.[`S${i + 1}`] ?? [];
            if (!sh.include || rows.length === 0) return null;
            return (
              <div key={sh.name}>
                <p className="font-semibold text-white/80">{sh.name}</p>
                {rows.map((cells, k) => (
                  <ul key={k} className="ml-3 list-disc">
                    {sh.fields.filter((f) => cells[f.col]).map((f) => (
                      <li key={f.col} title={cells[f.col].quote ?? undefined}>
                        <span className="text-muted">{f.label}: </span>
                        <span className="text-white/85">{String(cells[f.col].value)}</span>
                        {!cells[f.col].quote_found && <span className="ml-1 text-amber-300">{T("quoteNotFound")}</span>}
                        {!cells[f.col].on_list && <span className="ml-1 text-amber-300">{T("offList")}</span>}
                      </li>
                    ))}
                  </ul>
                ))}
              </div>
            );
          })}
        </div>
      )}
    </li>
  );
}

export function ExtractionTemplatePanel({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const confirmSpend = useSpendConfirm();
  const T = (k: string) => t(`scenarioDetail.extractionTemplate.${k}`);
  const mayWrite = useCanWrite();
  const [st, setSt] = React.useState<TemplateStatus | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [drafts, setDrafts] = React.useState<Record<string, SheetDraft>>({});
  const [papers, setPapers] = React.useState<{ total: number; papers: TemplatePaper[] } | null>(null);
  const [paperState, setPaperState] = React.useState<PaperState>("done");
  const fileRef = React.useRef<HTMLInputElement>(null);

  const load = React.useCallback(async () => {
    try {
      setSt(await fetchTemplateStatus(scenarioId));
      setError(null);
    } catch (e) {
      setError(errorText(e));
    }
  }, [scenarioId]);
  React.useEffect(() => { void load(); }, [load]);

  const running = Boolean(st?.job?.running);
  React.useEffect(() => {
    if (!running) return;
    const h = pollJob({ read: () => fetchTemplateStatus(scenarioId), running: (s) => Boolean(s.job?.running),
      onStatus: setSt, intervalMs: 4000 });
    void h.promise.then(() => { void load(); });
    return () => h.cancel();
  }, [running, scenarioId, load]);

  const template = st?.template ?? null;
  React.useEffect(() => {
    if (!template) { setPapers(null); return; }
    // An older read (the previous filter, the counts of a moment ago) that answers last must
    // not put its papers under the filter now chosen.
    let alive = true;
    fetchTemplatePapers(scenarioId, { state: paperState, limit: 20 })
      .then((p) => { if (alive) setPapers(p); }, () => { if (alive) setPapers(null); });
    return () => { alive = false; };
  }, [scenarioId, template, paperState, st?.counts?.done, st?.counts?.given_up]);

  const [replaced, setReplaced] = React.useState<TemplateReplaced | null>(null);
  const upload = useAction(async (file: File) => {
    const read = (st?.counts?.done ?? 0) + (st?.counts?.stale ?? 0);
    if (st?.template && read > 0 && !window.confirm(T("replaceConfirm").replace("{n}", String(read)))) return;
    const next = await uploadExtractionTemplate(scenarioId, file);
    setSt(next);
    setReplaced(next.replaced ?? null);
    setDrafts({});
  });
  const save = useAction(async () => {
    setSt(await editExtractionTemplate(scenarioId, draftEdit(drafts)));
    setDrafts({});
  });
  const run = useAction(async (opts: { maxArticles?: number; includeStale?: boolean; retryGivenUp?: boolean }) => {
    // One call per paper, asked only from CONFIRM_ABOVE_USD up (Lot D): the papers not read,
    // those an older version read, or those given up, which the run reads with the others.
    const counts = st?.counts ?? null;
    const all = papersToRead(counts, !!opts.includeStale) + (opts.retryGivenUp ? counts?.given_up ?? 0 : 0);
    const calls = opts.maxArticles ? Math.min(opts.maxArticles, all) : all;
    if (!confirmSpend([{ kind: "template_extraction", calls }])) return;
    setSt(await runExtractionTemplate(scenarioId, opts));
  });
  const stop = useAction(async () => setSt(await stopExtractionTemplate(scenarioId)));
  const remove = useAction(async () => {
    if (!window.confirm(T("removeConfirm"))) return;
    await deleteExtractionTemplate(scenarioId);
    setDrafts({});
    setReplaced(null);
    await load();
  });
  const changed = Object.keys(drafts).length > 0;
  const c = st?.counts ?? null;
  const toRead = papersToRead(c);
  const job = st?.job ?? null;

  const picker = (
    <>
      <input ref={fileRef} type="file" accept=".xlsx,.xlsm" className="hidden" data-testid="template-file"
        onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) void upload.run(f); }} />
      <button type="button" disabled={!mayWrite || upload.busy || running} onClick={() => fileRef.current?.click()}
        className="inline-flex items-center gap-1.5 rounded-lg bg-brand-500 px-3 py-1.5 font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
        {upload.busy ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />}
        {template ? T("replace") : T("upload")}
      </button>
    </>
  );

  return (
    <section className="space-y-3 rounded-xl border border-white/10 bg-white/[0.02] p-3 text-[12px]"
      aria-labelledby="xt-title" data-testid="extraction-template-panel">
      <h3 id="xt-title" className="flex items-center gap-1.5 text-sm font-semibold text-white">
        <FileSpreadsheet size={14} className="text-brand-400" /> {T("title")}
      </h3>
      <p className="text-white/70">{T("intro")}</p>
      {error && <p className="text-rose-300">{error}</p>}
      <ActionError error={upload.error} className="block" />
      {replaced && (
        <p className="text-white/80" data-testid="template-replaced">
          {T("replacedKept").replace("{kept}", String(replaced.papers_kept))
            .replace("{carried}", String(replaced.corrections_carried))}
          {replaced.columns_gone > 0 && <> {T("replacedGone").replace("{n}", String(replaced.columns_gone))}</>}
        </p>
      )}

      {!template && st && (
        <div className="flex flex-wrap items-center gap-2">{picker}<span className="text-muted">{T("formats")}</span></div>
      )}

      {template && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold text-white/90">{template.name}</span>
            <span className="text-muted">
              {T("uploaded").replace("{date}", formatDate(template.created_at, lang, DATE_TIME))
                .replace("{who}", template.created_by_name ?? "-")}
            </span>
            <span className="text-muted">{T("fieldsToExtract").replace("{n}", String(template.fields_to_extract))}</span>
            <span className="ml-auto flex items-center gap-2">
              {picker}
              <button type="button" disabled={!mayWrite || remove.busy || running} onClick={() => void remove.run()}
                className="inline-flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1.5 text-white/80 hover:bg-white/10 disabled:opacity-50">
                <Trash2 size={12} /> {T("remove")}
              </button>
            </span>
          </div>
          <ActionError error={remove.error} className="block" />

          <details className="space-y-2" open={!c?.done}>
            <summary className="cursor-pointer font-semibold text-white/85">{T("readTitle")}</summary>
            <p className="text-muted">{T("readHint")}</p>
            {template.spec.sheets.map((sh) => (
              <SheetCard key={sh.name} sh={sh} draft={drafts[sh.name]} mayWrite={mayWrite && !running}
                onChange={(d) => setDrafts((all) => ({ ...all, [sh.name]: d }))} />
            ))}
            {mayWrite && (
              <div className="flex items-center gap-2">
                <button type="button" disabled={!changed || save.busy || running} onClick={() => void save.run()}
                  className="rounded-lg bg-brand-500 px-3 py-1.5 font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
                  {T("save")}
                </button>
                {changed && <button type="button" onClick={() => setDrafts({})} className="text-muted underline">{T("undo")}</button>}
                <ActionError error={save.error} />
              </div>
            )}
          </details>

          {c && (
            <p className="text-white/80" data-testid="template-counts">
              {T("counts").replace("{relevant}", String(c.relevant)).replace("{done}", String(c.done))
                .replace("{pending}", String(c.pending)).replace("{waiting}", String(c.waiting_fulltext))
                .replace("{stale}", String(c.stale)).replace("{given_up}", String(c.given_up))
                .replace("{nothing}", String(c.nothing_to_read))}
            </p>
          )}

          {running && job ? (
            <div className="flex flex-wrap items-center gap-2 text-white/80">
              <Loader2 size={12} className="animate-spin" />
              {job.phase === "fulltext"
                ? T("fetching").replace("{done}", String(job.fulltext_done ?? 0)).replace("{total}", String(job.fulltext_total ?? 0))
                : T("running").replace("{done}", String(job.done + job.failed)).replace("{total}", String(job.total))}
              {mayWrite && (
                <button type="button" onClick={() => void stop.run()} disabled={stop.busy}
                  className="inline-flex items-center gap-1 rounded border border-white/15 px-2 py-1 hover:bg-white/10">
                  <Square size={11} /> {T("stop")}
                </button>
              )}
            </div>
          ) : (
            mayWrite && c && (
              <div className="flex flex-wrap items-center gap-2">
                <button type="button" disabled={toRead === 0 || run.busy || changed}
                  onClick={() => void run.run({ maxArticles: TRIAL })}
                  className="inline-flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1.5 text-white/85 hover:bg-white/10 disabled:opacity-50">
                  <Play size={12} /> {T("trial").replace("{n}", String(Math.min(TRIAL, toRead)))}
                </button>
                <CostHint kind="template_extraction" calls={Math.min(TRIAL, toRead)} />
                <button type="button" disabled={toRead === 0 || run.busy || changed} onClick={() => void run.run({})}
                  className="inline-flex items-center gap-1 rounded-lg bg-brand-500 px-3 py-1.5 font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
                  <Play size={12} /> {T("runAll").replace("{n}", String(toRead))}
                </button>
                <CostHint kind="template_extraction" calls={toRead} />
                {c.stale > 0 && (
                  <>
                    <button type="button" disabled={run.busy || changed} onClick={() => void run.run({ includeStale: true })}
                      className="rounded-lg border border-white/15 px-2 py-1.5 text-white/85 hover:bg-white/10 disabled:opacity-50">
                      {T("rereadStale").replace("{n}", String(c.stale))}
                    </button>
                    <CostHint kind="template_extraction" calls={papersToRead(c, true)} />
                  </>
                )}
                {c.given_up > 0 && (
                  <button type="button" disabled={run.busy || changed} onClick={() => void run.run({ retryGivenUp: true })}
                    className="rounded-lg border border-white/15 px-2 py-1.5 text-white/85 hover:bg-white/10 disabled:opacity-50">
                    {T("retryGivenUp").replace("{n}", String(c.given_up))}
                  </button>
                )}
                {changed && <span className="text-amber-300">{T("saveFirst")}</span>}
                {c.waiting_fulltext > 0 && (
                  <p className="basis-full text-white/60">{T("waitingNote").replace("{n}", String(c.waiting_fulltext))}</p>
                )}
              </div>
            )
          )}
          <ActionError error={run.error ?? stop.error} className="block" />
          {job?.paused && <p className="text-amber-300">{T("paused")}</p>}
          {job?.error && <p className="text-rose-300">{job.error}</p>}

          <div className="flex flex-wrap items-center gap-2">
            <KeyedDownloadLink href={templateExportUrl(scenarioId)} fallback="extraction_template_filled.xlsx"
              className="inline-flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1.5 text-white/85 hover:bg-white/10">
              <Download size={12} /> {T("download")}
            </KeyedDownloadLink>
            <span className="text-muted">{T("downloadHint")}</span>
          </div>

          <div className="space-y-1">
            <label className="flex items-center gap-2 text-white/80">
              {T("papers")}
              <select value={paperState} onChange={(e) => setPaperState(e.target.value as PaperState)}
                className="rounded border border-white/15 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-white">
                {PAPER_STATES.map((s) => <option key={s} value={s}>{T(`state.${s}`)} ({c?.[s] ?? 0})</option>)}
              </select>
            </label>
            {papers && papers.papers.length === 0 && <p className="text-muted">{T("noPapers")}</p>}
            {papers && papers.papers.length > 0 && (
              <ul className="space-y-1">
                {papers.papers.map((p) => <PaperRow key={p.id} p={p} sheets={template.spec.sheets} />)}
              </ul>
            )}
            {papers && papers.total > papers.papers.length && (
              <p className="text-muted">{T("moreInFile").replace("{n}", String(papers.total - papers.papers.length))}</p>
            )}
          </div>
        </>
      )}
    </section>
  );
}
