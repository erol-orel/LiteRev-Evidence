import React from "react";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, Download, Quote } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import {
  errorText, fetchAnalysisSettings, fetchRiskOfBias, riskOfBiasExportUrl, runRiskOfBias,
  saveAnalysisSettings, saveRiskOfBias,
} from "../lib/api";
import { pollJob } from "../lib/poll";
import { useCanWrite } from "../lib/access";
import { articleRef } from "../lib/articleId";
import type { AnalysisSettings, RobAssessment, RobQuestionKind, RobStudy, RobTool, RobView } from "../lib/api";

/** The colour of a judgement, as a traffic light reads: green low, amber in between, rose high,
 *  grey where the tool could not judge. Hues only, so both themes flip them (CLAUDE.md). */
const TONE: Record<string, string> = {
  low: "text-emerald-400", some_concerns: "text-amber-400", moderate: "text-amber-400",
  high: "text-rose-400", serious: "text-rose-400", critical: "text-rose-400", ni: "text-muted",
};

function tone(j: string | null | undefined): string {
  return (j && TONE[j]) || "text-muted";
}

/** The label of a judgement or an answer in the tool's own words, in the reader's language. */
function labelOf(list: { key: string; label: string }[] | undefined, key: string | null | undefined): string {
  return (key && list?.find((x) => x.key === key)?.label) || (key ?? "");
}

function studyName(s: RobStudy): string {
  const title = (s.title || "").trim();
  return `${title ? (title.length > 90 ? title.slice(0, 88) + "..." : title) : "?"} [${articleRef(s.article_id)}]`;
}

/** One study opened: every domain of its tool, every signalling question with the answer, the
 *  justification and the quote, and what the reviewer may change. The overall judgement is the
 *  tool's own; a reviewer who disagrees overrides it and says why, beside it, never in its place. */
function StudyDetail({ study, tool, canWrite, onSave, busy }: {
  study: RobStudy; tool: RobTool | undefined; canWrite: boolean; busy: boolean;
  onSave: (body: Parameters<typeof saveRiskOfBias>[2]) => void;
}) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.riskOfBias.${k}`);
  const a: RobAssessment | null = study.assessment;
  const [reason, setReason] = React.useState(a?.override_reason || "");
  if (!tool) return <p className="text-[11px] text-muted">{study.why}</p>;
  return (
    <div className="space-y-3 border-t border-white/10 pt-3">
      {tool.domains.map((d) => {
        const dj = a?.domains?.[d.key];
        const answers = a?.answers?.[d.key] || {};
        return (
          <div key={d.key} className="rounded-lg bg-white/[0.03] p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] font-semibold">{d.label}</span>
              <div className="flex items-center gap-2">
                <select
                  className="rounded border border-white/10 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-[10px]"
                  value={dj?.judgement || ""} disabled={!canWrite || busy}
                  aria-label={`${d.label}: ${T("judgement")}`}
                  onChange={(e) => onSave({ tool: tool.key, domains: { [d.key]: { judgement: e.target.value } } })}
                >
                  <option value="">{T("notJudged")}</option>
                  {tool.judgements.map((j) => <option key={j.key} value={j.key}>{j.label}</option>)}
                </select>
                {dj?.validated
                  ? <CheckCircle2 size={12} className="text-emerald-400" aria-label={T("validated")} />
                  : dj && <span className="text-[9px] text-muted">{T("proposedByModel")}</span>}
              </div>
            </div>
            {dj?.justification && <p className="text-[10px] leading-4 text-white/60">{dj.justification}</p>}
            <ul className="space-y-1.5">
              {d.questions.map((q) => {
                const ans = answers[q.key];
                return (
                  <li key={q.key} className="text-[10px] leading-4">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <span className="max-w-[70%] text-white/70">{q.label}</span>
                      <select
                        className="rounded border border-white/10 bg-[rgb(var(--surface))] px-1 py-0.5 text-[10px]"
                        value={ans?.answer || ""} disabled={!canWrite || busy} aria-label={q.label}
                        onChange={(e) => onSave({ tool: tool.key, answers: { [d.key]: { [q.key]: { answer: e.target.value } } } })}
                      >
                        <option value="">{T("noAnswer")}</option>
                        {tool.answers.map((x) => <option key={x.key} value={x.key}>{x.label}</option>)}
                      </select>
                    </div>
                    {ans?.justification && <p className="text-white/50">{ans.justification}</p>}
                    {ans?.quote && (
                      <p className={`flex items-start gap-1 ${ans.quote_verified === false ? "text-amber-400" : "text-muted"}`}>
                        <Quote size={9} className="mt-0.5 shrink-0" />
                        <span>
                          {ans.quote}
                          {ans.quote_verified === false && ` · ${T("quoteNotFound")}`}
                        </span>
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
      <div className="rounded-lg bg-white/[0.03] p-3 space-y-2">
        <p className="text-[10px] leading-4 text-white/60">
          <span className="font-semibold">{T("computed")}: </span>
          <span className={tone(a?.computed?.overall)}>{labelOf(tool.judgements, a?.computed?.overall) || T("notJudged")}</span>
          {a?.computed?.rule && <span className="text-muted"> · {a.computed.rule}</span>}
          {a?.computed?.stars != null && <span className="text-muted"> · {a.computed.stars} / {a.computed.max_stars}</span>}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <label className="text-[10px] text-muted" htmlFor={`ov-${study.article_id}`}>{T("override")}</label>
          <select id={`ov-${study.article_id}`} disabled={!canWrite || busy} value={a?.override || ""}
            className="rounded border border-white/10 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-[10px]"
            onChange={(e) => onSave({ tool: tool.key, override: e.target.value || null, override_reason: reason })}
          >
            <option value="">{T("noOverride")}</option>
            {tool.judgements.map((j) => <option key={j.key} value={j.key}>{j.label}</option>)}
          </select>
          <input
            className="min-w-[14rem] flex-1 rounded border border-white/10 bg-[rgb(var(--surface))] px-2 py-0.5 text-[10px]"
            placeholder={T("overrideReason")} value={reason} disabled={!canWrite || busy}
            aria-label={T("overrideReason")} onChange={(e) => setReason(e.target.value)}
          />
        </div>
        <p className="text-[9px] leading-4 text-muted">{T("overrideNote")}</p>
        {canWrite && a && (
          <button type="button" className="text-[10px] text-white/50 underline" disabled={busy}
            onClick={() => onSave({ reset: true })}>{T("readAgain")}</button>
        )}
      </div>
    </div>
  );
}

/** The risk of bias of every included study: which tool appraises it and why, what the model
 *  proposed with a quote per answer, and the reviewer's judgement, which is the one that counts.
 *  The pooled estimates never weigh a study by it: they drop the high-risk ones in a sensitivity
 *  analysis (audit extraction_rob-1, analysis_synthesis-6). */
export function RiskOfBiasPanel({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.riskOfBias.${k}`);
  const canWrite = useCanWrite();
  const [view, setView] = React.useState<RobView | null>(null);
  const [settings, setSettings] = React.useState<AnalysisSettings | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [open, setOpen] = React.useState<number | null>(null);
  const [busy, setBusy] = React.useState(false);

  const load = React.useCallback(async () => {
    try {
      setView(await fetchRiskOfBias(scenarioId));
      setError(null);
    } catch (e) { setError(errorText(e)); }
  }, [scenarioId]);

  React.useEffect(() => { void load(); }, [load]);
  React.useEffect(() => {
    void (async () => {
      try { setSettings((await fetchAnalysisSettings(scenarioId)).settings); } catch { /* the defaults serve */ }
    })();
  }, [scenarioId]);
  // While a pass is reading, the table fills itself, on the app's one poller (WP-23: no
  // loop of its own beside `pollJob`).
  const running = Boolean(view?.running);
  React.useEffect(() => {
    if (!running) return undefined;
    const h = pollJob({ read: () => fetchRiskOfBias(scenarioId), running: (v) => Boolean(v.running),
                        onStatus: setView, intervalMs: 5000 });
    void h.promise.then(() => { void load(); });
    return () => h.cancel();
  }, [running, scenarioId, load]);

  const tools = new Map((view?.tools || []).map((x) => [x.key, x]));
  const kind: RobQuestionKind = (settings?.rob_question_kind as RobQuestionKind) || view?.settings?.question_kind || "exposure";

  async function saveSettings(next: { kind?: RobQuestionKind; nos?: boolean }) {
    if (!settings) return;
    setBusy(true);
    try {
      const out = await saveAnalysisSettings(scenarioId, {
        reviewedOnly: settings.reviewed_only, verifiedOnly: settings.verified_only,
        splitDisease: settings.split_disease, minStudies: settings.min_studies,
        robQuestionKind: next.kind ?? kind,
        robPreferNos: next.nos ?? Boolean(settings.rob_prefer_nos),
      });
      setSettings(out.settings);
      await load();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  async function save(articleId: number, body: Parameters<typeof saveRiskOfBias>[2]) {
    setBusy(true);
    try {
      await saveRiskOfBias(scenarioId, articleId, body);
      await load();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  async function run() {
    setBusy(true);
    try {
      await runRiskOfBias(scenarioId);
      await load();
    } catch (e) { setError(errorText(e)); } finally { setBusy(false); }
  }

  if (!view) {
    return <p className="text-[11px] text-muted" data-testid="rob-panel">{error || T("loading")}</p>;
  }
  return (
    <section className="space-y-3" data-testid="rob-panel">
      <p className="max-w-3xl text-[11px] leading-5 text-muted">{T("intro")}</p>
      {error && (
        <p className="flex items-center gap-1 text-[11px] text-rose-400">
          <AlertTriangle size={12} />{error}
        </p>
      )}

      <div className="flex flex-wrap items-center gap-3 rounded-lg bg-white/[0.03] p-3 text-[11px]">
        <label htmlFor="rob-kind" className="text-muted">{T("questionKind")}</label>
        <select id="rob-kind" value={kind} disabled={!canWrite || busy}
          className="rounded border border-white/10 bg-[rgb(var(--surface))] px-1.5 py-0.5 text-[11px]"
          onChange={(e) => void saveSettings({ kind: e.target.value as RobQuestionKind })}
        >
          <option value="intervention">{T("kind.intervention")}</option>
          <option value="exposure">{T("kind.exposure")}</option>
          <option value="prevalence">{T("kind.prevalence")}</option>
        </select>
        <label className="flex items-center gap-1 text-muted">
          <input type="checkbox" checked={Boolean(settings?.rob_prefer_nos ?? view.settings?.prefer_nos)}
            disabled={!canWrite || busy} onChange={(e) => void saveSettings({ nos: e.target.checked })} />
          {T("preferNos")}
        </label>
        <span className="text-muted">
          {T("counts")
            .replace("{judged}", String(view.n_validated ?? 0))
            .replace("{proposed}", String(view.n_proposed ?? 0))
            .replace("{n}", String(view.n_with_tool ?? 0))
            .replace("{noTool}", String(view.n_no_tool ?? 0))}
        </span>
        <div className="ml-auto flex items-center gap-2">
          {canWrite && (
            <button type="button" onClick={() => void run()} disabled={busy || view.running || !view.n_pending}
              className="rounded border border-white/10 px-2 py-1 text-[11px] disabled:opacity-40">
              {view.running ? T("reading") : T("run").replace("{n}", String(view.n_pending ?? 0))}
            </button>
          )}
          <a href={riskOfBiasExportUrl(scenarioId)} className="flex items-center gap-1 text-[11px] text-white/60 underline">
            <Download size={12} />{T("export")}
          </a>
        </div>
      </div>
      {view.request?.stop && !view.request.gave_up && (
        <p className="text-[10px] text-amber-400">{T("willResume")}{view.request.reason ? ` · ${view.request.reason}` : ""}</p>
      )}

      <ul className="space-y-1.5">
        {view.studies.map((s) => {
          const a = s.assessment;
          const tool = s.tool ? tools.get(s.tool) : undefined;
          const isOpen = open === s.article_id;
          return (
            <li key={s.article_id} className="rounded-lg bg-white/5 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <button type="button" className="flex items-center gap-1 text-left text-[11px]"
                  onClick={() => setOpen(isOpen ? null : s.article_id)} aria-expanded={isOpen}>
                  {isOpen ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                  <span>{studyName(s)}</span>
                </button>
                <div className="flex items-center gap-2 text-[10px]">
                  <span className="text-muted">{tool ? tool.name : T("noTool")}</span>
                  <span className={tone(a?.overall)}>
                    {a?.overall ? labelOf(tool?.judgements, a.overall) : T(s.status === "no_tool" ? "notAppraised" : "pending")}
                  </span>
                  {a?.overall_is_override && <span className="text-muted">{T("byReviewer")}</span>}
                  {a?.status === "proposed" && <span className="text-amber-400">{T("awaitsAReader")}</span>}
                </div>
              </div>
              {!tool && <p className="mt-1 text-[10px] leading-4 text-muted">{s.why}</p>}
              {isOpen && (
                <StudyDetail study={s} tool={tool} canWrite={canWrite} busy={busy}
                  onSave={(body) => void save(s.article_id, body)} />
              )}
            </li>
          );
        })}
      </ul>
      {!view.studies.length && <p className="text-[11px] text-muted">{T("noStudy")}</p>}
    </section>
  );
}
