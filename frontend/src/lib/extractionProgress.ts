import type { CorpusCounts, ExtractionFailureKind, ExtractionStatus } from "./api";
import { costCeilingOf } from "./llmPause";

/** The kinds of a failed call, in the order the panel lists them (api/extraction.FAILURE_KINDS). */
export const FAILURE_KINDS: readonly ExtractionFailureKind[] = [
  "timeout", "cut_off", "unavailable", "declined", "cut_twice", "unreadable", "error",
];

type Translate = (key: string) => string;
type Status = Pick<ExtractionStatus,
  "n_relevant" | "n_extracted" | "n_pending" | "n_given_up" | "n_waiting_fulltext" | "n_failing"
  | "failure_kinds" | "n_given_up_unrecorded" | "running" | "request" | "n_upgradable" | "interrupted">;

/** The figures of the summary line, over every relevant article: extracted, queued (the next run
 *  reads them and none has failed yet), failed (failed at least once: still tried, or given up
 *  after three attempts), waiting for their full text. */
export function extractionTally(st: Status) {
  const failing = st.n_failing ?? 0;
  return {
    extracted: st.n_extracted,
    relevant: st.n_relevant,
    queued: Math.max(0, st.n_pending - failing),
    failed: failing + st.n_given_up,
    waiting: st.n_waiting_fulltext ?? 0,
  };
}

/** "127 of 414 relevant articles extracted · 250 queued · 30 waiting for their full text · 7 failed".
 *  `T` reads `scenarioDetail.extraction.*`. A part that is zero is left out, but the first. */
export function tallyLine(st: Status, T: Translate): string {
  const n = extractionTally(st);
  const parts = [
    T(st.running ? "tallyExtractedRunning" : "tallyExtracted")
      .replace("{extracted}", n.extracted.toLocaleString()).replace("{relevant}", n.relevant.toLocaleString()),
  ];
  if (n.queued > 0) parts.push(T("tallyQueued").replace("{n}", n.queued.toLocaleString()));
  if (n.waiting > 0) parts.push(T("tallyWaiting").replace("{n}", n.waiting.toLocaleString()));
  if (n.failed > 0) parts.push(T("tallyFailed").replace("{n}", n.failed.toLocaleString()));
  return parts.join(" · ");
}

/** The failed papers by the reason of their last failure, "3 timed out, 2 unreadable answers", or
 *  "" when none failed. The given up before the reason was recorded are named as such. */
export function failureReasons(st: Status, T: Translate): string {
  const kinds = st.failure_kinds ?? {};
  const parts = FAILURE_KINDS
    .filter((k) => (kinds[k] ?? 0) > 0)
    .map((k) => T(`failureKind.${k}`).replace("{n}", String(kinds[k])));
  const unrecorded = st.n_given_up_unrecorded ?? 0;
  if (unrecorded > 0) parts.push(T("failureKind.unrecorded").replace("{n}", String(unrecorded)));
  return parts.join(", ");
}

/** True when a request is being carried to its end: the server resumes it by itself. */
export function requestActive(st: Pick<ExtractionStatus, "request">): boolean {
  return !!st.request && !st.request.gave_up;
}

/** What the request waits for and when it resumes, in one sentence, or null: no request, or a
 *  run is going (the running chip and the summary line say it). `when` writes the server's ISO
 *  date in the interface's language and zone. `T` reads `scenarioDetail.extraction.*`. */
export function requestSentence(st: Status, T: Translate, when: (iso: string) => string): string | null {
  const req = st.request;
  if (!req || st.running) return null;
  const left = req.reread_fulltext ? (st.n_upgradable ?? 0)
    : req.new_variables ? (req.remaining ?? st.n_pending) : st.n_pending;
  const at = req.resume_at && new Date(req.resume_at).getTime() > Date.now() ? when(req.resume_at) : T("request.soon");
  const fill = (key: string) => T(key)
    .replace("{n}", left.toLocaleString()).replace("{when}", at).replace("{reason}", req.reason ?? "")
    .replace("{resumes}", String(req.resumes)).replace("{max}", String(req.max_resumes));
  if (req.gave_up) return fill("request.gaveUp");
  switch (req.stop) {
    case "ceiling": {
      const hit = costCeilingOf(req.reason);
      return hit
        ? fill("request.ceiling").replace("{spent}", hit.spent).replace("{budget}", hit.budget)
        : fill("request.ceilingNoFigures");
    }
    case "brake": return fill("request.brake");
    case "scores_stale": return fill("request.scoresStale");
    case "provider": return fill("request.provider");
    case "error": return fill("request.error");
    case "corpus_moved": return fill("request.corpusMoved");
    case "failures": return fill("request.failures");
    default: return fill("request.restart");
  }
}

/** The terms from "above the threshold" to "feed the analyses", as the server counts them
 *  (scenario_counts: relevant = above_threshold - above_excluded - above_rerank_cut +
 *  included_below), or null when the answer lacks them or they do not add up (a threshold of
 *  zero counts the unscored in the gate but not above it): never a sum that is false on screen. */
export function relevantTerms(n: Pick<CorpusCounts, "relevant" | "above_threshold" | "above_excluded"
  | "above_rerank_cut" | "included_below">) {
  const { above_excluded: excluded, above_rerank_cut: rerankCut, included_below: includedBelow } = n;
  if (excluded == null || rerankCut == null || includedBelow == null) return null;
  if (n.above_threshold - excluded - rerankCut + includedBelow !== n.relevant) return null;
  return { relevant: n.relevant, above: n.above_threshold, excluded, rerankCut, includedBelow };
}

/** "414 feed the analyses = 1,191 above the threshold - 780 of them excluded by a reviewer + 3
 *  included by hand below it", the terms that are zero left out, or null (`relevantTerms`). `t`
 *  reads the whole key. */
export function relevantFormula(n: Parameters<typeof relevantTerms>[0], t: Translate): string | null {
  const terms = relevantTerms(n);
  if (!terms) return null;
  const k = (key: string, v: number) => t(`scenarioDetail.corpus.relevantFormula.${key}`).replace("{n}", v.toLocaleString());
  let out = t("scenarioDetail.corpus.relevantFormula.head")
    .replace("{relevant}", terms.relevant.toLocaleString()).replace("{above}", terms.above.toLocaleString());
  if (terms.excluded > 0) out += " - " + k("excluded", terms.excluded);
  if (terms.rerankCut > 0) out += " - " + k("rerankCut", terms.rerankCut);
  if (terms.includedBelow > 0) out += " + " + k("includedBelow", terms.includedBelow);
  return out;
}
