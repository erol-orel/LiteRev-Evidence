import { useCallback, useSyncExternalStore } from "react";
import { useKeyAccess, type KeyAccessState } from "./access";

// The expert mode of the review page (Lot C, 10 December 2026). Off, the page says what to do
// next in plain words and keeps out of sight what only someone tuning the review reads: the
// completeness of every output (ReadinessStrip), the relevance scores card, the sources and
// the years of the corpus, the terms between "above the threshold" and "relevant". On, it
// shows them as it always did.
//
// Off by default for a user key, the people the seven steps are for; on by default for the
// master key and the read-only key of the demo tour, whose pages stay as they were. The choice
// is kept in this browser only (a per-viewer convenience: the server never reads it). Storage
// can be missing or refuse (a private window, blocked site data): the choice then lasts until
// the page is reloaded.

const STORAGE_KEY = "literev.expert";
let memory: boolean | null = null;
const listeners = new Set<() => void>();

function readChoice(): boolean | null {
  if (memory !== null) return memory;
  try {
    const v = window.localStorage.getItem(STORAGE_KEY);
    return v === "on" ? true : v === "off" ? false : null;
  } catch {
    return null;
  }
}

/** Turns the expert mode on or off in this browser. */
export function setExpertMode(on: boolean): void {
  memory = on;
  try {
    window.localStorage.setItem(STORAGE_KEY, on ? "on" : "off");
  } catch {
    // kept in memory only
  }
  listeners.forEach((l) => l());
}

/** Forgets the choice made in this page: the tests. */
export function forgetExpertChoice(): void {
  memory = null;
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** The mode a key has when this browser made no choice: off for a user key only. While the
 *  key's role is not known yet, on: nothing is taken away from a page before it is known for
 *  whom it is drawn. */
export function expertByDefault(access: KeyAccessState): boolean {
  return !(access.status === "known" && access.role === "user");
}

/** Whether the expert mode is on, and the switch. */
export function useExpertMode(): { on: boolean; setOn: (on: boolean) => void } {
  const access = useKeyAccess();
  const choice = useSyncExternalStore(subscribe, readChoice, () => null);
  const setOn = useCallback((on: boolean) => setExpertMode(on), []);
  return { on: choice ?? expertByDefault(access), setOn };
}
