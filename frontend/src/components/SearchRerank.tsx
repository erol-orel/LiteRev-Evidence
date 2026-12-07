import { RefreshCw } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";

/** What the search page says of the cross-encoder (Cohere's rerank): a step of the progress
 *  panel and the tooltip of the score chip (lib/crossEncoder.ts), the notice of a ranking
 *  still being refined and an article's rerank score (here). Each says NOTHING while the
 *  cross-encoder is off (`on`, read from `/search/limits`): the scores already stored stay
 *  in the database, and a search page that announced a refinement nobody runs any more, or
 *  showed a score nothing computes any more, described a ranking that does not exist. While
 *  it is on, the page is as it was. */

export type SearchRerankState = "running" | "ready" | "lost" | null;

/** The ranking was still being refined when the list was shown: the order is provisional,
 *  then the refined one is ready to be read. Nothing while off. */
export function SearchRerankNotice({ on, state, onReload }: {
  on: boolean;
  state: SearchRerankState;
  /** Reads the list again in the refined order; absent, no button. */
  onReload?: () => void;
}) {
  const { t } = useI18n();
  if (!on || !state) return null;
  return (
    <p className="flex flex-wrap items-center gap-2 text-xs text-white/50">
      {state === "running" && <RefreshCw size={11} className="animate-spin" />}
      <span>{t(state === "running" ? "search.rerankRunning"
        : state === "ready" ? "search.rerankReady" : "jobs.lostContact")}</span>
      {state !== "running" && onReload && (
        <button type="button" className="text-brand-300 underline hover:text-brand-200" onClick={onReload}>
          {t("search.reloadList")}
        </button>
      )}
    </p>
  );
}

/** An article's rerank score, when it has one. Nothing while off, even for a score stored
 *  before the cross-encoder was switched off. */
export function SearchRerankChip({ on, score }: { on: boolean; score: number | null | undefined }) {
  const { t } = useI18n();
  if (!on || score == null) return null;
  return (
    <span className="rounded-full bg-violet-500/15 px-2 py-1 text-violet-300 border border-violet-500/25"
      title={t("search.rerankTooltip")}>
      ⊕ Rerank {score.toFixed(2)}
    </span>
  );
}
