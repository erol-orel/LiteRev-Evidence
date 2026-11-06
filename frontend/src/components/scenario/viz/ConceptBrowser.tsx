// The concept browser of the concept section: EVERY concept of the scenario's relevant papers
// (not the sixty the map draws), searched, by type, each with its count of relevant papers and
// its papers per year (GET .../concepts, counted in SQL over every relevant paper with the
// review's synonyms: api/concept_table.py). Concepts picked are sent to the Corpus tab's filter;
// around one concept, the concepts that keep company with it, by lift with a minimum support
// (api/concept_gaps.py); and a reviewer merges synonyms of one type for this review only.
import React from "react";
import { Combine, Filter, ListTree, Loader2, Undo2, X } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import {
  errorText, fetchConceptCooccurring, fetchScenarioConcepts, hasApiKey, mergeConcepts, unmergeConcept,
  type ConceptCooccurrence, type ConceptMode, type ConceptRef, type ConceptType, type ScenarioConcept,
  type ScenarioConcepts,
} from "../../../lib/api";
import { useKeyMayWrite } from "../../../lib/access";
import { addConcept, conceptDisplayLabel, hasConcept, removeConcept, useCorpusNav } from "../../../lib/corpusConcepts";
import { trendYears } from "../../../lib/gapMap";
import { CONCEPT_TYPE_COLORS, CONCEPT_TYPE_HUE, themedHue } from "../palettes";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";

/** The concept types, in the order the concept map draws its columns. */
const TYPES: ConceptType[] = [
  "pathogen", "vector", "host", "population", "exposure", "intervention",
  "outcome", "method", "place", "setting", "design", "topic",
];
/** Concepts per page of the list. */
const PAGE = 50;
/** The pause in typing after which the concepts are searched. */
const SEARCH_DEBOUNCE_MS = 250;

const fill = (text: string, values: Record<string, number | string>) =>
  Object.entries(values).reduce(
    (out, [k, v]) => out.split(`{${k}}`).join(typeof v === "number" ? v.toLocaleString() : v), text);

function Sparkline({ years, counts, label, color }: {
  years: number[]; counts: Record<string, number> | undefined; label: string; color: string;
}) {
  if (!years.length) return null;
  const values = years.map(y => counts?.[String(y)] ?? 0);
  const top = Math.max(1, ...values);
  const w = 3, gap = 1, h = 14;
  return (
    <svg width={years.length * (w + gap)} height={h} role="img" aria-label={label} className="shrink-0">
      <title>{label}</title>
      {values.map((v, i) => (
        <rect key={years[i]} x={i * (w + gap)} y={h - Math.max(v ? 1.5 : 0.5, (h * v) / top)} width={w}
          height={Math.max(v ? 1.5 : 0.5, (h * v) / top)} fill={color} fillOpacity={v ? 0.9 : 0.25} />
      ))}
    </svg>
  );
}

export function ConceptBrowser({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.knowledgeGraph.browser.${key}`);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const chart = chartColors(useResolvedTheme());
  const { filterCorpus } = useCorpusNav();
  const mayWrite = useKeyMayWrite() && hasApiKey();
  const [q, setQ] = React.useState("");
  const [type, setType] = React.useState("");
  const [data, setData] = React.useState<ScenarioConcepts | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [loadingMore, setLoadingMore] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const [reload, setReload] = React.useState(0);
  const [picked, setPicked] = React.useState<{ concepts: ConceptRef[]; mode: ConceptMode }>({ concepts: [], mode: "any" });
  const [focus, setFocus] = React.useState<ScenarioConcept | null>(null);
  const [note, setNote] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    setLoading(true);
    const tid = setTimeout(() => {
      fetchScenarioConcepts(scenarioId, { q, type: type || undefined, limit: PAGE, years: true })
        .then(d => { if (alive) { setData(d); setError(null); } })
        .catch(e => { if (alive) setError(errorText(e)); })
        .finally(() => { if (alive) setLoading(false); });
    }, q ? SEARCH_DEBOUNCE_MS : 0);
    return () => { alive = false; clearTimeout(tid); };
  }, [scenarioId, q, type, reload]);

  const more = () => {
    if (!data) return;
    setLoadingMore(true);
    fetchScenarioConcepts(scenarioId, { q, type: type || undefined, limit: PAGE, years: true, offset: data.concepts.length })
      .then(d => setData(prev => (prev ? { ...d, concepts: [...prev.concepts, ...d.concepts] } : d)))
      .catch(e => setError(errorText(e)))
      .finally(() => setLoadingMore(false));
  };

  if (loading && !data) return <LoadingSpinner text={k("loading")} />;
  if (error && !data) return <ErrorBox message={fill(k("failed"), { error })} />;
  if (!data) return null;

  const years = trendYears(data.relevant_by_year);
  // The concept in focus as the list read last has it: after a merge, its merged keys.
  const focused = focus
    ? (data.concepts.find(c => c.type === focus.type && c.key === focus.key) ?? focus) : null;
  const name = (c: ConceptRef) => conceptDisplayLabel(c, lang);
  const toggle = (c: ScenarioConcept) => setPicked(p => (hasConcept(p, c) ? removeConcept(p, c) : addConcept(p, c)));
  const afterMerge = (message: string, target: ScenarioConcept | null) => {
    setNote(message);
    setPicked({ concepts: [], mode: "any" });
    setFocus(target);
    setReload(n => n + 1);
  };
  const undo = async (c: ScenarioConcept, key: string) => {
    try {
      await unmergeConcept(scenarioId, c.type, key);
      afterMerge(fill(k("undone"), { name: key }), c);
    } catch (e) {
      setNote(fill(k("mergeFailed"), { error: errorText(e) }));
    }
  };

  return (
    <div className="space-y-4">
      <SectionHeader icon={<ListTree size={14} className="text-brand-400" />} title={k("title")}
        subtitle={fill(k("subtitle"), { total: data.total, n: data.n_relevant })} />
      <div className="flex flex-wrap items-center gap-2">
        <input type="search" value={q} onChange={e => setQ(e.target.value)} placeholder={k("search")} aria-label={k("search")}
          className="min-w-[200px] flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white placeholder:text-faint focus:border-brand-500/40 focus:outline-none" />
        <select value={type} onChange={e => setType(e.target.value)} aria-label={k("typeLabel")}
          className="rounded-xl border border-white/10 bg-white/5 px-2 py-1.5 text-[11px] text-white/70">
          <option value="">{k("allTypes")}</option>
          {TYPES.map(ty => <option key={ty} value={ty}>{typeName(ty)}</option>)}
        </select>
        {loading && <Loader2 size={12} className="animate-spin text-brand-300" aria-hidden="true" />}
      </div>
      {note && <p role="status" className="text-[11px] text-brand-300">{note}</p>}
      {error && <p role="alert" className="text-[11px] text-rose-300">{fill(k("failed"), { error })}</p>}

      {picked.concepts.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-brand-500/20 bg-brand-500/5 px-3 py-2 text-[11px]">
          <span className="text-white/70">{fill(k("selected"), { n: picked.concepts.length })}</span>
          {picked.concepts.length > 1 && (
            <div role="radiogroup" aria-label={k("modeLabel")} className="flex items-center gap-1">
              {(["any", "all"] as const).map(m => (
                <button key={m} type="button" role="radio" aria-checked={picked.mode === m}
                  onClick={() => setPicked(p => ({ ...p, mode: m }))}
                  className={`rounded-full border px-2.5 py-0.5 text-[10px] ${picked.mode === m
                    ? "border-brand-500/40 bg-brand-500/15 text-brand-200" : "border-white/15 bg-white/5 text-white/55"}`}>
                  {k(m === "any" ? "filterAny" : "filterAll")}
                </button>
              ))}
            </div>
          )}
          {filterCorpus && (
            <button type="button" onClick={() => filterCorpus(picked.concepts, picked.concepts.length > 1 ? picked.mode : "any")}
              className="flex items-center gap-1.5 rounded-lg border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 text-[10px] font-semibold text-brand-300 hover:bg-brand-500/20">
              <Filter size={10} aria-hidden="true" />{fill(k("filterSelected"), { n: picked.concepts.length })}
            </button>
          )}
          <button type="button" onClick={() => setPicked({ concepts: [], mode: "any" })} className="text-[10px] text-muted hover:text-white">
            {k("clear")}
          </button>
        </div>
      )}

      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <div className="xl:col-span-2 space-y-1">
          {data.concepts.length === 0 && <p className="text-[11px] text-muted">{k("none")}</p>}
          <ul className="divide-y divide-white/5 rounded-2xl border border-white/5 bg-white/2" aria-label={k("title")}>
            {data.concepts.map(c => {
              const label = name(c);
              const on = hasConcept(picked, c);
              return (
                <li key={`${c.type}:${c.key}`} className={`flex items-center gap-2 px-3 py-1.5 text-[11px] ${focus?.key === c.key && focus?.type === c.type ? "bg-white/5" : ""}`}>
                  <input type="checkbox" checked={on} onChange={() => toggle(c)} aria-label={fill(k("select"), { name: label })}
                    className="accent-brand-500" />
                  <span className="h-1.5 w-1.5 shrink-0 rounded-full" style={{ background: CONCEPT_TYPE_COLORS[c.type as ConceptType] }} />
                  <button type="button" onClick={() => setFocus(c)} className="min-w-0 flex-1 truncate text-left text-white/80 hover:underline" title={label}>
                    {label}
                    {c.merged && c.merged.length > 0 && (
                      <span className="ml-1.5 text-[9px] text-faint">{fill(k("mergedShort"), { n: c.merged.length })}</span>
                    )}
                  </button>
                  <span className="hidden shrink-0 rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider sm:inline"
                    style={{ background: themedHue(CONCEPT_TYPE_HUE[c.type as ConceptType] ?? "slate", 400, 0.13),
                             color: themedHue(CONCEPT_TYPE_HUE[c.type as ConceptType] ?? "slate", 300) }}>
                    {typeName(c.type)}
                  </span>
                  <Sparkline years={years} counts={c.years} color={chart.edge}
                    label={years.length ? fill(k("trendOf"), { name: label, from: String(years[0]), to: String(years[years.length - 1]) }) : ""} />
                  <span className="w-16 shrink-0 text-right font-mono text-brand-300">{fill(k("count"), { n: c.n })}</span>
                </li>
              );
            })}
          </ul>
          {data.total > data.concepts.length && (
            <button type="button" onClick={more} disabled={loadingMore} className="text-[10px] text-brand-300 hover:underline disabled:opacity-50">
              {fill(k("more"), { n: Math.min(PAGE, data.total - data.concepts.length), shown: data.concepts.length, total: data.total })}
            </button>
          )}
          <p className="text-[10px] text-faint">{fill(k("countsOver"), { n: data.n_relevant })}</p>
        </div>
        <div>
          {focused ? (
            <ConceptFocus key={`${focused.type}:${focused.key}`} scenarioId={scenarioId} concept={focused} mayWrite={mayWrite}
              onClose={() => setFocus(null)} onOpen={setFocus} onMerged={afterMerge} onUndo={undo} />
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <ListTree size={20} aria-hidden="true" className="mx-auto mb-2 text-white/20" />
              <p className="text-[10px] text-faint">{k("clickConcept")}</p>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/** One concept: the keys merged into it (each undoable), its company by lift, and the merge of
 *  it into another concept of its type. */
function ConceptFocus({ scenarioId, concept, mayWrite, onClose, onOpen, onMerged, onUndo }: {
  scenarioId: string;
  concept: ScenarioConcept;
  mayWrite: boolean;
  onClose: () => void;
  onOpen: (c: ScenarioConcept) => void;
  onMerged: (message: string, target: ScenarioConcept | null) => void;
  onUndo: (c: ScenarioConcept, key: string) => void;
}) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.knowledgeGraph.browser.${key}`);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const [company, setCompany] = React.useState<ConceptCooccurrence | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [mergeOpen, setMergeOpen] = React.useState(false);
  const [mq, setMq] = React.useState("");
  const [options, setOptions] = React.useState<ScenarioConcept[]>([]);
  const [busy, setBusy] = React.useState(false);
  const name = conceptDisplayLabel(concept, lang);

  React.useEffect(() => {
    let alive = true;
    fetchConceptCooccurring(scenarioId, concept, { limit: 20 })
      .then(d => { if (alive) setCompany(d); })
      .catch(e => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId, concept]);

  // The concepts of the same type it can be merged into, searched as one types.
  React.useEffect(() => {
    if (!mergeOpen) return;
    let alive = true;
    const tid = setTimeout(() => {
      fetchScenarioConcepts(scenarioId, { q: mq, type: concept.type, limit: 20 })
        .then(d => { if (alive) setOptions(d.concepts.filter(c => c.key !== concept.key)); })
        .catch(e => { if (alive) setError(errorText(e)); });
    }, mq ? SEARCH_DEBOUNCE_MS : 0);
    return () => { alive = false; clearTimeout(tid); };
  }, [mergeOpen, mq, scenarioId, concept]);

  const merge = async (target: ScenarioConcept) => {
    const values = { source: name, target: conceptDisplayLabel(target, lang) };
    if (!window.confirm(fill(k("mergeConfirm"), values))) return;
    setBusy(true);
    try {
      await mergeConcepts(scenarioId, concept.type, concept.key, target.key);
      onMerged(fill(k("mergeDone"), values), target);
    } catch (e) {
      setError(fill(k("mergeFailed"), { error: errorText(e) }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3 rounded-2xl border border-white/10 bg-white/3 p-4" data-testid="concept-focus">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-sm font-bold leading-5 text-white break-words">{name}</p>
          <p className="text-[10px] text-white/50">{typeName(concept.type)} · {fill(k("count"), { n: concept.n })}</p>
        </div>
        <button type="button" onClick={onClose} aria-label={t("common.close")} className="text-faint hover:text-white"><X size={12} /></button>
      </div>

      {concept.merged && concept.merged.length > 0 && (
        <div className="space-y-1">
          <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{k("mergedTitle")}</p>
          {concept.merged.map(key => (
            <div key={key} className="flex items-center justify-between gap-2 text-[10px] text-white/70">
              <span className="truncate">{key}</span>
              {mayWrite && (
                <button type="button" onClick={() => onUndo(concept, key)} aria-label={fill(k("undoMerge"), { name: key })}
                  className="flex items-center gap-1 text-brand-300 hover:underline">
                  <Undo2 size={10} aria-hidden="true" />{k("undo")}
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="space-y-1">
        <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{fill(k("neighbours"), { name })}</p>
        {company && <p className="text-[9px] leading-3 text-faint">{fill(k("neighboursHint"), { min: company.min_support })}</p>}
        {!company && !error && <p className="flex items-center gap-1.5 text-[10px] text-muted"><Loader2 size={10} className="animate-spin" />{k("loading")}</p>}
        {company && company.neighbours.length === 0 && (
          <p className="text-[10px] text-muted">{fill(k("noNeighbours"), { min: company.min_support })}</p>
        )}
        {company?.neighbours.map(nb => {
          const label = conceptDisplayLabel(nb, lang);
          return (
            <button key={`${nb.type}:${nb.key}`} type="button" onClick={() => onOpen({ type: nb.type, key: nb.key, label: nb.label, n: nb.n })}
              className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3">
              <span className="flex min-w-0 items-center gap-1.5">
                <span className="h-1.5 w-1.5 shrink-0 rounded-full" style={{ background: CONCEPT_TYPE_COLORS[nb.type as ConceptType] }} />
                <span className="truncate text-white/70" title={label}>{label}</span>
              </span>
              <span className="shrink-0 font-mono text-[9px] text-faint">{fill(k("shared"), { n: nb.n_ab })}</span>
              <span className="w-14 shrink-0 text-right font-mono text-brand-300">{fill(k("lift"), { lift: (nb.lift ?? 0).toFixed(2) })}</span>
            </button>
          );
        })}
        {company && company.below_support > 0 && (
          <p className="text-[9px] text-faint">{fill(k("belowSupport"), { n: company.below_support, min: company.min_support })}</p>
        )}
      </div>

      {mayWrite ? (
        <div className="space-y-1.5">
          {!mergeOpen ? (
            <button type="button" onClick={() => setMergeOpen(true)}
              className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[10px] text-white/70 hover:text-white">
              <Combine size={10} aria-hidden="true" />{fill(k("mergeInto"), { type: typeName(concept.type) })}
            </button>
          ) : (
            <>
              <input type="search" value={mq} onChange={e => setMq(e.target.value)}
                placeholder={fill(k("mergePlaceholder"), { type: typeName(concept.type), name })}
                aria-label={fill(k("mergePlaceholder"), { type: typeName(concept.type), name })}
                className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white placeholder:text-faint" />
              <ul className="max-h-48 space-y-0.5 overflow-y-auto" aria-label={fill(k("mergeInto"), { type: typeName(concept.type) })}>
                {options.map(o => (
                  <li key={o.key}>
                    <button type="button" disabled={busy} onClick={() => merge(o)}
                      aria-label={fill(k("mergeOption"), { source: name, target: conceptDisplayLabel(o, lang) })}
                      className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] text-white/70 hover:bg-white/5 disabled:opacity-50">
                      <span className="truncate">{conceptDisplayLabel(o, lang)}</span>
                      <span className="font-mono text-brand-300">{o.n}</span>
                    </button>
                  </li>
                ))}
              </ul>
              <button type="button" onClick={() => { setMergeOpen(false); setMq(""); }} className="text-[10px] text-muted hover:text-white">
                {t("common.cancel")}
              </button>
            </>
          )}
          <p className="text-[9px] leading-3 text-faint">{k("mergeHint")}</p>
        </div>
      ) : (
        <p className="text-[9px] text-faint">{k("needsKey")}</p>
      )}
      {error && <p role="alert" className="text-[10px] text-rose-300">{error}</p>}
    </div>
  );
}
