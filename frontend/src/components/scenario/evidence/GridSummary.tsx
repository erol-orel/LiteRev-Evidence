// What the review's own grid says, column by column (api/grid_summary.py): the analysis of a
// review of any question. It describes, it pools nothing: a median and a range where a column
// reads as one number per paper, the values it repeats counted, and, one click away, what each
// paper reports with its quote.
import { useCallback, useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Loader2, Table2 } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { errorText } from "../../../lib/api";
import {
  fetchGridColumn, fetchGridSummary, type GridColumn, type GridSummary as Summary, type GridValue,
} from "../../../lib/extractionTemplate";
import { ErrorBox } from "../shared";

const PAGE = 50;
/** The units with a word of their own; the others (mg, ug/ml, %) are written as they are. */
const UNIT_WORDS = ["day", "week", "month", "year", "hour", "minute"];

const fill = (text: string, vars: Record<string, string | number>) =>
  Object.entries(vars).reduce((s, [k, v]) => s.split(`{${k}}`).join(String(v)), text);

function Values({ scenarioId, column }: { scenarioId: string; column: GridColumn }) {
  const { t, lang } = useI18n();
  const g = (k: string) => t(`scenarioDetail.gridSummary.${k}`);
  const [values, setValues] = useState<GridValue[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const more = useCallback(async (offset: number) => {
    setBusy(true);
    setError(null);
    try {
      const page = await fetchGridColumn(scenarioId, column.sheet, column.col, { limit: PAGE, offset });
      setValues((v) => [...v.slice(0, offset), ...page.values]);
      setTotal(page.total);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }, [scenarioId, column.sheet, column.col]);
  useEffect(() => { void more(0); }, [more]);
  return (
    <div className="mt-2 space-y-2 border-t border-white/10 pt-2" data-testid="grid-values">
      <ul className="space-y-2">
        {values.map((v, i) => (
          <li key={`${v.id}:${i}`} className="text-xs leading-5">
            <p className="text-white/85">{String(v.value)}</p>
            <p className="text-[11px] text-muted">
              {v.ref}{v.year ? ` · ${v.year}` : ""}{v.title ? ` · ${v.title}` : ""}
            </p>
            {v.quote && (
              <p className={`text-[11px] italic ${v.quote_found ? "text-muted" : "text-amber-300"}`}>
                « {v.quote} »{v.quote_found ? "" : ` (${g("quoteNotFound")})`}
              </p>
            )}
          </li>
        ))}
      </ul>
      {busy && <Loader2 size={13} className="animate-spin text-muted" />}
      {error && <ErrorBox message={error} />}
      {!busy && total !== null && values.length < total && (
        <button type="button" onClick={() => void more(values.length)}
          className="rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/75 hover:bg-white/10">
          {fill(g("more"), { n: (total - values.length).toLocaleString(lang) })}
        </button>
      )}
    </div>
  );
}

function Column({ scenarioId, column, read }: { scenarioId: string; column: GridColumn; read: number }) {
  const { t, lang } = useI18n();
  const g = (k: string) => t(`scenarioDetail.gridSummary.${k}`);
  const [open, setOpen] = useState(false);
  const num = (n: number) => n.toLocaleString(lang, { maximumFractionDigits: 2 });
  const n = column.numbers;
  const unit = n?.unit ? ` ${UNIT_WORDS.includes(n.unit) ? g(`units.${n.unit}`) : n.unit}` : "";
  return (
    <li className="rounded-2xl border border-white/10 bg-white/5 p-3" data-testid={`grid-column-${column.sheet}-${column.col}`}>
      <button type="button" aria-expanded={open} disabled={column.papers === 0} onClick={() => setOpen((o) => !o)}
        className="flex w-full items-start justify-between gap-3 text-left">
        <span className="flex items-start gap-1.5 text-sm font-medium text-white">
          {column.papers > 0 && (open ? <ChevronDown size={14} className="mt-0.5 shrink-0" /> : <ChevronRight size={14} className="mt-0.5 shrink-0" />)}
          {column.label}
        </span>
        <span className="shrink-0 text-[11px] text-muted">
          {fill(g("papers"), { n: num(column.papers), of: num(read) })}
        </span>
      </button>
      {n && (
        <p className="mt-1 text-xs text-white/85">
          {fill(g("numbers"), { median: num(n.median) + unit, min: num(n.min), max: num(n.max) + unit })}
          <span className="text-muted"> {fill(g("numbersBasis"), { n: num(n.papers), of: num(column.papers) })}</span>
        </p>
      )}
      {column.categories && (
        <p className="mt-1 text-xs text-white/85">
          {column.categories.map((c) => `${c.value} (${num(c.papers)})`).join(" · ")}
          {(column.categories_total ?? 0) > column.categories.length && " · …"}
        </p>
      )}
      {!n && !column.categories && column.papers > 0 && (
        <p className="mt-1 text-[11px] text-muted">{g("sideBySide")}</p>
      )}
      {column.quote_not_found > 0 && (
        <p className="mt-1 text-[11px] text-amber-300">{fill(g("quotesMissing"), { n: num(column.quote_not_found), of: num(column.values) })}</p>
      )}
      {open && <Values scenarioId={scenarioId} column={column} />}
    </li>
  );
}

export function GridSummary({ scenarioId, onExtraction }: {
  scenarioId: string;
  /** Opens the extraction step, where the grid is added and filled. */
  onExtraction: () => void;
}) {
  const { t, lang } = useI18n();
  const g = (k: string) => t(`scenarioDetail.gridSummary.${k}`);
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setData(null);
    setError(null);
    fetchGridSummary(scenarioId)
      .then((d) => { if (live) setData(d); })
      .catch((e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [scenarioId]);
  if (error) return <ErrorBox message={error} />;
  if (!data) return <Loader2 size={16} className="animate-spin text-muted" aria-label={t("common.loadingEllipsis")} />;
  const sheets = [...new Set(data.columns.map((c) => c.sheet))];
  const empty = !data.template || data.read === 0;
  return (
    <section className="space-y-3" data-testid="grid-summary">
      <h3 className="flex items-center gap-2 text-sm font-semibold text-white">
        <Table2 size={14} className="text-gold-300" /> {data.template ? fill(g("title"), { name: data.template.name }) : g("titleNone")}
      </h3>
      {empty ? (
        <div className="space-y-2 rounded-2xl border border-white/10 bg-white/5 p-4 text-xs leading-5 text-white/80">
          <p>{g(data.template ? "notRead" : "none")}</p>
          <button type="button" onClick={onExtraction}
            className="rounded-xl bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90">
            {g("goExtraction")}
          </button>
        </div>
      ) : (
        <>
          <p className="max-w-3xl text-xs leading-5 text-white/75">
            {fill(g("coverage"), { n: data.read.toLocaleString(lang), of: data.relevant.toLocaleString(lang) })}
            {data.stale > 0 && <> {fill(g("stale"), { n: data.stale.toLocaleString(lang) })}</>}
            {" "}{g("notPooled")}
          </p>
          {sheets.map((s) => {
            const cols = data.columns.filter((c) => c.sheet === s);
            return (
              <div key={s} className="space-y-2">
                {sheets.length > 1 && <h4 className="text-xs font-semibold text-white/80">{cols[0].sheet_name}</h4>}
                <ul className="grid items-start gap-2 lg:grid-cols-2">
                  {cols.map((c) => <Column key={`${c.sheet}:${c.col}`} scenarioId={scenarioId} column={c} read={data.read} />)}
                </ul>
              </div>
            );
          })}
        </>
      )}
    </section>
  );
}
