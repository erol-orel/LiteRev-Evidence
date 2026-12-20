/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The clustering of a scenario's corpus and its UMAP scatter plot.
import React, { useState, useEffect, useCallback, useRef } from "react";
import { StaleNote } from "../../StaleNote";
import { useI18n } from "../../../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { Brain, Layers, RotateCcw, Info } from "lucide-react";
import {
  errorText, fetchScenarioClustering, fetchScenarioClusteringStatus, projectionNote,
  exportClusterArticles, type ScenarioClustering, type ClusterResult, type ClusterPoint,
} from "../../../lib/api";
import { useCanWrite } from "../../../lib/access";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { getClusterColor } from "../palettes";
import { ArticleIdChip } from "../../ArticleIdChip";
import { articleRef } from "../../../lib/articleId";
import { ErrorBox, LoadingSpinner, SectionHeader, SubsetExportMenu, SubsetNarrowPanel } from "../shared";
import { CostHint } from "../../CostHint";

// ─── Section: Clustering UMAP & HDBSCAN (ENRICHI) ──────────────────────────────

export function ClusteringSection({ scenarioId }: { scenarioId: string }) {
  // `lang` est une dépendance du chargement : les résumés de clusters sont servis dans
  // la langue demandée (régénérés côté serveur si le cache est dans l'autre langue).
  const { t, lang } = useI18n();
  const mayWrite = useCanWrite();
  const [data, setData] = useState<ScenarioClustering | null>(null);
  const [loading, setLoading] = useState(false);
  const [polling, setPolling] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedCluster, setSelectedCluster] = useState<number | null>(null);
  // Les groupes cochés sont ceux qu'on GARDE : c'est le sens de la case, et c'est aussi
  // ce que l'API attend (`clusters` = la sélection retenue, le reste sort).
  const [keptClusters, setKeptClusters] = useState<Set<number>>(new Set());
  const pollRef = useRef<PollHandle<unknown> | null>(null);

  const stopPolling = useCallback(() => {
    if (pollRef.current) {
      pollRef.current.cancel();
      pollRef.current = null;
    }
    setPolling(false);
  }, []);

  // Whether clusters are on screen: a read again for a change of language keeps them there,
  // and keeps the cluster open, instead of giving way to the spinner (WP-26, audit A8-11).
  const shown = useRef(false);
  const handleResult = useCallback((result: ScenarioClustering, keepSelection = false) => {
    setData(result);
    shown.current = true;
    if (result.clusters && result.clusters.length > 0) {
      const firstDense = result.clusters.find((c: any) => !c.is_noise);
      const first = firstDense ? firstDense.cluster_id : result.clusters[0].cluster_id;
      setSelectedCluster((prev) => (keepSelection && prev != null
        && result.clusters.some((c) => c.cluster_id === prev) ? prev : first));
    }
  }, []);

  // `force`: the "Recompute" button, which now computes again instead of reading the cache.
  const load = useCallback(async (force = false) => {
    const quiet = !force && shown.current;
    if (!quiet) setLoading(true);
    setError(null);
    stopPolling();
    try {
      const result = await fetchScenarioClustering(scenarioId, undefined, { forceRefresh: force });
      // Si le backend répond "running", démarrer le polling
      if ((result as any).status === "running") {
        setLoading(false);
        setPolling(true);
        setData(result);
        // ── Le sondage a une FIN, et ce n'est pas un plafond ─────────────────
        // Il s'arrête quand le serveur ne dit plus « en cours » : résultat (y compris à
        // zéro cluster), erreur, ou job disparu après un redémarrage (« not_started »).
        // Il s'arrêtait aussi au bout de 15 minutes en annonçant « n'a pas abouti,
        // relancez », pendant que le calcul continuait : il ralentit maintenant au lieu
        // de s'arrêter, et ne lâche qu'après plusieurs erreurs réseau de suite, en disant
        // que le calcul continue sans doute sur le serveur.
        const h = pollJob({
          intervalMs: 5000,
          read: () => fetchScenarioClusteringStatus(scenarioId),
          running: s => s.status === "running",
        });
        pollRef.current = h as PollHandle<unknown>;
        h.promise.then(out => {
          if (out.kind === "cancelled") return;
          stopPolling();
          if (out.kind === "lost") { setError(t("scenarioDetail.clustering.pollTimedOut")); return; }
          const status = out.status;
          if (status.status === "done") {
            handleResult(status);      // y compris un résultat à zéro cluster
          } else if (status.status === "error") {
            setError(status.error || t("scenarioDetail.clustering.errorClustering"));
          } else {
            // Plus de job et rien en cache : l'API a redémarré pendant le calcul.
            setError(t("scenarioDetail.clustering.interrupted"));
          }
        });
      } else {
        handleResult(result, quiet);
        setLoading(false);
      }
    } catch (e) {
      setError(errorText(e));
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- lang: a change of language reads the clusters again, in that language (lib/api.ts sends it)
  }, [scenarioId, lang, stopPolling, handleResult, t]);

  useEffect(() => {
    load();
    return () => stopPolling();
  }, [load, stopPolling]);

  const activeClusterData = data?.clusters.find((c) => c.cluster_id === selectedCluster);

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-5">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <SectionHeader
          icon={<Layers size={14} className="text-brand-400" />}
          title={t("scenarioDetail.clustering.title")}
          subtitle={t("scenarioDetail.clustering.subtitle")}
        />
        {/* A forced computation pays the cluster summaries again: a read-only key is refused
            it, and the button is off for one. */}
        <button
          onClick={() => load(true)}
          disabled={loading || polling || !mayWrite}
          title={mayWrite ? undefined : t("scenarioDetail.clustering.needsKey")}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/20 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
        >
          <RotateCcw size={11} className={loading ? "animate-spin" : ""} />
          {loading ? t("scenarioDetail.clustering.calculating") : t("scenarioDetail.clustering.recalculate")}
        </button>
        {/* One summary per theme found: as many as the clustering on screen holds. */}
        <CostHint kind="cluster_summary" calls={(data?.clusters ?? []).filter((c) => !c.is_noise).length} />
      </div>

      {(loading || polling) && (
        <LoadingSpinner text={polling
          ? t("scenarioDetail.clustering.pollingText")
          : t("scenarioDetail.clustering.startingText")
        } />
      )}
      {error && <ErrorBox message={error} />}

      {data && !loading && (
        <>
          {/* Ce clustering n'est plus effacé quand le corpus bouge : ses résumés coûtent
              un appel de modèle par groupe. Il est donc servi, et il doit dire qu'il
              décrit l'ensemble d'avant. */}
          {data.stale && <StaleNote builtAt={data.built_at} movedAt={data.corpus_moved_at} />}
          {data.message && (
            <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 px-3 py-2.5 text-xs text-gold-300">
              <Info size={12} className="inline mr-1.5 shrink-0" />
              {data.message}
            </div>
          )}

          {data.clusters && data.clusters.length > 0 && (
            <div className="grid grid-cols-1 gap-6 lg:grid-cols-3">
              {/* Carte UMAP 2D (SVG) */}
              <div className="lg:col-span-1 space-y-4">
                <div className="rounded-2xl border border-white/5 bg-white/2 p-4 flex flex-col gap-3">
                  <span className="text-[10px] font-semibold uppercase tracking-wider text-gold-400">
                    {t(data.projection?.method === "pca" ? "scenarioDetail.clustering.pcaProjection" : "scenarioDetail.clustering.umapProjection")}
                  </span>
                  <p className="text-[10px] text-muted leading-4">{t("scenarioDetail.clustering.umapCaption")}</p>
                  {(() => {
                    // The map says how it was drawn when UMAP did not draw it (WP-19).
                    const note = projectionNote(data.projection);
                    return note && (
                      <p role="note" className="text-[10px] text-amber-300/80 leading-4">
                        {Object.entries(note.vars).reduce((acc, [k, v]) => acc.replace(`{${k}}`, v.toLocaleString()),
                          t(`scenarioDetail.clustering.${note.key}`))}
                      </p>
                    );
                  })()}
                  <div className="w-full bg-[rgb(var(--surface))] rounded-xl border border-white/5 overflow-hidden">
                    <UmapScatterPlot clusters={data.clusters} selectedCluster={selectedCluster} onSelectCluster={setSelectedCluster}/>
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-faint font-mono">
                    <span>← {data.projection?.method === "pca" ? "PCA" : "UMAP"} dim 1 →</span>
                    <span>
                      {data.n_docs} {t("scenarioDetail.clustering.articles")} · {data.n_clusters} {t("scenarioDetail.clustering.articlesClustersSeparator")}
                      {data.n_docs_total != null && data.n_docs_total > data.n_docs && (
                        <> · {t("scenarioDetail.clustering.docsCapped")
                          .replace("{n}", data.n_docs.toLocaleString())
                          .replace("{total}", data.n_docs_total.toLocaleString())}</>
                      )}
                      {!!data.n_docs_no_vector && (
                        <> · {t("scenarioDetail.clustering.docsNoVector").replace("{n}", data.n_docs_no_vector.toLocaleString())}</>
                      )}
                      {data.points_total != null && data.points_shown != null && data.points_shown < data.points_total && (
                        <> · {t("scenarioDetail.clustering.pointsSampled")
                          .replace("{shown}", data.points_shown.toLocaleString())
                          .replace("{total}", data.points_total.toLocaleString())}</>
                      )}
                    </span>
                  </div>
                </div>

                {/* Sélecteur de cluster de gauche */}
                <div className="space-y-2">
                  <span className="text-[10px] font-bold uppercase tracking-wider text-white/50 block px-1">{t("scenarioDetail.clustering.selectGroup")}</span>
                  <div className="space-y-1 max-h-64 overflow-y-auto pr-1">
                    {data.clusters.map((c) => (
                      <div
                        key={c.cluster_id}
                        className={`w-full rounded-xl px-3 py-2 text-xs transition flex items-center justify-between border gap-2 ${
                          selectedCluster === c.cluster_id
                            ? "border-brand-500/30 bg-brand-500/10 text-brand-300"
                            : "border-transparent text-white/50 hover:text-white hover:bg-white/3"
                        }`}
                      >
                        {/* Cocher = garder ce groupe dans le corpus ; cliquer le nom =
                            l'afficher. Deux gestes distincts sur la même ligne. */}
                        <input
                          type="checkbox"
                          aria-label={c.cluster_name}
                          checked={keptClusters.has(c.cluster_id)}
                          onChange={e => setKeptClusters(prev => {
                            const next = new Set(prev);
                            if (e.target.checked) next.add(c.cluster_id); else next.delete(c.cluster_id);
                            return next;
                          })}
                          className="accent-brand-500 shrink-0"
                        />
                        <button onClick={() => setSelectedCluster(c.cluster_id)}
                          className="flex-1 text-left flex items-center justify-between gap-2 min-w-0">
                          <div className="flex items-center gap-2 min-w-0">
                            <span
                              className="h-2 w-2 rounded-full shrink-0"
                              style={{ backgroundColor: getClusterColor(c.cluster_id, c.is_noise) }}
                            />
                            <span className="font-medium truncate">{c.cluster_name}</span>
                          </div>
                          <span className="text-[10px] font-mono opacity-70 bg-white/5 rounded px-1.5 py-0.5 shrink-0">{c.n_docs} {t("scenarioDetail.clustering.articles")}</span>
                        </button>
                      </div>
                    ))}
                  </div>
                  <SubsetNarrowPanel
                    scenarioId={scenarioId}
                    selection={{ clusters: [...keptClusters].sort((a, b) => a - b) }}
                    enabled={keptClusters.size > 0}
                    onApplied={() => { setKeptClusters(new Set()); load(); }}
                  />
                </div>
              </div>

              {/* Détails du cluster sélectionné */}
              <div className="lg:col-span-2 space-y-6">
                {activeClusterData && (
                  <div className="rounded-3xl border border-white/5 bg-white/2 p-5 space-y-5">
                    {/* En-tête */}
                    <div className="flex items-center justify-between flex-wrap gap-2 border-b border-white/5 pb-4">
                      <div className="flex items-center gap-3">
                        <span
                          className="h-3.5 w-3.5 rounded-full border border-white/10"
                          style={{ backgroundColor: getClusterColor(activeClusterData.cluster_id, activeClusterData.is_noise) }}
                        />
                        <div>
                          <h4 className="text-sm font-bold text-white uppercase tracking-wider">{activeClusterData.cluster_name}</h4>
                          <p className="text-xs text-white/50 mt-0.5">{activeClusterData.n_docs} {t("scenarioDetail.clustering.denseArticlesInGroup")}</p>
                        </div>
                      </div>
                      {/* La liste des articles DE CE GROUPE, dans les mêmes formats que
                          le corpus. Le fichier rappelle que le clustering est une
                          projection plafonnée, pas le corpus entier. */}
                      <SubsetExportMenu
                        title={t("scenarioDetail.clustering.exportCluster")}
                        run={format => exportClusterArticles(
                          scenarioId, activeClusterData.cluster_id, format, { lang })}
                      />
                    </div>

                    {/* Résumé clinique LLM */}
                    <div className="space-y-2">
                      <div className="flex items-center gap-1.5 text-xs font-semibold text-brand-300 uppercase tracking-wider">
                        <Brain size={13} />
                        {t("scenarioDetail.clustering.groupSynthesis")}
                      </div>
                      <div className="rounded-2xl border border-brand-500/15 bg-brand-500/5 p-4 text-xs text-white/80 leading-6 italic">
                        "{activeClusterData.summary}"
                      </div>
                    </div>

                    {/* Mots-clés TF-IDF */}
                    <div className="space-y-2">
                      <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.clustering.topKeywords")}</p>
                      <div className="flex flex-wrap gap-1.5">
                        {activeClusterData.top_words.map((w, i) => (
                          <span
                            key={i}
                            className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[10px] text-white/70 font-mono"
                          >
                            {w}
                          </span>
                        ))}
                      </div>
                    </div>

                    {/* Article représentatif (peut être absent pour un petit cluster) */}
                    {activeClusterData.representative_doc && (
                      <div className="space-y-2 border-t border-white/5 pt-4">
                        <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.clustering.representativeArticle")}</p>
                        <div className="rounded-xl border border-white/5 bg-white/3 p-3">
                          <div className="flex items-center gap-1.5 text-[10px] text-faint font-mono">
                            {/* The ID of the cluster's workbook and of every other export. */}
                            <ArticleIdChip id={activeClusterData.representative_doc.id} />
                            {activeClusterData.representative_doc.year && <span>• {activeClusterData.representative_doc.year}</span>}
                            {activeClusterData.representative_doc.journal && <span>• {activeClusterData.representative_doc.journal}</span>}
                          </div>
                          <h5 className="text-xs font-semibold text-white mt-1.5 leading-5">{activeClusterData.representative_doc.title}</h5>
                        </div>
                      </div>
                    )}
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
// Convex hull (gift wrapping)
function convexHull(pts: Array<{x:number;y:number}>): Array<{x:number;y:number}> {
  if (pts.length < 3) return pts;
  const sorted = [...pts].sort((a,b) => a.x-b.x||a.y-b.y);
  const cross = (o:{x:number;y:number},a:{x:number;y:number},b:{x:number;y:number}) =>
    (a.x-o.x)*(b.y-o.y)-(a.y-o.y)*(b.x-o.x);
  const lower: Array<{x:number;y:number}> = [];
  for (const p of sorted) {
    while (lower.length>=2 && cross(lower[lower.length-2],lower[lower.length-1],p)<=0) lower.pop();
    lower.push(p);
  }
  const upper: Array<{x:number;y:number}> = [];
  for (let i=sorted.length-1;i>=0;i--) {
    const p=sorted[i];
    while (upper.length>=2 && cross(upper[upper.length-2],upper[upper.length-1],p)<=0) upper.pop();
    upper.push(p);
  }
  upper.pop(); lower.pop();
  return lower.concat(upper);
}
function expandHull(hull: Array<{x:number;y:number}>, margin: number): Array<{x:number;y:number}> {
  if (!hull.length) return hull;
  const cx=hull.reduce((s,p)=>s+p.x,0)/hull.length;
  const cy=hull.reduce((s,p)=>s+p.y,0)/hull.length;
  return hull.map(p=>{const dx=p.x-cx,dy=p.y-cy,d=Math.sqrt(dx*dx+dy*dy)||1;return{x:p.x+(dx/d)*margin,y:p.y+(dy/d)*margin};});
}
// Scatter plot UMAP moderne avec nuages pastel
function UmapScatterPlot({clusters,selectedCluster,onSelectCluster}:{clusters:ClusterResult[];selectedCluster:number|null;onSelectCluster:(id:number)=>void}) {
  const { t } = useI18n();
  // Le liseré d'un point sélectionné doit contraster avec le fond du graphique, qui
  // suit le thème : blanc sur fond sombre, vert très foncé sur fond clair.
  const chart = chartColors(useResolvedTheme());
  const allPoints: Array<ClusterPoint&{cluster_id:number;is_noise:boolean}>=[];
  clusters.forEach(c=>{if(c.points) c.points.forEach(p=>allPoints.push({...p,cluster_id:c.cluster_id,is_noise:c.is_noise}));});
  if(!allPoints.length) return <span className="text-xs text-muted">{t("scenarioDetail.clustering.noPoint")}</span>;
  const xs=allPoints.map(p=>p.x),ys=allPoints.map(p=>p.y);
  const minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
  const rX=maxX-minX||1,rY=maxY-minY||1;
  const W=420,H=370,PAD=28;
  const sv=(x:number,y:number)=>({cx:PAD+((x-minX)/rX)*(W-2*PAD),cy:H-PAD-((y-minY)/rY)*(H-2*PAD)});
  const hulls: Record<number,string>={};
  clusters.filter(c=>!c.is_noise&&c.points&&c.points.length>=3).forEach(c=>{
    const pts=c.points!.map(p=>{const s=sv(p.x,p.y);return{x:s.cx,y:s.cy};});
    const hull=expandHull(convexHull(pts),16);
    if(hull.length>=3) hulls[c.cluster_id]=hull.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
  });
  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} className="overflow-visible">
      <defs>
        <filter id="ptglow"><feGaussianBlur stdDeviation="2.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
      </defs>
      {[0.25,0.5,0.75].map(f=>(
        <React.Fragment key={f}>
          <line x1={PAD} y1={PAD+f*(H-2*PAD)} x2={W-PAD} y2={PAD+f*(H-2*PAD)} stroke={chart.ink} strokeOpacity={0.06} strokeDasharray="4,4"/>
          <line x1={PAD+f*(W-2*PAD)} y1={PAD} x2={PAD+f*(W-2*PAD)} y2={H-PAD} stroke={chart.ink} strokeOpacity={0.06} strokeDasharray="4,4"/>
        </React.Fragment>
      ))}
      {Object.entries(hulls).map(([cid,pts])=>{
        const id=parseInt(cid),sel=selectedCluster===id;
        return(<polygon key={`h-${cid}`} points={pts}
          fill={getClusterColor(id,false)} fillOpacity={0.13}
          stroke={getClusterColor(id,false)} strokeWidth={sel?1.5:0.7}
          strokeOpacity={sel?0.55:0.2} strokeDasharray={sel?"none":"5,3"}
          className="transition-all duration-300 cursor-pointer" onClick={()=>onSelectCluster(id)}/>);
      })}
      {allPoints.map(p=>{
        const{cx,cy}=sv(p.x,p.y);
        const sel=selectedCluster===p.cluster_id;
        const col=getClusterColor(p.cluster_id,p.is_noise,chart.noise);
        const r=p.is_noise?2.5:sel?7:4.5;
        return(<g key={p.id} className="cursor-pointer" onClick={()=>onSelectCluster(p.cluster_id)}>
          {sel&&!p.is_noise&&<circle cx={cx} cy={cy} r={r+6} fill={col} opacity={0.14}/>}
          <circle cx={cx} cy={cy} r={r} fill={col}
            opacity={p.is_noise?0.22:sel?1:0.78}
            stroke={sel?chart.ink:p.is_noise?"transparent":col}
            strokeWidth={sel?2:0.5} strokeOpacity={0.5}
            filter={sel?"url(#ptglow)":undefined}
            className="transition-all duration-200">
            <title>{articleRef(p.id)} · {p.title} ({p.year||"?"})</title>
          </circle>
        </g>);
      })}
      {clusters.filter(c=>!c.is_noise&&c.points&&c.points.length>0).map(c=>{
        const pts=c.points!.map(p=>sv(p.x,p.y));
        const mx=pts.reduce((s,p)=>s+p.cx,0)/pts.length;
        const my=pts.reduce((s,p)=>s+p.cy,0)/pts.length;
        const sel=selectedCluster===c.cluster_id;
        // A cluster's name is TEXT: the chart's ink, on a halo of the chart's surface over the
        // points, so it reads at 4.5:1 in both themes. Its colour, a 400 shade at half opacity,
        // was about 1.3:1 on the white chart of the light theme; the hull and the points keep it.
        return(<text key={`lbl-${c.cluster_id}`} x={mx} y={my} textAnchor="middle" dominantBaseline="middle"
          fontSize="9" fontWeight="700" fill={chart.ink} fillOpacity={sel?1:0.75}
          stroke={chart.surface} strokeWidth={2.5} strokeOpacity={0.8} paintOrder="stroke"
          letterSpacing="0.05em" className="pointer-events-none select-none uppercase">
          {c.cluster_name.replace("Cluster ","C")}
        </text>);
      })}
    </svg>
  );
}
