/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The PICO table of a scenario, read over its relevant subset.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { Table2 } from "lucide-react";
import {
  errorText, fetchAllScenarioPico, exportArticleIds, type RelevantExportFormat,
  type PicoBulkResponse, type PicoScope,
} from "../../../lib/api";
import { picoRows, type PicoFilter, type PicoSort } from "../../../lib/picoRows";
import { ErrorBox, LoadingSpinner, SectionHeader, SubsetExportMenu } from "../shared";
import { ArticleIdChip } from "../../ArticleIdChip";

// ─── Section: PICO Tableau Comparatif ─────────────────────────────────────────
const PICO_PAGE = 100;

export function PicoSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [data, setData] = React.useState<PicoBulkResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [filter, setFilter] = React.useState<PicoFilter>('all');
  const [search, setSearch] = React.useState('');
  const [sortBy, setSortBy] = React.useState<PicoSort>('year');
  // Ce que la table couvre : le sous-ensemble pertinent, ou tout le corpus. Le second
  // est un choix explicite, parce qu'il coûte des dizaines de mégaoctets.
  const [picoScope, setPicoScope] = React.useState<PicoScope>('relevant');
  // Les lignes montrées, par tranches de 100, remises à 100 quand la vue change (même
  // mécanique que la table d'extraction). La table s'arrêtait aux cent premières sans
  // autre recours que le CSV.
  const viewKey = `${filter}|${search}|${sortBy}`;
  const [shownRows, setShownRows] = React.useState({ key: viewKey, n: PICO_PAGE });
  const visible = shownRows.key === viewKey ? shownRows.n : PICO_PAGE;
  // Les lignes dépliées : P, I, C et O étaient coupés à trois lignes, sans recours.
  const [openRows, setOpenRows] = React.useState<Set<number>>(new Set());
  const toggleRow = (id: number) => setOpenRows(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  React.useEffect(() => {
    // The answer for the scope asked last (switching scope twice let the first answer land
    // last), and a fresh start: an error stayed over the next scope's answer.
    let alive = true;
    setLoading(true);
    setError(null);
    // Les articles PERTINENTS, page par page. Le corpus entier était le défaut, et sur
    // 52 765 articles cela faisait 66 Mo de JSON que le navigateur n'a jamais fini de
    // lire : l'onglet restait sur « Chargement des données PICO ». Le PICO ne s'extrait
    // que sur les pertinents, donc le reste ne portait qu'un `has_pico: false`.
    fetchAllScenarioPico(scenarioId, 40, picoScope)
      .then(d => { if (alive) setData(d); })
      .catch(e => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, picoScope]);

  // The PICO table leaves through the server's export (six formats, the PICO columns and
  // the study design included, formula-leading cells guarded): the CSV this page built
  // itself had no such guard (audit A8-34).
  const exportPico = (format: RelevantExportFormat) =>
    exportArticleIds(scenarioId, (data?.articles ?? []).filter(a => a.has_pico).map(a => a.id), format, { label: "pico" });

  // Filtered and sorted once per change of the rows or of the view (lib/picoRows.ts).
  const filtered = React.useMemo(
    () => (data ? picoRows(data.articles, filter, search, sortBy) : []),
    [data, filter, search, sortBy]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.pico.loadingData")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorPico")} />;

  const coverage = data.total > 0 ? Math.round(data.with_pico/data.total*100) : 0;

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Table2 size={14} className="text-brand-400" />}
        title={t("scenarioDetail.pico.title")}
        subtitle={t("scenarioDetail.pico.subtitle")}
      />
      {/* Stats bar */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
        {[
          {label:t("scenarioDetail.pico.statTotalArticles"),value:data.total,color:'text-white'},
          {label:t("scenarioDetail.pico.statWithPico"),value:data.with_pico,color:'text-brand-300'},
          {label:t("scenarioDetail.pico.statCoverage"),value:coverage+'%',color:coverage>70?'text-brand-300':coverage>40?'text-gold-400':'text-rose-300'},
          {label:t("scenarioDetail.pico.statWithoutPico"),value:data.total-data.with_pico,color:'text-white/50'},
        ].map(s=>(
          <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
            <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
            <div className="text-[10px] text-muted mt-0.5">{s.label}</div>
          </div>
        ))}
      </div>
      {/* Ce que la table couvre, et comment en changer. Sans cette ligne, « 1 011
          articles » se lisait comme la taille du corpus. */}
      <p className="text-[11px] text-white/50">
        {(data.scope === "all"
          ? t("scenarioDetail.pico.scopeAll")
          : t("scenarioDetail.pico.scopeRelevant"))
          .replace("{n}", data.total.toLocaleString())
          .replace("{corpus}", (data.corpus_total ?? data.total).toLocaleString())}
        {" "}
        <button onClick={() => setPicoScope(data.scope === "all" ? "relevant" : "all")}
          className="underline underline-offset-2 text-brand-300/90 hover:text-brand-300">
          {data.scope === "all"
            ? t("scenarioDetail.pico.scopeToRelevant")
            : t("scenarioDetail.pico.scopeToAll")
                .replace("{corpus}", (data.corpus_total ?? data.total).toLocaleString())}
        </button>
      </p>
      {/* Coverage bar */}
      <div className="rounded-xl border border-white/5 bg-white/2 p-3">
        <div className="flex justify-between text-[10px] text-muted mb-1.5">
          <span>{t("scenarioDetail.pico.coverageLabel")}</span><span>{data.with_pico}/{data.total}</span>
        </div>
        <div className="h-2 bg-white/5 rounded-full overflow-hidden">
          <div className="h-full bg-brand-500 rounded-full transition-all" style={{width:`${coverage}%`}}/>
        </div>
      </div>
      {/* Le chargement suit les pages jusqu'à une limite : au-delà, le tableau, son tri
          et son CSV ne portent que ce qui a été chargé, et le disent. */}
      {data.truncated && (
        <p className="rounded-xl border border-gold-500/20 bg-gold-500/5 px-3 py-2 text-[10px] text-gold-300">
          {t("scenarioDetail.pico.truncated")
            .replace("{n}", data.articles.length.toLocaleString())
            .replace("{total}", data.total.toLocaleString())}
        </p>
      )}
      {/* Controls */}
      <div className="flex flex-wrap gap-2 items-center">
        <input
          type="text" placeholder={t("scenarioDetail.pico.searchArticlePlaceholder")} value={search}
          aria-label={t("scenarioDetail.pico.searchArticlePlaceholder")}
          onChange={e=>setSearch(e.target.value)}
          className="flex-1 min-w-[200px] rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-brand-500/50"
        />
        <div className="flex gap-1">
          {(['all','with_pico','without_pico'] as const).map(f=>(
            <button key={f} onClick={()=>setFilter(f)} aria-pressed={filter===f}
              className={`px-2.5 py-1.5 rounded-lg text-[10px] font-medium transition ${
                filter===f?'bg-pill text-onpill font-semibold':'text-white/60 hover:text-white hover:bg-white/8'
              }`}
            >
              {f==='all'?t("scenarioDetail.pico.filterAll"):f==='with_pico'?t("scenarioDetail.pico.filterWithPico"):t("scenarioDetail.pico.filterWithoutPico")}
            </button>
          ))}
        </div>
        <select value={sortBy} onChange={e=>setSortBy(e.target.value as PicoSort)} aria-label={t("a11y.sortOrder")}
          className="rounded-lg border border-white/10 bg-white/5 px-2 py-1.5 text-[10px] text-white/70 focus:outline-none"
        >
          <option value="year">{t("scenarioDetail.pico.sortByYear")}</option>
          <option value="confidence">{t("scenarioDetail.pico.sortByConfidence")}</option>
          <option value="design">{t("scenarioDetail.pico.sortByDesign")}</option>
        </select>
        {data.with_pico > 0 && (
          <SubsetExportMenu title={t("scenarioDetail.pico.exportCsv")} run={exportPico} />
        )}
      </div>
      {/* Table */}
      <div className="overflow-x-auto rounded-2xl border border-white/5">
        <table className="w-full text-[10px] border-collapse">
          <thead>
            <tr className="border-b border-white/5 bg-white/3">
              {[t("articleId.column"),t("scenarioDetail.pico.colTitle"),t("scenarioDetail.pico.colYear"),t("scenarioDetail.pico.colStudyType"),t("scenarioDetail.pico.colConfidence"),t("scenarioDetail.pico.colPopulation"),t("scenarioDetail.pico.colIntervention"),t("scenarioDetail.pico.colComparator"),t("scenarioDetail.pico.colOutcome")].map(h=>(
                <th key={h} className="text-left px-3 py-2 text-muted font-semibold uppercase tracking-wider whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {/* Trié sur TOUTES les lignes filtrées, puis montré par tranches : la
                tranche affichée est le début de l'ordre choisi, jamais un tri des seules
                lignes déjà à l'écran. Un clic sur une ligne la déplie. */}
            {filtered.slice(0, visible).map((a,i)=>{
              const open = openRows.has(a.id);
              return (
              <tr key={a.id} onClick={() => toggleRow(a.id)}
                title={open ? t("scenarioDetail.pico.collapseRow") : t("scenarioDetail.pico.expandRow")}
                className={`border-b border-white/3 transition cursor-pointer ${i%2===0?'bg-white/1':'bg-transparent'} hover:bg-white/4`}>
                <td className="px-3 py-2 align-top"><ArticleIdChip id={a.id} /></td>
                <td className="px-3 py-2 max-w-[200px]">
                  <div className="flex items-start gap-1.5">
                    {a.has_pico
                      ? <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-brand-400 shrink-0"/>
                      : <span className="mt-0.5 h-1.5 w-1.5 rounded-full bg-white/20 shrink-0"/>
                    }
                    {/* The row opens on a click anywhere; the title is the button a
                        keyboard and a screen reader use, and it says whether it is open. */}
                    <button type="button" aria-expanded={open}
                      onClick={(e) => { e.stopPropagation(); toggleRow(a.id); }}
                      className={`text-left text-white/70 leading-4 ${open ? "" : "line-clamp-2"}`}>{a.title}</button>
                  </div>
                </td>
                <td className="px-3 py-2 text-white/50 font-mono whitespace-nowrap">{a.year||'-'}</td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {a.study_design
                    ? <span className="rounded-md bg-brand-500/10 border border-brand-500/20 px-1.5 py-0.5 text-brand-300">{a.study_design}</span>
                    : <span className="text-faint"> - </span>
                  }
                </td>
                <td className="px-3 py-2 whitespace-nowrap">
                  {a.pico_confidence!=null
                    ? <span className={`font-mono font-semibold ${a.pico_confidence>0.7?'text-brand-300':a.pico_confidence>0.4?'text-gold-400':'text-rose-300'}`}>
                        {Math.round(a.pico_confidence*100)}%
                      </span>
                    : <span className="text-faint"> - </span>
                  }
                </td>
                {(['P','I','C','O'] as const).map(key=>(
                  <td key={key} className="px-3 py-2 max-w-[160px]">
                    <span className={`text-white/60 leading-4 ${open ? "whitespace-pre-line" : "line-clamp-3"}`}>{(a as any)[key]||<span className="text-faint"> - </span>}</span>
                  </td>
                ))}
              </tr>
              );
            })}
          </tbody>
        </table>
        {filtered.length > visible && (
          <div className="text-center py-3 text-[10px] text-muted">
            {t("scenarioDetail.pico.showingFirst")
              .replace("{n}", visible.toLocaleString())
              .replace("{total}", filtered.length.toLocaleString())}{" "}
            <button onClick={() => setShownRows({ key: viewKey, n: visible + PICO_PAGE })}
              className="text-brand-300 underline">
              {t("lists.loadMore").replace("{n}", String(Math.min(PICO_PAGE, filtered.length - visible)))}
            </button>
          </div>
        )}
        {filtered.length === 0 && (
          <div className="text-center py-8 text-xs text-faint">{t("scenarioDetail.pico.noArticleMatch")}</div>
        )}
      </div>
    </div>
  );
}
