import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { errorText } from "./api";

/** A write the screen launched, as the screen needs it: is it running, and why did it fail.
 *
 *  A click that failed used to say nothing: the error went to the console, or to an
 *  `alert()` that stopped the page, and the button came back as if the write had happened.
 *  `run` keeps `busy` true while the write runs and `error` set to its reason once it
 *  failed, for the button to show next to itself. A second click, or a second Enter, while
 *  the first is still running does nothing: one write, not two.
 *
 *  `runOn(key, ...)` is the same for a list whose rows share one action (a card, an article
 *  row): each row has its own busy state and its own error, and one row's write does not
 *  hold back another's. */
export interface Action<A extends unknown[], R> {
  /** Runs the write. Resolves with its result, or `undefined` when it failed (the reason is
   *  in `error`) or was refused because the previous run had not finished. */
  run: (...args: A) => Promise<R | undefined>;
  runOn: (key: string, ...args: A) => Promise<R | undefined>;
  /** The state of `run`. */
  busy: boolean;
  error: string | null;
  /** The state of `runOn` for this row. */
  busyOn: (key: string) => boolean;
  errorOn: (key: string) => string | null;
  /** Forgets the error of `run`, or of one row. */
  clear: (key?: string) => void;
}

/** The key `run` keeps its state under: no row's key can be it. */
const OWN = "\u0000";

type RowState = { busy: boolean; error: string | null };

export function useAction<A extends unknown[], R>(fn: (...args: A) => Promise<R>): Action<A, R> {
  const [rows, setRows] = useState<Record<string, RowState>>({});
  // The latest closure: a write reads the state of the render that launched it.
  const fnRef = useRef(fn);
  useLayoutEffect(() => { fnRef.current = fn; });
  const running = useRef(new Set<string>());
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const start = useCallback(async (key: string, args: A): Promise<R | undefined> => {
    if (running.current.has(key)) return undefined;
    running.current.add(key);
    const put = (s: RowState) => { if (mounted.current) setRows((prev) => ({ ...prev, [key]: s })); };
    put({ busy: true, error: null });
    try {
      const out = await fnRef.current(...args);
      put({ busy: false, error: null });
      return out;
    } catch (e) {
      put({ busy: false, error: errorText(e) });
      return undefined;
    } finally {
      running.current.delete(key);
    }
  }, []);

  const run = useCallback((...args: A) => start(OWN, args), [start]);
  const runOn = useCallback((key: string, ...args: A) => start(key, args), [start]);
  const clear = useCallback((key: string = OWN) => setRows((prev) => (
    prev[key] ? { ...prev, [key]: { ...prev[key], error: null } } : prev)), []);
  return {
    run, runOn, clear,
    busy: rows[OWN]?.busy ?? false,
    error: rows[OWN]?.error ?? null,
    busyOn: (key: string) => rows[key]?.busy ?? false,
    errorOn: (key: string) => rows[key]?.error ?? null,
  };
}
