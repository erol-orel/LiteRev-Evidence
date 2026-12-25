// The groups every tab of the scenario page draws with: section headers, the loading and
// error states, the folded lists, the sub-tab bar, the export and narrowing panels.
import React, { useState } from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import { moveFocusAmongTabs } from "../../lib/a11y";
import { FileText, RotateCcw, AlertTriangle, Loader2, Download, Sliders } from "lucide-react";
import {
  errorText, previewScenarioSubset, applyScenarioSubset, fetchScenarioSubsetState,
  undoScenarioSubset, type SubsetSelection, type SubsetPlan, type SubsetState, downloadBlob,
  downloadUrl, RELEVANT_EXPORT_FORMATS, type RelevantExportFormat, type ProvArticle,
} from "../../lib/api";
import { ArticleIdChip } from "../ArticleIdChip";

export function SectionHeader({ icon, title, subtitle }: { icon: React.ReactNode; title: string; subtitle?: string }) {
  return (
    <div className="flex items-center gap-3 mb-4">
      <div className="rounded-xl border border-white/10 bg-white/5 p-2 shrink-0">{icon}</div>
      <div>
        <h3 className="text-sm font-semibold text-white uppercase tracking-wider">{title}</h3>
        {subtitle && <p className="text-xs text-white/50 mt-0.5">{subtitle}</p>}
      </div>
    </div>
  );
}

export function LoadingSpinner({ text }: { text?: string }) {
  const { t } = useI18n();
  return (
    <div className="flex items-center justify-center py-8 text-white/50 gap-2">
      <RotateCcw size={16} className="animate-spin" />
      <span className="text-sm">{text ?? t("scenarioDetail.common.loading")}</span>
    </div>
  );
}

export function ErrorBox({ message }: { message: string }) {
  return (
    <div className="rounded-2xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-sm text-rose-300">
      <AlertTriangle size={14} className="inline mr-2" />
      {message}
    </div>
  );
}

/** Une liste coupée pour la place dit ce qu'elle coupe (« +N ») et se déplie. `items` est
 *  la liste ENTIÈRE, `initial` ce qu'on en montre replié. */
export function MoreList<T>({ items, initial, render, buttonClassName }: {
  items: T[]; initial: number; render: (item: T, i: number) => React.ReactNode; buttonClassName?: string;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const rest = items.length - initial;
  return (
    <>
      {(open ? items : items.slice(0, initial)).map(render)}
      {rest > 0 && (
        <button type="button" onClick={() => setOpen(o => !o)}
          className={buttonClassName ?? "text-[10px] text-brand-300/80 hover:text-brand-300 underline underline-offset-2"}>
          {open ? t("lists.showLess") : t("lists.more").replace("{n}", String(rest))}
        </button>
      )}
    </>
  );
}

// ─── Section: Variables & Databases (NOUVEAU) ──────────────────────────────────

// Lien vers l'article source (le plus récent / le plus cité) d'un élément du spec.
export function ArticleSourceLink({ a, label }: { a?: ProvArticle | null; label?: string }) {
  const { t } = useI18n();
  if (!a) return null;
  const resolvedLabel = label ?? t("scenarioDetail.common.source");
  const text = `${(a.title ?? 'article').slice(0, 70)}${a.year ? ` (${a.year})` : ''}`;
  const inner = (
    <span className="inline-flex items-center gap-1 text-[10px] text-brand-300/80 hover:text-brand-300">
      <FileText size={9} /> {resolvedLabel} : {text}
      {typeof a.citation_count === 'number' && a.citation_count > 0 && (
        <span className="text-faint">· {a.citation_count} {t("scenarioDetail.articleSourceLink.citations")}</span>
      )}
    </span>
  );
  // The ID beside the link, not in it: a button cannot sit inside a link.
  return (
    <span className="mt-0.5 flex items-center gap-1">
      <ArticleIdChip id={a.id} />
      {a.url
        ? <a href={a.url} target="_blank" rel="noreferrer" title={a.title} className="min-w-0">{inner}</a>
        : <span title={a.title} className="min-w-0">{inner}</span>}
    </span>
  );
}

/** A file of its own in an export menu, beside the six formats of the subset: its address
 *  (downloaded with the access key, under the name the server gives) and its label. */
export interface ExtraExport { key: string; label: string; href: string }
/** A group of such files under the label that says what they are. */
export interface ExtraGroup { label: string; items: ExtraExport[] }

/** Le MÊME sélecteur de format partout où l'on peut sortir une liste d'articles :
 *  corpus pertinent, cluster, concept, réponse du RAG. Seul `run` change, parce que
 *  seule la SÉLECTION des lignes change : le serveur rend les six mêmes formats avec
 *  les mêmes colonnes. `title` et `disabled` adaptent l'intitulé au sous-ensemble.
 *  `extras` adds files of another kind in a group of their own, whose label says what
 *  they are (the corpus menu: each reviewer's decisions). */
export function SubsetExportMenu({
  run, title, disabled = false, compact = false, extras, formatsLabel,
}: {
  run: (format: RelevantExportFormat) => Promise<{ blob: Blob; filename: string }>;
  title: string;
  disabled?: boolean;
  compact?: boolean;
  /** One group of other files, or several, each under its own label. */
  extras?: ExtraGroup | ExtraGroup[];
  /** The label of a group around the six formats of `run`, when the menu holds other groups
   *  of articles (the corpus menu: the evidence set beside the included studies). */
  formatsLabel?: string;
}) {
  const groups = extras ? (Array.isArray(extras) ? extras : [extras]) : [];
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const go = async (choice: string) => {
    setBusy(true); setFailed(false);
    try {
      const extra = groups.flatMap(g => g.items).find(x => `extra:${x.key}` === choice);
      if (extra) {
        await downloadUrl(extra.href, extra.key);
      } else {
        const { blob, filename } = await run(choice as RelevantExportFormat);
        downloadBlob(blob, filename);
      }
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="flex items-center gap-1.5" title={title}>
      {busy ? <Loader2 size={11} className="animate-spin text-brand-300" /> : <Download size={11} className="text-brand-300" />}
      <select value="" disabled={busy || disabled} aria-label={title}
        onChange={e => { if (e.target.value) void go(e.target.value); }}
        className={`rounded-lg border border-brand-500/30 bg-brand-500/10 px-2 text-brand-300 focus:outline-none disabled:opacity-40 ${
          compact ? "py-0.5 text-[9px]" : "py-1 text-[10px]"}`}>
        <option value="">{busy ? t("scenarioDetail.corpus.exporting") : t("scenarioDetail.corpus.exportPlaceholder")}</option>
        {formatsLabel ? (
          <optgroup label={formatsLabel}>
            {RELEVANT_EXPORT_FORMATS.map(f => (
              <option key={f} value={f}>{t(`scenarioDetail.corpus.exportFormats.${f}`)}</option>
            ))}
          </optgroup>
        ) : RELEVANT_EXPORT_FORMATS.map(f => (
          <option key={f} value={f}>{t(`scenarioDetail.corpus.exportFormats.${f}`)}</option>
        ))}
        {groups.filter(g => g.items.length > 0).map(g => (
          <optgroup key={g.label} label={g.label}>
            {g.items.map(x => <option key={x.key} value={`extra:${x.key}`}>{x.label}</option>)}
          </optgroup>
        ))}
      </select>
      {failed && <span className="text-[10px] text-rose-300">{t("scenarioDetail.corpus.exportFailed")}</span>}
    </span>
  );
}
/** Restreindre le corpus à une sélection de groupes ou de concepts.
 *
 * Trois choses doivent être dites avant qu'on clique, et aucune n'est cosmétique :
 * combien d'articles restent, combien sortent, et combien la sélection ne sait PAS juger.
 * Ce dernier nombre est celui qui trompe : le clustering est plafonné et la carte des
 * concepts ne couvre que les articles dont les concepts ont été extraits, donc sur un gros
 * corpus une sélection « garder ces deux groupes » ne dit rien de milliers d'articles. Ils
 * sont gardés par défaut ; les exclure est une case à cocher, jamais un effet de bord. */
export function SubsetNarrowPanel({ scenarioId, selection, enabled, onApplied }: {
  scenarioId: string;
  selection: SubsetSelection;
  enabled: boolean;
  onApplied: () => void;
}) {
  const { t } = useI18n();
  const [plan, setPlan] = React.useState<SubsetPlan | null>(null);
  const [state, setState] = React.useState<SubsetState | null>(null);
  const [dropUnjudged, setDropUnjudged] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const key = JSON.stringify(selection);

  const refreshState = React.useCallback(() => {
    fetchScenarioSubsetState(scenarioId).then(setState).catch(() => {});
  }, [scenarioId]);
  React.useEffect(() => { refreshState(); }, [refreshState]);

  React.useEffect(() => {
    if (!enabled) { setPlan(null); setError(null); return; }
    let live = true;
    setError(null);
    previewScenarioSubset(scenarioId, { ...selection, unassigned: dropUnjudged ? "exclude" : "keep" })
      .then(p => { if (live) setPlan(p); })
      .catch(e => { if (live) { setPlan(null); setError(errorText(e, t("scenarioDetail.subset.error"))); } });
    return () => { live = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId, key, dropUnjudged, enabled, t]);

  const apply = async () => {
    if (!plan || plan.exclude === 0) return;
    setBusy(true);
    setError(null);
    try {
      await applyScenarioSubset(scenarioId, { ...selection, unassigned: dropUnjudged ? "exclude" : "keep" });
      setPlan(null);
      refreshState();
      onApplied();
    } catch (e) {
      setError(errorText(e, t("scenarioDetail.subset.error")));
    }
    setBusy(false);
  };

  const undo = async () => {
    setBusy(true);
    setError(null);
    try {
      await undoScenarioSubset(scenarioId);
      refreshState();
      onApplied();
    } catch (e) {
      setError(errorText(e, t("scenarioDetail.subset.error")));
    }
    setBusy(false);
  };

  return (
    <div className="rounded-xl border border-white/8 bg-white/5 px-3 py-2.5 space-y-2 text-[11px]">
      <div className="flex items-center gap-1.5 font-medium text-white/70">
        <Sliders size={11} className="text-brand-400" />
        {t("scenarioDetail.subset.title")}
      </div>

      {state?.narrowed && (
        <div className="rounded-lg border border-gold-400/20 bg-gold-400/5 px-2 py-1.5 space-y-1">
          <p className="text-gold-300/90">
            {t("scenarioDetail.subset.inForce").replace("{n}", state.excluded_by_scope.toLocaleString())}
          </p>
          {state.steps.map(s => (
            <p key={s.reason} className="text-[10px] text-muted truncate" title={s.reason}>
              {s.articles.toLocaleString()} · {s.reason}
            </p>
          ))}
          <button onClick={undo} disabled={busy}
            className="rounded-md border border-white/10 bg-white/5 hover:bg-white/10 px-2 py-0.5 text-white/60 hover:text-white/90 transition disabled:opacity-50">
            {t("scenarioDetail.subset.undo")}
          </button>
        </div>
      )}

      {!enabled && <p className="text-faint">{t("scenarioDetail.subset.pickSome")}</p>}
      {error && <p className="text-red-300">{error}</p>}

      {enabled && plan && !error && (
        <>
          <p className="text-white/60">
            {t("scenarioDetail.subset.summary")
              .replace("{keep}", plan.keep.toLocaleString())
              .replace("{relevant}", plan.relevant.toLocaleString())
              .replace("{exclude}", plan.exclude.toLocaleString())}
          </p>
          {plan.undecided > 0 && (
            <label className="flex items-start gap-1.5 text-gold-400/80 cursor-pointer">
              <input type="checkbox" checked={dropUnjudged}
                onChange={e => setDropUnjudged(e.target.checked)}
                className="accent-gold-400 mt-0.5 shrink-0" />
              <span>{t("scenarioDetail.subset.unjudged").replace("{n}", plan.undecided.toLocaleString())}</span>
            </label>
          )}
          <p className="text-[10px] text-faint">{t("scenarioDetail.subset.caveat")}</p>
          <button onClick={apply} disabled={busy || plan.exclude === 0}
            className="flex items-center gap-1 rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/20 text-brand-300 px-2.5 py-1 font-medium transition disabled:opacity-40">
            {busy ? <Loader2 size={10} className="animate-spin" /> : <Sliders size={10} />}
            {plan.exclude === 0
              ? t("scenarioDetail.subset.nothingToDo")
              : t("scenarioDetail.subset.apply").replace("{n}", plan.exclude.toLocaleString())}
          </button>
        </>
      )}
    </div>
  );
}

/** The bar of sub-tabs of a section: a tab list named after the section, the open tab
 *  marked for a screen reader (it was said by colour only), the arrow keys moving along it,
 *  and wrapping at phone width instead of running off the screen. */
export function SubTabs<K extends string>({ items, current, onSelect, label }: {
  items: { key: K; label: string; icon: React.ReactNode }[];
  current: K; onSelect: (key: K) => void; label: string;
}) {
  return (
    <div role="tablist" aria-label={label} className="flex flex-wrap gap-1.5 border-b border-white/5 pb-3">
      {items.map(s => (
        <button key={s.key} type="button" role="tab" aria-selected={current === s.key}
          tabIndex={current === s.key ? 0 : -1} onKeyDown={moveFocusAmongTabs}
          onClick={() => onSelect(s.key)}
          className={`flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition ${
            current === s.key ? "bg-pill text-onpill font-semibold" : "text-white/60 hover:text-white hover:bg-white/8"
          }`}>
          {s.icon}{s.label}
        </button>
      ))}
    </div>
  );
}
