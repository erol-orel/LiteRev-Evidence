import React from "react";
import {
  AlertTriangle, CheckCircle2, ChevronDown, ChevronUp, Download, Loader2,
  RotateCcw, Sparkles, Square, Table2,
} from "lucide-react";
import { currentLang, useI18n } from "../i18n/LanguageProvider";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { CodebookPanel } from "./CodebookPanel";
import { ExtractionTemplatePanel } from "./ExtractionTemplatePanel";
import { StudyCardPanel } from "./StudyCardPanel";
import { GeographyPanel } from "./GeographyPanel";
import { ObservationPanel } from "./ObservationPanel";
import { PooledPanel } from "./PooledPanel";
import type { Detail } from "./ObservationPanel";
import { ReviewSummaryCard } from "./ReviewSummaryCard";
import {
  errorText, extractionExportUrl, extractionItemExportUrl, extractionReportUrl, fetchAllExtractionArticles, fetchArticleExtraction,
  fetchExtractionDigest, fetchExtractionStatus, reverifyExtractionQuotes, startExtraction, stopExtraction,
} from "../lib/api";
import { useCanWrite, useIsMaster } from "../lib/access";
import type {
  ExtractionArticle, ExtractionArticlesResponse, ExtractionDigest, ExtractionObservation, ExtractionStatus,
} from "../lib/api";
import { COVERAGE_KEYS, SHEET_KEYS, filterArticles, listProgressKey, quotesToCheck, share, shouldReloadList, sortArticles } from "../lib/extraction";
import { ceilingSentence, pauseReasonText } from "../lib/llmPause";
import { FAILURE_KINDS, failureReasons, requestActive, requestSentence, tallyLine } from "../lib/extractionProgress";
import type { CoverageKey, ExtractionFilter, ExtractionSort, ItemMode } from "../lib/extraction";
import { KeyedDownloadLink } from "./KeyedDownloadLink";
import { ArticleIdChip } from "./ArticleIdChip";
import { ItemExportMenu } from "./ItemExportMenu";
import { pollJob } from "../lib/poll";
import { CostHint } from "./CostHint";
import { useSpendConfirm } from "../lib/spendConfirm";

const PAGE = 100;
const POLL_MS = 4000;
/** After a request's resume time, the server's worker looks every minute: read the status again
 *  a little after that, and never wait more than half an hour between two reads. */
const RESUME_LOOK_MS = 75_000;
const RESUME_LOOK_MAX_MS = 30 * 60_000;

/** Structured extraction: what each relevant paper reports, in the review template's shape,
 *  with the exact quote behind every value. Counts always say out of how many papers. */
/** The Extraction of a review, by its profile (api/scenario_store.py, PROFILES): the One Health
 *  template of the T2.4 / T4.5 reviews, or, for every other review, its own grid beside the
 *  common study card (the PICO table). A generic review asks nothing of the One Health
 *  extraction: its routes are not even called. `oneHealth` absent: an older server, whose
 *  reviews are all One Health. */
export function ExtractionSection({ scenarioId, oneHealth = true, pooled = true }: {
  scenarioId: string; oneHealth?: boolean;
  /** The pooled estimates at the foot of the One Health extraction: the classic tab shows them,
   *  the seven steps show them in step 5, the analysis. */
  pooled?: boolean;
}) {
  return oneHealth ? <OneHealthExtraction scenarioId={scenarioId} pooled={pooled} />
    : <GenericExtraction scenarioId={scenarioId} />;
}

function GenericExtraction({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extraction.${k}`);
  return (
    <div className="space-y-5" data-testid="generic-extraction">
      <div className="flex items-center gap-3 mb-4">
        <div className="rounded-xl border border-white/10 bg-white/5 p-2 shrink-0">
          <Table2 size={14} className="text-brand-400" />
        </div>
        <div>
          <h3 className="text-sm font-semibold text-white uppercase tracking-wider">{T("genericTitle")}</h3>
          <p className="text-xs text-white/50 mt-0.5">{T("genericSubtitle")}</p>
        </div>
      </div>
      <StudyCardPanel scenarioId={scenarioId} />
      <ExtractionTemplatePanel scenarioId={scenarioId} />
    </div>
  );
}

function OneHealthExtraction({ scenarioId, pooled = true }: { scenarioId: string; pooled?: boolean }) {
  const { t, lang } = useI18n();
  const confirmSpend = useSpendConfirm();
  // Starting, stopping and rechecking write: a user key on its own scenario, or the master key;
  // never a read-only key (lib/access.ts). Reading and downloading need no more than a key.
  const mayWrite = useCanWrite();
  // A cost is the owner's: a user key, for whom LiteRev is free, is never shown one.
  const master = useIsMaster();
  const T = (k: string) => t(`scenarioDetail.extraction.${k}`);

  const [status, setStatus] = React.useState<ExtractionStatus | null>(null);
  const [digest, setDigest] = React.useState<ExtractionDigest | null>(null);
  const [list, setList] = React.useState<ExtractionArticlesResponse | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [notice, setNotice] = React.useState<string | null>(null);
  const [recheck, setRecheck] = React.useState<{ busy: boolean; text: string | null }>({ busy: false, text: null });
  // Which papers the Excel and CSV files hold: every relevant article (the default, what the
  // analyses read), or only the studies included at the last screening stage reached.
  const [exportIncludedOnly, setExportIncludedOnly] = React.useState(false);

  const [filter, setFilter] = React.useState<ExtractionFilter>("all");
  const [search, setSearch] = React.useState("");
  const [sortBy, setSortBy] = React.useState<ExtractionSort>("year");
  const [item, setItem] = React.useState<CoverageKey | null>(null);
  const [itemMode, setItemMode] = React.useState<ItemMode>("reports");
  // How many rows are listed. Tied to the view it was set for, so a new filter or sort
  // starts again at the first page without an effect to reset it.
  const viewKey = [filter, search, item, itemMode, sortBy].join("|");
  const [shownRows, setShownRows] = React.useState({ key: viewKey, n: PAGE });
  const visible = shownRows.key === viewKey ? shownRows.n : PAGE;
  const [open, setOpen] = React.useState<number | null>(null);
  const [details, setDetails] = React.useState<Record<number, Detail>>({});
  // Who is reviewing: a name kept in this browser. It labels each decision and the agreement
  // between reviewers; the application has one write key, not user accounts.
  const [reviewer, setReviewerState] = React.useState<string>(() => {
    try { return localStorage.getItem("literev-reviewer") ?? ""; } catch { return ""; }
  });
  const setReviewer = (v: string) => {
    setReviewerState(v);
    try { localStorage.setItem("literev-reviewer", v); } catch { /* storage unavailable */ }
  };
  const [reviewTick, setReviewTick] = React.useState(0);

  const load = React.useCallback(
    () => Promise.all([
      fetchExtractionStatus(scenarioId),
      fetchExtractionDigest(scenarioId),
      fetchAllExtractionArticles(scenarioId),
    ]),
    [scenarioId],
  );
  const apply = React.useCallback(
    ([st, dg, ls]: [ExtractionStatus, ExtractionDigest, ExtractionArticlesResponse]) => {
      setStatus(st);
      setDigest(dg);
      setList(ls);
    },
    [],
  );
  const reload = React.useCallback(() => load().then(apply), [load, apply]);

  // The parent keys this component by scenario, so a new scenario starts from a clean state.
  React.useEffect(() => {
    let alive = true;
    load()
      .then((r) => { if (alive) apply(r); })
      .catch((e: Error) => { if (alive) setError(e.message); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [load, apply]);

  // While a run is going: follow its progress, and refresh the figures now and then, only when
  // the progress moved: the list is every relevant article, and a run that waits read it again
  // every 12 seconds for nothing (audit A9-21).
  const running = !!status?.running;
  const listKey = React.useRef<string | null>(null);
  React.useEffect(() => {
    if (status && !status.running) listKey.current = listProgressKey(status);
  }, [status]);
  // The rules of every poll (`pollJob`): every 4 s, every 15 s after five minutes, and
  // several failed reads in a row say that the contact was lost rather than polling for ever.
  React.useEffect(() => {
    if (!running) return;
    let tick = 0;
    const job = pollJob({
      intervalMs: POLL_MS,
      read: () => fetchExtractionStatus(scenarioId),
      running: (st) => !!st.running,
      onStatus: (st) => {
        tick += 1;
        setStatus(st);
        if (shouldReloadList(listKey.current, st, tick)) {
          listKey.current = listProgressKey(st);
          reload().catch(() => undefined);
        }
      },
    });
    void job.promise.then((end) => { if (end.kind === "lost") setNotice(t("jobs.lostContact")); });
    return () => job.cancel();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t: the notice reads the language of the moment; a change of language does not restart the poll
  }, [running, scenarioId, reload]);

  // A request waiting to resume: the server starts it again by itself (at `resume_at`, or at its
  // next look, every minute), so a page left open reads the status once more a little after
  // that moment, at most every 30 minutes; the poll above takes over when the run has started.
  const awaitingResume = !!status && !status.running && requestActive(status);
  const resumeAt = status?.request?.resume_at ?? null;
  React.useEffect(() => {
    if (!awaitingResume) return;
    const at = resumeAt ? new Date(resumeAt).getTime() : 0;
    const delay = Math.min(Math.max(at - Date.now(), 0) + RESUME_LOOK_MS, RESUME_LOOK_MAX_MS);
    const id = window.setTimeout(() => {
      fetchExtractionStatus(scenarioId).then(setStatus).catch(() => undefined);
    }, delay);
    return () => window.clearTimeout(id);
  }, [awaitingResume, resumeAt, status, scenarioId]);

  const run = async (retryGivenUp = false, rereadFulltext = false) => {
    if (!status) return;
    // A run started here first fetches the full texts the waiting articles need, then reads
    // them too: the confirmation names every article the run can pay for, an upper bound.
    const waiting = retryGivenUp || rereadFulltext ? 0 : (status.n_waiting_fulltext ?? 0);
    const n = retryGivenUp ? status.n_given_up : rereadFulltext ? (status.n_upgradable ?? 0) : status.n_pending + waiting;
    const question = waiting > 0
      ? T("confirmRunUpTo").replace("{waiting}", String(waiting)).replace("{n}", String(n))
      : T("confirmRun").replace("{n}", String(n));
    // Asked only from CONFIRM_ABOVE_USD up (Lot D); a reread with the full text is priced by the
    // server, which knows the length of each text.
    const spend = rereadFulltext ? (status.upgrade_estimate_usd ?? null) : [{ kind: "extraction" as const, calls: n }];
    if (!confirmSpend(spend, question)) return;
    setNotice(null);
    try {
      const r = await startExtraction(scenarioId, retryGivenUp, rereadFulltext);
      if (r.status === "no_llm") setNotice(T("runNoLlm"));
      // Paused with a request kept: the server starts it by itself when calls are allowed
      // again, and the refreshed status says when. Without one, nothing was started.
      else if (r.status === "paused" && !r.request) setNotice(T("runPaused").replace("{reason}", pauseReasonText(r.reason, t)));
      // `scores_stale` included: the refreshed status carries the date, and the panel says it.
      else setStatus(await fetchExtractionStatus(scenarioId));
    } catch (e) {
      setNotice(`${T("runFailed")} ${errorText(e)}`);
    }
  };

  // A request is carried to its end by the server: stopping it is the only way to end it early.
  const stop = async () => {
    if (!window.confirm(T("confirmStop"))) return;
    setNotice(null);
    try {
      const r = await stopExtraction(scenarioId);
      setNotice(r.status === "stopping" ? T("stopping") : T("stopped"));
      setStatus(await fetchExtractionStatus(scenarioId));
    } catch (e) {
      setNotice(`${T("stopFailed")} ${errorText(e)}`);
    }
  };

  // The stored quotes checked again against each paper's whole text, with today's check (it
  // undoes ligatures and words split at a line break): no AI call, nothing else changes.
  const recheckQuotes = async () => {
    setRecheck({ busy: true, text: null });
    try {
      const r = await reverifyExtractionQuotes(scenarioId);
      setRecheck({ busy: false, text: T("recheckDone")
        .replace("{before}", String(r.verified_before)).replace("{after}", String(r.verified_after))
        .replace("{total}", String(r.n_observations)) });
      setReviewTick((n) => n + 1);
      reload().catch(() => undefined);
    } catch (e) {
      setRecheck({ busy: false, text: `${T("recheckFailed")} ${errorText(e)}` });
    }
  };

  const toggle = (a: ExtractionArticle) => {
    if (!a.has_extraction) return;
    const next = open === a.id ? null : a.id;
    setOpen(next);
    if (next !== null && !details[a.id]) {
      setDetails((d) => ({ ...d, [a.id]: { loading: true } }));
      fetchArticleExtraction(scenarioId, a.id)
        .then((data) => setDetails((d) => ({ ...d, [a.id]: { loading: false, data } })))
        .catch((e: Error) => setDetails((d) => ({ ...d, [a.id]: { loading: false, error: e.message } })));
    }
  };

  const afterReview = (articleId: number, updated: ExtractionObservation | null) => {
    if (updated?.obs_key) {
      setDetails((d) => {
        const cur = d[articleId];
        const ex = cur?.data?.extraction;
        if (!cur || !ex) return d;
        const observations = ex.observations.map((o) => (o.obs_key === updated.obs_key ? { ...o, ...updated } : o));
        return { ...d, [articleId]: { ...cur, data: { ...cur.data!, extraction: { ...ex, observations } } } };
      });
    } else {
      setDetails((d) => { const n = { ...d }; delete n[articleId]; return n; });    // re-read on next open
      setOpen(null);
    }
    setReviewTick((n) => n + 1);                                    // the counts and the summary
    reload().catch(() => undefined);
  };

  const shown = React.useMemo(
    () => sortArticles(filterArticles(list?.articles ?? [], { filter, search, item, itemMode }), sortBy),
    [list, filter, search, item, itemMode, sortBy],
  );

  if (loading) {
    return (
      <div className="flex items-center justify-center py-8 text-white/50 gap-2">
        <RotateCcw size={16} className="animate-spin" /><span className="text-sm">{T("loading")}</span>
      </div>
    );
  }
  if (error || !status || !digest || !list) {
    return (
      <div className="rounded-2xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-sm text-rose-300">
        <AlertTriangle size={14} className="inline mr-2" />{error ?? T("error")}
      </div>
    );
  }

  const extracted = status.n_extracted;
  const progress = share(extracted, status.n_relevant);
  const reasons = failureReasons(status, T);
  const requestText = requestSentence(status, T, (iso) => formatDate(iso, lang, DATE_TIME));
  const carried = !!status.request;
  const toCheck = list.articles.reduce((n, a) => n + quotesToCheck(a), 0);
  const sheetName = (k: string) => T(`sheet.${k}`);

  return (
    <div className="space-y-5">
      <div className="flex items-center gap-3 mb-4">
        <div className="rounded-xl border border-white/10 bg-white/5 p-2 shrink-0">
          <Table2 size={14} className="text-brand-400" />
        </div>
        <div>
          <h3 className="text-sm font-semibold text-white uppercase tracking-wider">{T("title")}</h3>
          <p className="text-xs text-white/50 mt-0.5">{T("subtitle")}</p>
        </div>
      </div>
      {/* The study card every review has (where, when, how many), then the review's own Excel
          template, filled beside the standard extraction. */}
      <StudyCardPanel scenarioId={scenarioId} />
      <ExtractionTemplatePanel scenarioId={scenarioId} />

      {/* Stats */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
        {[
          { label: T("statRelevant"), value: status.n_relevant, color: "text-white", hint: T("tallyHint") },
          { label: T("statExtracted"), value: extracted, color: "text-brand-300" },
          { label: T("statFulltext"), value: status.n_from_fulltext, color: "text-brand-300" },
          { label: T("statAbstract"), value: status.n_from_abstract, color: status.n_from_abstract ? "text-gold-400" : "text-white/50" },
          { label: T("statRows"), value: status.n_observations, color: "text-white" },
        ].map((s: { label: string; value: number; color: string; hint?: string }) => (
          <div key={s.label} title={s.hint} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
            <div className={`text-xl font-bold ${s.color}`}>{s.value.toLocaleString()}</div>
            <div className="text-[10px] text-muted mt-0.5">{s.label}</div>
          </div>
        ))}
      </div>

      {/* La seule phrase qui fait tomber les tuiles juste. Elles se lisaient comme cinq
          nombres devant faire une somme ; ils en font deux, et les voici. */}
      <p className="text-[11px] text-white/50">
        {T("tilesAddUp")
          .replace("{relevant}", status.n_relevant.toLocaleString())
          .replace("{extracted}", extracted.toLocaleString())
          .replace("{fulltext}", status.n_from_fulltext.toLocaleString())
          .replace("{abstract}", status.n_from_abstract.toLocaleString())
          .replace("{unread}", Math.max(0, status.n_relevant - extracted).toLocaleString())}
        {(digest.n_title_only ?? 0) > 0 && (
          " " + T("tilesTitleOnly").replace("{n}", String(digest.n_title_only))
        )}
      </p>

      {/* Progress, run, downloads */}
      <div className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-3">
        <div>
          <div className="flex justify-between text-[10px] text-muted mb-1.5">
            <span>{T("progressLabel")}</span>
            <span>{extracted}/{status.n_relevant} ({progress}%)</span>
          </div>
          <div className="h-2 bg-white/5 rounded-full overflow-hidden">
            <div className="h-full bg-brand-500 rounded-full transition-all" style={{ width: `${progress}%` }} />
          </div>
          {/* X of Y relevant extracted, Z queued, W failed: the coverage below counts out of X,
              and this says where the other relevant papers are. */}
          <p className="mt-1.5 text-[11px] text-white/70" title={T("tallyHint")} data-testid="extraction-tally">
            {tallyLine(status, T)}
          </p>
          {reasons && (
            <p className="text-[10px] text-muted" data-testid="extraction-failures">
              {T("failureReasons").replace("{list}", reasons)}
              {(status.n_failing ?? 0) > 0 && " " + T("failingRetry").replace("{n}", String(status.n_failing))}
            </p>
          )}
          {/* The request is carried to its end by the server: why it waits, and when it resumes. */}
          {requestText && (
            <p className="text-[10px] text-amber-300/80" data-testid="extraction-request">{requestText}</p>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {status.running ? (
            <span className="flex items-center gap-1.5 rounded-xl border border-gold-400/30 bg-gold-400/10 px-3 py-1.5 text-[11px] text-gold-400">
              <Loader2 size={12} className="animate-spin" />
              {status.job?.phase === "fulltext"
                ? T("fetchingFulltext")
                  .replace("{done}", String(status.job?.fulltext_done ?? 0))
                  .replace("{total}", String(status.job?.fulltext_total ?? 0))
                : T("runningLabel")
                  .replace("{done}", String((status.job?.done ?? 0) + (status.job?.failed ?? 0)))
                  .replace("{total}", String(status.job?.total ?? status.n_pending))}
            </span>
          ) : status.scores_stale_since ? (
            // The scoring question changed: the subset is the previous question's until the
            // corpus is scored again, and nothing is paid on it.
            <span className="text-[10px] text-amber-300/80">
              {T("scoresStale").replace("{date}", formatDate(status.scores_stale_since, lang, DATE_TIME))}
            </span>
          ) : (status.n_pending > 0 || (status.n_waiting_fulltext ?? 0) > 0) && mayWrite ? (
            <span className="flex items-center gap-2">
            <button onClick={() => run()}
              className="flex items-center gap-1.5 rounded-xl border border-brand-500/40 bg-brand-500/15 px-3 py-1.5 text-[11px] font-medium text-brand-300 hover:bg-brand-500/25 transition">
              <Sparkles size={12} />
              {status.n_pending > 0 && (status.n_waiting_fulltext ?? 0) > 0
                ? T("runPendingAndWaiting")
                  .replace("{total}", String(status.n_pending + (status.n_waiting_fulltext ?? 0)))
                  .replace("{waiting}", String(status.n_waiting_fulltext ?? 0))
                : status.n_pending > 0
                  ? T("runPending").replace("{n}", String(status.n_pending))
                  : T("runWaiting").replace("{n}", String(status.n_waiting_fulltext ?? 0))}
            </button>
            {/* One call per article read: those pending, and those waiting for their full text. */}
            <CostHint kind="extraction" calls={status.n_pending + (status.n_waiting_fulltext ?? 0)} />
            </span>
          ) : status.n_pending > 0 || (status.n_waiting_fulltext ?? 0) > 0 ? (
            <span className="text-[10px] text-muted">{T("runNeedsKey")}</span>
          ) : (
            <span className="flex items-center gap-1.5 text-[11px] text-brand-300">
              <CheckCircle2 size={12} />{T("runNothing")}
            </span>
          )}
          {(status.running || requestActive(status)) && mayWrite && (
            <button onClick={stop} title={T("stopHint")}
              className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 hover:bg-white/10 transition">
              <Square size={11} />{T("stop")}
            </button>
          )}
          {extracted > 0 && (
            <label className="flex items-center gap-1.5 text-[11px] text-white/70" title={T("includedOnlyHint")}>
              <input type="checkbox" checked={exportIncludedOnly}
                onChange={(e) => setExportIncludedOnly(e.target.checked)} />
              {T("includedOnly")}
            </label>
          )}
          {extracted > 0 && (["xlsx", "csv"] as const).map((f) => (
            <KeyedDownloadLink key={f} href={extractionExportUrl(scenarioId, f, exportIncludedOnly)}
              className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 hover:bg-white/10 transition">
              <Download size={11} />{f === "xlsx" ? T("downloadExcel") : T("downloadCsv")}
            </KeyedDownloadLink>
          ))}
          {extracted > 0 && (["pdf", "docx"] as const).map((f) => (
            <KeyedDownloadLink key={f} href={extractionReportUrl(scenarioId, f, currentLang())}
              className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/10 px-3 py-1.5 text-[11px] text-brand-300 hover:bg-brand-500/20 transition">
              <Download size={11} />{f === "pdf" ? T("downloadReportPdf") : T("downloadReportWord")}
            </KeyedDownloadLink>
          ))}
          {extracted > 0 && mayWrite && !status.running && (
            <button onClick={recheckQuotes} disabled={recheck.busy} title={T("recheckHint")}
              className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-[11px] text-white/70 hover:bg-white/10 transition disabled:opacity-50">
              {recheck.busy ? <Loader2 size={11} className="animate-spin" /> : <RotateCcw size={11} />}{T("recheckQuotes")}
            </button>
          )}
        </div>
        {notice && <p className="text-[11px] text-rose-300">{notice}</p>}
        {recheck.text && <p className="text-[10px] text-white/50">{recheck.text}</p>}
        {/* A run that stopped early because the provider looked down: no article was charged for it. */}
        {status.job?.paused && !status.running && !carried && (
          <p className="text-[10px] text-amber-300/80">
            {ceilingSentence(status.job.paused, t, "scenarioDetail.extraction.pausedCeiling")
              ?? T("pausedProvider").replace("{reason}", pauseReasonText(status.job.paused, t))}
          </p>
        )}
        {/* A restart cut the run: its start is recorded, its end never was, no job runs. */}
        {status.interrupted && !status.running && !carried && (
          <p className="text-[10px] text-amber-300/80">{T("interrupted")}</p>
        )}
        {status.n_given_up > 0 && (
          <p className="text-[10px] text-muted">
            {T("givenUp").replace("{n}", String(status.n_given_up))}
            {(status.n_given_up_reread ?? 0) > 0 && (
              " " + T("givenUpReread").replace("{n}", String(status.n_given_up_reread))
            )}
            {(status.n_given_up_timeout ?? 0) > 0 && (
              " " + T("givenUpTimeout").replace("{n}", String(status.n_given_up_timeout))
            )}
            {/* Once the cause of the failures is fixed, they can be tried again. */}
            {!status.running && mayWrite && (
              <>
                <button onClick={() => run(true)} className="ml-2 underline text-brand-300 hover:text-brand-200">
                  {T("retryGivenUp")}
                </button>
                <CostHint kind="extraction" calls={status.n_given_up} className="ml-1.5" />
              </>
            )}
          </p>
        )}
        {(status.n_condensed ?? 0) > 0 && (
          <p className="text-[10px] text-muted">{T("condensedCount").replace("{n}", String(status.n_condensed))}</p>
        )}
        {(status.n_salvaged ?? 0) > 0 && (
          <p className="text-[10px] text-muted">{T("salvagedCount").replace("{n}", String(status.n_salvaged))}</p>
        )}
        {/* The relevant subset kept moving during the run: what it did not read waits for the next. */}
        {status.job?.stopped === "corpus_kept_moving" && !status.running && (
          <p className="text-[10px] text-amber-300/80">{T("corpusKeptMoving")}</p>
        )}
        {((status.job?.stale ?? 0) > 0 || (status.job?.busy ?? 0) > 0) && !status.running && (
          <p className="text-[10px] text-muted">
            {T("staleOrBusy").replace("{stale}", String(status.job?.stale ?? 0)).replace("{busy}", String(status.job?.busy ?? 0))}
          </p>
        )}
        {(status.n_truncated ?? 0) > 0 && (
          <p className="text-[10px] text-muted">
            {T("truncatedCount").replace("{n}", String(status.n_truncated)).replace("{max}", (status.max_chars ?? 0).toLocaleString())}
          </p>
        )}
        {(status.n_to_reread ?? 0) > 0 && !status.running && (
          <p className="text-[10px] text-muted">{T("rereadCount").replace("{n}", String(status.n_to_reread))}</p>
        )}
        {/* Read once: an article whose full text is not settled waits for it, said here. */}
        {(status.n_waiting_fulltext ?? 0) > 0 && (
          <p className="text-[10px] text-muted">{T("waitingFulltext").replace("{n}", String(status.n_waiting_fulltext))}</p>
        )}
        {/* Of them, those whose last attempt met an outage: asked again by itself after the delay. */}
        {(status.n_waiting_fulltext_error ?? 0) > 0 && (
          <p className="text-[10px] text-muted">
            {T("waitingFulltextError")
              .replace("{n}", String(status.n_waiting_fulltext_error))
              .replace("{hours}", String(status.fulltext_retry_hours ?? 6))}
          </p>
        )}
        {/* Read from the abstract, a full text stored since: read again only on demand, priced. */}
        {(status.n_upgradable ?? 0) > 0 && !status.running && (
          <p className="text-[10px] text-muted">
            {T("upgradeFulltext").replace("{n}", String(status.n_upgradable))}
            {mayWrite && (
              <button onClick={() => run(false, true)} className="ml-2 underline text-brand-300 hover:text-brand-200">
                {master
                  ? T("upgradeFulltextRun").replace("{cost}", (status.upgrade_estimate_usd ?? 0).toFixed(2))
                  : T("upgradeFulltextRunFree")}
              </button>
            )}
          </p>
        )}
        {(status.n_rows_dropped ?? 0) > 0 && (
          <p className="text-[10px] text-muted">{T("rowsDroppedCount").replace("{n}", String(status.n_rows_dropped))}</p>
        )}
      </div>


      {extracted === 0 ? (
        <div className="rounded-2xl border border-white/5 bg-white/2 px-4 py-8 text-center text-xs text-muted">
          {T("nothingYet")}
        </div>
      ) : (
        <>
          {/* What the papers report: click to filter the table */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div>
                <h4 className="text-xs font-semibold text-white/80 uppercase tracking-wider">{T("coverageTitle")}</h4>
                <p className="text-[10px] text-muted mt-0.5">
                  {T("coverageHint").replace("{n}", String(extracted)).replace("{relevant}", String(status.n_relevant))}
                </p>
              </div>
              {/* Every card at once: one sheet per item, the server reading every extracted paper. */}
              <ItemExportMenu scenarioId={scenarioId} item="all" />
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
              {COVERAGE_KEYS.map((k) => {
                const n = digest.coverage[k] ?? 0;
                const ft = digest.coverage_fulltext[k] ?? 0;
                const sel = item === k;
                // The card filters the table; its export sits under it, outside the button.
                return (
                  <div key={k} className={`flex flex-col rounded-2xl border transition ${
                    sel ? "border-brand-500/60 bg-brand-500/10" : "border-white/5 bg-white/3 hover:bg-white/6"}`}>
                    <button onClick={() => setItem(sel ? null : k)} aria-pressed={sel} className="flex-1 text-left p-3 pb-1.5">
                      <div className="text-[10px] text-white/55 leading-4 min-h-[2rem]">{T(`cov.${k}`)}</div>
                      <div className="mt-1 flex items-baseline gap-1.5">
                        <span className="text-xl font-bold text-white">{n}</span>
                        <span className="text-[10px] text-muted">{share(n, extracted)}%</span>
                      </div>
                      <div className="mt-1.5 h-1.5 rounded-full bg-white/5 overflow-hidden flex">
                        <div className="h-full bg-brand-500" style={{ width: `${share(ft, extracted)}%` }} />
                        <div className="h-full bg-brand-500/35" style={{ width: `${share(n - ft, extracted)}%` }} />
                      </div>
                      <div className="mt-1 text-[9px] text-faint">
                        {T("coverageOf").replace("{n}", String(extracted))} · {T("coverageFulltext").replace("{n}", String(ft))}
                      </div>
                    </button>
                    <div className="px-3 pb-2.5">
                      <ItemExportMenu scenarioId={scenarioId} item={k} itemLabel={T(`cov.${k}`)} compact />
                    </div>
                  </div>
                );
              })}
            </div>
            {item && (
              <div className="flex flex-wrap items-center gap-2 text-[10px]">
                <span className="text-white/50">{T(`cov.${item}`)}:</span>
                {(["reports", "missing"] as const).map((m) => (
                  <button key={m} onClick={() => setItemMode(m)} aria-pressed={itemMode === m}
                    className={`px-2.5 py-1 rounded-lg font-medium transition ${
                      itemMode === m ? "bg-pill text-onpill font-semibold" : "text-white/60 hover:text-white hover:bg-white/8"}`}>
                    {m === "reports" ? T("modeReports") : T("modeMissing")}
                  </button>
                ))}
                <button onClick={() => setItem(null)} className="text-muted hover:text-white underline">{T("clearItem")}</button>
                {/* The list as it opened (this item, this side), as a file: every extracted paper
                    of the scenario that it holds, not the page shown. */}
                <span className="flex items-center gap-1.5 sm:ml-auto">
                  <span className="text-white/50">
                    {T("itemExport.listLabel").replace("{n}", String(itemMode === "reports"
                      ? (digest.coverage[item] ?? 0) : Math.max(0, extracted - (digest.coverage[item] ?? 0))))}
                  </span>
                  {(["xlsx", "csv"] as const).map((f) => (
                    <KeyedDownloadLink key={f} href={extractionItemExportUrl(scenarioId, item, itemMode, f)}
                      fallback={`extraction_${item}_${itemMode}`}
                      className="flex items-center gap-1 rounded-lg border border-brand-500/30 bg-brand-500/10 px-2 py-1 text-brand-300 hover:bg-brand-500/20 transition">
                      <Download size={10} />{T(f === "xlsx" ? "itemExport.excel" : "itemExport.csv")}
                    </KeyedDownloadLink>
                  ))}
                </span>
              </div>
            )}
          </div>

          <CodebookPanel scenarioId={scenarioId} onChanged={() => { void reload(); }} />

          {/* Narrowing by country changes the corpus, so the panels above it are stale
              the moment it is applied: the same reload the codebook uses. */}
          <GeographyPanel scenarioId={scenarioId} onNarrowed={() => { void reload(); }} />

          {/* Rows by sheet */}
          {digest.by_sheet.length > 0 && (
            <div className="space-y-2">
              <h4 className="text-xs font-semibold text-white/80 uppercase tracking-wider">{T("sheetsTitle")}</h4>
              <div className="grid grid-cols-2 sm:grid-cols-5 gap-3">
                {SHEET_KEYS.map((k) => {
                  const r = digest.by_sheet.find((x) => x.sheet === k);
                  return (
                    <div key={k} className="rounded-2xl border border-white/5 bg-white/3 p-3">
                      <div className="text-[10px] text-white/55">{sheetName(k)}</div>
                      <div className="text-lg font-bold text-white mt-0.5">{(r?.n_rows ?? 0).toLocaleString()}</div>
                      <div className="text-[9px] text-faint">
                        {T("sheetDetail")
                          .replace("{articles}", String(r?.n_articles ?? 0))
                          .replace("{pct}", String(share(r?.n_quote_found ?? 0, r?.n_rows ?? 0)))}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </>
      )}

      {extracted > 0 && (
        <ReviewSummaryCard scenarioId={scenarioId} reviewer={reviewer} onReviewer={setReviewer} tick={reviewTick} />
      )}

      {pooled && extracted > 0 && <PooledPanel scenarioId={scenarioId} tick={reviewTick} />}

      {/* Controls */}
      <div className="flex flex-wrap gap-2 items-center">
        <input type="text" placeholder={T("searchPlaceholder")} aria-label={T("searchPlaceholder")} value={search} onChange={(e) => setSearch(e.target.value)}
          className="flex-1 min-w-[200px] rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white focus:outline-none focus:border-brand-500/50" />
        <div className="flex flex-wrap gap-1">
          {(["all", "extracted", "pending", "failed", "quote_missing", "to_review", "conflict"] as const).map((f) => (
            <button key={f} onClick={() => setFilter(f)} aria-pressed={filter === f}
              className={`px-2.5 py-1.5 rounded-lg text-[10px] font-medium transition ${
                filter === f ? "bg-pill text-onpill font-semibold" : "text-white/60 hover:text-white hover:bg-white/8"}`}>
              {T(`filter.${f}`)}{f === "quote_missing" && toCheck > 0 ? ` (${toCheck})` : ""}
            </button>
          ))}
        </div>
        <select value={sortBy} onChange={(e) => setSortBy(e.target.value as ExtractionSort)} aria-label={t("a11y.sortOrder")}
          className="rounded-lg border border-white/10 bg-white/5 px-2 py-1.5 text-[10px] text-white/70 focus:outline-none">
          <option value="year">{T("sortYear")}</option>
          <option value="rows">{T("sortRows")}</option>
          <option value="quotes">{T("sortQuotes")}</option>
        </select>
      </div>

      {/* Table */}
      {/* A region the keyboard can reach: at phone width the table scrolls sideways, and a
          row without an extraction has nothing else to focus (axe: scrollable-region-focusable). */}
      <div role="region" aria-label={T("title")} tabIndex={0} className="overflow-x-auto rounded-2xl border border-white/5">
        <table className="w-full text-[10px] border-collapse">
          <thead>
            <tr className="border-b border-white/5 bg-white/3">
              <th className="text-left px-3 py-2 text-muted font-semibold uppercase tracking-wider whitespace-nowrap">{t("articleId.column")}</th>
              {["colTitle", "colYear", "colSource", "colReports", "colRows", "colQuotes", "colReview"].map((h) => (
                <th key={h} className="text-left px-3 py-2 text-muted font-semibold uppercase tracking-wider whitespace-nowrap">{T(h)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.slice(0, visible).map((a, i) => {
              const check = quotesToCheck(a);
              const isOpen = open === a.id;
              return (
                <React.Fragment key={a.id}>
                  <tr onClick={() => toggle(a)}
                    className={`border-b border-white/5 transition ${i % 2 === 0 ? "bg-white/1" : "bg-transparent"} ${
                      a.has_extraction ? "cursor-pointer hover:bg-white/4" : ""}`}>
                    {/* The ID of every LiteRev export, so a row of the workbooks is found here. */}
                    <td className="px-3 py-2 align-top"><ArticleIdChip id={a.id} /></td>
                    <td className="px-3 py-2 max-w-[260px]">
                      <div className="flex items-start gap-1.5">
                        {a.has_extraction
                          ? (isOpen ? <ChevronUp size={11} className="mt-0.5 text-brand-300 shrink-0" /> : <ChevronDown size={11} className="mt-0.5 text-muted shrink-0" />)
                          : <span className="mt-1 h-1.5 w-1.5 rounded-full bg-white/20 shrink-0" />}
                        {/* The row opens on a click anywhere; the title is the button a
                            keyboard and a screen reader use, and it says whether it is open. */}
                        {a.has_extraction
                          ? <button type="button" aria-expanded={isOpen}
                              onClick={(e) => { e.stopPropagation(); toggle(a); }}
                              className="text-left text-white/70 leading-4 line-clamp-2">{a.title}</button>
                          : <span className="text-white/70 leading-4 line-clamp-2">{a.title}</span>}
                      </div>
                    </td>
                    <td className="px-3 py-2 text-white/50 font-mono whitespace-nowrap">{a.year || "-"}</td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {a.source === "fulltext" && <span className="rounded-md bg-brand-500/10 border border-brand-500/20 px-1.5 py-0.5 text-brand-300">{T("sourceFulltext")}</span>}
                      {a.source === "abstract" && <span className="rounded-md bg-gold-400/10 border border-gold-400/20 px-1.5 py-0.5 text-gold-400">{T("sourceAbstract")}</span>}
                      {!a.source && <span className="text-faint">{T("sourceNone")}</span>}
                      {/* Why its last call failed, the provider's words on hover. */}
                      {a.error_kind && (
                        <span title={a.error ?? undefined}
                          className="ml-1 rounded-md bg-rose-500/10 border border-rose-500/20 px-1.5 py-0.5 text-rose-300">
                          {T(`failureShort.${(FAILURE_KINDS as readonly string[]).includes(a.error_kind) ? a.error_kind : "error"}`)}
                        </span>
                      )}
                      {a.text_truncated && <span className="ml-1 text-faint" title={T("textTruncated")}>…</span>}
                      {a.condensed && <span className="ml-1 text-gold-300/80" title={T("condensed")}>{T("condensedShort")}</span>}
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap gap-1">
                        {a.coverage && COVERAGE_KEYS.filter((k) => a.coverage![k]).map((k) => (
                          <span key={k} title={T(`cov.${k}`)}
                            className="rounded bg-brand-500/10 border border-brand-500/20 px-1 py-px text-brand-300">{T(`chip.${k}`)}</span>
                        ))}
                        {a.has_extraction && !COVERAGE_KEYS.some((k) => a.coverage?.[k]) && <span className="text-faint">-</span>}
                      </div>
                    </td>
                    <td className="px-3 py-2 text-white/60 font-mono">{a.has_extraction ? a.n_observations : "-"}</td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {a.has_extraction && a.n_observations > 0
                        ? (check === 0
                          ? <span className="text-brand-300">{T("quotesOk")}</span>
                          : <span className="font-semibold text-gold-400">{T("quotesCheck").replace("{n}", String(check))}</span>)
                        : <span className="text-faint">-</span>}
                    </td>
                    <td className="px-3 py-2 whitespace-nowrap">
                      {a.has_extraction && a.n_observations > 0 ? (
                        <span className={a.n_reviewed >= a.n_observations ? "text-brand-300" : "text-white/55"}>
                          {a.n_reviewed}/{a.n_observations}
                          {a.n_conflict > 0 && <span className="ml-1.5 font-semibold text-gold-400">{T("review.conflicts").replace("{n}", String(a.n_conflict))}</span>}
                        </span>
                      ) : <span className="text-faint">-</span>}
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="border-b border-white/5 bg-white/2">
                      <td colSpan={8} className="px-4 py-3">
                        <ObservationPanel scenarioId={scenarioId} articleId={a.id} detail={details[a.id]} reviewer={reviewer}
                          onUpdated={(u) => afterReview(a.id, u)} />
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              );
            })}
          </tbody>
        </table>
        {shown.length > visible && (
          <div className="text-center py-3 text-[10px] text-muted">
            {T("showingFirst").replace("{n}", String(visible)).replace("{total}", String(shown.length))}{" "}
            <button onClick={() => setShownRows({ key: viewKey, n: visible + PAGE })} className="text-brand-300 underline">{T("showMore")}</button>
          </div>
        )}
        {shown.length === 0 && <div className="text-center py-8 text-xs text-faint">{T("noMatch")}</div>}
        {list?.truncated && (
          <div className="text-center pb-3 text-[10px] text-gold-300">
            {T("listTruncated").replace("{n}", String(list.articles.length)).replace("{total}", String(list.total))}
          </div>
        )}
      </div>
    </div>
  );
}
