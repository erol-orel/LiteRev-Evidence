// The articles the review keeps that were retracted, questioned or corrected since they were
// published (api/notices.py). LiteRev excludes none of them: a reviewer does, with the reason
// "retracted", or keeps it and says why.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { fetchScenarioNotices, type ScenarioNotices } from "../../../lib/api";
import { DATE, formatDate } from "../../../lib/formatDate";
import { onApiWrite, urlNamesScenario } from "../../../lib/scenarioResource";
import { ArticleIdChip } from "../../ArticleIdChip";
import { NoticeBadge } from "./NoticeBadge";

export function NoticesPanel({ scenarioId, sayNone = false }: {
  scenarioId: string;
  /** Say it too when no article kept was retracted: a review reports that it looked. */
  sayNone?: boolean;
}) {
  const { t, lang } = useI18n();
  const s = (k: string) => t(`scenarioDetail.notices.${k}`);
  const [data, setData] = React.useState<{ for: string; got: ScenarioNotices } | null>(null);
  // A decision taken elsewhere on the page may drop an article from the list: read again two
  // seconds after the last of a run of writes, as the steps do.
  const [written, setWritten] = React.useState(0);
  React.useEffect(() => {
    let timer: number | undefined;
    const stop = onApiWrite(url => {
      if (!urlNamesScenario(url, scenarioId)) return;
      window.clearTimeout(timer);
      timer = window.setTimeout(() => setWritten(n => n + 1), 2000);
    });
    return () => { stop(); window.clearTimeout(timer); };
  }, [scenarioId]);
  React.useEffect(() => {
    let live = true;
    fetchScenarioNotices(scenarioId)
      .then(got => { if (live && Array.isArray(got?.articles)) setData({ for: scenarioId, got }); })
      .catch(() => { /* the marks on the articles themselves remain */ });
    return () => { live = false; };
  }, [scenarioId, written]);
  if (data?.for !== scenarioId) return null;
  const { articles, checked_at: checkedAt } = data.got;
  const serious = articles.filter(a => a.notice.kind !== "corrected");
  const corrected = articles.filter(a => a.notice.kind === "corrected");
  const day = checkedAt ? formatDate(checkedAt, lang, DATE) : null;
  const list = (rows: ScenarioNotices["articles"]) => (
    <ul className="space-y-1.5">
      {rows.map(a => (
        <li key={a.id} className="flex flex-wrap items-center gap-2 text-xs text-white/80">
          <ArticleIdChip id={a.id} />
          <NoticeBadge notice={a.notice} />
          <span className="min-w-0">{a.title}{a.year ? ` (${a.year})` : ""}</span>
        </li>
      ))}
    </ul>
  );
  if (serious.length === 0 && !sayNone) return null;
  return (
    <section data-testid="notices" aria-label={s("title")} className={serious.length > 0
      ? "space-y-2 rounded-2xl border border-rose-500/30 bg-rose-500/5 p-3" : "space-y-2"}>
      {serious.length > 0 ? (
        <>
          <h4 className="text-xs font-semibold text-rose-300">{s("title")} : {serious.length}</h4>
          <p className="max-w-3xl text-[11px] leading-5 text-white/75">{s("explain")}</p>
          {list(serious)}
        </>
      ) : (
        <p className="text-[11px] text-muted">{day ? s("none").replace("{date}", day) : s("notYet")}</p>
      )}
      {corrected.length > 0 && (
        <details>
          <summary className="cursor-pointer text-[11px] text-muted">{s("corrected")} : {corrected.length}</summary>
          <div className="pt-2">{list(corrected)}</div>
        </details>
      )}
    </section>
  );
}
