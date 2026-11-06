// The evidence gap map, the default view of the concept section (api/concept_gaps.py): two
// concept types as axes (intervention x outcome by default), each cell the relevant papers
// carrying both concepts with their mix of study designs, the gaps by the one rule of the
// application (the Evidence tab and the living-review alert read it too). A cell opens its
// papers and offers the Corpus tab filtered by both concepts. Every count is over every
// relevant paper; only the axes are cut, and the screen says by how much.
import React from "react";
import { ArrowLeftRight, ExternalLink, Filter, LayoutGrid, Loader2, X } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  errorText, fetchGapCellPapers, fetchGapMap, type ConceptRef, type GapAxisConcept, type GapCellPapers,
  type GapMapData,
} from "../../../lib/api";
import { conceptDisplayLabel, useCorpusNav } from "../../../lib/corpusConcepts";
import { GAP_AXIS_STEP, designHue, gapCells, moreOnAxis, type GapCellView } from "../../../lib/gapMap";
import { ArticleIdChip } from "../../ArticleIdChip";
import { CONCEPT_TYPE_COLORS, themedHue } from "../palettes";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";
import type { ConceptType } from "../../../lib/api";

/** Papers a cell lists at once. */
const CELL_PAGE = 50;

const fill = (text: string, values: Record<string, number | string>) =>
  Object.entries(values).reduce(
    (out, [k, v]) => out.split(`{${k}}`).join(typeof v === "number" ? v.toLocaleString() : v), text);

interface OpenCell { r: number; c: number }

export function ConceptGapMap({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.knowledgeGraph.gapMap.${key}`);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const { filterCorpus } = useCorpusNav();
  const [axes, setAxes] = React.useState<{ rows?: string; cols?: string }>({});
  const [limits, setLimits] = React.useState({ rows: GAP_AXIS_STEP, cols: GAP_AXIS_STEP });
  const [minSupport, setMinSupport] = React.useState<number | undefined>(undefined);
  const [data, setData] = React.useState<GapMapData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState<OpenCell | null>(null);

  React.useEffect(() => {
    let alive = true;
    setLoading(true);
    fetchGapMap(scenarioId, { ...axes, rowsLimit: limits.rows, colsLimit: limits.cols, minSupport })
      .then(d => { if (alive) { setData(d); setError(null); } })
      .catch(e => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, axes, limits, minSupport]);

  // A cell is a position on the axes: when they change, the open cell would be another one.
  React.useEffect(() => { setOpen(null); }, [axes, minSupport]);

  if (loading && !data) return <LoadingSpinner text={k("loading")} />;
  if (error && !data) return <ErrorBox message={fill(k("failed"), { error })} />;
  if (!data) return null;

  const label = (c: GapAxisConcept, type: string) => conceptDisplayLabel({ type, label: c.label }, lang);
  const cellOf = gapCells(data);
  const max = Math.max(1, ...data.cells.map(c => c.n));
  const designLabel = (key: string) => {
    if (!key) return k("noDesign");
    const d = data.designs.find(x => x.key === key);
    return d ? (lang === "en" ? d.label.en : d.label.fr || d.label.en) || key : key;
  };
  const setAxis = (which: "rows" | "cols", value: string) => {
    setAxes({ rows: data.row_type, cols: data.col_type, [which]: value });
    setLimits({ rows: GAP_AXIS_STEP, cols: GAP_AXIS_STEP });
  };
  const swap = () => {
    setAxes({ rows: data.col_type, cols: data.row_type });
    setLimits({ rows: limits.cols, cols: limits.rows });
  };
  const typeOptions = data.types.length ? data.types : [];
  const noAxes = !data.row_type || !data.col_type;
  const describe = (r: number, c: number, cell: GapCellView) => {
    const v = { row: label(data.rows[r], data.row_type), col: label(data.cols[c], data.col_type) };
    switch (cell.kind) {
      case "papers": return fill(k("cellCount"), { ...v, n: cell.n });
      case "gap": return fill(k("cellGap"), { ...v, expected: cell.expected ?? 0 });
      case "artefact": return fill(k("cellArtefact"), { ...v, n: cell.mentioned });
      default: return fill(k("cellEmpty"), v);
    }
  };

  return (
    <div className="space-y-4">
      <SectionHeader icon={<LayoutGrid size={14} className="text-brand-400" />} title={k("title")}
        subtitle={noAxes ? undefined : fill(k("subtitle"), {
          rows: typeName(data.row_type), cols: typeName(data.col_type), n: data.n_relevant })} />

      {noAxes ? (
        <p className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">{k("noAxes")}</p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-white/60">
            <label className="flex items-center gap-1.5">
              <span>{k("rowAxis")}</span>
              <select value={data.row_type} onChange={e => setAxis("rows", e.target.value)} aria-label={k("rowAxis")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/80">
                {typeOptions.map(x => <option key={x.type} value={x.type}>{typeName(x.type)} ({x.concepts})</option>)}
              </select>
            </label>
            <button type="button" onClick={swap} aria-label={k("swap")} title={k("swap")}
              className="rounded-lg border border-white/10 bg-white/5 p-1 text-white/60 hover:text-white">
              <ArrowLeftRight size={12} aria-hidden="true" />
            </button>
            <label className="flex items-center gap-1.5">
              <span>{k("colAxis")}</span>
              <select value={data.col_type} onChange={e => setAxis("cols", e.target.value)} aria-label={k("colAxis")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/80">
                {typeOptions.map(x => <option key={x.type} value={x.type}>{typeName(x.type)} ({x.concepts})</option>)}
              </select>
            </label>
            <label className="flex items-center gap-1.5 ml-auto">
              <span>{k("minSupport")}</span>
              <input type="number" min={1} max={50} value={data.rule.min_support}
                onChange={e => { const v = parseInt(e.target.value, 10); if (v >= 1) setMinSupport(v); }}
                className="w-14 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/80" />
            </label>
            {loading && <Loader2 size={12} className="animate-spin text-brand-300" aria-hidden="true" />}
          </div>

          <p className="text-[10px] leading-relaxed text-muted">{fill(k("rule"), { min: data.rule.min_support })}</p>
          {data.pending_relevant > 0 && (
            <p className="text-[10px] text-gold-300">{fill(k("pending"), { n: data.pending_relevant })}</p>
          )}
          {error && <p role="alert" className="text-[11px] text-rose-300">{fill(k("failed"), { error })}</p>}

          {data.rows.length === 0 || data.cols.length === 0 ? (
            <p className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">{k("empty")}</p>
          ) : (
            <div className="grid grid-cols-1 xl:grid-cols-3 gap-4">
              <div className="xl:col-span-2 space-y-2 min-w-0">
                <div className="overflow-x-auto rounded-2xl border border-white/5 bg-[rgb(var(--chart-surface))] p-2">
                  <table className="border-separate border-spacing-0.5 text-[10px]">
                    <caption className="sr-only">{fill(k("subtitle"), {
                      rows: typeName(data.row_type), cols: typeName(data.col_type), n: data.n_relevant })}</caption>
                    <thead>
                      <tr>
                        <th scope="col" className="p-1 text-left align-bottom">
                          <span className="flex items-center gap-1 text-[9px] uppercase tracking-wider text-faint">
                            <span className="h-1.5 w-1.5 rounded-full" style={{ background: CONCEPT_TYPE_COLORS[data.row_type as ConceptType] }} />
                            {typeName(data.row_type)} \ {typeName(data.col_type)}
                          </span>
                        </th>
                        {data.cols.map(c => (
                          <th key={c.key} scope="col" className="px-1 py-0.5 text-left align-bottom font-medium text-white/60">
                            <span className="block max-w-[5.5rem] truncate" title={`${label(c, data.col_type)} (${c.n})`}>{label(c, data.col_type)}</span>
                            <span className="font-mono text-[9px] text-faint">{c.n}</span>
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {data.rows.map((row, r) => (
                        <tr key={row.key}>
                          <th scope="row" className="pr-2 text-right font-medium text-white/60">
                            <span className="block max-w-[9rem] truncate" title={`${label(row, data.row_type)} (${row.n})`}>{label(row, data.row_type)}</span>
                            <span className="font-mono text-[9px] text-faint">{row.n}</span>
                          </th>
                          {data.cols.map((col, c) => {
                            const cell = cellOf(r, c);
                            const isOpen = open?.r === r && open?.c === c;
                            const text = describe(r, c, cell);
                            const tone = cell.kind === "gap"
                              ? "border border-amber-400/50 bg-amber-400/10 text-amber-300"
                              : cell.kind === "artefact"
                                ? "border border-dashed border-white/25 text-faint"
                                : cell.kind === "papers" ? "text-brand-100 border border-transparent" : "text-faint border border-transparent";
                            return (
                              <td key={col.key} className="p-0">
                                <button type="button" onClick={() => setOpen(isOpen ? null : { r, c })}
                                  aria-label={text} title={text} aria-pressed={isOpen}
                                  className={`flex h-8 w-12 flex-col items-center justify-center rounded tabular-nums transition hover:ring-1 hover:ring-white/30 ${tone} ${isOpen ? "ring-2 ring-brand-400" : ""}`}
                                  style={cell.kind === "papers" ? { backgroundColor: `rgb(var(--c-teal-400) / ${0.1 + 0.4 * (cell.n / max)})` } : undefined}>
                                  <span>{cell.kind === "papers" ? cell.n : cell.kind === "gap" ? k("gapMark") : "·"}</span>
                                  {cell.kind === "papers" && cell.designs.length > 0 && (
                                    <span className="mt-0.5 flex h-1 w-9 overflow-hidden rounded-full" aria-hidden="true">
                                      {cell.designs.map(d => (
                                        <span key={d.key} style={{ width: `${(100 * d.n) / Math.max(1, cell.designs.reduce((s, x) => s + x.n, 0))}%`,
                                          background: themedHue(designHue(d.key), 400) }} />
                                      ))}
                                    </span>
                                  )}
                                </button>
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {/* What the grid does not draw, said. */}
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-muted">
                  <span>{fill(k("shown"), { shown: data.rows.length, total: data.rows_total, type: typeName(data.row_type) })}</span>
                  {data.rows.length < data.rows_total && data.rows.length < 60 && (
                    <button type="button" className="text-brand-300 hover:underline"
                      onClick={() => setLimits(l => ({ ...l, rows: moreOnAxis(data.rows.length, data.rows_total) }))}>
                      {fill(k("showMore"), { n: moreOnAxis(data.rows.length, data.rows_total) - data.rows.length })}
                    </button>
                  )}
                  <span>{fill(k("shown"), { shown: data.cols.length, total: data.cols_total, type: typeName(data.col_type) })}</span>
                  {data.cols.length < data.cols_total && data.cols.length < 60 && (
                    <button type="button" className="text-brand-300 hover:underline"
                      onClick={() => setLimits(l => ({ ...l, cols: moreOnAxis(data.cols.length, data.cols_total) }))}>
                      {fill(k("showMore"), { n: moreOnAxis(data.cols.length, data.cols_total) - data.cols.length })}
                    </button>
                  )}
                  {(limits.rows > GAP_AXIS_STEP || limits.cols > GAP_AXIS_STEP) && (
                    <button type="button" className="text-brand-300 hover:underline"
                      onClick={() => setLimits({ rows: GAP_AXIS_STEP, cols: GAP_AXIS_STEP })}>{k("showFewer")}</button>
                  )}
                </div>
                <div className="space-y-0.5 text-[10px] text-muted">
                  <p>{fill(k("gapsSummary"), { gaps: data.gaps.length })}
                    {data.gaps_beyond > 0 && ` · ${fill(k("gapsBeyond"), { n: data.gaps_beyond })}`}</p>
                  {data.index_artefacts.length > 0 && <p>{fill(k("artefacts"), { n: data.index_artefacts.length })}</p>}
                  {!data.text_checked && <p className="text-gold-300">{k("textNotChecked")}</p>}
                </div>
                {data.designs.length > 0 && (
                  <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-white/60" aria-label={k("designs")}>
                    <span className="uppercase tracking-wider text-faint">{k("designs")}</span>
                    {data.designs.map(d => (
                      <span key={d.key} className="flex items-center gap-1">
                        <span className="h-2 w-2 rounded-sm" style={{ background: themedHue(designHue(d.key), 400) }} />
                        {designLabel(d.key)}
                      </span>
                    ))}
                    <span className="flex items-center gap-1">
                      <span className="h-2 w-2 rounded-sm border border-amber-400/60 bg-amber-400/10" />{k("legendGap")}
                    </span>
                  </div>
                )}
              </div>

              <div>
                {open ? (
                  <GapCellPanel key={`${open.r}:${open.c}:${data.row_type}:${data.col_type}`} scenarioId={scenarioId}
                    row={{ type: data.row_type, label: data.rows[open.r].label }}
                    col={{ type: data.col_type, label: data.cols[open.c].label }}
                    cell={cellOf(open.r, open.c)} designLabel={designLabel}
                    onClose={() => setOpen(null)} filterCorpus={filterCorpus} />
                ) : (
                  <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
                    <LayoutGrid size={20} aria-hidden="true" className="mx-auto mb-2 text-white/20" />
                    <p className="text-[10px] text-faint">{k("clickCell")}</p>
                  </div>
                )}
              </div>
            </div>
          )}
        </>
      )}
    </div>
  );
}

/** The papers of one cell, a page at a time, and the Corpus tab filtered by both concepts. */
function GapCellPanel({ scenarioId, row, col, cell, designLabel, onClose, filterCorpus }: {
  scenarioId: string;
  row: ConceptRef;
  col: ConceptRef;
  cell: GapCellView;
  designLabel: (key: string) => string;
  onClose: () => void;
  filterCorpus: ((concepts: ConceptRef[], mode?: "any" | "all") => void) | null;
}) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.knowledgeGraph.gapMap.${key}`);
  const [papers, setPapers] = React.useState<GapCellPapers | null>(null);
  const [loading, setLoading] = React.useState(cell.kind === "papers");
  const [error, setError] = React.useState<string | null>(null);
  const names = { row: conceptDisplayLabel(row, lang), col: conceptDisplayLabel(col, lang) };

  const load = React.useCallback((offset: number) => {
    setLoading(true);
    fetchGapCellPapers(scenarioId, row, col, { limit: CELL_PAGE, offset })
      .then(p => setPapers(prev => (offset && prev ? { ...p, papers: [...prev.papers, ...p.papers] } : p)))
      .catch(e => setError(errorText(e)))
      .finally(() => setLoading(false));
    // `row` and `col` are new objects at every render of the map; their labels are what counts.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId, row.type, row.label.en, col.type, col.label.en]);

  React.useEffect(() => { if (cell.kind === "papers") load(0); }, [cell.kind, load]);

  return (
    <div className="space-y-3 rounded-2xl border border-white/10 bg-white/3 p-4" data-testid="gap-cell-panel">
      <div className="flex items-start justify-between gap-2">
        <p className="text-sm font-bold leading-5 text-white break-words">{fill(k("papersTitle"), names)}</p>
        <button type="button" onClick={onClose} aria-label={t("common.close")} className="text-faint hover:text-white">
          <X size={12} />
        </button>
      </div>
      {cell.kind === "gap" && (
        <p className="text-[11px] leading-relaxed text-amber-300">{fill(k("gapExplain"), { expected: cell.expected ?? 0 })}</p>
      )}
      {cell.kind === "artefact" && (
        <p className="text-[11px] leading-relaxed text-white/60">{fill(k("artefactExplain"), { n: cell.mentioned })}</p>
      )}
      {cell.kind === "empty" && <p className="text-[11px] text-white/60">{k("noPapers")}</p>}
      {cell.kind === "papers" && (
        <>
          <p className="text-[11px] text-white/60">{fill(k("papersCount"), { n: papers?.n ?? cell.n })}</p>
          {cell.designs.length > 0 && (
            <ul className="space-y-0.5 text-[10px] text-white/60" aria-label={k("designs")}>
              {cell.designs.map(d => (
                <li key={d.key} className="flex items-center gap-1.5">
                  <span className="h-2 w-2 shrink-0 rounded-sm" style={{ background: themedHue(designHue(d.key), 400) }} />
                  <span className="flex-1 truncate">{designLabel(d.key)}</span>
                  <span className="font-mono text-brand-300">{d.n}</span>
                </li>
              ))}
            </ul>
          )}
          {filterCorpus && (
            <button type="button" title={k("filterBothHint")} onClick={() => filterCorpus([row, col], "all")}
              className="flex items-center gap-1.5 rounded-lg border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 text-[10px] font-semibold text-brand-300 hover:bg-brand-500/20">
              <Filter size={10} aria-hidden="true" />{k("filterBoth")}
            </button>
          )}
          {error && <p role="alert" className="text-[11px] text-rose-300">{error}</p>}
          <div className="space-y-1">
            {(papers?.papers ?? []).map(p => {
              const href = p.doi ? `https://doi.org/${p.doi}` : p.pmid ? `https://pubmed.ncbi.nlm.nih.gov/${p.pmid}/` : null;
              return (
                <div key={p.id} className="flex items-start gap-1.5 text-[10px]">
                  <ArticleIdChip id={p.id} />
                  <span className="w-8 shrink-0 font-mono text-faint">{p.year ?? "-"}</span>
                  <span className="flex-1 leading-3 text-white/70 line-clamp-2" title={p.title}>{p.title}</span>
                  {href && (
                    <a href={href} target="_blank" rel="noreferrer" className="shrink-0 text-brand-300"
                      aria-label={fill(k("openPaper"), { id: p.id })}>
                      <ExternalLink size={10} />
                    </a>
                  )}
                </div>
              );
            })}
            {loading && <p className="flex items-center gap-1.5 text-[10px] text-muted"><Loader2 size={10} className="animate-spin" />{k("loadingPapers")}</p>}
            {papers && papers.papers.length < papers.n && !loading && (
              <button type="button" onClick={() => load(papers.papers.length)} className="text-[10px] text-brand-300 hover:underline">
                {fill(k("loadMore"), { listed: papers.papers.length, n: papers.n })}
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
