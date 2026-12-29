// The screening queue of step 3 (Lot C, 10 December 2026): the records left to screen, one at
// a time, in the order of relevance, with three decisions and their keys. Include (I), Exclude
// (E, then the reason, 1 to 7: PRISMA counts the exclusions by reason), Later (P or L: to the
// end of the queue, in this page only, still to screen). The last decisions can be undone (Z).
//
// The records are those the next action counts (`to_screen`, api/scenarios.py): above the
// threshold, with an abstract, and decided by nobody in this review. They are read twenty at a
// time, the likeliest first once the decisions have taught the model; a decision is written at
// once, and the queue moves on only once it is saved. Said above the record: the order, and,
// once reading on has stopped paying, that the screening can stop (api/screening_stop.py).
// The records without an abstract have a queue of their own, judged on their title.
import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Check, Clock, ExternalLink, Flag, Loader2, RotateCcw, X } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  ApiError, errorText, fetchScenarioCorpus, fetchScreeningStop, screenArticle, stopScreening, undoBulkExclusion,
  type CorpusArticle, type ScreeningStop,
  fetchSameTitle, type NeighbourArticle,
} from "../../../lib/api";
import { ErrorBox, LoadingSpinner } from "../shared";
import { EligibilityBadge } from "./Eligibility";
import { NoticeBadge } from "./NoticeBadge";

const BATCH = 20;

/** The reasons of an exclusion, as the list's rows offer them, in the order of their keys. */
const EXCLUSION_REASONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "wrong-population", label: "reasonWrongPopulation" },
  { value: "wrong-intervention", label: "reasonWrongIntervention" },
  { value: "wrong-outcome", label: "reasonWrongOutcome" },
  { value: "no-fulltext", label: "reasonNoFulltext" },
  { value: "duplicate", label: "reasonDuplicate" },
  { value: "other", label: "reasonOther" },
  { value: "retracted", label: "reasonRetracted" },
];

type Decided = { article: CorpusArticle; status: "included" | "excluded" };

function Key({ children }: { children: React.ReactNode }) {
  return (
    <kbd className="ml-1 rounded border border-white/20 px-1 font-mono text-[10px] font-normal opacity-80">
      {children}
    </kbd>
  );
}

/** Whether a key press belongs to a field being typed in, or to the browser. */
function typing(e: KeyboardEvent): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey) return true;
  const el = e.target as HTMLElement | null;
  return !!el && (el.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(el.tagName));
}

const fill = (text: string, vars: Record<string, string | number>) =>
  Object.entries(vars).reduce((s, [k, v]) => s.split(`{${k}}`).join(typeof v === "number" ? v.toLocaleString() : v), text);

/** The order of the queue, and the cue that the screening can stop, with its button. */
function StopCue({ scenarioId, cue, onStopped }: {
  scenarioId: string; cue: ScreeningStop; onStopped: (batch: number, n: number) => void;
}) {
  const { t } = useI18n();
  const q = (k: string) => t(`scenarioDetail.queue.${k}`);
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const stop = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await stopScreening(scenarioId, cue.left);
      onStopped(r.batch_id, r.excluded);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
      setAsking(false);
    }
  };
  return (
    <>
      <p className="text-[11px] text-muted" data-testid="queue-order">
        {cue.ordering === "learned"
          ? fill(q("orderLearned"), { included: cue.included, excluded: cue.excluded })
          : fill(q("orderRelevance"), { min: cue.min_per_class })}
      </p>
      {cue.level && cue.left > 0 && (
        <div className="space-y-2 rounded-2xl border border-gold-500/30 bg-gold-500/5 p-3" data-testid="queue-stop">
          <p className="flex items-center gap-2 text-sm font-semibold text-white">
            <Flag size={13} className="text-gold-300" /> {q(cue.level === "statistical" ? "stopTitle" : "stopTitleRun")}
          </p>
          <p className="text-xs leading-5 text-white/75">
            {fill(q(cue.level === "statistical" ? "stopStatistical" : "stopRun"), {
              run: cue.since_last_inclusion, target: Math.round(cue.recall_target * 100),
              confidence: Math.round(cue.confidence * 100) })}
            {cue.expected_left != null && <> {fill(q("stopExpected"), {
              x: cue.expected_left < 1 ? q("lessThanOne") : Math.round(cue.expected_left), left: cue.left })}</>}
          </p>
          {asking ? (
            <div className="space-y-2" role="group" aria-label={q("stopTitle")}>
              <p className="text-xs leading-5 text-white/85">{fill(q("stopConfirm"), { n: cue.left })}</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" onClick={() => void stop()} disabled={busy}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
                  {busy && <Loader2 size={12} className="animate-spin" />} {fill(q("stopYes"), { n: cue.left })}
                </button>
                <button type="button" onClick={() => setAsking(false)} disabled={busy}
                  className="rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/75 hover:bg-white/10">
                  {q("stopNo")}
                </button>
              </div>
            </div>
          ) : (
            <button type="button" onClick={() => setAsking(true)}
              className="rounded-xl border border-gold-500/40 bg-gold-500/10 px-3 py-1.5 text-xs font-semibold text-gold-300 hover:bg-gold-500/20">
              {q("stopButton")}
            </button>
          )}
          {error && <ErrorBox message={error} />}
        </div>
      )}
    </>
  );
}

export function ScreeningQueue({ scenarioId, onDecided }: {
  scenarioId: string;
  /** After each decision saved (or undone): the page reads its counts again. */
  onDecided?: () => void;
}) {
  const { t } = useI18n();
  const q = (k: string) => t(`scenarioDetail.queue.${k}`);
  const [titles, setTitles] = useState(false);
  const [cue, setCue] = useState<ScreeningStop | null>(null);
  const [stopped, setStopped] = useState<{ batch: number; n: number } | null>(null);
  const [round, setRound] = useState(0);
  const [error, setError] = useState<string | null>(null);
  // Read with each batch of the queue. Without it the queue works as before: a cue missing is
  // no reason to stop a screening.
  const readCue = useCallback(() => {
    fetchScreeningStop(scenarioId).then(setCue).catch(() => setCue(null));
  }, [scenarioId]);
  const restart = () => { setRound((n) => n + 1); onDecided?.(); };
  const undoStop = async () => {
    if (!stopped) return;
    setError(null);
    try {
      await undoBulkExclusion(scenarioId, stopped.batch);
      setStopped(null);
      restart();
    } catch (e) {
      setError(errorText(e));
    }
  };
  return (
    <div className="space-y-3">
      {(titles || (cue?.titles_left ?? 0) > 0) && (
        <div role="group" aria-label={q("whichLabel")} className="flex flex-wrap gap-2">
          {[false, true].map((v) => (
            <button key={String(v)} type="button" aria-pressed={titles === v} onClick={() => setTitles(v)}
              className={`rounded-full border px-2.5 py-1 text-[11px] transition ${titles === v
                ? "border-gold-400/40 bg-gold-500/15 text-gold-300"
                : "border-white/15 bg-white/5 text-white/70 hover:text-white"}`}>
              {v ? fill(q("whichTitles"), { n: cue?.titles_left ?? 0 }) : q("whichAbstracts")}
            </button>
          ))}
        </div>
      )}
      {!titles && cue && (
        <StopCue scenarioId={scenarioId} cue={cue} onStopped={(batch, n) => { setStopped({ batch, n }); restart(); }} />
      )}
      {stopped && !titles && (
        <p className="flex flex-wrap items-center gap-2 text-xs text-white/75" role="status" data-testid="queue-stopped">
          <span>{fill(q("stopDone"), { n: stopped.n })}</span>
          <button type="button" onClick={() => void undoStop()}
            className="inline-flex items-center gap-1 text-white/70 underline underline-offset-2 hover:text-white">
            <RotateCcw size={11} /> {q("stopUndo")}
          </button>
        </p>
      )}
      {error && <ErrorBox message={error} />}
      <Queue key={`${titles}:${round}`} scenarioId={scenarioId} titles={titles} onDecided={onDecided} onRead={readCue} />
    </div>
  );
}

/** The other records of the review with this title: a congress abstract and its article, two
 *  versions of a review, or the same record twice. Said, never decided for the reviewer. */
function SameTitle({ scenarioId, articleId }: { scenarioId: string; articleId: number }) {
  const { t } = useI18n();
  const q = (k: string) => t(`scenarioDetail.queue.${k}`);
  const [found, setFound] = useState<{ total: number; records: Array<NeighbourArticle & { ref: string }> } | null>(null);
  useEffect(() => {
    let live = true;
    // An aid beside the record: when it cannot be read, the screening goes on without it.
    fetchSameTitle(scenarioId, articleId).then((d) => { if (live) setFound(d); }).catch(() => {});
    return () => { live = false; };
  }, [scenarioId, articleId]);
  if (!found?.records?.length) return null;
  return (
    <div className="rounded-xl border border-gold-500/25 bg-gold-500/5 px-3 py-2 text-xs text-white/85 space-y-1" data-testid="queue-same-title">
      <p className="font-medium">{found.total === 1 ? q("sameTitleOne") : q("sameTitleMany").replace("{n}", String(found.total))}</p>
      <ul className="space-y-0.5">
        {found.records.map((r) => (
          <li key={r.id}>
            {[r.ref, r.year, r.journal, r.doi].filter(Boolean).join(" · ")}
            <span className="text-muted"> ({q(r.status === "included" ? "sameTitleIncluded" : r.status === "excluded" ? "sameTitleExcluded" : "sameTitlePending")})</span>
          </li>
        ))}
      </ul>
      <p className="text-[11px] text-muted">{q("sameTitleHint")}</p>
    </div>
  );
}

function Queue({ scenarioId, titles, onDecided, onRead }: {
  scenarioId: string;
  /** The records without an abstract, judged on their title. */
  titles: boolean;
  onDecided?: () => void;
  /** Each time a batch is asked for: the order and the cue are read again with it. */
  onRead: () => void;
}) {
  const { t } = useI18n();
  const q = (k: string) => t(`scenarioDetail.queue.${k}`);
  const [items, setItems] = useState<CorpusArticle[]>([]);
  const [later, setLater] = useState<CorpusArticle[]>([]);
  const [left, setLeft] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const [done, setDone] = useState<Decided[]>([]);
  const [readNonce, setReadNonce] = useState(0);
  // The records put off, by id: a new read keeps them at the end, not at the head.
  const laterIds = useRef<Set<number>>(new Set());
  // Those the server would not let one person decide (a vote waits for the other reviewer's,
  // another decision was written meanwhile): out of this queue, which would serve them again.
  const refusedIds = useRef<Set<number>>(new Set());

  useEffect(() => {
    let alive = true;
    setLoading(true);
    onRead();
    fetchScenarioCorpus(scenarioId, { toScreen: true, noAbstract: titles, limit: BATCH + laterIds.current.size + refusedIds.current.size })
      .then((d) => {
        if (!alive) return;
        setItems(d.articles.filter((a) => !laterIds.current.has(a.id) && !refusedIds.current.has(a.id)));
        const refused = d.articles.filter((a) => refusedIds.current.has(a.id)).length;
        setLeft((d.filtered_total ?? d.articles.length) - refused);
        setLoadError(null);
      })
      .catch((e) => { if (alive) setLoadError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, readNonce, titles, onRead]);

  const fromLater = items.length === 0;
  const current: CorpusArticle | null = items[0] ?? later[0] ?? null;

  // The batch is screened and the server holds more: read the next twenty.
  useEffect(() => {
    if (!loading && items.length === 0 && left != null && left - later.length > 0) setReadNonce((n) => n + 1);
  }, [loading, items.length, left, later.length]);

  const leave = useCallback((id: number) => {
    setLater((l) => l.filter((a) => a.id !== id));
    laterIds.current.delete(id);
    setItems((l) => l.filter((a) => a.id !== id));
    setLeft((n) => (n == null ? n : Math.max(0, n - 1)));
  }, []);

  const decide = useCallback(async (status: "included" | "excluded", reason?: string) => {
    if (!current || busy) return;
    setBusy(true);
    setSaveError(null);
    setChoosing(false);
    try {
      await screenArticle(scenarioId, current.id, status, reason, undefined, "pending");
    } catch (e) {
      setSaveError(errorText(e));
      if (e instanceof ApiError && e.status === 409) {
        refusedIds.current.add(current.id);
        leave(current.id);
      }
      setBusy(false);
      return;
    }
    leave(current.id);
    setDone((d) => [...d, { article: current, status }]);
    setBusy(false);
    onDecided?.();
  }, [current, busy, leave, scenarioId, onDecided]);

  const putOff = useCallback(() => {
    if (!current || busy) return;
    setChoosing(false);
    if (fromLater) {
      setLater((l) => (l.length > 1 ? [...l.slice(1), l[0]] : l));
    } else {
      laterIds.current.add(current.id);
      setItems((l) => l.slice(1));
      setLater((l) => [...l, current]);
    }
  }, [current, busy, fromLater]);

  const undo = useCallback(async () => {
    const last = done[done.length - 1];
    if (!last || busy) return;
    setBusy(true);
    setSaveError(null);
    try {
      await screenArticle(scenarioId, last.article.id, "pending", undefined, undefined, last.status);
    } catch (e) {
      setSaveError(errorText(e));
      // Another decision stands there now: this one can no longer be undone from here.
      if (e instanceof ApiError && e.status === 409) setDone((d) => d.slice(0, -1));
      setBusy(false);
      return;
    }
    setDone((d) => d.slice(0, -1));
    setItems((l) => [last.article, ...l]);
    setLeft((n) => (n == null ? n : n + 1));
    setBusy(false);
    onDecided?.();
  }, [done, busy, scenarioId, onDecided]);

  // Registered as the record is drawn (a layout effect), so that a key pressed as soon as
  // the record shows reaches the listener that knows it.
  useLayoutEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || typing(e)) return;
      const k = e.key.toLowerCase();
      if (choosing && /^[1-7]$/.test(k)) {
        e.preventDefault();
        void decide("excluded", EXCLUSION_REASONS[Number(k) - 1].value);
      } else if (choosing && k === "escape") {
        setChoosing(false);
      } else if (k === "i") {
        e.preventDefault();
        void decide("included");
      } else if (k === "e") {
        e.preventDefault();
        if (current) setChoosing(true);
      } else if (k === "p" || k === "l") {
        e.preventDefault();
        putOff();
      } else if (k === "z" || k === "u") {
        e.preventDefault();
        void undo();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [choosing, current, decide, putOff, undo]);

  if (loadError && left == null) return <ErrorBox message={loadError} />;
  // The first read, or the next twenty while nothing is left on screen.
  if (loading && !current) return <LoadingSpinner />;

  const last = done[done.length - 1];
  const source = current ? (current.doi ? `https://doi.org/${current.doi}` : current.url) : null;
  // « ; » joins "Family, Given" names. Without one: a single such name, or an older list
  // joined by commas ("Doe J, Roe K").
  const stored = current?.authors ?? "";
  const oneName = !stored.includes(";") && stored.split(",").length === 2 && !/\s/.test(stored.split(",")[0].trim());
  const names = (stored.includes(";") ? stored.split(";") : oneName ? [stored] : stored.split(","))
    .map((a) => a.trim()).filter(Boolean);
  const authors = names.length ? names.slice(0, 3).join("; ") + (names.length > 3 ? " et al." : "") : null;

  return (
    <section aria-label={q("title")} data-testid="screening-queue" className="space-y-3">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-white/70" role="status">
        <span data-testid="queue-left">
          {(left ?? 0) === 1 ? q("leftOne") : q("leftMany").replace("{n}", (left ?? 0).toLocaleString())}
        </span>
        {later.length > 0 && (
          <span className="text-gold-300">{q("laterCount").replace("{n}", later.length.toLocaleString())}</span>
        )}
      </p>

      {current ? (
        <article className="rounded-2xl border border-white/10 bg-white/5 p-4 space-y-3" data-testid="queue-article">
          {fromLater && <p className="text-[11px] text-gold-300">{q("laterBack")}</p>}
          <h3 className="text-base font-semibold leading-snug text-white">{current.title}</h3>
          <NoticeBadge notice={current.notice} />
          <p className="text-xs text-muted">
            {[current.year, current.journal, authors].filter(Boolean).join(" · ")}
          </p>
          <EligibilityBadge article={current} />
          <SameTitle key={current.id} scenarioId={scenarioId} articleId={current.id} />
          {source && (
            <a href={source} target="_blank" rel="noreferrer noopener"
              className="inline-flex items-center gap-1 text-xs text-brand-300 underline underline-offset-2 hover:text-brand-200">
              {q("source")} <ExternalLink size={11} />
            </a>
          )}
          <p className="whitespace-pre-line text-sm leading-6 text-white/85">
            {titles ? <span className="text-muted">{q("noAbstract")}</span> : current.abstract}
          </p>
          {current.keywords && <p className="text-[11px] text-muted">{current.keywords}</p>}
        </article>
      ) : (
        <p className="flex items-center gap-2 rounded-2xl border border-emerald-500/25 bg-emerald-500/5 p-4 text-sm text-white/85"
          data-testid="queue-done">
          <Check size={14} className="text-emerald-300" /> {q(titles ? "doneTitles" : "done")}
        </p>
      )}

      {current && (
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" onClick={() => void decide("included")} disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
            <Check size={12} /> {q("include")} <Key>I</Key>
          </button>
          <button type="button" onClick={() => setChoosing((c) => !c)} disabled={busy} aria-expanded={choosing}
            className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/40 bg-rose-500/10 px-3 py-1.5 text-xs font-semibold text-rose-300 hover:bg-rose-500/20 disabled:opacity-50">
            <X size={12} /> {q("exclude")} <Key>E</Key>
          </button>
          <button type="button" onClick={putOff} disabled={busy}
            className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/75 hover:bg-white/10 disabled:opacity-50">
            <Clock size={12} /> {q("later")} <Key>{q("keyLater")}</Key>
          </button>
          {busy && <Loader2 size={13} className="animate-spin text-muted" aria-label={q("saving")} />}
        </div>
      )}

      {current && choosing && (
        <div role="group" aria-label={q("why")} className="space-y-1.5" data-testid="queue-reasons">
          <p className="text-[11px] text-muted">{q("why")}</p>
          <div className="flex flex-wrap gap-2">
            {EXCLUSION_REASONS.map((r, i) => (
              <button key={r.value} type="button" onClick={() => void decide("excluded", r.value)} disabled={busy}
                className="inline-flex items-center rounded-full border border-rose-500/30 px-2.5 py-1 text-[11px] text-rose-300 hover:bg-rose-500/10 disabled:opacity-50">
                {t(`scenarioDetail.articleRow.${r.label}`)} <Key>{i + 1}</Key>
              </button>
            ))}
          </div>
        </div>
      )}

      {last && (
        <p className="flex flex-wrap items-center gap-2 text-[11px] text-muted" data-testid="queue-last">
          <span>
            {q(last.status === "included" ? "lastIncluded" : "lastExcluded").replace("{title}", last.article.title)}
          </span>
          <button type="button" onClick={() => void undo()} disabled={busy}
            className="inline-flex items-center gap-1 text-white/70 underline underline-offset-2 hover:text-white disabled:opacity-50">
            <RotateCcw size={11} /> {q("undo")} <Key>Z</Key>
          </button>
        </p>
      )}

      {current && <p className="text-[11px] text-muted">{q("keysHint")}</p>}
      {saveError && <ErrorBox message={q("saveFailed").replace("{reason}", saveError)} />}
    </section>
  );
}
