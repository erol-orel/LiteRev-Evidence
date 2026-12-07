// Evidence L1 to L6: each question of the poster, the review that answers it, the version of
// its answer the forecast uses, its papers and its date; a changed answer (a new paper, a
// design generated again) is proposed, and waits for someone to accept or reject it: it never
// replaces the one in use alone.
import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { errorText, fetchUserScenarios, type UserScenario } from "../../lib/api";
import type { Question, QuestionId, QuestionVersion } from "../../lib/forecasts";
import { answerSummary, decideForecastProposal, fetchForecastQuestions, linkForecastQuestion,
  refreshForecastQuestions } from "../../lib/forecasts";
import { useFT } from "../../lib/forecastView";
import { formatDate } from "../../lib/formatDate";
import { useI18n } from "../../i18n/LanguageProvider";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";

function Answer({ v }: { v: QuestionVersion }) {
  const T = useFT();
  const { lang } = useI18n();
  const a = v.answer;
  const words = answerSummary(a);
  return (
    <div className="space-y-0.5">
      <p className="text-white/80">
        {T("evidence.version", { n: v.version, date: formatDate(v.made_at, lang, undefined, "-"),
          review: a.scenario_name ?? a.scenario_id })}
      </p>
      {a.part !== "papers" && (a.empty
        ? <p className="text-amber-300">{T("evidence.empty")}</p>
        : <p className="text-white/70">{words.join(" · ") || "-"}</p>)}
      <p className="text-muted">
        {T("evidence.papers", { relevant: a.relevant_papers, cited: a.cited_papers.length,
          last: formatDate(a.last_paper_at, lang, undefined, "-") })}
      </p>
    </div>
  );
}

function QuestionRow({ forecastId, q, reviews, canWrite, onChange }: { forecastId: string; q: Question;
  reviews: UserScenario[]; canWrite: boolean; onChange: (qs: Question[]) => void }) {
  const T = useFT();
  const link = useAction(async (sid: string | null) => onChange((await linkForecastQuestion(forecastId, q.question, sid)).questions));
  const decide = useAction(async (accept: boolean) => onChange((await decideForecastProposal(forecastId, q.question, accept)).questions));
  return (
    <li className="space-y-2 rounded-xl border border-white/10 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="rounded bg-brand-500/20 px-1.5 font-semibold text-brand-300">{q.question}</span>
        <h3 className="mr-auto font-semibold text-white/90">{T(`evidence.q.${q.question}`)}</h3>
        <span className="text-muted">{T("evidence.versions", { n: q.versions })}</span>
      </div>
      <label className="flex flex-wrap items-center gap-2">
        <span className="text-muted">{T("evidence.review")}</span>
        <select value={q.scenario?.id ?? ""} disabled={!canWrite || link.busy}
          onChange={(e) => void link.run(e.target.value || null)}
          className="max-w-full rounded border border-white/15 bg-[rgb(var(--surface))] px-2 py-1">
          <option value="">{T("evidence.noReview")}</option>
          {q.scenario && !reviews.some((r) => r.id === q.scenario?.id) && (
            <option value={q.scenario.id}>{q.scenario.name ?? q.scenario.id}</option>
          )}
          {reviews.map((r) => <option key={r.id} value={r.id}>{r.title}</option>)}
        </select>
        <ActionError error={link.error} />
      </label>
      {q.in_use ? <Answer v={q.in_use} /> : <p className="text-muted">{T("evidence.notAnswered")}</p>}
      {q.proposal && (
        <div className="space-y-1 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2">
          <p className="font-medium text-amber-300">{T("evidence.proposal")}</p>
          <Answer v={q.proposal} />
          {canWrite && (
            <div className="flex gap-2">
              <button type="button" disabled={decide.busy} onClick={() => void decide.run(true)}
                className="rounded bg-brand-500 px-2 py-1 font-medium text-onsolid hover:brightness-90 disabled:opacity-50">
                {T("evidence.accept")}
              </button>
              <button type="button" disabled={decide.busy} onClick={() => void decide.run(false)}
                className="rounded border border-white/15 px-2 py-1 hover:bg-white/5 disabled:opacity-50">
                {T("evidence.reject")}
              </button>
              <ActionError error={decide.error} />
            </div>
          )}
        </div>
      )}
    </li>
  );
}

export function EvidenceScreen({ forecastId, canWrite }: { forecastId: string; canWrite: boolean }) {
  const T = useFT();
  const [questions, setQuestions] = useState<Question[] | null>(null);
  const [reviews, setReviews] = useState<UserScenario[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    fetchForecastQuestions(forecastId).then((r) => setQuestions(r.questions), (e) => setError(errorText(e)));
  }, [forecastId]);
  useEffect(load, [load]);
  useEffect(() => { fetchUserScenarios().then(setReviews, () => setReviews([])); }, []);
  const refresh = useAction(async () => setQuestions((await refreshForecastQuestions(forecastId)).questions));
  return (
    <div className="space-y-3 text-[12px]">
      <p className="text-muted">{T("evidence.intro")}</p>
      {canWrite && (
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => void refresh.run()} disabled={refresh.busy}
            className="inline-flex items-center gap-1 rounded border border-white/15 px-2 py-1 hover:bg-white/5 disabled:opacity-50">
            <RefreshCw size={12} /> {T("evidence.refresh")}
          </button>
          <ActionError error={refresh.error} />
        </div>
      )}
      {error && <p className="text-rose-300">{error}</p>}
      {!questions && !error && <p className="text-muted">{T("loading")}</p>}
      {questions && (
        <ul className="space-y-3">
          {questions.map((q) => (
            <QuestionRow key={q.question as QuestionId} forecastId={forecastId} q={q} reviews={reviews}
              canWrite={canWrite} onChange={setQuestions} />
          ))}
        </ul>
      )}
    </div>
  );
}
