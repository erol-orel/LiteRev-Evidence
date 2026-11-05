// The article similarity network: the articles as nodes, their cosine similarity as links.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { Network } from "lucide-react";
import { errorText, fetchKnowledgeGraph, type KnowledgeGraphData, type KGNode } from "../../../lib/api";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";
import { ArticleIdChip } from "../../ArticleIdChip";

export function ArticleSimilarityGraph({ scenarioId }: { scenarioId: string }) {
  const chart = chartColors(useResolvedTheme());
  const { t } = useI18n();
  const [data, setData] = React.useState<KnowledgeGraphData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [hoveredNode, setHoveredNode] = React.useState<number | null>(null);
  const [selectedNode, setSelectedNode] = React.useState<number | null>(null);
  const [tooltip, setTooltip] = React.useState<{x:number;y:number;node:KGNode}|null>(null);
  const [minSim, setMinSim] = React.useState(0.35);
  const [attempt, setAttempt] = React.useState(0);

  // Each read starts clean: a failed read left its error behind, and every later answer,
  // a good one too, still drew the error box. A read overtaken by the next (the slider
  // moved again) writes nothing.
  React.useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    fetchKnowledgeGraph(scenarioId, 400, minSim)
      .then(d => { if (alive) setData(d); })
      .catch(e => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, minSim, attempt]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.knowledgeGraph.calculating")} />;
  if (error || !data) return (
    <div className="space-y-2">
      <ErrorBox message={error ?? t("scenarioDetail.common.errorKnowledgeGraph")} />
      <button type="button" onClick={() => setAttempt(a => a + 1)}
        className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
        {t("common.retry")}
      </button>
    </div>
  );
  if (!data.nodes.length) return <div className="text-xs text-muted p-4">{t("scenarioDetail.knowledgeGraph.noArticleEmbeddings")}</div>;

  const W = 700, H = 500;
  const CLUSTER_COLORS = [
    "#22c55e","#38bdf8","#a78bfa","#fb923c","#f472b6",
    "#34d399","#fbbf24","#60a5fa","#e879f9","#4ade80",
  ];
  const PASTEL = [
    "rgba(34,197,94,0.08)","rgba(56,189,248,0.08)","rgba(167,139,250,0.08)",
    "rgba(251,146,60,0.08)","rgba(244,114,182,0.08)","rgba(52,211,153,0.08)",
    "rgba(251,191,36,0.08)","rgba(96,165,250,0.08)","rgba(232,121,249,0.08)",
  ];

  // Force-directed layout simulation (static, pre-computed)
  // Use cluster assignment to position nodes in cluster groups
  const clusterCenters: Record<number, {x:number;y:number}> = {};
  const uniqueClusters = [...new Set(data.nodes.map(n => n.cluster))];
  uniqueClusters.forEach((cid, i) => {
    const angle = (2 * Math.PI * i) / uniqueClusters.length - Math.PI / 2;
    const r = Math.min(W, H) * 0.3;
    clusterCenters[cid] = { x: W/2 + r * Math.cos(angle), y: H/2 + r * Math.sin(angle) };
  });

  // Position nodes around their cluster center with jitter based on degree
  const nodePositions: Record<number, {x:number;y:number}> = {};
  const clusterNodeCounts: Record<number, number> = {};
  data.nodes.forEach(n => { clusterNodeCounts[n.cluster] = (clusterNodeCounts[n.cluster] || 0) + 1; });
  const clusterNodeIdx: Record<number, number> = {};
  data.nodes.forEach(n => {
    const idx = clusterNodeIdx[n.cluster] || 0;
    clusterNodeIdx[n.cluster] = idx + 1;
    const count = clusterNodeCounts[n.cluster];
    const center = clusterCenters[n.cluster] || {x: W/2, y: H/2};
    const spread = Math.min(80, 20 + count * 4);
    const angle2 = (2 * Math.PI * idx) / count;
    const r2 = spread * (0.3 + 0.7 * (idx / count));
    nodePositions[n.id] = {
      x: Math.max(20, Math.min(W-20, center.x + r2 * Math.cos(angle2))),
      y: Math.max(20, Math.min(H-20, center.y + r2 * Math.sin(angle2))),
    };
  });

  const nodeMap = new Map(data.nodes.map(n => [n.id, n]));
  const maxDegree = Math.max(1, ...data.nodes.map(n => n.degree));

  const isActive = (nodeId: number) => {
    if (!selectedNode) return true;
    if (nodeId === selectedNode) return true;
    return data.edges.some(e =>
      (e.source === nodeId || e.target === nodeId) &&
      (e.source === selectedNode || e.target === selectedNode)
    );
  };

  const selectedNodeData = selectedNode ? nodeMap.get(selectedNode) : null;

  return (
    <div className="space-y-4">
      <SectionHeader
        icon={<Network size={14} className="text-brand-400" />}
        title={t("scenarioDetail.knowledgeGraph.title")}
        subtitle={
          (data.n_total && data.n_total > data.n_nodes
            ? `${data.n_nodes} ${t("scenarioDetail.knowledgeGraph.subtitleMostRelevantPrefix")} ${data.n_total} · `
            : `${data.n_nodes} ${t("scenarioDetail.knowledgeGraph.subtitleArticles")} · `) +
          `${data.n_edges} ${t("scenarioDetail.knowledgeGraph.subtitleLinks")} · ${data.n_clusters} ${t("scenarioDetail.knowledgeGraph.subtitleCommunities")} · ${t("scenarioDetail.knowledgeGraph.subtitleProximity")}`
        }
      />

      {/* Contrôles */}
      <div className="flex flex-wrap items-center gap-4">
        <div className="flex items-center gap-2 text-xs text-white/50">
          <span>{t("scenarioDetail.knowledgeGraph.similarityThreshold")}</span>
          <input type="range" min={0.2} max={0.7} step={0.05} value={minSim}
            aria-label={t("scenarioDetail.knowledgeGraph.similarityThreshold")}
            onChange={e => setMinSim(parseFloat(e.target.value))}
            className="w-28 accent-brand-500"
          />
          <span className="font-mono text-brand-300">{minSim.toFixed(2)}</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {[...data.clusters].sort((a,b)=>b.size-a.size).slice(0,5).map((c) => {
            const i = uniqueClusters.indexOf(c.id);
            return (
              <span key={c.id}
                className="flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/3 px-2 py-1 text-[10px] text-white/50"
              >
                <span className="h-2 w-2 rounded-full shrink-0" style={{background: CLUSTER_COLORS[i % CLUSTER_COLORS.length]}}/>
                <span className="text-white/70">{c.label || `${t("scenarioDetail.knowledgeGraph.groupFallback")} ${c.id + 1}`}</span>
                <span className="text-faint font-mono">· {c.size}</span>
              </span>
            );
          })}
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        {/* SVG Graph */}
        <div className="lg:col-span-2">
          <svg width="100%" viewBox={`0 0 ${W} ${H}`}
            className="bg-[rgb(var(--chart-surface))] rounded-2xl border border-white/5 overflow-visible"
            style={{maxHeight: 500}}
          >
            <defs>
              <filter id="kg-glow"><feGaussianBlur stdDeviation="3" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
              <filter id="kg-glow-sm"><feGaussianBlur stdDeviation="1.5" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
              {uniqueClusters.map((cid, i) => (
                <radialGradient key={cid} id={`kg-rg-${cid}`} cx="50%" cy="50%" r="50%">
                  <stop offset="0%" stopColor={CLUSTER_COLORS[i % CLUSTER_COLORS.length]} stopOpacity="0.9"/>
                  <stop offset="100%" stopColor={CLUSTER_COLORS[i % CLUSTER_COLORS.length]} stopOpacity="0.3"/>
                </radialGradient>
              ))}
            </defs>

            {/* Cluster halos */}
            {uniqueClusters.map((cid, i) => {
              const center = clusterCenters[cid];
              const count = clusterNodeCounts[cid] || 1;
              const r = Math.min(90, 30 + count * 5);
              return (
                <ellipse key={cid}
                  cx={center.x} cy={center.y}
                  rx={r * 1.4} ry={r}
                  fill={PASTEL[i % PASTEL.length]}
                  stroke={CLUSTER_COLORS[i % CLUSTER_COLORS.length]}
                  strokeWidth="0.5" strokeOpacity="0.3"
                />
              );
            })}

            {/* Edges */}
            {data.edges.map((e, i) => {
              const pa = nodePositions[e.source];
              const pb = nodePositions[e.target];
              if (!pa || !pb) return null;
              const active = isActive(e.source) && isActive(e.target);
              const highlighted = selectedNode && (e.source === selectedNode || e.target === selectedNode);
              return (
                <line key={i}
                  x1={pa.x} y1={pa.y} x2={pb.x} y2={pb.y}
                  stroke={chart.ink} strokeOpacity={highlighted ? 0.4 : 0.08}
                  strokeWidth={highlighted ? e.weight * 2 : e.weight * 0.5}
                  opacity={active ? 1 : 0.1}
                />
              );
            })}

            {/* Nodes */}
            {data.nodes.map(n => {
              const pos = nodePositions[n.id];
              if (!pos) return null;
              const ci = uniqueClusters.indexOf(n.cluster);
              const color = CLUSTER_COLORS[ci % CLUSTER_COLORS.length];
              const r = Math.max(4, Math.min(12, 3 + (n.degree / maxDegree) * 9));
              const active = isActive(n.id);
              const sel = selectedNode === n.id;
              const hov = hoveredNode === n.id;
              return (
                <g key={n.id}
                  className="cursor-pointer"
                  onClick={() => setSelectedNode(sel ? null : n.id)}
                  onMouseEnter={_e => { setHoveredNode(n.id); setTooltip({x: pos.x, y: pos.y, node: n}); }}
                  onMouseLeave={() => { setHoveredNode(null); setTooltip(null); }}
                >
                  {(sel || hov) && <circle cx={pos.x} cy={pos.y} r={r + 6} fill={color} opacity={0.15}/>}
                  {sel && <circle cx={pos.x} cy={pos.y} r={r + 4} fill="none" stroke={color} strokeWidth="1.5" strokeDasharray="3,2" opacity={0.7}/>}
                  <circle
                    cx={pos.x} cy={pos.y} r={sel || hov ? r + 2 : r}
                    fill={`url(#kg-rg-${n.cluster})`}
                    stroke={sel ? chart.ink : color}
                    strokeWidth={sel ? 1.5 : 0.8}
                    opacity={active ? 1 : 0.15}
                    filter={(sel || hov) ? "url(#kg-glow)" : undefined}
                  />
                </g>
              );
            })}

            {/* Tooltip */}
            {tooltip && (() => {
              const n = tooltip.node;
              const x = tooltip.x;
              const y = tooltip.y;
              const title = (n.title || '').slice(0, 50);
              const meta = `${n.year || 'N/A'} · ${n.design} · ${n.degree} ${t("scenarioDetail.knowledgeGraph.tooltipConnections")}`;
              const tw = Math.max(title.length, meta.length) * 4.5 + 16;
              const tx = Math.max(tw/2 + 4, Math.min(W - tw/2 - 4, x));
              const ty = y - 30;
              return (
                <g>
                  <rect x={tx - tw/2} y={ty - 22} width={tw} height={28}
                    rx="5" fill={chart.surface} fillOpacity={0.95} stroke={chart.ink} strokeOpacity={0.15} strokeWidth="0.8"/>
                  <text x={tx} y={ty - 10} textAnchor="middle" fontSize="7.5" fill={chart.ink} fillOpacity={0.9}
                    className="pointer-events-none select-none" fontWeight="600">{title}</text>
                  <text x={tx} y={ty + 1} textAnchor="middle" fontSize="6.5" fill={chart.ink} fillOpacity={0.6}
                    className="pointer-events-none select-none">{meta}</text>
                </g>
              );
            })()}
          </svg>
        </div>

        {/* Panel latéral */}
        <div className="space-y-3">
          {selectedNodeData ? (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1">
                  <ArticleIdChip id={selectedNodeData.id} />
                  <p className="text-xs font-bold text-white leading-4">{selectedNodeData.title}</p>
                </div>
                <button onClick={() => setSelectedNode(null)} aria-label={t("common.close")} className="text-faint hover:text-white text-xs shrink-0">✕</button>
              </div>
              <div className="space-y-1.5 text-[10px] text-white/50">
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.year")}</span><span className="text-white/70">{selectedNodeData.year || 'N/A'}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.journal")}</span><span className="text-white/70 text-right max-w-[120px] truncate" title={selectedNodeData.journal || undefined}>{selectedNodeData.journal || '-'}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.studyType")}</span><span className="rounded bg-brand-500/10 border border-brand-500/20 px-1 text-brand-300">{selectedNodeData.design}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.connections")}</span><span className="text-brand-300 font-semibold">{selectedNodeData.degree}</span></div>
                <div className="flex justify-between"><span>{t("scenarioDetail.knowledgeGraph.quality")}</span><span className="text-gold-400 font-semibold">{selectedNodeData.quality > 0 ? Math.round(selectedNodeData.quality * 100) + '%' : '-'}</span></div>
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <Network size={20} aria-hidden="true" className="text-white/20 mx-auto mb-2"/>
              <p className="text-[10px] text-faint">{t("scenarioDetail.knowledgeGraph.clickNode")}</p>
            </div>
          )}

          {/* Articles pivots (les plus connectés) */}
          {(() => {
            const hubs = [...data.nodes].filter(n => n.degree > 0).sort((a,b)=>b.degree-a.degree).slice(0,5);
            if (!hubs.length) return null;
            return (
              <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
                <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.hubArticles")}</p>
                {hubs.map(n => (
                  <div key={n.id} className="flex items-start gap-1.5">
                    <ArticleIdChip id={n.id} />
                    <button onClick={() => setSelectedNode(n.id)}
                      className="flex-1 min-w-0 text-left flex items-start gap-2 text-[10px] hover:bg-white/3 rounded px-1 py-0.5 transition">
                      <span className="text-brand-300 font-mono shrink-0 w-5">{n.degree}</span>
                      <span className="text-white/60 leading-3 line-clamp-2">{n.title}</span>
                    </button>
                  </div>
                ))}
              </div>
            );
          })()}

          {/* Légende des communautés thématiques */}
          <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
            <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.knowledgeGraph.thematicCommunities")}</p>
            {[...data.clusters].filter(c => c.size > 1).sort((a,b)=>b.size-a.size).slice(0, 8).map((c) => {
              const i = uniqueClusters.indexOf(c.id);
              return (
                <div key={c.id} className="flex items-center justify-between gap-2 text-[10px]">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="h-2 w-2 rounded-full shrink-0" style={{background: CLUSTER_COLORS[i % CLUSTER_COLORS.length]}}/>
                    <span className="text-white/60 truncate">{c.label || `${t("scenarioDetail.knowledgeGraph.groupFallback")} ${c.id + 1}`}</span>
                  </div>
                  <span className="text-muted font-mono shrink-0">{c.size}</span>
                </div>
              );
            })}
          </div>

          {/* Stats */}
          <div className="grid grid-cols-2 gap-2">
            {[
              {label: t("scenarioDetail.knowledgeGraph.statArticles"), value: data.n_nodes},
              {label: t("scenarioDetail.knowledgeGraph.statConnections"), value: data.n_edges},
              {label: t("scenarioDetail.knowledgeGraph.statGroups"), value: data.n_clusters},
              {label: t("scenarioDetail.knowledgeGraph.statThreshold"), value: data.min_similarity.toFixed(2)},
            ].map(s => (
              <div key={s.label} className="rounded-xl border border-white/5 bg-white/2 p-2 text-center">
                <div className="text-sm font-bold text-brand-300">{s.value}</div>
                <div className="text-[9px] text-faint">{s.label}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
