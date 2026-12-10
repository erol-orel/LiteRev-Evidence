// The corpus filters on a record's own properties (abstract, language, full text), the line
// that says what "relevant" holds, and the bulk exclusion by a rule with its confirmation and
// its undo (api/bulk_screening.py). With a concept filter on (ConceptFilter.tsx), the bulk
// exclusion acts on the papers carrying those concepts only.
import { useEffect, useState } from "react";
import { Ban, Loader2, RotateCcw } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  applyBulkExclusion, errorText, previewBulkExclusion, undoBulkExclusion,
  type BulkExclusionAction, type BulkExclusionPreview, type BulkExclusionResult, type CorpusConceptFilter,
  type CorpusFacets, type CorpusFilterState, type CorpusLanguageFilter,
} from "../../../lib/api";
import { conceptDisplayLabel } from "../../../lib/corpusConcepts";
import { formatDate } from "../../../lib/formatDate";
import { actorLabel } from "../../../lib/actor";
import { useEscape } from "../../../lib/useEscape";
import {
  RULE_NO_ABSTRACT, RULE_NOT_ENGLISH, makesExclusionRule, sameCorpusFilters as sameFilters,
} from "../../../lib/corpusFilters";
import { Backdrop } from "../../Backdrop";

/** `{name}` placeholders filled with numbers written in the interface's language. */
function fill(text: string, values: Record<string, number | string>): string {
  return Object.entries(values).reduce(
    (out, [k, v]) => out.split(`{${k}}`).join(typeof v === "number" ? v.toLocaleString() : v), text);
}

/** The criteria of a rule in the interface's language; the concept criterion names its
 *  concepts (`labels`, their English labels as the server recorded them). */
function useCriteriaText(): (criteria: string[], labels?: string[], mode?: string) => string {
  const { t } = useI18n();
  return (criteria, labels, mode) => criteria.map((c) => {
    const name = t(`scenarioDetail.corpus.bulkCriterion.${c}`);
    if (c !== "concept" || !labels?.length) return name;
    const join = t(`scenarioDetail.corpus.conceptFilter.${mode === "all" ? "joinAll" : "joinAny"}`);
    return `${name}: ${labels.join(join)}`;
  }).join("; ");
}

function Chip({ label, pressed, onClick }: { label: string; pressed: boolean; onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={pressed}
      className={`rounded-full border px-2.5 py-1 text-[10px] transition ${
        pressed
          ? "bg-gold-500/15 border-gold-400/40 text-gold-300"
          : "bg-white/5 border-white/15 text-white/55 hover:text-white/80"
      }`}
    >
      {label}
    </button>
  );
}

/** The three filters, each value with its count; a value clicked again clears its filter. */
export function CorpusFilterBar({ facets, value, onChange }: {
  facets: CorpusFacets | null;
  value: CorpusFilterState;
  onChange: (next: CorpusFilterState) => void;
}) {
  const { t } = useI18n();
  const k = (key: string) => t(`scenarioDetail.corpus.${key}`);
  const n = (count: number | undefined) => (facets && count != null ? count.toLocaleString() : "…");
  const label = (key: string, count: number | undefined) => k(key).replace("{n}", n(count));
  const toggle = <K extends keyof CorpusFilterState>(key: K, v: CorpusFilterState[K]) =>
    onChange({ ...value, [key]: value[key] === v ? null : v });
  const lang = (v: CorpusLanguageFilter, key: string, count: number | undefined) => (
    <Chip label={label(key, count)} pressed={value.language === v} onClick={() => toggle("language", v)} />
  );
  return (
    <div role="group" aria-label={k("filtersLabel")} className="space-y-1.5" data-testid="corpus-filters">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] uppercase tracking-wider text-muted">{k("filterAbstract")}</span>
          <Chip label={label("filterWithAbstract", facets?.abstract.yes)} pressed={value.abstract === true}
            onClick={() => toggle("abstract", true)} />
          <Chip label={label("filterWithoutAbstract", facets?.abstract.no)} pressed={value.abstract === false}
            onClick={() => toggle("abstract", false)} />
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] uppercase tracking-wider text-muted">{k("filterLanguage")}</span>
          {lang("en", "filterEnglish", facets?.language.en)}
          {lang("other", "filterNotEnglish", facets?.language.other)}
          {lang("unknown", "filterLanguageUnknown", facets?.language.unknown)}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[10px] uppercase tracking-wider text-muted">{k("filterFulltext")}</span>
          <Chip label={label("filterWithFulltext", facets?.fulltext.yes)} pressed={value.fulltext === true}
            onClick={() => toggle("fulltext", true)} />
          <Chip label={label("filterWithoutFulltext", facets?.fulltext.no)} pressed={value.fulltext === false}
            onClick={() => toggle("fulltext", false)} />
        </div>
      </div>
      {facets && (
        <p className="text-[10px] text-muted leading-relaxed">
          {fill(k("filterLanguageNote"), { detected: facets.language.detected })}
          {facets.language.classifying && facets.language.unclassified > 0 && (
            <span className="ml-1 inline-flex items-center gap-1 text-gold-300">
              <Loader2 size={9} className="animate-spin" />
              {fill(k("filterLanguageClassifying"), { n: facets.language.unclassified })}
            </span>
          )}
        </p>
      )}
    </div>
  );
}

/** One line under the relevance counts: what "relevant" holds, and how much of it is read
 *  from a full text. The ISS team believed only full texts counted. */
export function RelevanceExplanation({ facets }: { facets: CorpusFacets | null }) {
  const { t } = useI18n();
  if (!facets) return null;
  const r = facets.relevant;
  return (
    <p className="text-[11px] text-white/60 leading-relaxed" data-testid="relevance-explained">
      {fill(t("scenarioDetail.corpus.relevantExplained"), {
        total: r.total, threshold: r.by_threshold, hand: r.by_hand,
        fulltext: r.fulltext, abstract: r.abstract_only,
      })}
      {r.title_only > 0 && fill(t("scenarioDetail.corpus.relevantExplainedTitleOnly"), { title: r.title_only })}
    </p>
  );
}

/** The confirmation of a bulk exclusion: the exact number it writes, read from the server,
 *  what it leaves alone and why, and the reason PRISMA records. The count confirmed is sent
 *  with the exclusion: if the corpus moved meanwhile, nothing is written and the dialog
 *  shows the new count. */
export function BulkExcludeDialog({ scenarioId, filters, concepts, onClose, onDone }: {
  scenarioId: string;
  filters: CorpusFilterState;
  /** The concept filter of the list: only the papers carrying those concepts. */
  concepts?: CorpusConceptFilter | null;
  onClose: () => void;
  onDone: (result: BulkExclusionResult) => void;
}) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.corpus.${key}`);
  const criteriaText = useCriteriaText();
  const scoped = (concepts?.concepts.length ?? 0) > 0;
  const conceptNames = (concepts?.concepts ?? []).map(c => conceptDisplayLabel(c, lang))
    .join(t(`scenarioDetail.corpus.conceptFilter.${concepts?.mode === "all" ? "joinAll" : "joinAny"}`));
  const [preview, setPreview] = useState<BulkExclusionPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  useEscape(!busy, onClose);
  useEffect(() => {
    let alive = true;
    previewBulkExclusion(scenarioId, filters, concepts)
      .then((p) => { if (alive) setPreview(p); })
      .catch((e) => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId, filters, concepts, reload]);

  const n = preview?.excludable ?? 0;
  const confirm = () => {
    if (!preview) return;
    setBusy(true);
    setError(null);
    applyBulkExclusion(scenarioId, filters, n, concepts)
      .then(onDone)
      .catch((e) => {
        // The count confirmed is no longer the corpus's: read it again, say why.
        setError(errorText(e));
        setPreview(null);
        setReload((x) => x + 1);
      })
      .finally(() => setBusy(false));
  };
  const kept = preview ? preview.kept_included + preview.already_excluded + preview.kept_votes : 0;
  return (
    <Backdrop onClose={() => { if (!busy) onClose(); }}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm p-4">
      <div role="dialog" aria-modal="true" aria-labelledby="bulk-exclude-title"
        className="w-full max-w-lg rounded-3xl border border-rose-500/30 bg-[rgb(var(--surface))] p-6 shadow-2xl space-y-3">
        <h3 id="bulk-exclude-title" className="text-base font-bold text-white">
          {!preview ? k("bulkDialogLoading")
            : n > 0 && preview.ready ? fill(k("bulkDialogTitle"), { n })
            : preview.blocked ? k("bulkDialogTitle").replace("{n}", "…")
            : k("bulkDialogTitleNone")}
        </h3>
        {!preview && !error && <Loader2 size={14} className="animate-spin text-brand-400" />}
        {preview && (
          <div className="space-y-2 text-xs text-white/70 leading-relaxed">
            {preview.criteria.length > 0 && (
              <p className="text-white/85">
                {fill(k("bulkDialogReason"), {
                  reason: criteriaText(preview.criteria, preview.concept_labels, concepts?.mode),
                })}
              </p>
            )}
            {scoped && !preview.criteria.includes("concept") && (
              <p>{fill(k("bulkDialogConcepts"), { concepts: conceptNames })}</p>
            )}
            <p>{fill(k("bulkDialogMatching"), { n: preview.matching })}</p>
            {kept > 0 && (
              <p>{fill(k("bulkDialogKept"), { n: kept, included: preview.kept_included,
                                              excluded: preview.already_excluded, votes: preview.kept_votes })}</p>
            )}
            {preview.relevant_now > 0 && <p className="text-gold-300">{fill(k("bulkDialogRelevant"), { n: preview.relevant_now })}</p>}
            {preview.criteria.includes("no_abstract") && <p>{k("bulkDialogNoAbstractNote")}</p>}
            {filters.language != null && <p>{fill(k("bulkDialogLanguageNote"), { n: preview.language_detected })}</p>}
            {filters.eligibility && <p>{k("bulkDialogEligibilityNote")}</p>}
            {preview.double_blind && <p className="text-violet-300">{k("bulkDialogDoubleBlind")}</p>}
            {preview.blocked === "languages_pending" && (
              <p className="text-gold-300">{fill(k("bulkDialogLanguagesPending"), { n: preview.languages_pending })}</p>
            )}
            {preview.blocked === "no_criterion" && <p className="text-gold-300">{k("bulkDialogNoCriterion")}</p>}
            {n > 0 && preview.ready && <p className="text-muted">{k("bulkDialogUndo")}</p>}
          </div>
        )}
        {error && <p role="alert" className="text-xs text-rose-300">{error}</p>}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" onClick={onClose} disabled={busy}
            className="rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/70 hover:bg-white/10 disabled:opacity-50">
            {k("bulkDialogCancel")}
          </button>
          <button type="button" onClick={confirm} disabled={busy || !preview || !preview.ready || n === 0}
            className="flex items-center gap-1.5 rounded-xl bg-rose-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:bg-rose-500/90 disabled:opacity-40">
            {busy ? <Loader2 size={11} className="animate-spin" /> : <Ban size={11} />}
            {busy ? k("bulkDialogApplying") : fill(k("bulkDialogConfirm"), { n })}
          </button>
        </div>
      </div>
    </Backdrop>
  );
}

/** The bulk exclusions offered for the corpus: no abstract, not English, and whatever the
 *  filters on screen make a rule of; then the last exclusion still in force, with its undo.
 *  With a concept filter on, only the exclusion of the records the list shows is offered:
 *  "all without an abstract" would reach beyond the papers the reviewer is looking at. */
export function BulkExclusionBar({ scenarioId, facets, filters, concepts, last, onChanged }: {
  scenarioId: string;
  facets: CorpusFacets | null;
  filters: CorpusFilterState;
  /** The concept filter of the list: the exclusion acts on the papers carrying them. */
  concepts?: CorpusConceptFilter | null;
  /** The latest bulk exclusion not undone, if any. */
  last: BulkExclusionAction | null;
  /** A bulk exclusion was applied or undone: the list, the counts and the history are read again. */
  onChanged: () => void;
}) {
  const { t, lang } = useI18n();
  const k = (key: string) => t(`scenarioDetail.corpus.${key}`);
  const [asking, setAsking] = useState<CorpusFilterState | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [undoing, setUndoing] = useState(false);
  const criteriaText = useCriteriaText();
  const scoped = (concepts?.concepts.length ?? 0) > 0;
  // The concepts alone are a rule (the server's `bulk_criteria`); beside one, they narrow it.
  const offerMatching = scoped || (makesExclusionRule(filters)
    && !sameFilters(filters, RULE_NO_ABSTRACT) && !sameFilters(filters, RULE_NOT_ENGLISH));
  const button = (rule: CorpusFilterState, key: string, disabled = false) => (
    <button type="button" onClick={() => { setMessage(null); setAsking(rule); }} disabled={disabled}
      className="flex items-center gap-1 rounded-full border border-rose-500/30 bg-rose-500/10 px-3 py-1 text-[10px] font-semibold text-rose-300 hover:bg-rose-500/20 disabled:opacity-40">
      <Ban size={10} />{k(key)}
    </button>
  );
  const undo = () => {
    if (!last) return;
    setUndoing(true);
    undoBulkExclusion(scenarioId, last.id)
      .then((r) => { setMessage(fill(k("bulkUndone"), { restored: r.restored, kept: r.kept })); onChanged(); })
      .catch((e) => setMessage(fill(k("bulkFailed"), { error: errorText(e) })))
      .finally(() => setUndoing(false));
  };
  const who = last ? actorLabel(t, last.created_by_name ?? last.created_by) : null;
  return (
    <div className="space-y-1.5" data-testid="bulk-exclusion">
      <div className="flex flex-wrap items-center gap-2">
        {!scoped && button(RULE_NO_ABSTRACT, "bulkExcludeNoAbstract", (facets?.abstract.no ?? 1) === 0)}
        {!scoped && button(RULE_NOT_ENGLISH, "bulkExcludeNotEnglish", (facets?.language.other ?? 1) === 0)}
        {offerMatching && button(filters, scoped ? "bulkExcludeListed" : "bulkExcludeMatching")}
      </div>
      {last && (
        <p className="flex flex-wrap items-center gap-2 text-[11px] text-white/60">
          <span>
            {fill(k("bulkLast"), {
              n: last.still_excluded, reason: criteriaText(last.criteria, last.concept_labels),
              date: formatDate(last.created_at, lang), who: who ? ` ${who}` : "",
            })}
          </span>
          <button type="button" onClick={undo} disabled={undoing}
            className="flex items-center gap-1 rounded-full border border-white/15 bg-white/5 px-2.5 py-0.5 text-[10px] text-white/70 hover:bg-white/10 disabled:opacity-50">
            {undoing ? <Loader2 size={9} className="animate-spin" /> : <RotateCcw size={9} />}
            {undoing ? k("bulkUndoing") : k("bulkUndo")}
          </button>
        </p>
      )}
      {message && <p role="status" className="text-[11px] text-brand-300">{message}</p>}
      {asking && (
        <BulkExcludeDialog
          scenarioId={scenarioId}
          filters={asking}
          concepts={scoped ? concepts : null}
          onClose={() => setAsking(null)}
          onDone={(r) => {
            setAsking(null);
            setMessage(fill(k("bulkDone"), { n: r.excluded, reason: criteriaText(r.criteria, concepts?.concepts.map(c => c.label.en), concepts?.mode) }));
            onChanged();
          }}
        />
      )}
    </div>
  );
}
