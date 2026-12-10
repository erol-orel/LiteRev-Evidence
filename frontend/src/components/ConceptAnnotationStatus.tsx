import React from "react";
import { Loader2, Sparkles } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { errorText, startConceptAnnotation } from "../lib/api";
import { useCanWrite, useIsReadOnly } from "../lib/access";
import type { ConceptGraphData } from "../lib/api";
import { ceilingSentence, pauseReasonText } from "../lib/llmPause";
import { conceptRequestSentence } from "../lib/conceptMap";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { CostHint } from "./CostHint";
import { useSpendConfirm } from "../lib/spendConfirm";

/** Where the concept annotation stands: how many relevant articles are not annotated yet, how many
 *  cannot be, and a button to run the pass. Reading the map never starts it: it is paid, and it
 *  used to start on every visit. */
export function ConceptAnnotationStatus({ scenarioId, data, onStarted }: {
  scenarioId: string; data: ConceptGraphData; onStarted: () => void;
}) {
  const { t, lang } = useI18n();
  const T = (k: string) => t(`scenarioDetail.knowledgeGraph.annotation.${k}`);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState<string | null>(null);
  // A user key annotates its own scenario; a read-only key reads the counts only.
  const mayWrite = useCanWrite();
  const confirmSpend = useSpendConfirm();
  const readOnly = useIsReadOnly();
  const missing = data.n_missing_concepts ?? 0;
  const unannotatable = data.n_unannotatable ?? 0;
  const givenUp = data.n_concepts_given_up ?? 0;
  // A request someone made is saved and resumes by itself: its sentence replaces the note on
  // the last pass, which only described this server process.
  const when = (iso: string) => formatDate(iso, lang, DATE_TIME);
  const requestLine = conceptRequestSentence(data.request, !!data.enriching,
    data.request?.remaining ?? missing, T, when);
  const paused = !data.enriching && !requestLine && data.annotation?.status === "paused";
  if (!missing && !unannotatable && !paused && !requestLine && !msg) return null;
  const canRun = mayWrite && !data.enriching;

  const run = async (retryGivenUp: boolean) => {
    const n = retryGivenUp ? givenUp + missing : missing;
    // Eight articles per call (api/knowledge_graph.py); asked only from CONFIRM_ABOVE_USD up.
    if (!confirmSpend([{ kind: "concepts", calls: Math.ceil(n / 8) }], T("confirm").replace("{n}", String(n)))) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await startConceptAnnotation(scenarioId, retryGivenUp);
      if (r.status === "no_llm") setMsg(T("noLlm"));
      // Paused with the request saved: it resumes by itself, and the map read again says when.
      else if (r.status === "paused" && !r.request) setMsg(T("paused").replace("{reason}", pauseReasonText(r.reason, t)));
      else onStarted();
    } catch (e) {
      setMsg(`${T("failed")} ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-xl border border-white/10 bg-white/3 px-3 py-2 text-xs text-white/55">
      {missing > 0 && <span>{T("missing").replace("{n}", String(missing))}</span>}
      {unannotatable > 0 && (
        <span>
          {T("unannotatable").replace("{n}", String(unannotatable))
            .replace("{given_up}", String(givenUp)).replace("{no_text}", String(data.n_without_text ?? 0))}
        </span>
      )}
      {requestLine && <span className="text-amber-300/80">{requestLine}</span>}
      {paused && (
        <span className="text-amber-300/80">
          {ceilingSentence(data.annotation?.reason, t, "scenarioDetail.knowledgeGraph.annotation.lastPausedCeiling")
            ?? T("lastPaused").replace("{reason}", pauseReasonText(data.annotation?.reason, t))}
        </span>
      )}
      {canRun && missing > 0 && (
        <button type="button" disabled={busy} onClick={() => run(false)}
          className="flex items-center gap-1.5 rounded-lg border border-brand-500/40 bg-brand-500/15 px-2.5 py-1 text-[11px] font-medium text-brand-300 hover:bg-brand-500/25 transition disabled:opacity-50">
          {busy ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
          {T("run").replace("{n}", String(missing))}
        </button>
      )}
      {/* One call per batch of eight articles. */}
      {canRun && missing > 0 && <CostHint kind="concepts" calls={Math.ceil(missing / 8)} />}
      {canRun && givenUp > 0 && (
        <button type="button" disabled={busy} onClick={() => run(true)} className="text-[11px] underline text-brand-300 hover:text-brand-200 disabled:opacity-50">
          {T("retry")}
        </button>
      )}
      {readOnly && missing > 0 && <span className="text-faint">{T("needsKey")}</span>}
      {msg && <span className="text-rose-300">{msg}</span>}
    </div>
  );
}
