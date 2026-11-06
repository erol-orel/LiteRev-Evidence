// The Neighbours view (api/neighbours.py): pairwise similarity read per article. Four uses:
// near-duplicates and companion reports, possibly missed papers, outliers, and the
// neighbours of one article. The server computes the 12 nearest articles of every article
// exactly, in the background when the article set changed; the lists poll until it is done.
import React from "react";
import { Copy, Crosshair, Download, Loader2, Network, SearchCheck, Unlink } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  decideDuplicatePair, downloadBlob, errorText, exportDuplicateDecisions, fetchNeighbourDuplicates,
  fetchNeighbourMissed, fetchNeighbourOutliers,
  type DuplicateDecision, type DuplicatePair, type NeighbourDuplicates, type NeighbourGraphInfo,
  type NeighbourMissed, type NeighbourOutliers, type NeighboursPending,
} from "../../../lib/api";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { useAction } from "../../../lib/useAction";
import { articleRef, parseArticleRef } from "../../../lib/articleId";
import { ActionError } from "../../ActionError";
import { SectionHeader, SubTabs } from "../shared";
import {
  ArticleNeighboursDrawer, ArticleNeighboursPanel, NeighbourArticleCard, type OnScreened,
} from "../NeighbourList";

type Use = "duplicates" | "missed" | "outliers" | "article";
const DUPLICATE_THRESHOLDS = [0.9, 0.95, 0.98] as const;
const LIST_LIMIT = 100;
/** The number of neighbours the server keeps per article (api/neighbours.py, NEIGHBOURS_K). */
const K = 12;

type Ready = { status: "ready"; graph: NeighbourGraphInfo };

/** A neighbour list's read: the answer once the graph is computed, the progress while the
 *  server computes it (polled every 2 s, as long as it says so), or why it failed. */
function useNeighbourRead<T extends Ready>(read: () => Promise<T | NeighboursPending>, key: string) {
  const [data, setData] = React.useState<T | null>(null);
  const [pending, setPending] = React.useState<NeighboursPending | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [lost, setLost] = React.useState(false);
  const [attempt, setAttempt] = React.useState(0);
  const latest = React.useRef(read);
  React.useEffect(() => { latest.current = read; });
  React.useEffect(() => {
    let alive = true;
    let poll: PollHandle<T | NeighboursPending> | null = null;
    setError(null); setLost(false); setLoading(true);
    const take = (d: T | NeighboursPending) => {
      if (!alive) return;
      if (d.status === "ready") { setData(d as T); setPending(null); setLoading(false); }
      else { setPending(d as NeighboursPending); setLoading(false); }
    };
    latest.current()
      .then((d) => {
        take(d);
        if (d.status !== "computing") return;
        poll = pollJob<T | NeighboursPending>({
          intervalMs: 2000, read: () => latest.current(), running: (s) => s.status === "computing", onStatus: take,
        });
        poll.promise.then((out) => { if (alive && out.kind === "lost") setLost(true); });
      })
      .catch((e: unknown) => { if (alive) { setError(errorText(e)); setLoading(false); } });
    return () => { alive = false; poll?.cancel(); };
  }, [key, attempt]);
  return { data, setData, pending, error, loading, lost, retry: () => setAttempt((a) => a + 1) };
}

function RetryButton({ onClick }: { onClick: () => void }) {
  const { t } = useI18n();
  return (
    <button type="button" onClick={onClick}
      className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
      {t("scenarioDetail.neighbours.retry")}
    </button>
  );
}

/** What a list says while its graph is not ready: the progress, a failure, or a lost poll. */
function NotReady({ pending, error, lost, loading, retry }: {
  pending: NeighboursPending | null; error: string | null; lost: boolean; loading: boolean; retry: () => void;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  if (error || pending?.status === "error") {
    return (
      <div className="space-y-2">
        <p role="alert" className="text-xs text-rose-300">{N("failed").replace("{error}", error ?? pending?.error ?? "")}</p>
        <RetryButton onClick={retry} />
      </div>
    );
  }
  if (lost) {
    return <div className="space-y-2"><p className="text-xs text-gold-400">{N("pollLost")}</p><RetryButton onClick={retry} /></div>;
  }
  const total = pending?.progress.total;
  return (
    <p role="status" className="flex items-center gap-2 text-xs text-muted">
      <Loader2 size={12} className="animate-spin" />
      {pending && total
        ? N("computing").replace("{done}", pending.progress.done.toLocaleString()).replace("{total}", total.toLocaleString())
        : loading && !pending ? N("loading") : N("computingStart")}
    </p>
  );
}

/** What the graph covers: the articles in it, out of how many, and what it left out. */
function Coverage({ graph }: { graph: NeighbourGraphInfo }) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const parts = [N(graph.scope === "relevant" ? "coverageRelevant" : "coverage")
    .replace("{n}", graph.n_articles.toLocaleString()).replace("{total}", graph.n_total.toLocaleString())];
  if (graph.n_without_embedding > 0) parts.push(N("coverageWithout").replace("{n}", graph.n_without_embedding.toLocaleString()));
  if (graph.n_beyond_cap > 0) {
    parts.push(N("coverageCap").replace("{n}", graph.n_beyond_cap.toLocaleString()).replace("{cap}", graph.cap.toLocaleString()));
  }
  return <p className="text-[11px] text-muted">{parts.join(" ")}</p>;
}

const sim = (x: number | null | undefined) => (x == null ? "" : x.toFixed(3));

/** The decisions written since the list was read (in it, or in the drawer over it), by
 *  article: a row shows its latest decision at once. */
type Decided = Record<number, string>;
function seen<A extends { id: number; status: string }>(a: A, decided: Decided): A {
  return decided[a.id] ? { ...a, status: decided[a.id] } : a;
}

// ── 1. Near-duplicates ───────────────────────────────────────────────────────────────

function DuplicatesView({ scenarioId, onShowNeighbours, onScreened, decided }: {
  scenarioId: string; onShowNeighbours: (id: number) => void; onScreened: OnScreened; decided: Decided;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const [min, setMin] = React.useState<number>(0.95);
  const r = useNeighbourRead<NeighbourDuplicates>(() => fetchNeighbourDuplicates(scenarioId, min), `${scenarioId}:${min}`);
  const decide = useAction(async (pair: DuplicatePair, decision: DuplicateDecision | "undecided", keep?: number) => {
    const out = await decideDuplicatePair(scenarioId, pair.a.id, pair.b.id, decision, keep);
    for (const [id, status] of Object.entries(out.statuses)) onScreened(Number(id), status);
    r.setData((prev) => {
      if (!prev) return prev;
      const was = prev.pairs.find((p) => p.a.id === pair.a.id && p.b.id === pair.b.id)?.decision ?? null;
      const delta = (was === null ? 0 : 1) - (out.decision === null ? 0 : 1);
      return {
        ...prev,
        n_undecided: prev.n_undecided + delta,
        n_decisions: prev.n_decisions - delta,
        pairs: prev.pairs.map((p) => (p.a.id === pair.a.id && p.b.id === pair.b.id ? {
          ...p, decision: out.decision, kept_id: out.kept_id,
          a: { ...p.a, status: out.statuses[String(p.a.id)] ?? p.a.status },
          b: { ...p.b, status: out.statuses[String(p.b.id)] ?? p.b.status },
        } : p)),
      };
    });
  });
  const exporting = useAction(async () => {
    const { blob, filename } = await exportDuplicateDecisions(scenarioId);
    downloadBlob(blob, filename);
  });
  const d = r.data;
  const key = (p: DuplicatePair) => `${p.a.id}-${p.b.id}`;
  const btn = (pressed: boolean) => `rounded-lg border px-2.5 py-1 text-[11px] font-medium transition disabled:opacity-40 ${pressed
    ? "border-brand-500/50 bg-brand-500/20 text-brand-200" : "border-white/10 bg-white/5 text-white/70 hover:bg-white/10 hover:text-white"}`;
  return (
    <div className="space-y-3">
      <p className="text-xs text-white/60">{N("duplicatesIntro").replace("{k}", String(K))}</p>
      <div className="flex flex-wrap items-center gap-2">
        <span id={`${scenarioId}-dup-min`} className="text-[11px] text-muted">{N("threshold")}</span>
        <div role="group" aria-labelledby={`${scenarioId}-dup-min`} className="flex gap-1">
          {DUPLICATE_THRESHOLDS.map((v) => (
            <button key={v} type="button" aria-pressed={min === v} onClick={() => setMin(v)} className={btn(min === v)}>
              {v.toFixed(2)}
            </button>
          ))}
        </div>
        {d && (
          <button type="button" disabled={exporting.busy || d.n_decisions === 0} onClick={() => void exporting.run()}
            className="ml-auto inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/70 hover:bg-white/10 hover:text-white transition disabled:opacity-40">
            <Download size={11} aria-hidden="true" />{N("exportDecisions").replace("{n}", d.n_decisions.toLocaleString())}
          </button>
        )}
      </div>
      {exporting.error && <ActionError className="block" error={N("exportFailed").replace("{reason}", exporting.error)} />}
      {!d ? <NotReady {...r} /> : (
        <div className={`space-y-3 ${r.loading ? "opacity-60" : ""}`}>
          {r.pending && <NotReady {...r} />}
          <Coverage graph={d.graph} />
          <p className="text-xs font-medium text-white/80">
            {N("pairsCount").replace("{n}", d.n_pairs.toLocaleString()).replace("{min}", d.min_similarity.toFixed(2))
              .replace("{undecided}", d.n_undecided.toLocaleString())}
          </p>
          {d.pairs.length === 0 ? <p className="text-xs text-muted">{N("noPairs").replace("{min}", d.min_similarity.toFixed(2))}</p> : (
            <ul className="space-y-3">
              {d.pairs.map((p) => (
                <li key={key(p)} className="space-y-2 rounded-2xl border border-white/8 bg-white/2 p-3">
                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono text-sky-300">
                      {N("similarity").replace("{s}", sim(p.similarity))}
                    </span>
                    {p.decision && (
                      <span className="rounded-full border border-brand-500/30 bg-brand-500/10 px-2 py-0.5 text-brand-300">
                        {t(`scenarioDetail.neighbours.decided.${p.decision}`).replace("{id}", articleRef(p.kept_id))}
                      </span>
                    )}
                  </div>
                  <div className="grid gap-2 md:grid-cols-2">
                    {[p.a, p.b].map((a) => (
                      <NeighbourArticleCard key={a.id} as="div" scenarioId={scenarioId} article={seen(a, decided)} screening={false}
                        onScreened={() => {}} onShowNeighbours={onShowNeighbours} />
                    ))}
                  </div>
                  <div role="group" aria-label={N("pairActions").replace("{a}", articleRef(p.a.id)).replace("{b}", articleRef(p.b.id))}
                    className="flex flex-wrap items-center gap-1.5">
                    {[[p.a.id, p.b.id], [p.b.id, p.a.id]].map(([keep, drop]) => (
                      <button key={keep} type="button" disabled={decide.busyOn(key(p))}
                        aria-pressed={p.decision === "same_record" && p.kept_id === keep}
                        title={N("sameRecordHint").replace(/\{keep\}/g, articleRef(keep)).replace(/\{drop\}/g, articleRef(drop))}
                        onClick={() => void decide.runOn(key(p), p, "same_record", keep)}
                        className={btn(p.decision === "same_record" && p.kept_id === keep)}>
                        <Copy size={11} className="mr-1 inline" aria-hidden="true" />
                        {N("sameRecordKeep").replace("{id}", articleRef(keep))}
                      </button>
                    ))}
                    <button type="button" disabled={decide.busyOn(key(p))} aria-pressed={p.decision === "companion"}
                      onClick={() => void decide.runOn(key(p), p, "companion")} className={btn(p.decision === "companion")}>
                      {N("companion")}
                    </button>
                    <button type="button" disabled={decide.busyOn(key(p))} aria-pressed={p.decision === "distinct"}
                      onClick={() => void decide.runOn(key(p), p, "distinct")} className={btn(p.decision === "distinct")}>
                      <Unlink size={11} className="mr-1 inline" aria-hidden="true" />{N("distinct")}
                    </button>
                    {p.decision && (
                      <button type="button" disabled={decide.busyOn(key(p))} onClick={() => void decide.runOn(key(p), p, "undecided")}
                        className="rounded-lg px-2 py-1 text-[11px] text-white/60 underline-offset-2 hover:text-white hover:underline">
                        {N("undo")}
                      </button>
                    )}
                    {decide.busyOn(key(p)) && <Loader2 size={12} className="animate-spin text-muted" aria-label={N("saving")} />}
                  </div>
                  <ActionError className="block" error={decide.errorOn(key(p)) && N("screenFailed").replace("{reason}", decide.errorOn(key(p)) ?? "")} />
                </li>
              ))}
            </ul>
          )}
          {d.pairs.length < d.n_pairs && (
            <p className="text-[11px] text-muted">{N("shownOf").replace("{shown}", d.pairs.length.toLocaleString()).replace("{total}", d.n_pairs.toLocaleString())}</p>
          )}
        </div>
      )}
    </div>
  );
}

// ── 2. Possibly missed papers ────────────────────────────────────────────────────────

function MissedView({ scenarioId, onShowNeighbours, onScreened, decided }: {
  scenarioId: string; onShowNeighbours: (id: number) => void; onScreened: OnScreened; decided: Decided;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const r = useNeighbourRead<NeighbourMissed>(() => fetchNeighbourMissed(scenarioId, LIST_LIMIT), `${scenarioId}:missed`);
  const d = r.data;
  return (
    <div className="space-y-3">
      <p className="text-xs text-white/60">{N("missedIntro").replace("{k}", String(K))}</p>
      {!d ? <NotReady {...r} /> : (
        <div className="space-y-3">
          {r.pending && <NotReady {...r} />}
          <Coverage graph={d.graph} />
          {d.targets.mode === "relevant" && (
            <p role="note" className="rounded-lg border border-gold-500/20 bg-gold-500/5 px-3 py-2 text-[11px] text-gold-300">
              {(d.targets.reason === "included_without_embedding" ? N("missedFallbackNoEmbedding") : N("missedFallbackNone"))
                .replace("{n}", d.targets.n_included.toLocaleString()).replace("{targets}", d.targets.n.toLocaleString())}
            </p>
          )}
          <p className="text-xs font-medium text-white/80">
            {N(d.targets.mode === "included" ? "missedCount" : "missedCountRelevant")
              .replace("{n}", d.candidates.length.toLocaleString()).replace("{linked}", d.n_linked.toLocaleString())
              .replace("{candidates}", d.n_candidates.toLocaleString()).replace("{targets}", d.targets.n.toLocaleString())}
          </p>
          {d.candidates.length === 0 ? <p className="text-xs text-muted">{N("noCandidates")}</p> : (
            <ol className="space-y-2">
              {d.candidates.map((c) => (
                <NeighbourArticleCard key={c.id} scenarioId={scenarioId} article={seen(c, decided)} onScreened={onScreened}
                  onShowNeighbours={onShowNeighbours}
                  metric={N("closeTo").replace("{s}", sim(c.similarity)).replace("{id}", articleRef(c.nearest.id))}
                  extra={<p className="truncate text-[11px] text-muted" title={c.nearest.title}>
                    {N("nearestTitle").replace("{id}", articleRef(c.nearest.id)).replace("{title}", c.nearest.title)}
                  </p>} />
              ))}
            </ol>
          )}
        </div>
      )}
    </div>
  );
}

// ── 3. Outliers ──────────────────────────────────────────────────────────────────────

function OutliersView({ scenarioId, onShowNeighbours, onScreened, decided }: {
  scenarioId: string; onShowNeighbours: (id: number) => void; onScreened: OnScreened; decided: Decided;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const r = useNeighbourRead<NeighbourOutliers>(() => fetchNeighbourOutliers(scenarioId, LIST_LIMIT), `${scenarioId}:outliers`);
  const d = r.data;
  return (
    <div className="space-y-3">
      <p className="text-xs text-white/60">{N("outliersIntro").replace("{k}", String(K))}</p>
      {!d ? <NotReady {...r} /> : (
        <div className="space-y-3">
          {r.pending && <NotReady {...r} />}
          <Coverage graph={d.graph} />
          {d.outliers.length === 0 ? <p className="text-xs text-muted">{N("noOutliers")}</p> : (
            <>
              <p className="text-xs font-medium text-white/80">
                {N("outliersCount").replace("{n}", d.n_scored.toLocaleString()).replace("{median}", sim(d.median_mean_similarity))}
              </p>
              <ol className="space-y-2">
                {d.outliers.map((o) => (
                  <NeighbourArticleCard key={o.id} scenarioId={scenarioId} article={seen(o, decided)} onScreened={onScreened}
                    onShowNeighbours={onShowNeighbours}
                    metric={N("meanSimilarity").replace("{s}", sim(o.mean_similarity))}
                    extra={o.nearest && (
                      <p className="truncate text-[11px] text-muted" title={o.nearest.title}>
                        {N("nearestRelevant").replace("{id}", articleRef(o.nearest.id)).replace("{s}", sim(o.nearest.similarity))
                          .replace("{title}", o.nearest.title)}
                      </p>
                    )} />
                ))}
              </ol>
            </>
          )}
        </div>
      )}
    </div>
  );
}

// ── 4. One article ───────────────────────────────────────────────────────────────────

function ArticleView({ scenarioId, onScreened }: { scenarioId: string; onScreened: OnScreened }) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const inputId = React.useId();
  const [draft, setDraft] = React.useState("");
  const [shown, setShown] = React.useState<number | null>(null);
  const [invalid, setInvalid] = React.useState(false);
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const id = parseArticleRef(draft) ?? (/^\s*\d+\s*$/.test(draft) ? Number(draft) : null);
    setInvalid(id === null);
    if (id !== null) setShown(id);
  };
  return (
    <div className="space-y-3">
      <p className="text-xs text-white/60">{N("articleIntro").replace("{k}", String(K))}</p>
      <form onSubmit={submit} className="flex flex-wrap items-end gap-2">
        <div>
          <label htmlFor={inputId} className="mb-1 block text-[10px] text-muted">{N("articleIdLabel")}</label>
          <input id={inputId} value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="LR12345"
            aria-invalid={invalid}
            className="w-40 rounded-lg border border-white/10 bg-white/5 px-2.5 py-1.5 font-mono text-xs text-white outline-none focus:border-brand-400" />
        </div>
        <button type="submit"
          className="rounded-lg border border-brand-500/30 bg-brand-500/10 px-3 py-1.5 text-xs font-medium text-brand-300 hover:bg-brand-500/20 transition">
          {N("articleShow")}
        </button>
      </form>
      {invalid && <p role="alert" className="text-[11px] text-rose-300">{N("articleIdInvalid")}</p>}
      {shown !== null && (
        <ArticleNeighboursPanel key={shown} scenarioId={scenarioId} articleId={shown} onScreened={onScreened}
          onNavigate={(id) => { setShown(id); setDraft(articleRef(id)); }} />
      )}
    </div>
  );
}

/** The Neighbours view of the Visualisation tab. */
export function NeighboursSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const [use, setUse] = React.useState<Use>("duplicates");
  const [drawer, setDrawer] = React.useState<number | null>(null);
  // Every decision written here, in a list or in the drawer, shown at once by every list.
  const [decided, setDecided] = React.useState<Decided>({});
  const onScreened: OnScreened = React.useCallback(
    (id: number, status: string) => setDecided((prev) => ({ ...prev, [id]: status })), []);
  const items = [
    { key: "duplicates" as const, label: N("tabDuplicates"), icon: <Copy size={12} /> },
    { key: "missed" as const, label: N("tabMissed"), icon: <SearchCheck size={12} /> },
    { key: "outliers" as const, label: N("tabOutliers"), icon: <Crosshair size={12} /> },
    { key: "article" as const, label: N("tabArticle"), icon: <Network size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SectionHeader icon={<Network size={16} className="text-brand-300" />} title={N("title")}
        subtitle={N("subtitle").replace("{k}", String(K))} />
      <SubTabs items={items} current={use} onSelect={setUse} label={N("tabs")} />
      {use === "duplicates" && <DuplicatesView scenarioId={scenarioId} onShowNeighbours={setDrawer} onScreened={onScreened} decided={decided} />}
      {use === "missed" && <MissedView scenarioId={scenarioId} onShowNeighbours={setDrawer} onScreened={onScreened} decided={decided} />}
      {use === "outliers" && <OutliersView scenarioId={scenarioId} onShowNeighbours={setDrawer} onScreened={onScreened} decided={decided} />}
      {use === "article" && <ArticleView scenarioId={scenarioId} onScreened={onScreened} />}
      {drawer !== null && (
        <ArticleNeighboursDrawer scenarioId={scenarioId} articleId={drawer} onClose={() => setDrawer(null)}
          onScreened={onScreened} />
      )}
    </div>
  );
}
