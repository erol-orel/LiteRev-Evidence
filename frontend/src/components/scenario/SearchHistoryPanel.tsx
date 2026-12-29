// What a methods section reports of the search (PRISMA-S): each search with the text every database
// received, the files imported and where they come from, the records removed as duplicates.
import { History, Loader2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import {
  declareImport, duplicatesExportUrl, errorText, fetchRemovedDuplicates, fetchSearchHistory, searchReportUrl,
  undoRemovedDuplicate, type ImportRecord, type RemovedDuplicates, type SearchHistory, type SearchRun,
} from "../../lib/api";
import { useCanWrite } from "../../lib/access";
import { formatDate } from "../../lib/formatDate";
import { SOURCE_LABELS_MAP } from "../../lib/sourceLabels";
import { useAction } from "../../lib/useAction";
import { useI18n } from "../../i18n/LanguageProvider";
import { ActionError } from "../ActionError";
import { ExportButton } from "../ExportButton";
import { ImportSourceFields } from "./ImportSourceFields";
import type { ImportSource } from "./importSource";

const DUPLICATES_PAGE = 50;
const named = (source: string | null) => source && (SOURCE_LABELS_MAP[source] ?? source);
const small = "rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition disabled:opacity-40";

export function SearchHistoryPanel({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const [history, setHistory] = useState<SearchHistory | null>(null);
  const [error, setError] = useState<string | null>(null);
  const h = (k: string) => t(`scenarioDetail.searchHistory.${k}`);
  const load = useCallback(() => {
    fetchSearchHistory(scenarioId).then((x) => { setHistory(x); setError(null); }).catch((e) => setError(errorText(e)));
  }, [scenarioId]);
  useEffect(() => { load(); }, [load]);
  if (error) return <p className="text-[11px] text-rose-300">{h("failed")} : {error}</p>;
  if (!history) return null;
  const { searches, imports, duplicates } = history;
  if (!searches.length && !imports.length && !duplicates.removed && !duplicates.undone) return null;
  return (
    <section aria-label={h("title")} data-testid="search-history" className="rounded-2xl border border-white/10 bg-white/3 p-3 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <History size={12} className="text-brand-400" />
        <h3 className="text-xs font-semibold text-brand-300 uppercase tracking-wider">{h("title")}</h3>
        <div className="ml-auto"><ExportButton href={searchReportUrl(scenarioId, "docx", lang)} label={h("report")} title={h("reportHint")} /></div>
      </div>
      <p className="text-[11px] text-muted leading-5">{h("intro")}</p>
      {searches.length > 0 && (
        <ul className="divide-y divide-white/5">
          {searches.map((run, i) => <SearchLine key={run.id ?? `r${i}`} run={run} />)}
        </ul>
      )}
      {imports.length > 0 && (
        <div className="space-y-1">
          <h4 className="text-[11px] font-semibold text-white/70">{h("imports")}</h4>
          <ul className="divide-y divide-white/5">
            {imports.map((it) => <ImportLine key={it.id} scenarioId={scenarioId} item={it} onSaved={load} />)}
          </ul>
        </div>
      )}
      {(duplicates.removed > 0 || duplicates.undone > 0) && (
        <Duplicates scenarioId={scenarioId} removed={duplicates.removed} />
      )}
    </section>
  );
}

function SearchLine({ run }: { run: SearchRun }) {
  const { t, lang } = useI18n();
  const h = (k: string) => t(`scenarioDetail.searchHistory.${k}`);
  const total = run.sources.reduce((n, s) => n + s.records, 0);
  const when = (v: string) => formatDate(v, lang, { dateStyle: "medium", timeStyle: "short" });
  return (
    <li className="py-2">
      <details>
        <summary className="cursor-pointer text-[11px] text-white/80">
          <span className="font-semibold">{when(run.ran_at)}</span>
          {" · "}{h(`kind.${run.kind}`)}
          {" · "}{h("records").replace("{n}", total.toLocaleString(lang))}
          {run.by && <span className="text-muted">{" · "}{h("by").replace("{name}", run.by === "master" ? h("master") : run.by)}</span>}
        </summary>
        <div className="mt-2 space-y-2 pl-3">
          {!run.text_kept && <p className="text-[11px] text-muted leading-5">{h("noText")}</p>}
          {run.sources.map((s) => (
            <div key={s.source} className="text-[11px]">
              <p className="text-white/70">
                <span className="font-semibold">{SOURCE_LABELS_MAP[s.source] ?? s.source}</span>
                {" · "}{h(`outcome.${s.outcome}`)}
                {" · "}{h("records").replace("{n}", s.records.toLocaleString(lang))}
                {s.total !== undefined && s.total > s.records && (
                  <span className="text-muted">{" · "}{h("found").replace("{n}", s.total.toLocaleString(lang))}</span>
                )}
                {s.answered_at && <span className="text-muted">{" · "}{h("replayed").replace("{date}", when(s.answered_at))}</span>}
                {s.resumed && <span className="text-muted">{" · "}{h("resumed")}</span>}
              </p>
              {s.sent.map((q, i) => (
                <div key={i}>
                  <code className="mt-1 block max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/[0.03] p-2 font-mono text-[10px] leading-5 text-white/70">{q.q}</code>
                  {(q.in || q.limits) && <p className="text-[10px] text-faint">{[q.in, q.limits].filter(Boolean).join(" · ")}</p>}
                </div>
              ))}
            </div>
          ))}
        </div>
      </details>
    </li>
  );
}

function ImportLine({ scenarioId, item, onSaved }: { scenarioId: string; item: ImportRecord; onSaved: () => void }) {
  const { t, lang } = useI18n();
  const mayWrite = useCanWrite();
  const h = (k: string) => t(`scenarioDetail.searchHistory.${k}`);
  const [draft, setDraft] = useState<ImportSource | null>(null);
  const save = useAction(async (d: ImportSource) => {
    await declareImport(scenarioId, item.id, d);
    setDraft(null);
    onSaved();
  });
  return (
    <li className="py-2 space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-white/80">
        <span className="font-semibold">{item.name ?? item.filename}</span>
        <span className={item.origin ? "text-muted" : "text-amber-300"}>{t(`scenarioDetail.importSource.origin.${item.origin ?? "none"}`)}</span>
        <span className="text-muted">
          {h("imported").replace("{records}", item.records.toLocaleString(lang)).replace("{added}", item.added.toLocaleString(lang))}
          {item.searched_on && <> · {h("searchedOn").replace("{date}", formatDate(item.searched_on, lang))}</>}
          {item.name && <> · {item.filename}</>}
        </span>
        {mayWrite && draft === null && (
          <button type="button" className={`ml-auto ${small}`} onClick={() => setDraft({
            origin: item.origin, name: item.name ?? "", platform: item.platform ?? "",
            searched_on: item.searched_on ?? "", strategy: item.strategy ?? "",
          })}>{h(item.origin ? "correct" : "declare")}</button>
        )}
      </div>
      {draft && (
        <div className="space-y-2">
          <ImportSourceFields value={draft} onChange={setDraft} />
          <div className="flex gap-2">
            <button type="button" className={small} disabled={save.busy || (draft.origin !== null && !draft.name.trim())}
              onClick={() => void save.run(draft)}>{save.busy ? <Loader2 size={10} className="animate-spin" /> : h("save")}</button>
            <button type="button" className={small} disabled={save.busy} onClick={() => { setDraft(null); save.clear(); }}>{h("cancel")}</button>
          </div>
          <ActionError error={save.error} />
        </div>
      )}
      {!draft && item.strategy && (
        <code className="block max-h-24 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-white/[0.03] p-2 font-mono text-[10px] leading-5 text-white/70">{item.strategy}</code>
      )}
    </li>
  );
}

function Duplicates({ scenarioId, removed }: { scenarioId: string; removed: number }) {
  const { t, lang } = useI18n();
  const mayWrite = useCanWrite();
  const h = (k: string) => t(`scenarioDetail.searchHistory.${k}`);
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<RemovedDuplicates | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    fetchRemovedDuplicates(scenarioId, DUPLICATES_PAGE, offset)
      .then((p) => { setPage(p); setError(null); }).catch((e) => setError(errorText(e)));
  }, [scenarioId, offset]);
  useEffect(() => { if (open) load(); }, [open, load]);
  const undo = useAction(async (id: number) => { await undoRemovedDuplicate(scenarioId, id); load(); });
  const total = page ? page.removed + page.undone : removed;
  const line = (r: { title: string | null; year: number | null; source: string | null; doi: string | null }) =>
    [r.title ?? "-", r.year, r.source, r.doi].filter(Boolean).join(" · ");
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" aria-expanded={open} onClick={() => setOpen((o) => !o)}
          className="text-[11px] font-semibold text-white/70 hover:text-white transition">
          {h("duplicates").replace("{n}", (page?.removed ?? removed).toLocaleString(lang))}
        </button>
        <button type="button" className={small} onClick={() => setOpen((o) => !o)}>{h(open ? "hide" : "show")}</button>
        <div className="ml-auto"><ExportButton href={duplicatesExportUrl(scenarioId)} label="CSV" title={h("duplicatesExport")} /></div>
      </div>
      {open && (
        <>
          <p className="text-[11px] text-muted leading-5">{h("duplicatesIntro")}</p>
          {error && <p className="text-[11px] text-rose-300">{error}</p>}
          <ul className="divide-y divide-white/5">
            {page?.pairs.map((p) => (
              <li key={p.removed_id} className="flex flex-wrap items-start gap-2 py-2 text-[11px]">
                <div className="min-w-0 flex-1 space-y-0.5">
                  <p className="text-white/70"><span className="text-muted">{h("removed")} : </span>{line({ title: p.removed_title, year: p.removed_year, source: named(p.removed_source), doi: p.removed_doi })}</p>
                  <p className="text-white/70"><span className="text-muted">{h("kept")} : </span>{line({ title: p.kept_title, year: p.kept_year, source: named(p.kept_source), doi: p.kept_doi })}</p>
                  <p className="text-[10px] text-faint">{h(`rule.${p.rule}`)}</p>
                  <ActionError error={undo.errorOn(String(p.removed_id))} />
                </div>
                {p.undone_at ? <span className="text-[10px] text-emerald-300">{h("undone")}</span> : mayWrite && (
                  <button type="button" className={small} disabled={undo.busyOn(String(p.removed_id))}
                    onClick={() => void undo.runOn(String(p.removed_id), p.removed_id)}>{h("undo")}</button>
                )}
              </li>
            ))}
          </ul>
          {total > DUPLICATES_PAGE && (
            <div className="flex items-center gap-2 text-[10px] text-muted">
              <button type="button" className={small} disabled={offset === 0} onClick={() => setOffset((o) => Math.max(0, o - DUPLICATES_PAGE))}>{h("previous")}</button>
              <span>{Math.floor(offset / DUPLICATES_PAGE) + 1} / {Math.ceil(total / DUPLICATES_PAGE)}</span>
              <button type="button" className={small} disabled={offset + DUPLICATES_PAGE >= total} onClick={() => setOffset((o) => o + DUPLICATES_PAGE)}>{h("next")}</button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

