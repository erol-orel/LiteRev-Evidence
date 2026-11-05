// The counts of a scenario page, read by the two places that show them (WP-26, audit A8-12).
//
// The page held the counts in its own state and polled them every 5 s while a pipeline ran:
// each answer re-rendered the whole page, the tab on screen and the 200 rows of the corpus
// list, for two numbers in the header. The poll now writes into a small store the page
// creates and never reads; the header and the review tab subscribe to it, and only they
// render again when a number moves. An answer equal to the one shown changes nothing.

import { createContext, useContext, useEffect, useMemo, useRef, useSyncExternalStore } from "react";
import { fetchScenarioCounts, type ScenarioCounts } from "./api";
import { pollJob } from "./poll";

/** Every 5 s while a search or a pipeline runs (every 15 s after five minutes). */
export const COUNTS_POLL_MS = 5000;

export interface CountsStore {
  get: () => ScenarioCounts | null;
  set: (counts: ScenarioCounts) => void;
  subscribe: (listener: () => void) => () => void;
  /** Reads the counts once more, now (after a decision, a threshold saved). */
  refresh: () => void;
}

export function createCountsStore(read: () => Promise<ScenarioCounts>): CountsStore {
  let value: ScenarioCounts | null = null;
  let shown = "";
  const listeners = new Set<() => void>();
  const store: CountsStore = {
    get: () => value,
    set: (counts) => {
      const text = JSON.stringify(counts);
      if (text === shown) return;
      shown = text;
      value = counts;
      for (const listener of [...listeners]) listener();
    },
    subscribe: (listener) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    refresh: () => { read().then(store.set).catch(() => {}); },
  };
  return store;
}

/** The store of the scenario page on screen. */
export const ScenarioCountsContext = createContext<CountsStore | null>(null);

const NO_COUNTS = (): ScenarioCounts | null => null;
const NO_SUBSCRIPTION = () => () => {};

/** The counts of the scenario page (null until read, and outside a page), and the way to
 *  read them again. Renders again only when they change. */
export function useScenarioCounts(): { counts: ScenarioCounts | null; refresh: () => void } {
  const store = useContext(ScenarioCountsContext);
  const counts = useSyncExternalStore(store?.subscribe ?? NO_SUBSCRIPTION, store?.get ?? NO_COUNTS);
  return { counts, refresh: store?.refresh ?? noop };
}

function noop() { /* no page, nothing to read */ }

/** The page's side: creates the store of `scenarioId` and polls it at once, then while the
 *  server says a search or a pipeline runs. `onFinished` is called once when a run the poll
 *  saw running has ended. The page itself does not render again on each answer. */
export function useCountsPoll(scenarioId: string, enabled: boolean, onFinished: () => void): CountsStore {
  const store = useMemo(() => createCountsStore(() => fetchScenarioCounts(scenarioId)), [scenarioId]);
  const finished = useRef(onFinished);
  useEffect(() => { finished.current = onFinished; });
  useEffect(() => {
    if (!enabled) return;
    let alive = true;
    let sawRunning = false;
    // A read that failed was tried again every 15 s for as long as the page stayed open
    // (audit A8-40): several failures in a row end it (`pollJob`).
    const job = pollJob({
      intervalMs: COUNTS_POLL_MS, firstDelayMs: 0,
      read: () => fetchScenarioCounts(scenarioId),
      running: (c) => c.in_progress,
      onStatus: (c) => {
        store.set(c);
        if (c.in_progress) sawRunning = true;
      },
    });
    void job.promise.then((end) => {
      if (!alive || end.kind !== "done" || !sawRunning) return;
      finished.current();
    });
    return () => { alive = false; job.cancel(); };
  }, [scenarioId, enabled, store]);
  return store;
}
