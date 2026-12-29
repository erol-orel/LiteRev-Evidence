// The article similarity network: each relevant article linked to its k most similar ones
// (cosine of the embeddings), placed by the server's force layout of those links, coloured
// by its group in the Clusters tab.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { useCanWrite } from "../../../lib/access";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { CheckCircle2, CircleDashed, ExternalLink, Loader2, Network, XCircle } from "lucide-react";
import {
  errorText, fetchKnowledgeGraph, screenArticle, type KGEdge, type KGNode, type KnowledgeGraphData,
} from "../../../lib/api";
import { useAction } from "../../../lib/useAction";
import { ActionError } from "../../ActionError";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";
import { ArticleIdChip } from "../../ArticleIdChip";
import { getClusterColor } from "../palettes";

const W = 700, H = 500, PAD = 18;
/** Articles drawn: the server's default, the graph its cache holds. */
const MAX_NODES = 400;
const DEFAULT_K = 5;
/** The slider's bound when the server does not say it (a graph of before). */
const DEFAULT_K_MAX = 15;
/** The slider reads the graph once the hand has stopped for this long. */
const DEBOUNCE_MS = 300;
const NEIGHBOURS_LISTED = 8;
const PUBMED = "https://pubmed.ncbi.nlm.nih.gov/";

type Pos = { x: number; y: number };
type Link = { id: number; weight: number };
type Decision = "included" | "excluded" | "pending";
type DrawnNode = { id: number; x: number; y: number; r: number; color: string; label: string; excluded: boolean };

const EXCLUSION_REASONS = [
  ["wrong-population", "reasonWrongPopulation"], ["wrong-intervention", "reasonWrongIntervention"],
  ["wrong-outcome", "reasonWrongOutcome"], ["no-fulltext", "reasonNoFulltext"],
  ["duplicate", "reasonDuplicate"], ["retracted", "reasonRetracted"], ["other", "reasonOther"],
] as const;

/** The server's positions (unit square) on the canvas. A graph cached before the server
 *  laid it out has none: its articles go round a circle, which claims nothing. */
function positionsOf(nodes: KGNode[]): Map<number, Pos> {
  const out = new Map<number, Pos>();
  nodes.forEach((n, i) => {
    if (typeof n.x === "number" && typeof n.y === "number") {
      out.set(n.id, { x: PAD + n.x * (W - 2 * PAD), y: PAD + n.y * (H - 2 * PAD) });
    } else {
      const a = (2 * Math.PI * i) / Math.max(nodes.length, 1) - Math.PI / 2;
      out.set(n.id, { x: W / 2 + (W / 2 - PAD) * Math.cos(a), y: H / 2 + (H / 2 - PAD) * Math.sin(a) });
    }
  });
  return out;
}

/** Every link, drawn once per graph: hovering or selecting a node never draws them again. */
const EdgeLayer = React.memo(function EdgeLayer({ edges, positions, stroke }: {
  edges: KGEdge[]; positions: Map<number, Pos>; stroke: string;
}) {
  let lo = Infinity, hi = -Infinity;
  for (const e of edges) { lo = Math.min(lo, e.weight); hi = Math.max(hi, e.weight); }
  const span = hi > lo ? hi - lo : 1;
  return (
    <g aria-hidden="true">
      {edges.map((e) => {
        const a = positions.get(e.source), b = positions.get(e.target);
        if (!a || !b) return null;
        const s = (e.weight - lo) / span;
        return (
          <line key={`${e.source}-${e.target}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
            stroke={stroke} strokeOpacity={0.08 + 0.22 * s} strokeWidth={0.4 + 0.8 * s} />
        );
      })}
    </g>
  );
});

/** Every node, focusable: Tab reaches it, Enter or Space selects it, Escape clears the
 *  selection. Drawn again when the selection changes, not when the pointer moves. */
const NodeLayer = React.memo(function NodeLayer({ drawn, active, selectedId, ink, onSelect, onHover }: {
  drawn: DrawnNode[]; active: Set<number> | null; selectedId: number | null; ink: string;
  onSelect: (id: number | null) => void; onHover: (id: number | null) => void;
}) {
  return (
    <g>
      {drawn.map((n) => {
        const sel = n.id === selectedId;
        const dim = active !== null && !active.has(n.id);
        return (
          <g key={n.id} role="button" tabIndex={0} aria-label={n.label} aria-pressed={sel}
            className="cursor-pointer outline-none"
            onClick={() => onSelect(sel ? null : n.id)}
            onKeyDown={(ev) => {
              if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onSelect(sel ? null : n.id); }
              else if (ev.key === "Escape") onSelect(null);
            }}
            onMouseEnter={() => onHover(n.id)} onMouseLeave={() => onHover(null)}
            onFocus={() => onHover(n.id)} onBlur={() => onHover(null)}
          >
            <circle cx={n.x} cy={n.y} r={sel ? n.r + 1.5 : n.r}
              fill={n.color} fillOpacity={n.excluded ? 0.25 : 0.85}
              stroke={sel ? ink : n.color} strokeWidth={sel ? 1.6 : 0.8}
              opacity={dim ? 0.15 : 1} />
          </g>
        );
      })}
    </g>
  );
});

export function ArticleSimilarityGraph({ scenarioId }: { scenarioId: string }) {
  const chart = chartColors(useResolvedTheme());
  const { t } = useI18n();
  const T = React.useCallback((key: string) => t(`scenarioDetail.knowledgeGraph.${key}`), [t]);
  const R = React.useCallback((key: string) => t(`scenarioDetail.articleRow.${key}`), [t]);
  const [data, setData] = React.useState<KnowledgeGraphData | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  // The slider as the hand moves it, and the k actually read, once the hand has stopped.
  const [k, setK] = React.useState(DEFAULT_K);
  const [kAsked, setKAsked] = React.useState(DEFAULT_K);
  const [selectedId, setSelectedId] = React.useState<number | null>(null);
  const [hoveredId, setHoveredId] = React.useState<number | null>(null);
  // Decisions taken from the panel, shown at once (the graph is not read again for them).
  const [decided, setDecided] = React.useState<Record<number, Decision>>({});
  const [reason, setReason] = React.useState("");

  React.useEffect(() => {
    setData(null);
    setSelectedId(null);
    setDecided({});
  }, [scenarioId]);

  React.useEffect(() => {
    if (k === kAsked) return;
    const id = window.setTimeout(() => setKAsked(k), DEBOUNCE_MS);
    return () => window.clearTimeout(id);
  }, [k, kAsked]);

  // Each read starts clean: a failed read left its error behind, and every later answer,
  // a good one too, still drew the error box. A read overtaken by the next (the slider
  // moved again) writes nothing. The graph on screen stays until the new one arrives.
  React.useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    fetchKnowledgeGraph(scenarioId, MAX_NODES, kAsked)
      .then((d) => { if (alive) { setData(d); setDecided({}); } })
      .catch((e) => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, kAsked, attempt]);

  const nodes = React.useMemo(() => data?.nodes ?? [], [data]);
  const edges = React.useMemo(() => data?.edges ?? [], [data]);
  const positions = React.useMemo(() => positionsOf(nodes), [nodes]);
  const nodeById = React.useMemo(() => new Map(nodes.map((n) => [n.id, n])), [nodes]);
  // Each node's links, the strongest first: a selection or a hover reads its own, O(degree).
  const links = React.useMemo(() => {
    const m = new Map<number, Link[]>(nodes.map((n) => [n.id, [] as Link[]]));
    for (const e of edges) {
      m.get(e.source)?.push({ id: e.target, weight: e.weight });
      m.get(e.target)?.push({ id: e.source, weight: e.weight });
    }
    for (const list of m.values()) list.sort((a, b) => b.weight - a.weight);
    return m;
  }, [nodes, edges]);
  const statusOf = React.useCallback(
    (n: KGNode): string => decided[n.id] ?? n.screening_status ?? "pending", [decided]);
  const drawn = React.useMemo<DrawnNode[]>(() => {
    const strengthOf = (n: KGNode) => n.strength ?? n.degree;
    const top = Math.max(1e-9, ...nodes.map(strengthOf));
    return nodes.map((n) => {
      const p = positions.get(n.id) ?? { x: W / 2, y: H / 2 };
      return {
        id: n.id, x: p.x, y: p.y,
        r: 2.5 + 6 * Math.sqrt(Math.max(0, strengthOf(n)) / top),
        color: n.cluster >= 0 ? getClusterColor(n.cluster, false) : chart.noise,
        label: n.year ? `${n.title} (${n.year})` : n.title,
        excluded: statusOf(n) === "excluded",
      };
    });
  }, [nodes, positions, chart.noise, statusOf]);
  const active = React.useMemo(() => {
    if (selectedId === null) return null;
    return new Set([selectedId, ...(links.get(selectedId) ?? []).map((l) => l.id)]);
  }, [selectedId, links]);
  const onSelect = React.useCallback((id: number | null) => { setSelectedId(id); setReason(""); }, []);
  const onHover = React.useCallback((id: number | null) => setHoveredId(id), []);

  const mayWrite = useCanWrite();
  const screening = useAction(async (id: number, status: Decision) => {
    await screenArticle(scenarioId, id, status, status === "excluded" ? reason : undefined);
    setDecided((d) => ({ ...d, [id]: status }));
  });

  if (!data) {
    if (error) return (
      <div className="space-y-2">
        <ErrorBox message={error} />
        <button type="button" onClick={() => setAttempt((a) => a + 1)}
          className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
          {t("common.retry")}
        </button>
      </div>
    );
    return <LoadingSpinner text={T("calculating")} />;
  }

  const nRelevant = data.n_relevant ?? data.n_total ?? data.n_nodes;
  const kServed = data.k ?? kAsked;
  const kMax = data.k_max ?? DEFAULT_K_MAX;
  const notDrawable = data.n_not_drawable ?? 0;
  const notes: string[] = [];
  if ((data.n_capped ?? 0) > 0) {
    notes.push(T("cappedNote").replace("{drawn}", String(data.n_nodes))
      .replace("{max}", String(data.max_nodes ?? MAX_NODES)).replace("{capped}", String(data.n_capped)));
  }
  if (notDrawable > 0) {
    notes.push((data.n_included_not_drawable ? T("notDrawableIncluded") : T("notDrawable"))
      .replace("{n}", String(notDrawable)).replace("{included}", String(data.n_included_not_drawable ?? 0)));
  }

  if (!nodes.length) return (
    <div className="space-y-1 p-4 text-xs text-muted">
      <p>{T("noArticleEmbeddings")}</p>
      {notes.map((s) => <p key={s}>{s}</p>)}
    </div>
  );

  const subtitle = [
    T("drawnOfRelevant").replace("{drawn}", String(data.n_nodes)).replace("{relevant}", String(nRelevant)),
    T("linksSubtitle").replace("{links}", String(data.n_edges)).replace("{k}", String(kServed)),
    data.layout === "force" ? T("layoutSubtitle") : null,
  ].filter(Boolean).join(" · ");

  const focusId = selectedId ?? hoveredId;
  const focusLinks = focusId !== null ? links.get(focusId) ?? [] : [];
  const focusPos = focusId !== null ? positions.get(focusId) : undefined;
  const hovered = hoveredId !== null ? nodeById.get(hoveredId) ?? null : null;
  const selected = selectedId !== null ? nodeById.get(selectedId) ?? null : null;
  const na = T("notAvailable");
  const hubs = (data.hubs?.length
    ? data.hubs.map((id) => nodeById.get(id)).filter((n): n is KGNode => !!n)
    : [...nodes].filter((n) => n.degree > 0)
      .sort((a, b) => (b.strength ?? b.degree) - (a.strength ?? a.degree)).slice(0, 5));
  const groupsMissing = !data.groups?.source;
  const nUngrouped = data.n_ungrouped ?? nodes.filter((n) => n.cluster < 0).length;
  const groupName = (id: number, name?: string | null) => name || `${T("groupFallback")} ${id + 1}`;

  const statusBadge = (s: string) => ({
    included: "bg-brand-500/20 text-brand-300 border border-brand-500/30",
    excluded: "bg-rose-500/20 text-rose-300 border border-rose-500/30",
  }[s] ?? "bg-gold-500/10 text-gold-400 border border-gold-500/20");
  const statusLabel = (s: string) => ({
    included: R("statusIncluded"), excluded: R("statusExcluded"),
  }[s] ?? R("statusPending"));

  return (
    <div className="space-y-4">
      <SectionHeader icon={<Network size={14} className="text-brand-400" />} title={T("title")} subtitle={subtitle} />
      {notes.length > 0 && <p className="-mt-2 text-[11px] text-muted">{notes.join(" · ")}</p>}

      <div className="flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2 text-xs text-white/50" title={T("linksPerArticleHint")}>
          <span>{T("linksPerArticle")}</span>
          <input type="range" min={1} max={kMax} step={1} value={k}
            onChange={(e) => setK(parseInt(e.target.value, 10))}
            className="w-28 accent-brand-500" />
          <span className="font-mono text-brand-300 w-5">{k}</span>
        </label>
        {loading && (
          <span role="status" className="flex items-center gap-1.5 text-[11px] text-muted">
            <Loader2 size={12} className="animate-spin" />{T("updating")}
          </span>
        )}
        {error && (
          <span className="flex items-center gap-2">
            <ActionError error={error} />
            <button type="button" onClick={() => setAttempt((a) => a + 1)}
              className="rounded-lg border border-white/10 bg-white/5 px-2 py-0.5 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
              {t("common.retry")}
            </button>
          </span>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 relative">
          <svg width="100%" viewBox={`0 0 ${W} ${H}`} role="group" aria-label={T("title")}
            className="bg-[rgb(var(--chart-surface))] rounded-2xl border border-white/5 overflow-visible"
            style={{ maxHeight: 500 }}
          >
            <g opacity={selectedId !== null ? 0.15 : 1}>
              <EdgeLayer edges={edges} positions={positions} stroke={chart.edge} />
            </g>
            {focusPos && (
              <g aria-hidden="true">
                {focusLinks.map((l) => {
                  const b = positions.get(l.id);
                  return b ? (
                    <line key={l.id} x1={focusPos.x} y1={focusPos.y} x2={b.x} y2={b.y}
                      stroke={chart.ink} strokeOpacity={0.55} strokeWidth={0.6 + 1.4 * Math.max(0, l.weight)} />
                  ) : null;
                })}
              </g>
            )}
            <NodeLayer drawn={drawn} active={active} selectedId={selectedId} ink={chart.ink}
              onSelect={onSelect} onHover={onHover} />
            {hovered && (() => {
              const p = positions.get(hovered.id);
              if (!p) return null;
              const d = drawn.find((x) => x.id === hovered.id);
              return <circle cx={p.x} cy={p.y} r={(d?.r ?? 4) + 4} fill="none" stroke={chart.ink}
                strokeOpacity={0.6} strokeWidth={1} className="pointer-events-none" />;
            })()}
            {hovered && (() => {
              const p = positions.get(hovered.id);
              if (!p) return null;
              const title = (hovered.title || "").slice(0, 60);
              const meta = `${hovered.year || na} · ${hovered.design} · ${hovered.degree} ${T("tooltipLinks")}`;
              const tw = Math.max(title.length, meta.length) * 4.5 + 16;
              const tx = Math.max(tw / 2 + 4, Math.min(W - tw / 2 - 4, p.x));
              const ty = p.y < 50 ? p.y + 46 : p.y - 18;
              return (
                <g className="pointer-events-none select-none">
                  <rect x={tx - tw / 2} y={ty - 22} width={tw} height={28}
                    rx="5" fill={chart.surface} fillOpacity={0.95} stroke={chart.ink} strokeOpacity={0.15} strokeWidth="0.8" />
                  <text x={tx} y={ty - 10} textAnchor="middle" fontSize="7.5" fill={chart.ink} fillOpacity={0.9} fontWeight="600">{title}</text>
                  <text x={tx} y={ty + 1} textAnchor="middle" fontSize="6.5" fill={chart.ink} fillOpacity={0.6}>{meta}</text>
                </g>
              );
            })()}
          </svg>
          {loading && (
            <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
              <span className="flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 backdrop-blur-sm">
                <Loader2 size={12} className="animate-spin" />{T("updating")}
              </span>
            </div>
          )}
          <p className="mt-1 text-[10px] text-faint">{T("keyboardHint")}</p>
        </div>

        {/* Panel latéral */}
        <div className="space-y-3">
          {selected ? (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-3">
              <div className="flex items-start justify-between gap-2">
                <div className="space-y-1 min-w-0">
                  <ArticleIdChip id={selected.id} />
                  <p className="text-xs font-bold text-white leading-4">{selected.title}</p>
                </div>
                <button type="button" onClick={() => onSelect(null)} aria-label={t("common.close")}
                  className="text-faint hover:text-white text-xs shrink-0">✕</button>
              </div>
              <div className="space-y-1.5 text-[10px] text-white/50">
                <div className="flex justify-between"><span>{T("year")}</span><span className="text-white/70">{selected.year || na}</span></div>
                <div className="flex justify-between gap-2"><span>{T("journal")}</span><span className="text-white/70 text-right max-w-[160px] truncate" title={selected.journal || undefined}>{selected.journal || na}</span></div>
                <div className="flex justify-between"><span>{T("studyType")}</span><span className="rounded bg-brand-500/10 border border-brand-500/20 px-1 text-brand-300">{selected.design}</span></div>
                <div className="flex justify-between"><span>{T("links")}</span><span className="text-brand-300 font-semibold">{selected.degree}</span></div>
                {selected.strength !== undefined && (
                  <div className="flex justify-between"><span>{T("weightedDegree")}</span><span className="text-brand-300 font-mono">{selected.strength.toFixed(2)}</span></div>
                )}
                <div className="flex justify-between"><span>{T("quality")}</span><span className="text-gold-400 font-semibold">{selected.quality > 0 ? Math.round(selected.quality * 100) + "%" : na}</span></div>
                <div className="flex justify-between items-center"><span>{T("status")}</span>
                  <span className={`rounded-full px-2 py-0.5 text-[9px] font-medium ${statusBadge(statusOf(selected))}`}>{statusLabel(statusOf(selected))}</span>
                </div>
              </div>
              {(selected.doi || selected.pmid) && (
                <div className="flex flex-wrap gap-3 text-[11px]">
                  {selected.doi && (
                    <a href={`https://doi.org/${selected.doi}`} target="_blank" rel="noopener noreferrer"
                      className="flex items-center gap-1 text-brand-300 hover:underline">
                      <ExternalLink size={11} aria-hidden="true" />{T("doi")}
                    </a>
                  )}
                  {selected.pmid && (
                    <a href={`${PUBMED}${selected.pmid}/`} target="_blank" rel="noopener noreferrer"
                      className="flex items-center gap-1 text-brand-300 hover:underline">
                      <ExternalLink size={11} aria-hidden="true" />{T("pubmed")}
                    </a>
                  )}
                </div>
              )}

              {/* The decision, through the Corpus tab's route; an exclusion names its reason.
                  Not shown to a key that only reads, which would be refused it. */}
              {mayWrite && (
              <div className="space-y-2 rounded-xl border border-white/5 bg-white/2 p-2.5">
                <label className="block text-[10px] text-muted">
                  {R("exclusionReasonLabel")}
                  <select value={reason} onChange={(e) => setReason(e.target.value)}
                    className="mt-1 w-full rounded-lg border border-white/10 bg-forest-950/80 px-2 py-1 text-[11px] text-white outline-none focus:border-brand-400">
                    <option value="">{R("selectReason")}</option>
                    {EXCLUSION_REASONS.map(([value, key]) => <option key={value} value={value}>{R(key)}</option>)}
                  </select>
                </label>
                {screening.busy ? (
                  <p className="flex items-center gap-2 text-[11px] text-muted"><Loader2 size={12} className="animate-spin" />{R("saving")}</p>
                ) : (
                  <div className="flex flex-wrap gap-1.5">
                    <button type="button" onClick={() => void screening.run(selected.id, "included")}
                      aria-pressed={statusOf(selected) === "included"}
                      className="flex items-center gap-1 rounded-lg border border-brand-500/30 bg-brand-500/10 px-2 py-1 text-[11px] font-semibold text-brand-300 hover:bg-brand-500/20 transition">
                      <CheckCircle2 size={11} aria-hidden="true" />{T("include")}
                    </button>
                    <button type="button" onClick={() => void screening.run(selected.id, "excluded")}
                      disabled={!reason} aria-pressed={statusOf(selected) === "excluded"}
                      className="flex items-center gap-1 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2 py-1 text-[11px] font-semibold text-rose-300 hover:bg-rose-500/20 transition disabled:opacity-40 disabled:cursor-not-allowed">
                      <XCircle size={11} aria-hidden="true" />{T("exclude")}
                    </button>
                    <button type="button" onClick={() => void screening.run(selected.id, "pending")}
                      aria-pressed={statusOf(selected) === "pending"}
                      className="flex items-center gap-1 rounded-lg border border-gold-500/20 bg-gold-500/10 px-2 py-1 text-[11px] font-semibold text-gold-300 hover:bg-gold-500/15 transition">
                      <CircleDashed size={11} aria-hidden="true" />{R("pending")}
                    </button>
                  </div>
                )}
                <ActionError error={screening.error} />
                <p className="text-[9px] text-faint">{T("decisionNote")}</p>
              </div>
              )}

              {(links.get(selected.id) ?? []).length > 0 && (
                <div className="space-y-1">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{T("neighbours")}</p>
                  {(links.get(selected.id) ?? []).slice(0, NEIGHBOURS_LISTED).map((l) => {
                    const nb = nodeById.get(l.id);
                    if (!nb) return null;
                    return (
                      <button key={l.id} type="button" onClick={() => onSelect(l.id)}
                        className="w-full text-left flex items-start gap-2 text-[10px] hover:bg-white/3 rounded px-1 py-0.5 transition">
                        <span className="text-brand-300 font-mono shrink-0">{l.weight.toFixed(2)}</span>
                        <span className="text-white/60 leading-3 line-clamp-2">{nb.title}</span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-4 text-center">
              <Network size={20} aria-hidden="true" className="text-white/20 mx-auto mb-2" />
              <p className="text-[10px] text-faint">{T("clickNode")}</p>
            </div>
          )}

          {/* Articles pivots : les plus connectés, par degré pondéré */}
          {hubs.length > 0 && (
            <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{T("hubArticles")}</p>
              {hubs.map((n) => (
                <div key={n.id} className="flex items-start gap-1.5">
                  <ArticleIdChip id={n.id} />
                  <button type="button" onClick={() => onSelect(n.id)}
                    className="flex-1 min-w-0 text-left flex items-start gap-2 text-[10px] hover:bg-white/3 rounded px-1 py-0.5 transition">
                    <span className="text-brand-300 font-mono shrink-0 w-7" title={T("weightedDegree")}>
                      {(n.strength ?? n.degree).toFixed(n.strength !== undefined ? 1 : 0)}
                    </span>
                    <span className="text-white/60 leading-3 line-clamp-2">{n.title}</span>
                  </button>
                </div>
              ))}
            </div>
          )}

          {/* Les groupes : ceux de l'onglet Clusters */}
          <div className="rounded-2xl border border-white/5 bg-white/2 p-3 space-y-2">
            <p className="text-[10px] font-bold uppercase tracking-wider text-muted">{T("groupsTitle")}</p>
            {groupsMissing && <p className="text-[10px] text-faint">{T("groupsMissing")}</p>}
            {data.groups?.stale && <p className="text-[10px] text-amber-300">{T("groupsStale")}</p>}
            {data.clusters.slice(0, 8).map((c) => (
              <div key={c.id} className="flex items-center justify-between gap-2 text-[10px]">
                <div className="flex items-center gap-1.5 min-w-0">
                  <span className="h-2 w-2 rounded-full shrink-0" style={{ background: getClusterColor(c.id, false) }} />
                  <span className="text-white/70 shrink-0">{groupName(c.id, c.name)}</span>
                  {c.label && <span className="text-white/50 truncate">{c.label}</span>}
                </div>
                <span className="text-muted font-mono shrink-0">{c.size}</span>
              </div>
            ))}
            {nUngrouped > 0 && (
              <div className="flex items-center justify-between gap-2 text-[10px]">
                <div className="flex items-center gap-1.5 min-w-0">
                  <span className="h-2 w-2 rounded-full shrink-0" style={{ background: chart.noise }} />
                  <span className="text-white/60">{T("noGroup")}</span>
                </div>
                <span className="text-muted font-mono shrink-0">{nUngrouped}</span>
              </div>
            )}
          </div>

          {/* Stats */}
          <div className="grid grid-cols-2 gap-2">
            {[
              { label: T("statDrawn"), value: T("statDrawnValue").replace("{drawn}", String(data.n_nodes)).replace("{relevant}", String(nRelevant)) },
              { label: T("statLinks"), value: data.n_edges },
              { label: T("statGroups"), value: data.n_clusters },
              { label: T("linksPerArticle"), value: kServed },
            ].map((s) => (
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
