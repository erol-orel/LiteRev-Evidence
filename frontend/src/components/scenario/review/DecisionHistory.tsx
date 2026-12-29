// How one record was decided: every decision and vote, what it replaced, when, by whom and how.
import React from "react";
import { History } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { tOr } from "../../../i18n/tOr";
import { DATE_TIME, formatDate } from "../../../lib/formatDate";
import { actorLabel } from "../../../lib/actor";
import { errorText, fetchDecisionHistory, type DecisionEvent } from "../../../lib/api";

const REASONS: Record<string, string> = {
  "wrong-population": "reasonWrongPopulation", "wrong-intervention": "reasonWrongIntervention",
  "wrong-outcome": "reasonWrongOutcome", "no-fulltext": "reasonNoFulltext",
  retracted: "reasonRetracted", duplicate: "reasonDuplicate", other: "reasonOther",
};

/** Read when it is opened, and again when the record's decision changes under it. */
export function DecisionHistory({ scenarioId, articleId, status }: {
  scenarioId: string; articleId: number; status: string;
}) {
  const { t, lang } = useI18n();
  const h = (k: string) => t(`scenarioDetail.history.${k}`);
  const [open, setOpen] = React.useState(false);
  const [events, setEvents] = React.useState<DecisionEvent[] | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  React.useEffect(() => {
    if (!open) return;
    let live = true;
    fetchDecisionHistory(scenarioId, articleId)
      .then(e => { if (live) { setEvents(e); setError(null); } })
      .catch(e => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [open, scenarioId, articleId, status]);
  const said = (s: string | null) => h(`status.${s === "included" || s === "excluded" ? s : "pending"}`);
  const reasonOf = (r: string) => {
    const [code, ...rest] = r.split(":");
    const label = REASONS[code] ? t(`scenarioDetail.articleRow.${REASONS[code]}`)
      : tOr(t, `scenarioDetail.fullText.reasons.${code}`, code);
    return rest.length ? `${label}: ${rest.join(":").trim()}` : label;
  };
  return (
    <div className="space-y-2">
      <button type="button" aria-expanded={open} onClick={() => setOpen(o => !o)}
        className="inline-flex items-center gap-1 text-[11px] text-brand-300 underline underline-offset-2 hover:text-brand-200">
        <History size={11} /> {h(open ? "hide" : "show")}
      </button>
      {open && error && <p role="alert" className="text-[11px] text-rose-300">{error}</p>}
      {open && !error && events?.length === 0 && <p className="text-[11px] text-muted">{h("empty")}</p>}
      {open && !error && !!events?.length && (
        <ol className="space-y-1.5" data-testid="decision-history">
          {events.map(e => (
            <li key={e.id} className="text-[11px] leading-5 text-white/75">
              <span className="text-muted">{formatDate(e.at, lang, DATE_TIME)}</span>
              {" · "}{tOr(t, `scenarioDetail.history.stage.${e.stage}`, e.stage)}{" : "}
              {e.stage === "text" ? h("supplied") : <span className={e.to_status === "included" ? "text-brand-300" : e.to_status === "excluded" ? "text-rose-300" : "text-white/75"}>
                {said(e.to_status)}
              </span>}
              {(e.from_status === "included" || e.from_status === "excluded") && e.from_status !== e.to_status
                && ` (${h("before").replace("{status}", said(e.from_status))})`}
              {e.reason && ` · ${reasonOf(e.reason)}`}
              {e.notes && ` · ${e.notes}`}
              {actorLabel(t, e.by_name) && ` · ${actorLabel(t, e.by_name)}`}
              {e.via && <span className="text-muted">{` · ${tOr(t, `scenarioDetail.history.via.${e.via}`, e.via)}`}</span>}
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
