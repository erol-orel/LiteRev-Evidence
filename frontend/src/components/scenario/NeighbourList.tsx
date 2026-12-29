// The pieces the Neighbours view and the corpus rows share (api/neighbours.py): an article
// as a neighbour list shows it, with its decision and the screening buttons of the corpus
// tab, and the nearest neighbours of one article, inline or in a drawer.
import React from "react";
import { ArrowLeft, CheckCircle2, ExternalLink, Loader2, Network, X, XCircle } from "lucide-react";
import { useI18n } from "../../i18n/LanguageProvider";
import { useCanWrite } from "../../lib/access";
import {
  errorText, fetchArticleNeighbours, screenArticle, type ArticleNeighbours, type NeighbourArticle,
} from "../../lib/api";
import { useAction } from "../../lib/useAction";
import { useEscape } from "../../lib/useEscape";
import { articleRef } from "../../lib/articleId";
import { ActionError } from "../ActionError";
import { ArticleIdChip } from "../ArticleIdChip";
import { Backdrop } from "../Backdrop";

/** A decision written from a neighbour list: the list shows it at once, and the corpus
 *  list behind it follows. */
export type OnScreened = (id: number, status: string) => void;

/** The exclusion reasons of the corpus tab's article row, in its order, with its labels. */
const EXCLUSION_REASONS = [
  ["wrong-population", "reasonWrongPopulation"],
  ["wrong-intervention", "reasonWrongIntervention"],
  ["wrong-outcome", "reasonWrongOutcome"],
  ["no-fulltext", "reasonNoFulltext"],
  ["duplicate", "reasonDuplicate"], ["retracted", "reasonRetracted"],
  ["other", "reasonOther"],
] as const;

const STATUS_CHIP: Record<string, string> = {
  included: "bg-brand-500/20 text-brand-300 border border-brand-500/30",
  excluded: "bg-rose-500/20 text-rose-300 border border-rose-500/30",
  pending: "bg-gold-500/10 text-gold-400 border border-gold-500/20",
};

export function StatusChip({ status }: { status: string }) {
  const { t } = useI18n();
  const label = {
    included: t("scenarioDetail.articleRow.statusIncluded"),
    excluded: t("scenarioDetail.articleRow.statusExcluded"),
    pending: t("scenarioDetail.articleRow.statusPending"),
  }[status] ?? status;
  return (
    <span className={`rounded-full px-2 py-0.5 text-[9px] font-medium ${STATUS_CHIP[status] ?? "bg-white/5 text-white/50 border border-white/10"}`}>
      {label}
    </span>
  );
}

/** Include, exclude (with a reason, as in the corpus tab) or back to pending: the corpus
 *  tab's screening route, one article at a time. */
export function ScreeningButtons({ scenarioId, article, onScreened }: {
  scenarioId: string; article: NeighbourArticle; onScreened: OnScreened;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const [picking, setPicking] = React.useState(false);
  const reasonsId = React.useId();
  const act = useAction(async (status: "included" | "excluded" | "pending", reason?: string) => {
    await screenArticle(scenarioId, article.id, status, reason);
    onScreened(article.id, status);
  });
  // A key that only reads is not shown a decision it would be refused.
  const mayWrite = useCanWrite();
  if (!mayWrite) return null;
  const base = "flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition disabled:opacity-40";
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        <button type="button" disabled={act.busy} aria-pressed={article.status === "included"}
          onClick={() => { setPicking(false); void act.run("included"); }}
          className={`${base} ${article.status === "included"
            ? "border-brand-500/50 bg-brand-500/20 text-brand-200"
            : "border-brand-500/30 bg-brand-500/10 text-brand-300 hover:bg-brand-500/20"}`}>
          <CheckCircle2 size={11} />{N("include")}
        </button>
        <button type="button" disabled={act.busy} aria-pressed={article.status === "excluded"}
          aria-expanded={picking} aria-controls={picking ? reasonsId : undefined}
          onClick={() => setPicking((p) => !p)}
          className={`${base} ${article.status === "excluded"
            ? "border-rose-500/50 bg-rose-500/20 text-rose-200"
            : "border-rose-500/30 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"}`}>
          <XCircle size={11} />{N("exclude")}
        </button>
        <button type="button" disabled={act.busy} aria-pressed={article.status === "pending"}
          onClick={() => { setPicking(false); void act.run("pending"); }}
          className={`${base} ${article.status === "pending"
            ? "border-gold-500/30 bg-gold-500/15 text-gold-300"
            : "border-white/10 bg-white/5 text-white/60 hover:bg-white/10"}`}>
          {N("pending")}
        </button>
        {act.busy && <Loader2 size={12} className="animate-spin text-muted" aria-label={N("saving")} />}
      </div>
      {picking && (
        <div id={reasonsId} role="group" aria-label={N("excludeWhy").replace("{title}", article.title)}
          className="flex flex-wrap items-center gap-1">
          {EXCLUSION_REASONS.map(([value, key]) => (
            <button key={value} type="button" disabled={act.busy}
              onClick={() => { setPicking(false); void act.run("excluded", value); }}
              className="rounded-md border border-rose-500/20 bg-rose-500/5 px-2 py-0.5 text-[10px] text-rose-300 hover:bg-rose-500/15 transition">
              {t(`scenarioDetail.articleRow.${key}`)}
            </button>
          ))}
          <button type="button" onClick={() => setPicking(false)}
            className="rounded-md border border-white/10 px-2 py-0.5 text-[10px] text-white/60 hover:text-white transition">
            {N("cancel")}
          </button>
        </div>
      )}
      {act.error && <ActionError className="block" error={N("screenFailed").replace("{reason}", act.error)} />}
    </div>
  );
}

/** An article of a neighbour list: its ID, year, decision, side of the threshold, the
 *  figure the list ranks it by (`metric`), its title and journal, its DOI and PubMed links,
 *  the screening buttons and the way to its own neighbours. */
export function NeighbourArticleCard({
  scenarioId, article, metric, extra, onScreened, onShowNeighbours, screening = true, as = "li",
}: {
  scenarioId: string;
  article: NeighbourArticle;
  metric?: React.ReactNode;
  extra?: React.ReactNode;
  onScreened: OnScreened;
  onShowNeighbours?: (id: number) => void;
  screening?: boolean;
  as?: "li" | "div";
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const Tag = as;
  return (
    <Tag className={`rounded-xl border p-3 space-y-2 ${article.status === "excluded"
      ? "border-rose-500/15 bg-rose-500/3" : article.status === "included"
        ? "border-brand-500/20 bg-brand-500/3" : "border-white/8 bg-white/3"}`}>
      <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
        <ArticleIdChip id={article.id} />
        {article.year && <span className="font-mono text-faint">{article.year}</span>}
        <StatusChip status={article.status} />
        <span className={`rounded-full border px-2 py-0.5 text-[9px] ${article.relevant
          ? "border-brand-500/20 text-brand-300" : "border-white/10 text-faint"}`}>
          {article.relevant ? N("relevant") : N("notRelevant")}
        </span>
        {metric != null && (
          <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 font-mono text-[10px] text-sky-300">
            {metric}
          </span>
        )}
      </div>
      <p className="text-sm font-semibold leading-5 text-white">{article.title}</p>
      {article.journal && <p className="text-[11px] text-faint">{article.journal}</p>}
      {extra}
      <div className="flex flex-wrap items-center gap-3 text-[11px]">
        {article.doi && (
          <a href={`https://doi.org/${article.doi}`} target="_blank" rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-brand-400 hover:underline">
            DOI {article.doi} <ExternalLink size={10} aria-hidden="true" />
          </a>
        )}
        {article.pmid && (
          <a href={`https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(article.pmid)}/`} target="_blank"
            rel="noopener noreferrer" className="inline-flex items-center gap-1 text-brand-400 hover:underline">
            PubMed {article.pmid} <ExternalLink size={10} aria-hidden="true" />
          </a>
        )}
        {!article.doi && !article.pmid && article.url && (
          <a href={article.url} target="_blank" rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-brand-400 hover:underline">
            {N("link")} <ExternalLink size={10} aria-hidden="true" />
          </a>
        )}
        {onShowNeighbours && (
          <button type="button" onClick={() => onShowNeighbours(article.id)}
            aria-label={N("showNeighboursOf").replace("{title}", article.title)}
            className="inline-flex items-center gap-1 rounded-md border border-white/10 px-2 py-0.5 text-white/60 hover:text-white hover:bg-white/8 transition">
            <Network size={11} aria-hidden="true" />{N("showNeighbours")}
          </button>
        )}
      </div>
      {screening && <ScreeningButtons scenarioId={scenarioId} article={article} onScreened={onScreened} />}
    </Tag>
  );
}

/** The article and its nearest neighbours, computed by the server over every article of the
 *  scenario. `onNavigate` opens the neighbours of a neighbour. */
export function ArticleNeighboursPanel({ scenarioId, articleId, onScreened, onNavigate }: {
  scenarioId: string; articleId: number; onScreened?: OnScreened; onNavigate?: (id: number) => void;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const [data, setData] = React.useState<ArticleNeighbours | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [attempt, setAttempt] = React.useState(0);
  React.useEffect(() => {
    let alive = true;
    setError(null);
    setData(null);
    fetchArticleNeighbours(scenarioId, articleId)
      .then((d) => { if (alive) setData(d); })
      .catch((e: unknown) => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId, articleId, attempt]);

  const screened: OnScreened = (id, status) => {
    setData((prev) => prev && {
      ...prev,
      article: prev.article.id === id ? { ...prev.article, status } : prev.article,
      neighbours: prev.neighbours.map((n) => (n.id === id ? { ...n, status } : n)),
    });
    onScreened?.(id, status);
  };

  if (error) {
    return (
      <div className="space-y-2">
        <p role="alert" className="text-xs text-rose-300">{N("failed").replace("{error}", error)}</p>
        <button type="button" onClick={() => setAttempt((a) => a + 1)}
          className="rounded-lg border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition">
          {N("retry")}
        </button>
      </div>
    );
  }
  if (!data) {
    return <p className="flex items-center gap-2 text-xs text-muted"><Loader2 size={12} className="animate-spin" />{N("loading")}</p>;
  }
  return (
    <div className="space-y-3">
      <NeighbourArticleCard as="div" scenarioId={scenarioId} article={data.article} onScreened={screened} />
      {data.no_embedding ? (
        <p className="text-xs text-muted">{N("noEmbedding")}</p>
      ) : (
        <>
          <p className="text-[11px] text-muted">
            {N("comparedWith").replace("{n}", data.n_compared.toLocaleString())
              .replace("{without}", data.n_without_embedding.toLocaleString())}
          </p>
          {data.neighbours.length === 0 ? (
            <p className="text-xs text-muted">{N("noNeighbours")}</p>
          ) : (
            <ol className="space-y-2" aria-label={N("neighboursOf").replace("{id}", articleRef(data.article.id))}>
              {data.neighbours.map((n) => (
                <NeighbourArticleCard key={n.id} scenarioId={scenarioId} article={n} onScreened={screened}
                  onShowNeighbours={onNavigate}
                  metric={N("similarity").replace("{s}", n.similarity.toFixed(3))} />
              ))}
            </ol>
          )}
        </>
      )}
    </div>
  );
}

/** The nearest neighbours of one article, in a drawer: from a corpus row ("Neighbours") or
 *  from any neighbour list. A neighbour's own neighbours open in the same drawer, and Back
 *  returns to the article before. Escape or the close button closes it. */
export function ArticleNeighboursDrawer({ scenarioId, articleId, onClose, onScreened }: {
  scenarioId: string; articleId: number; onClose: () => void; onScreened?: OnScreened;
}) {
  const { t } = useI18n();
  const N = (k: string) => t(`scenarioDetail.neighbours.${k}`);
  const [trail, setTrail] = React.useState<number[]>([articleId]);
  const titleId = React.useId();
  const closeRef = React.useRef<HTMLButtonElement>(null);
  React.useEffect(() => { setTrail([articleId]); }, [articleId]);
  React.useEffect(() => { closeRef.current?.focus(); }, []);
  useEscape(true, onClose);
  const current = trail[trail.length - 1];
  return (
    <Backdrop onClose={onClose} className="fixed inset-0 z-50 flex justify-end bg-black/50">
      <aside role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="flex h-full w-full max-w-[640px] flex-col border-l border-white/10 bg-[rgb(var(--surface))] shadow-2xl">
        <header className="flex items-start justify-between gap-3 border-b border-white/10 px-4 py-3">
          <div className="flex min-w-0 items-center gap-2">
            {trail.length > 1 && (
              <button type="button" onClick={() => setTrail((s) => s.slice(0, -1))} aria-label={N("back")}
                className="rounded-lg border border-white/10 p-1.5 text-white/60 hover:bg-white/10 hover:text-white transition">
                <ArrowLeft size={14} />
              </button>
            )}
            <h3 id={titleId} className="text-xs font-semibold uppercase tracking-wider text-white">
              {N("drawerTitle").replace("{id}", articleRef(current))}
            </h3>
          </div>
          <button ref={closeRef} type="button" onClick={onClose} aria-label={N("close")}
            className="rounded-lg border border-white/10 p-1.5 text-white/60 hover:bg-white/10 hover:text-white transition">
            <X size={14} />
          </button>
        </header>
        <div className="flex-1 overflow-y-auto px-4 py-4">
          <ArticleNeighboursPanel key={current} scenarioId={scenarioId} articleId={current} onScreened={onScreened}
            onNavigate={(id) => setTrail((s) => (s[s.length - 1] === id ? s : [...s, id]))} />
        </div>
      </aside>
    </Backdrop>
  );
}
