// The knowledge graph of a scenario: the concept map, and the article similarity network as
// its second mode.
import React from "react";
import { StaleNote } from "../../StaleNote";
import { ConceptAnnotationStatus } from "../../ConceptAnnotationStatus";
import { useI18n } from "../../../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { ExternalLink, Filter, Loader2, Network } from "lucide-react";
import {
  errorText, fetchConceptGraph, exportConceptArticles, type ConceptGraphData, type ConceptNode,
  type ConceptType,
} from "../../../lib/api";
import { pollJob, type PollHandle } from "../../../lib/poll";
import {
  CONCEPTS_DRAWN_PER_TYPE, composeConceptMap, composedConceptCount, composedFilter, conceptKey,
} from "../../../lib/conceptMap";
import { CONCEPT_TYPE_COLORS, CONCEPT_TYPE_HUE, themedHue } from "../palettes";
import { ErrorBox, LoadingSpinner, SectionHeader, SubsetExportMenu, SubsetNarrowPanel } from "../shared";
import { ArticleSimilarityGraph } from "./ArticleSimilarityGraph";
import { ConceptBrowser } from "./ConceptBrowser";
import { ConceptGapMap } from "./ConceptGapMap";
import { NeighboursSection } from "./NeighboursSection";
import { ArticleIdChip } from "../../ArticleIdChip";
import { conceptDisplayLabel, useCorpusNav } from "../../../lib/corpusConcepts";

// ─── Section: Knowledge Graph (co-citations) ─────────────────────────────────

// ─── Knowledge graph: concept map (default), article similarity network, neighbours ────
//
// The concept map relates what the articles are ABOUT: typed concepts (pathogen, vector,
// host, population, exposure, intervention, outcome, method, place, design, setting,
// topic), one column per type, node size = number of articles citing the concept, link =
// cited by the same articles. Every node and link opens its articles. The similarity
// network (articles as nodes, cosine similarity as links) is kept as the second mode.

const CONCEPT_TYPE_ORDER: ConceptType[] = [
  "pathogen", "vector", "host", "population", "exposure", "intervention",
  "outcome", "method", "place", "setting", "design", "topic",
];

/** Label of a concept in the interface language; a place is an ISO2 code localised by the
 *  browser. The same reading as the Corpus tab's concept filter (lib/corpusConcepts.ts). */
function conceptLabel(n: ConceptNode, lang: string): string {
  return conceptDisplayLabel(n, lang);
}

/** The modes of the section: the evidence gap map (the default), the concept browser, the
 *  concept map in columns, the article similarity network, and the neighbours of each article
 *  (pairwise similarity read per article). The gap map, the browser and the neighbours read
 *  the `/user-scenarios` routes (api/concept_gaps.py, api/concept_table.py, api/neighbours.py),
 *  which every scenario has. */
type KnowledgeMode = "gaps" | "browser" | "concepts" | "articles" | "neighbours";
const MODES: KnowledgeMode[] = ["gaps", "browser", "concepts", "articles", "neighbours"];
const MODE_LABEL: Record<KnowledgeMode, string> = {
  gaps: "scenarioDetail.knowledgeGraph.modeGaps",
  browser: "scenarioDetail.knowledgeGraph.modeBrowser",
  concepts: "scenarioDetail.knowledgeGraph.modeConcepts",
  articles: "scenarioDetail.knowledgeGraph.modeArticles",
  neighbours: "scenarioDetail.knowledgeGraph.modeNeighbours",
};

export function KnowledgeGraphSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const modes = MODES;
  const [mode, setMode] = React.useState<KnowledgeMode>("gaps");
  const shown = modes.includes(mode) ? mode : modes[0];
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {modes.map(m => (
          <button key={m} type="button" onClick={() => setMode(m)} aria-pressed={shown === m}
            className={`rounded-lg border px-3 py-1.5 text-xs transition ${shown === m
              ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
              : "border-white/10 bg-white/3 text-white/50 hover:text-white/80"}`}>
            {t(MODE_LABEL[m])}
          </button>
        ))}
      </div>
      {shown === "gaps" && <ConceptGapMap scenarioId={scenarioId} />}
      {shown === "browser" && <ConceptBrowser scenarioId={scenarioId} />}
      {shown === "concepts" && <ConceptMapView scenarioId={scenarioId} />}
      {shown === "articles" && <ArticleSimilarityGraph scenarioId={scenarioId} />}
      {shown === "neighbours" && <NeighboursSection scenarioId={scenarioId} />}
    </div>
  );
}

function ConceptMapView({ scenarioId }: { scenarioId: string }) {
  const chart = chartColors(useResolvedTheme());
  const { t, lang } = useI18n();
  // The Corpus tab's concept filter, set from here (null outside a scenario page).
  const { filterCorpus } = useCorpusNav();
  const [data, setData] = React.useState<ConceptGraphData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [selected, setSelected] = React.useState<number | null>(null);
  // The link whose papers are listed: a link was a weight and nothing else, and clicking
  // it selected one of its two concepts (audit of 5 November 2026).
  const [openLink, setOpenLink] = React.useState<{ source: number; target: number } | null>(null);
  // The documented chain whose papers are listed (its index in `data.triples`): a chain was
  // plain text (same audit).
  const [openChain, setOpenChain] = React.useState<number | null>(null);
  const [hovered, setHovered] = React.useState<number | null>(null);
  const [latestOnly, setLatestOnly] = React.useState(false);
  const [showAll, setShowAll] = React.useState(false);
  // Choix de l'utilisateur sur CE qui entre dans le graphe : catégories masquées,
  // concepts retirés un par un, et nombre minimal d'articles derrière un concept.
  // Conservé par scénario (localStorage) : un graphe composé pour une présentation
  // survit au rechargement de la page.
  const filterKey = `literev-kg-filter-${scenarioId}`;
  const [hiddenTypes, setHiddenTypes] = React.useState<Set<ConceptType>>(new Set());
  // Par clé de concept (`conceptKey`), jamais par identifiant de noeud : l'identifiant n'est
  // qu'une position dans un calcul, et désignait un autre concept après un recalcul.
  const [hiddenConcepts, setHiddenConcepts] = React.useState<Set<string>>(new Set());
  const [minArticles, setMinArticles] = React.useState(1);
  const [filtersReady, setFiltersReady] = React.useState(false);
  // Restreindre le corpus invalide la carte en cache : elle décrivait le corpus d'avant.
  const [reloadKey, setReloadKey] = React.useState(0);
  // Le suivi de l'annotation a perdu le contact : le serveur continue sans doute.
  const [pollLost, setPollLost] = React.useState(false);
  // Le concept dont les voisins sont dépliés (tous, et non les huit premiers).
  const [neighboursOpenFor, setNeighboursOpenFor] = React.useState<number | null>(null);

  React.useEffect(() => {
    setFiltersReady(false);
    try {
      const raw = localStorage.getItem(filterKey);
      const saved = raw ? JSON.parse(raw) : null;
      setHiddenTypes(new Set<ConceptType>(saved?.hiddenTypes ?? []));
      // `hiddenNodes` (des positions) d'avant le 6 novembre 2026 n'est pas relu : ses
      // numéros désignent d'autres concepts depuis le dernier recalcul.
      setHiddenConcepts(new Set<string>((saved?.hiddenConcepts ?? []).filter((k: unknown) => typeof k === "string")));
      setMinArticles(Number(saved?.minArticles) > 0 ? Number(saved.minArticles) : 1);
    } catch {
      setHiddenTypes(new Set()); setHiddenConcepts(new Set()); setMinArticles(1);
    }
    setFiltersReady(true);
  }, [filterKey]);

  React.useEffect(() => {
    if (!filtersReady) return;                       // ne pas écraser avant d'avoir lu
    try {
      localStorage.setItem(filterKey, JSON.stringify({
        hiddenTypes: [...hiddenTypes], hiddenConcepts: [...hiddenConcepts], minArticles,
      }));
    } catch { /* navigation privée : le filtre reste simplement en mémoire */ }
  }, [filterKey, filtersReady, hiddenTypes, hiddenConcepts, minArticles]);

  const toggleType = (ty: ConceptType) => setHiddenTypes(prev => {
    const next = new Set(prev);
    if (next.has(ty)) next.delete(ty); else next.add(ty);
    return next;
  });
  const hideConcept = (n: ConceptNode) => setHiddenConcepts(prev => new Set(prev).add(conceptKey(n)));
  const resetFilters = () => { setHiddenTypes(new Set()); setHiddenConcepts(new Set()); setMinArticles(1); };

  React.useEffect(() => {
    let cancelled = false;
    let poll: PollHandle<ConceptGraphData> | null = null;
    setLoading(true); setError(null); setSelected(null); setShowAll(false); setPollLost(false);
    fetchConceptGraph(scenarioId)
      .then(d => {
        if (cancelled) return;
        setData(d);
        setLoading(false);
        // The API normalises the missing concepts in the background: re-read the map for
        // as long as it says so. It stopped after 40 reads (4 minutes) and the banner kept
        // promising a refresh that never came.
        if (!d.enriching) return;
        poll = pollJob({
          intervalMs: 6000, read: () => fetchConceptGraph(scenarioId),
          running: s => !!s.enriching, onStatus: s => { if (!cancelled) setData(s); },
        });
        poll.promise.then(out => { if (!cancelled && out.kind === "lost") setPollLost(true); });
      })
      .catch((e: Error) => { if (!cancelled) { setError(errorText(e)); setLoading(false); } });
    return () => { cancelled = true; poll?.cancel(); };
  }, [scenarioId, reloadKey]);

  if (loading && !data) return <LoadingSpinner text={t("scenarioDetail.knowledgeGraph.calculating")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorKnowledgeGraph")} />;
  if (!data.nodes.length) {
    return (
      <div className="space-y-2 p-4 text-xs text-muted">
        <p>{t("scenarioDetail.knowledgeGraph.noConcepts")}</p>
        {data.enriching && <p className="flex items-center gap-2 text-brand-300"><Loader2 size={12} className="animate-spin" />{t("scenarioDetail.knowledgeGraph.enriching")}</p>}
        <ConceptAnnotationStatus scenarioId={scenarioId} data={data} onStarted={() => setReloadKey(k => k + 1)} />
      </div>
    );
  }

  // ── Layered layout: one column per type, nodes stacked by article count ─────
  // Le graphe ne montre que ce que l'utilisateur a retenu : catégories cochées,
  // concepts non retirés, au moins `minArticles` articles derrière chacun ; puis, faute
  // de place, quatorze concepts par colonne. Cette dernière coupe est l'affaire de
  // l'écran seul : l'export et la restriction envoient les FILTRES, que le serveur
  // applique à l'index complet des concepts (lib/conceptMap.ts).
  const presentTypes = CONCEPT_TYPE_ORDER.filter(ty => data.nodes.some(n => n.type === ty));
  const keep = (n: ConceptNode) => !hiddenConcepts.has(conceptKey(n)) && n.count >= minArticles;
  const countInType = (ty: ConceptType) => data.nodes.filter(n => n.type === ty && keep(n)).length;
  const mapFilters = { hiddenTypes, hiddenConcepts, minArticles };
  const composed = composeConceptMap(data, mapFilters, CONCEPT_TYPE_ORDER);
  const { types, byType, shown, filtersActive } = composed;
  const composedCount = composedConceptCount(data, mapFilters);
  const cutTypes = composed.perType.filter(p => p.total > p.shown);
  const maxCount = Math.max(1, ...data.nodes.map(n => n.count));
  const radius = (n: ConceptNode) => 4 + 12 * Math.sqrt(n.count / maxCount);
  const W = 980;
  const rows = Math.max(1, ...types.map(ty => (byType[ty] ?? []).length));
  const H = Math.max(420, 70 + rows * 30);
  const colW = W / Math.max(1, types.length);
  const pos: Record<number, { x: number; y: number }> = {};
  types.forEach((ty, ci) => {
    const list = byType[ty] ?? [];
    const x = colW * ci + colW / 2;
    const step = Math.min(30, (H - 70) / Math.max(1, list.length));
    const total = step * (list.length - 1);
    list.forEach((n, ri) => { pos[n.id] = { x, y: 40 + (H - 40) / 2 - total / 2 + ri * step }; });
  });
  const nodeById = new Map(data.nodes.map(n => [n.id, n]));
  const edges = data.edges.filter(e => shown.has(e.source) && shown.has(e.target));
  const maxW = Math.max(1, ...edges.map(e => e.weight));
  const focus = selected ?? hovered;
  const incident = (id: number) => focus !== null && edges.some(e =>
    (e.source === focus && e.target === id) || (e.target === focus && e.source === id));
  const dimmed = (id: number) => focus !== null && id !== focus && !incident(id);
  const label = (n: ConceptNode) => conceptLabel(n, lang);
  const typeName = (ty: string) => t(`scenarioDetail.knowledgeGraph.conceptTypes.${ty}`);
  const sel = selected !== null ? (nodeById.get(selected) ?? null) : null;
  const neighbours = sel
    ? edges.filter(e => e.source === sel.id || e.target === sel.id)
        .map(e => ({ n: nodeById.get(e.source === sel.id ? e.target : e.source), w: e.weight }))
        .filter((x): x is { n: ConceptNode; w: number } => !!x.n)
        .sort((a, b) => b.w - a.w)
    : [];
  const selArticles = sel
    ? sel.articles.map(id => ({ id, a: data.articles[String(id)] })).filter(x => x.a)
        .filter(x => !latestOnly || (data.latest_year !== null && x.a.y === data.latest_year))
    : [];
  const links = [...edges].sort((a, b) => b.weight - a.weight).slice(0, 10);
  // Le sous-titre compte ce qui est AFFICHÉ : annoncer le total du payload pendant
  // qu'une partie est masquée serait exactement le genre d'écart qu'on corrige ailleurs.
  const subtitle = t("scenarioDetail.knowledgeGraph.conceptSubtitle")
    .replace("{n}", String(shown.size)).replace("{e}", String(edges.length))
    .replace("{a}", String(data.n_articles))
    + (filtersActive ? ` · ${t("scenarioDetail.knowledgeGraph.filtered")
        .replace("{total}", String(data.nodes.length))}` : "");
  const nameOf = (id: number) => { const n = nodeById.get(id); return n ? label(n) : "?"; };
  // The papers behind a link or a chain, with their ID and a link to the DOI or PubMed.
  // A render helper, as `badge` below.
  const paperRows = (ids: number[]) => ids.map(id => ({ id, a: data.articles[String(id)] })).filter(x => x.a)
    .map(({ id, a }) => {
      const href = a.doi ? `https://doi.org/${a.doi}` : a.pmid ? `https://pubmed.ncbi.nlm.nih.gov/${a.pmid}/` : null;
      return (
        <div key={id} className="flex items-start gap-1.5 text-[10px]">
          <ArticleIdChip id={id} />
          <span className="font-mono text-faint shrink-0 w-8">{a.y ?? "-"}</span>
          <span className="text-white/65 leading-3 line-clamp-2 flex-1" title={a.t}>{a.t}</span>
          {href && <a href={href} target="_blank" rel="noreferrer" className="text-brand-300 shrink-0"
            aria-label={t("common.openArticleNewTab")} title={t("common.openArticleNewTab")}><ExternalLink size={10} /></a>}
        </div>
      );
    });
  const listedOf = (ids: number[]) => ids.filter(id => data.articles[String(id)]).length;
  // A render helper, not a component: one declared here would be a new type at every render.
  const badge = (ty: ConceptType) => (
    <span className="rounded px-1.5 py-0.5 text-[9px] font-semibold uppercase tracking-wider"
      style={{ background: themedHue(CONCEPT_TYPE_HUE[ty], 400, 0.13), color: themedHue(CONCEPT_TYPE_HUE[ty], 300) }}>
      {typeName(ty)}
    </span>
  );

  return (
    <div className="space-y-4">
      <SectionHeader icon={<Network size={14} className="text-brand-400" />}
        title={t("scenarioDetail.knowledgeGraph.conceptTitle")} subtitle={subtitle} />

      {/* The map is a free recount of the concepts stored on the papers: it is rebuilt
          when the corpus moves (`FREE_CACHE_RESET`), so this note shows only on a map
          cached before that rule. */}
      {data.stale && <StaleNote builtAt={data.built_at} movedAt={data.corpus_moved_at} />}
      {data.enriching && (
        <div className="flex items-center gap-2 rounded-xl border border-brand-500/20 bg-brand-500/5 px-3 py-2 text-xs text-brand-200">
          <Loader2 size={12} className="animate-spin shrink-0" />{t("scenarioDetail.knowledgeGraph.enriching")}
        </div>
      )}
      {!data.enriching && data.source === "structured" && (
        <div className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">
          {t("scenarioDetail.knowledgeGraph.structuredOnly")}
        </div>
      )}
      {/* L'annotation ne part plus à la lecture de la carte : ses comptes, et le bouton qui la lance. */}
      <ConceptAnnotationStatus scenarioId={scenarioId} data={data} onStarted={() => setReloadKey(k => k + 1)} />

      <div className="flex flex-wrap items-center gap-3">
        {data.latest_year !== null && (
          <button type="button" onClick={() => setLatestOnly(v => !v)} aria-pressed={latestOnly}
            className={`rounded-lg border px-2.5 py-1 text-[11px] transition ${latestOnly
              ? "border-amber-400/40 bg-amber-400/15 text-amber-200" : "border-white/10 bg-white/3 text-white/50 hover:text-white/80"}`}>
            {t("scenarioDetail.knowledgeGraph.highlightYear").replace("{year}", String(data.latest_year))}
          </button>
        )}
        {/* Catégories : cliquer en retire une du graphe, recliquer la remet. */}
        <div className="flex flex-wrap gap-2">
          {presentTypes.map(ty => {
            const off = hiddenTypes.has(ty);
            return (
              <button key={ty} type="button" onClick={() => toggleType(ty)} aria-pressed={!off}
                title={t(off ? "scenarioDetail.knowledgeGraph.includeType" : "scenarioDetail.knowledgeGraph.excludeType")
                  .replace("{type}", typeName(ty))}
                className={`flex items-center gap-1.5 rounded-lg border px-2 py-1 text-[10px] transition ${off
                  ? "border-white/5 bg-transparent text-faint line-through"
                  : "border-white/10 bg-white/5 text-white/70 hover:border-white/25"}`}>
                <span className="h-2 w-2 rounded-full shrink-0"
                  style={{ background: off ? "transparent" : CONCEPT_TYPE_COLORS[ty],
                           border: off ? `1px solid ${CONCEPT_TYPE_COLORS[ty]}66` : undefined }} />
                {typeName(ty)} <span className="font-mono text-faint">{countInType(ty)}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Seuil d'inclusion et remise à zéro de la composition. */}
      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2 text-[11px] text-white/50">
          <span>{t("scenarioDetail.knowledgeGraph.minArticles")}</span>
          <input type="range" min={1} max={Math.max(2, Math.min(20, maxCount))} step={1} value={minArticles}
            onChange={e => setMinArticles(parseInt(e.target.value, 10))}
            className="w-28 accent-brand-500" />
          <span className="font-mono text-brand-300">{minArticles}</span>
        </label>
        {hiddenConcepts.size > 0 && (
          <span className="text-[11px] text-muted">
            {t("scenarioDetail.knowledgeGraph.removedConcepts").replace("{n}", String(hiddenConcepts.size))}
          </span>
        )}
        {filtersActive && (
          <button type="button" onClick={resetFilters}
            className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white">
            {t("scenarioDetail.knowledgeGraph.resetFilters")}
          </button>
        )}
        {/* La liste des articles de la carte TELLE QU'ELLE EST COMPOSÉE : tous les
            concepts de l'index que les choix de l'utilisateur retiennent, et non les seuls
            concepts que l'écran a la place de dessiner. Une carte filtrée pour une
            question précise devient ainsi une bibliographie complète. */}
        <SubsetExportMenu
          disabled={composedCount === 0}
          title={t("scenarioDetail.knowledgeGraph.exportVisible")
            .replace("{n}", composedCount.toLocaleString())}
          run={format => exportConceptArticles(
            scenarioId, [], format, { composed: composedFilter(data, mapFilters) })}
        />
      </div>

      {/* Ce que l'écran ne dessine pas, dit : quatorze concepts par colonne, sur les
          noeuds que le serveur garde pour la carte. L'export et la restriction n'en
          tiennent pas compte. */}
      {(cutTypes.length > 0 || (data.concepts_total ?? 0) > data.nodes.length || pollLost) && (
        <div className="rounded-xl border border-white/8 bg-white/2 px-3 py-2 text-[10px] leading-4 text-muted space-y-0.5">
          {cutTypes.length > 0 && (
            <p>
              {t("scenarioDetail.knowledgeGraph.drawnPerType")
                .replace("{max}", String(CONCEPTS_DRAWN_PER_TYPE))
                .replace("{list}", cutTypes.map(p => t("scenarioDetail.knowledgeGraph.drawnOf")
                  .replace("{type}", typeName(p.type))
                  .replace("{shown}", String(p.shown))
                  .replace("{total}", p.total.toLocaleString())).join(", "))}
            </p>
          )}
          {data.max_nodes != null && data.concepts_total != null && data.concepts_total > data.nodes.length && (
            <p>
              {t("scenarioDetail.knowledgeGraph.serverCap")
                .replace("{nodes}", String(data.nodes.length))
                .replace("{min}", String(data.min_count ?? 1))
                .replace("{total}", data.concepts_total.toLocaleString())
                .replace("{max}", String(data.max_nodes))}
            </p>
          )}
          {pollLost && <p className="text-gold-300/80">{t("jobs.lostContact")}</p>}
        </div>
      )}

      {/* Composer la carte est déjà une façon de dire ce qui compte : la restreindre au
          corpus est le geste suivant. La sélection est la carte composée, ses FILTRES,
          appliqués à l'index complet : exactement ce que l'export produit. Seul un choix
          de l'utilisateur l'ouvre, jamais la place qui manque à l'écran. */}
      <SubsetNarrowPanel
        scenarioId={scenarioId}
        selection={{ concept_filter: composedFilter(data, mapFilters) }}
        enabled={filtersActive && composedCount > 0}
        onApplied={() => setReloadKey(k => k + 1)}
      />

      {types.length === 0 && (
        <p className="rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/50">
          {t("scenarioDetail.knowledgeGraph.everythingFiltered")}
        </p>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 overflow-x-auto">
          <svg width="100%" viewBox={`0 0 ${W} ${H}`} className="bg-[rgb(var(--chart-surface))] rounded-2xl border border-white/5" style={{ minWidth: 640 }}>
            {types.map((ty, ci) => (
              <g key={ty}>
                <circle cx={colW * ci + 14} cy={18} r={3} fill={CONCEPT_TYPE_COLORS[ty]} />
                <text x={colW * ci + 22} y={21} fontSize="9.5" fontWeight="700" fill={chart.ink} fillOpacity={0.6}
                  className="uppercase select-none" style={{ letterSpacing: 0.8 }}>{typeName(ty)}</text>
              </g>
            ))}
            {edges.map((e, i) => {
              const a = pos[e.source], b = pos[e.target];
              if (!a || !b) return null;
              const mx = (a.x + b.x) / 2;
              const hot = focus !== null && (e.source === focus || e.target === focus);
              const base = 0.10 + 0.30 * (e.weight / maxW);
              return (
                <path key={i} d={`M ${a.x} ${a.y} C ${mx} ${a.y}, ${mx} ${b.y}, ${b.x} ${b.y}`} fill="none"
                  stroke={hot ? chart.ink : chart.edge} strokeWidth={0.6 + 3 * (e.weight / maxW)}
                  strokeOpacity={focus === null ? base : hot ? 0.85 : 0.04} className="cursor-pointer"
                  onClick={() => setSelected(e.source)}>
                  <title>{`${nameOf(e.source)} - ${nameOf(e.target)} · ${e.weight}`}</title>
                </path>
              );
            })}
            {types.map((ty, ci) => (byType[ty] ?? []).map(n => {
              const p = pos[n.id];
              if (!p) return null;
              const r = radius(n);
              const color = CONCEPT_TYPE_COLORS[n.type];
              const isSel = selected === n.id;
              const faded = dimmed(n.id) || (latestOnly && n.new_count === 0);
              const rightSide = ci < types.length - 1;
              const txt = label(n);
              return (
                <g key={n.id} className="cursor-pointer" opacity={faded ? 0.18 : 1}
                  onClick={() => setSelected(isSel ? null : n.id)}
                  onMouseEnter={() => setHovered(n.id)} onMouseLeave={() => setHovered(null)}>
                  <title>{`${txt} · ${n.count}`}</title>
                  {isSel && <circle cx={p.x} cy={p.y} r={r + 5} fill="none" stroke={chart.ink} strokeWidth="1.2" strokeDasharray="3,2" opacity={0.8} />}
                  {latestOnly && n.new_count > 0 && <circle cx={p.x} cy={p.y} r={r + 3} fill="none" stroke={chart.highlight} strokeWidth="1.5" />}
                  <circle cx={p.x} cy={p.y} r={r} fill={color} fillOpacity={0.85} stroke={isSel ? chart.ink : color} strokeWidth={isSel ? 1.5 : 0.6} />
                  <text x={rightSide ? p.x + r + 4 : p.x - r - 4} y={p.y + 3} fontSize="9" fill={chart.ink} fillOpacity={0.85}
                    textAnchor={rightSide ? "start" : "end"} className="select-none">
                    {txt.length > 26 ? `${txt.slice(0, 25)}…` : txt}
                    <tspan fill={chart.ink} fillOpacity={0.6} fontSize="7.5"> {n.count}</tspan>
                  </text>
                </g>
              );
            }))}
          </svg>
        </div>

        <div className="space-y-3">
          {sel ? (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1 min-w-0">
                  {badge(sel.type)}
                  <p className="text-sm font-bold text-white leading-5 break-words">{label(sel)}</p>
                  <p className="text-[10px] text-white/50">
                    {sel.count} {t("scenarioDetail.knowledgeGraph.subtitleArticles")}
                    {data.latest_year !== null && sel.new_count > 0 && (
                      <span className="text-amber-300"> · {sel.new_count} {t("scenarioDetail.knowledgeGraph.newIn").replace("{year}", String(data.latest_year))}</span>
                    )}
                  </p>
                </div>
                <div className="flex items-center gap-2 shrink-0">
                  {/* TOUS les articles du concept, pas les 40 que le panneau liste :
                      le serveur recalcule la carte sans le plafond d'affichage. */}
                  <SubsetExportMenu
                    compact
                    title={t("scenarioDetail.knowledgeGraph.exportConcept")}
                    run={format => exportConceptArticles(
                      scenarioId, [{ type: sel.type, label: sel.label.en }], format)}
                  />
                  <button type="button" onClick={() => { hideConcept(sel); setSelected(null); }}
                    title={t("scenarioDetail.knowledgeGraph.removeConcept")}
                    className="rounded border border-white/10 px-1.5 py-0.5 text-[9px] text-muted hover:border-rose-400/40 hover:text-rose-300">
                    {t("scenarioDetail.knowledgeGraph.removeConcept")}
                  </button>
                  <button type="button" onClick={() => setSelected(null)} aria-label={t("common.close")} className="text-faint hover:text-white text-xs">✕</button>
                </div>
              </div>
              {/* Every paper carrying the concept, in the Corpus tab, ready to screen or
                  export: the map lists the most relevant forty at most. */}
              {filterCorpus && (
                <button type="button" title={t("scenarioDetail.knowledgeGraph.filterCorpusHint")}
                  onClick={() => filterCorpus([{ type: sel.type, label: sel.label }])}
                  className="flex items-center gap-1.5 rounded-lg border border-brand-500/30 bg-brand-500/10 px-2.5 py-1 text-[10px] font-semibold text-brand-300 hover:bg-brand-500/20">
                  <Filter size={10} aria-hidden="true" />{t("scenarioDetail.knowledgeGraph.filterCorpus")}
                </button>
              )}
              {neighbours.length > 0 && (
                <div className="space-y-1">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.connectedConcepts")}</p>
                  {(neighboursOpenFor === sel.id ? neighbours : neighbours.slice(0, 8)).map(({ n, w }) => (
                    <button key={n.id} type="button" onClick={() => setSelected(n.id)}
                      className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3">
                      <span className="flex items-center gap-1.5 min-w-0">
                        <span className="h-1.5 w-1.5 rounded-full shrink-0" style={{ background: CONCEPT_TYPE_COLORS[n.type] }} />
                        <span className="truncate text-white/70" title={label(n)}>{label(n)}</span>
                      </span>
                      <span className="font-mono text-brand-300 shrink-0">{w}</span>
                    </button>
                  ))}
                  {neighbours.length > 8 && (
                    <button type="button" onClick={() => setNeighboursOpenFor(neighboursOpenFor === sel.id ? null : sel.id)}
                      className="text-[10px] text-brand-300 hover:underline">
                      {neighboursOpenFor === sel.id
                        ? t("lists.showLess")
                        : t("lists.showAll").replace("{n}", String(neighbours.length))}
                    </button>
                  )}
                </div>
              )}
              <div className="space-y-1">
                <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.articlesOf")}</p>
                {(showAll ? selArticles : selArticles.slice(0, 8)).map(({ id, a }) => {
                  const href = a.doi ? `https://doi.org/${a.doi}` : a.pmid ? `https://pubmed.ncbi.nlm.nih.gov/${a.pmid}/` : null;
                  return (
                    <div key={id} className="flex items-start gap-1.5 text-[10px]">
                      <ArticleIdChip id={id} />
                      <span className="font-mono text-faint shrink-0 w-8">{a.y ?? "-"}</span>
                      <span className="text-white/65 leading-3 line-clamp-2 flex-1" title={a.t}>{a.t}</span>
                      {href && <a href={href} target="_blank" rel="noreferrer" className="text-brand-300 shrink-0"
            aria-label={t("common.openArticleNewTab")} title={t("common.openArticleNewTab")}><ExternalLink size={10} /></a>}
                    </div>
                  );
                })}
                {!showAll && selArticles.length > 8 && (
                  <button type="button" onClick={() => setShowAll(true)} className="text-[10px] text-brand-300 hover:underline">
                    {t("scenarioDetail.knowledgeGraph.showAll")} ({selArticles.length})
                  </button>
                )}
                {/* La charge utile ne transporte qu'un échantillon des articles d'un
                    concept très fréquent. Le dire ICI : l'entête annonce le total (1 200)
                    et « Tout afficher » en listait 40 sans que rien n'explique l'écart. */}
                {(sel.articles_listed ?? sel.articles.length) < sel.count && (
                  <p className="text-[9px] text-faint leading-3">
                    {t("scenarioDetail.knowledgeGraph.articlesTruncated")
                      .replace("{listed}", String(sel.articles_listed ?? sel.articles.length))
                      .replace("{total}", String(sel.count))}
                  </p>
                )}
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <Network size={20} aria-hidden="true" className="text-white/20 mx-auto mb-2" />
              <p className="text-[10px] text-faint">{t("scenarioDetail.knowledgeGraph.clickConcept")}</p>
            </div>
          )}

          {links.length > 0 && (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.strongestLinks")}</p>
              {links.map((e, i) => {
                const open = openLink?.source === e.source && openLink?.target === e.target;
                return (
                  <div key={i}>
                    <button type="button" aria-expanded={open}
                      onClick={() => setOpenLink(open ? null : { source: e.source, target: e.target })}
                      className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3">
                      <span className="truncate text-white/65" title={`${nameOf(e.source)} - ${nameOf(e.target)}`}>{nameOf(e.source)} <span className="text-faint"> - </span> {nameOf(e.target)}</span>
                      <span className="font-mono text-brand-300 shrink-0">{e.weight}</span>
                    </button>
                    {open && (
                      <div className="mt-1 mb-1.5 space-y-1 pl-2 border-l border-white/10">
                        <p className="text-[9px] text-faint">
                          {t("scenarioDetail.knowledgeGraph.linkArticles")
                            .replace("{n}", String(e.weight))
                            .replace("{listed}", String(listedOf(e.articles)))}
                        </p>
                        {paperRows(e.articles)}
                        <button type="button" onClick={() => setSelected(e.source)} className="text-[9px] text-brand-300 hover:underline">
                          {t("scenarioDetail.knowledgeGraph.openConcept").replace("{name}", nameOf(e.source))}
                        </button>
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {data.triples.length > 0 && (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.documentedChains")}</p>
              {data.triples.map((tr, i) => {
                const open = openChain === i;
                const ids = tr.articles ?? [];
                return (
                  <div key={i}>
                    <button type="button" aria-expanded={open} disabled={!ids.length}
                      onClick={() => setOpenChain(open ? null : i)}
                      className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left text-[10px] hover:bg-white/3 disabled:hover:bg-transparent">
                      <span className="truncate text-white/65" title={tr.nodes.map(nameOf).join(" › ")}>{tr.nodes.map(nameOf).join(" › ")}</span>
                      <span className="font-mono text-brand-300 shrink-0">{tr.count}</span>
                    </button>
                    {open && (
                      <div className="mt-1 mb-1.5 space-y-1 pl-2 border-l border-white/10">
                        <p className="text-[9px] text-faint">
                          {t("scenarioDetail.knowledgeGraph.chainArticles")
                            .replace("{n}", String(tr.count)).replace("{listed}", String(listedOf(ids)))}
                        </p>
                        {paperRows(ids)}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {data.gaps.length > 0 && (
            <div className="rounded-2xl border border-amber-400/15 bg-amber-400/5 p-3 space-y-1.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-amber-200/70">{t("scenarioDetail.knowledgeGraph.evidenceGaps")}</p>
              <p className="text-[9px] text-faint">{t("scenarioDetail.knowledgeGraph.gapsHint")}</p>
              {/* A gap has no paper by definition: each side opens its own concept, to read
                  what is known on either side of it. */}
              {data.gaps.map((g, i) => (
                <div key={i} className="flex items-center gap-1 text-[10px] text-white/65 min-w-0" title={`${nameOf(g.nodes[0])} × ${nameOf(g.nodes[1])}`}>
                  <button type="button" onClick={() => setSelected(g.nodes[0])} className="truncate hover:underline hover:text-white/85"
                    aria-label={t("scenarioDetail.knowledgeGraph.openConcept").replace("{name}", nameOf(g.nodes[0]))}>
                    {nameOf(g.nodes[0])}
                  </button>
                  <span className="text-amber-300/70 shrink-0">×</span>
                  <button type="button" onClick={() => setSelected(g.nodes[1])} className="truncate hover:underline hover:text-white/85"
                    aria-label={t("scenarioDetail.knowledgeGraph.openConcept").replace("{name}", nameOf(g.nodes[1]))}>
                    {nameOf(g.nodes[1])}
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
