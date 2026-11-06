// The concept filter of the Corpus tab: the reviewer picks concepts of the relevant papers,
// searched with the number of relevant papers carrying each (GET .../concepts, counted in SQL
// over every relevant paper: api/concept_table.py), and the list keeps the papers carrying any
// or all of them. The bulk exclusion and the export of the list then act on that set.
import { useEffect, useId, useRef, useState } from "react";
import { Loader2, Tags, X } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  errorText, fetchScenarioConcepts, type ConceptMode, type ConceptType, type CorpusConceptFilter,
  type ScenarioConcepts,
} from "../../../lib/api";
import { addConcept, conceptDisplayLabel, hasConcept, removeConcept } from "../../../lib/corpusConcepts";
import { CONCEPT_TYPE_COLORS } from "../palettes";

/** The concept types, in the order the concept map draws its columns. */
const TYPES: ConceptType[] = [
  "pathogen", "vector", "host", "population", "exposure", "intervention",
  "outcome", "method", "place", "setting", "design", "topic",
];
/** The concepts a search lists at once; typing narrows them. */
const LISTED = 30;
/** The pause in typing after which the concepts are searched. */
const SEARCH_DEBOUNCE_MS = 250;

const fill = (text: string, values: Record<string, number | string>) =>
  Object.entries(values).reduce(
    (out, [k, v]) => out.split(`{${k}}`).join(typeof v === "number" ? v.toLocaleString() : v), text);

const dot = (type: string) => CONCEPT_TYPE_COLORS[type as ConceptType] ?? CONCEPT_TYPE_COLORS.topic;

export function ConceptFilterBar({ scenarioId, threshold, value, onChange, pending }: {
  scenarioId: string;
  /** The threshold of the list (the slider's while one is tried): the counts are of the
   *  papers relevant at it. */
  threshold?: number;
  value: CorpusConceptFilter;
  onChange: (next: CorpusConceptFilter) => void;
  /** Records of the corpus whose concepts are still being indexed (`concepts_pending`). */
  pending?: number;
}) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.corpus.conceptFilter.${key}`);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const listId = useId();
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<ScenarioConcepts | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);

  // Read when the list is open, again when the search, the type or the threshold changes.
  useEffect(() => {
    if (!open) return;
    let alive = true;
    setLoading(true);
    const tid = setTimeout(() => {
      fetchScenarioConcepts(scenarioId, { q, type: type || undefined, limit: LISTED, threshold })
        .then((d) => { if (alive) { setData(d); setError(null); } })
        .catch((e) => { if (alive) setError(errorText(e)); })
        .finally(() => { if (alive) setLoading(false); });
    }, SEARCH_DEBOUNCE_MS);
    return () => { alive = false; clearTimeout(tid); };
  }, [open, q, type, threshold, scenarioId]);

  // A click outside the search closes its list.
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  const setMode = (mode: ConceptMode) => onChange({ ...value, mode });
  const options = (data?.concepts ?? []).filter(c => !hasConcept(value, c));
  return (
    <div className="space-y-1.5" data-testid="concept-filter" role="group" aria-label={k("label")}>
      <div className="flex flex-wrap items-center gap-1.5">
        <span className="flex items-center gap-1 text-[10px] uppercase tracking-wider text-muted">
          <Tags size={10} aria-hidden="true" />{k("label")}
        </span>
        {value.concepts.map((c) => {
          const name = conceptDisplayLabel(c, lang);
          return (
            <span key={`${c.type}:${c.label.en}`}
              className="flex items-center gap-1 rounded-full border border-gold-400/40 bg-gold-500/15 px-2.5 py-1 text-[10px] text-gold-300">
              <span className="h-1.5 w-1.5 rounded-full shrink-0" style={{ background: dot(c.type) }} />
              <span>{name}</span>
              <span className="text-gold-300/60">· {typeName(c.type)}</span>
              <button type="button" onClick={() => onChange(removeConcept(value, c))}
                aria-label={fill(k("remove"), { name })} title={fill(k("remove"), { name })}
                className="ml-0.5 text-gold-300/70 hover:text-gold-200">
                <X size={10} />
              </button>
            </span>
          );
        })}
        {value.concepts.length > 1 && (
          <div role="radiogroup" aria-label={k("modeLabel")} className="flex items-center gap-1">
            <span className="text-[10px] text-muted">{k("modeLabel")}</span>
            {(["any", "all"] as const).map((m) => (
              <button key={m} type="button" role="radio" aria-checked={value.mode === m} onClick={() => setMode(m)}
                className={`rounded-full border px-2.5 py-1 text-[10px] transition ${
                  value.mode === m
                    ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
                    : "border-white/15 bg-white/5 text-white/55 hover:text-white/80"
                }`}>
                {k(m)}
              </button>
            ))}
          </div>
        )}
      </div>
      <div ref={box} className="relative flex flex-wrap items-center gap-1.5">
        <input
          type="search"
          role="combobox"
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          value={q}
          onChange={(e) => { setQ(e.target.value); setOpen(true); }}
          onFocus={() => setOpen(true)}
          onKeyDown={(e) => { if (e.key === "Escape") setOpen(false); }}
          placeholder={k("placeholder")}
          aria-label={k("placeholder")}
          className="flex-1 min-w-[200px] rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white placeholder:text-faint focus:border-brand-500/40 focus:outline-none"
        />
        <select value={type} onChange={(e) => { setType(e.target.value); setOpen(true); }}
          aria-label={k("typeLabel")}
          className="rounded-xl border border-white/10 bg-white/5 px-2 py-1.5 text-[11px] text-white/70 focus:outline-none">
          <option value="">{k("allTypes")}</option>
          {TYPES.map(ty => <option key={ty} value={ty}>{typeName(ty)}</option>)}
        </select>
        {open && (
          <div id={listId} role="listbox" aria-label={k("label")}
            className="absolute left-0 top-full z-20 mt-1 max-h-72 w-full max-w-xl overflow-y-auto rounded-xl border border-white/10 bg-[rgb(var(--surface))] p-1 shadow-2xl">
            {loading && !data && (
              <p className="flex items-center gap-1.5 px-2 py-1.5 text-[11px] text-muted">
                <Loader2 size={11} className="animate-spin" />{k("loading")}
              </p>
            )}
            {error && <p role="alert" className="px-2 py-1.5 text-[11px] text-rose-300">{fill(k("failed"), { error })}</p>}
            {data && !error && options.length === 0 && (
              <p className="px-2 py-1.5 text-[11px] text-muted">{k("none")}</p>
            )}
            {options.map((c) => {
              const name = conceptDisplayLabel(c, lang);
              return (
                <button key={`${c.type}:${c.key}`} type="button" role="option" aria-selected={false}
                  onClick={() => { onChange(addConcept(value, c)); setQ(""); setOpen(false); }}
                  aria-label={fill(k("option"), { name, type: typeName(c.type), n: c.n })}
                  className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1 text-left text-[11px] hover:bg-white/5">
                  <span className="flex min-w-0 items-center gap-1.5">
                    <span className="h-1.5 w-1.5 rounded-full shrink-0" style={{ background: dot(c.type) }} />
                    <span className="truncate text-white/80" title={name}>{name}</span>
                    <span className="shrink-0 text-faint">· {typeName(c.type)}</span>
                  </span>
                  <span className="shrink-0 font-mono text-brand-300">{fill(k("relevantCount"), { n: c.n })}</span>
                </button>
              );
            })}
            {data && data.total > data.concepts.length && (
              <p className="px-2 py-1 text-[10px] text-faint">
                {fill(k("more"), { shown: data.concepts.length, total: data.total })}
              </p>
            )}
            {data && (
              <p className="px-2 pt-1 text-[10px] leading-relaxed text-faint">
                {fill(k("countsOver"), { n: data.n_relevant })}
              </p>
            )}
          </div>
        )}
      </div>
      {value.concepts.length > 0 && (
        <p className="text-[10px] leading-relaxed text-muted">{k("note")}</p>
      )}
      {value.concepts.length > 0 && (pending ?? 0) > 0 && (
        <p className="text-[10px] text-gold-300">{fill(k("pending"), { n: pending ?? 0 })}</p>
      )}
    </div>
  );
}
