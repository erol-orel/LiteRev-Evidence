// What a scenario page reads, kept for its tabs (WP-26, audit A8-13).
//
// Every visit of a tab read everything again, and sibling sub-tabs read the same resources
// on their own: the model spec three times (SEIR, variables, model), the list of data
// connectors twice, the first page of the corpus at every return to the corpus. The page now
// holds one `ResourceCache`, given to its tabs by `ScenarioResourceContext`:
//
//   - an answer is served again, without a read, for `RESOURCE_FRESH_MS` after it arrived;
//   - past that, it is still shown at once, and read again behind it (stale-while-revalidate);
//   - two readers of the same key while a read is in flight share that read;
//   - any write the API accepts for the scenario (lib/api.ts calls `noteApiWrite`) forgets
//     what was kept for it, so that nothing written is ever answered by a copy from before;
//   - the cache lives and dies with the scenario page: a component rendered without one
//     (a test, another page) gets a cache of its own, which shares nothing.

import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";

/** How long an answer is served again without a read (ms). A tab round trip takes seconds. */
export const RESOURCE_FRESH_MS = 60_000;

/** The prefix of a key that does not depend on the scenario (the data connectors): a write
 *  to the scenario leaves it. */
export const GLOBAL_KEY = "global:";

type Entry = { has: boolean; value?: unknown; at: number; pending?: Promise<unknown> };

export class ResourceCache {
  private entries = new Map<string, Entry>();
  // Bumped by every `forget`: a read that started before it does not write its answer back.
  private generation = 0;
  private readonly now: () => number;
  /** The scenario whose answers are kept ("" for none). */
  readonly scenarioId: string;

  constructor(scenarioId = "", now: () => number = () => Date.now()) {
    this.scenarioId = scenarioId;
    this.now = now;
  }

  /** Forgets what is kept for the scenario at every write the API accepts for it (the global
   *  keys stay). Returns the way to stop. */
  followWrites(): () => void {
    return onApiWrite((url) => {
      if (this.scenarioId && urlNamesScenario(url, this.scenarioId)) {
        this.forget((key) => !key.startsWith(GLOBAL_KEY));
      }
    });
  }

  /** What is kept for `key`, and whether it is still fresh. */
  peek<T>(key: string, maxAgeMs = RESOURCE_FRESH_MS): { value: T; fresh: boolean } | undefined {
    const e = this.entries.get(key);
    if (!e || !e.has) return undefined;
    const age = this.now() - e.at;
    return { value: e.value as T, fresh: age >= 0 && age < maxAgeMs };
  }

  /** The kept answer while it is fresh; otherwise the read in flight, or a new one. */
  read<T>(key: string, fetcher: () => Promise<T>, maxAgeMs = RESOURCE_FRESH_MS): Promise<T> {
    const kept = this.peek<T>(key, maxAgeMs);
    if (kept?.fresh) return Promise.resolve(kept.value);
    return this.revalidate(key, fetcher);
  }

  /** Reads `key` again, joining a read already in flight. */
  revalidate<T>(key: string, fetcher: () => Promise<T>): Promise<T> {
    const e = this.entries.get(key);
    if (e?.pending) return e.pending as Promise<T>;
    const gen = this.generation;
    const settle = () => {
      const cur = this.entries.get(key);
      if (cur?.pending === pending) cur.pending = undefined;
    };
    const pending: Promise<T> = fetcher().then(
      (value) => {
        settle();
        if (gen === this.generation) this.entries.set(key, { has: true, value, at: this.now() });
        return value;
      },
      (err: unknown) => {
        settle();
        throw err;
      },
    );
    this.entries.set(key, { has: e?.has ?? false, value: e?.value, at: e?.at ?? 0, pending });
    return pending;
  }

  /** Keeps `value` as the answer for `key`, as of now (a list changed on screen). */
  put<T>(key: string, value: T): void {
    const e = this.entries.get(key);
    this.entries.set(key, { has: true, value, at: this.now(), pending: e?.pending });
  }

  /** Forgets what `which` selects (every key by default), and any answer still on its way. */
  forget(which: (key: string) => boolean = () => true): void {
    this.generation += 1;
    for (const key of [...this.entries.keys()]) if (which(key)) this.entries.delete(key);
  }
}

/** The cache of the scenario page on screen. */
export const ScenarioResourceContext = createContext<ResourceCache | null>(null);

/** The page's cache, or one of the component's own outside a scenario page. */
export function useResourceCache(): ResourceCache {
  const shared = useContext(ScenarioResourceContext);
  const [own] = useState(() => new ResourceCache());
  return shared ?? own;
}

export interface ScenarioResource<T> {
  /** The answer on screen: the kept one, or the last one read. */
  data: T | undefined;
  error: unknown;
  /** Nothing to show yet. */
  loading: boolean;
  /** A read is running behind what is shown. */
  refreshing: boolean;
  /** Reads again now, keeping what is shown until the answer arrives. */
  reload: () => void;
}

/** One resource of the scenario page, read through its cache. `key` names the answer (with
 *  everything it depends on: the scenario is the page's, the language is not); `null` reads
 *  nothing. A new key keeps the previous answer on screen until its own arrives: a change of
 *  language reads again without a spinner. */
export function useScenarioResource<T>(
  key: string | null,
  fetcher: () => Promise<T>,
  opts: { maxAgeMs?: number } = {},
): ScenarioResource<T> {
  const cache = useResourceCache();
  const maxAgeMs = opts.maxAgeMs ?? RESOURCE_FRESH_MS;
  const fetcherRef = useRef(fetcher);
  useEffect(() => { fetcherRef.current = fetcher; });
  // The answer is the cache's: one kept by another page's cache (another scenario) is not.
  const [state, setState] = useState<{ owner: ResourceCache; data: T | undefined; error: unknown; refreshing: boolean }>(
    () => ({ owner: cache, data: key ? cache.peek<T>(key, maxAgeMs)?.value : undefined, error: null, refreshing: false }));
  const [nonce, setNonce] = useState(0);
  const handledNonce = useRef(0);

  useEffect(() => {
    if (!key) return;
    let alive = true;
    const forced = nonce !== handledNonce.current;
    handledNonce.current = nonce;
    const kept = cache.peek<T>(key, maxAgeMs);
    if (kept?.fresh && !forced) {
      setState({ owner: cache, data: kept.value, error: null, refreshing: false });
      return;
    }
    setState((s) => ({
      owner: cache, data: kept ? kept.value : (s.owner === cache ? s.data : undefined),
      error: null, refreshing: true,
    }));
    const read = forced ? cache.revalidate(key, () => fetcherRef.current())
      : cache.read(key, () => fetcherRef.current(), maxAgeMs);
    read.then(
      (data) => { if (alive) setState({ owner: cache, data, error: null, refreshing: false }); },
      (error: unknown) => { if (alive) setState((s) => ({ ...s, error, refreshing: false })); },
    );
    return () => { alive = false; };
  }, [cache, key, maxAgeMs, nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);
  const data = state.owner === cache ? state.data : undefined;
  return {
    data,
    error: state.owner === cache ? state.error : null,
    loading: key !== null && data === undefined && (state.owner !== cache || state.error === null),
    refreshing: state.refreshing,
    reload,
  };
}

// ── Writes ────────────────────────────────────────────────────────────────────────────
// lib/api.ts says here every write the API accepted; the scenario page forgets what it kept
// for the scenario the write names.

type WriteListener = (url: string) => void;
const writeListeners = new Set<WriteListener>();

/** Called by `safeFetch` for every write (not a GET) the API answered with success. */
export function noteApiWrite(url: string): void {
  for (const listener of [...writeListeners]) listener(url);
}

/** Listens to the API's accepted writes; returns the way to stop. */
export function onApiWrite(listener: WriteListener): () => void {
  writeListeners.add(listener);
  return () => { writeListeners.delete(listener); };
}

/** Whether `url` names the scenario `scenarioId` as one of its path segments. */
export function urlNamesScenario(url: string, scenarioId: string): boolean {
  const path = url.split(/[?#]/)[0];
  return path.split("/").some((segment) => {
    try {
      return decodeURIComponent(segment) === scenarioId;
    } catch {
      return segment === scenarioId;
    }
  });
}
