import { useCallback, useSyncExternalStore } from "react";
import { useHasPreview, useKeyAccess } from "./access";

// The previews a key can be given (api/core.py, `KNOWN_PREVIEWS`): a new part of the interface
// that the keys trying it see, while every other key keeps the interface as it is (delivery 2,
// 11 November 2026). The master key sees every one; the admin panel switches one on for a user
// key (`PUT /admin/users/{id}/previews`).
//
//   review_steps  the review page as the poster's seven steps in a left rail, with three tools
//                 at every step, instead of its nine tabs.
//   forecast      the forecast workspace (Today, Season, Decisions, Data, Model, Setup) and its
//                 light front door for the services (#ops).
//   one_health    not a preview but a capability kept for some keys: the reviews the key
//                 creates extract with the One Health template (api/scenario_store.py,
//                 PROFILES). The interface reads what a review IS from its capabilities
//                 (`one_health`), never from this flag of the key looking at it.
//
// Since 9 December 2026 a key that works in the app (a user key, an invited one included) has
// the seven steps only, without the way back to the tabs (`useReviewSteps`): one way through a
// review for the people who use it. The master key keeps both, and the read-only key of the
// demo tour the tabs it films, unless the admin panel gives it the steps.
export const PREVIEW_REVIEW_STEPS = "review_steps";
export const PREVIEW_FORECAST = "forecast";
export const PREVIEW_ONE_HEALTH = "one_health";
export const KNOWN_PREVIEWS: readonly string[] = [PREVIEW_REVIEW_STEPS, PREVIEW_FORECAST, PREVIEW_ONE_HEALTH];

// Whoever tries a preview can go back to the classic interface, and back again: the choice is
// kept in this browser only (a per-viewer convenience: the server never reads it). Storage can
// be missing or refuse (a private window, blocked site data): the preview then shows, and the
// choice lasts until the page is reloaded.
const STORAGE_PREFIX = "literev.preview.";
const memory = new Map<string, boolean>();
const listeners = new Set<() => void>();

function readClassic(name: string): boolean {
  if (memory.has(name)) return memory.get(name) as boolean;
  try {
    return window.localStorage.getItem(STORAGE_PREFIX + name) === "classic";
  } catch {
    return false;
  }
}

/** Shows the classic interface instead of the preview `name` (true), or the preview again. */
export function setPreviewClassic(name: string, classic: boolean): void {
  memory.set(name, classic);
  try {
    if (classic) window.localStorage.setItem(STORAGE_PREFIX + name, "classic");
    else window.localStorage.removeItem(STORAGE_PREFIX + name);
  } catch {
    // kept in memory only
  }
  listeners.forEach((l) => l());
}

/** Forgets the choices made in this page: the tests. */
export function forgetPreviewChoices(): void {
  memory.clear();
  listeners.forEach((l) => l());
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

/** For the preview `name`: whether this key tries it (`offered`), whether it is shown now
 *  (`shown`: offered, and not sent back to the classic interface in this browser), and the
 *  switch between the two. */
export function usePreview(name: string): { offered: boolean; shown: boolean; setShown: (on: boolean) => void } {
  const offered = useHasPreview(name);
  const classic = useSyncExternalStore(subscribe, () => readClassic(name), () => false);
  const setShown = useCallback((on: boolean) => setPreviewClassic(name, !on), [name]);
  return { offered, shown: offered && !classic, setShown };
}

/** The seven-step review for this key: `forced` for a key that works in the app (a user key),
 *  which has no way back to the tabs; otherwise the preview, offered to the master key and to
 *  a read-only key the admin panel gives it, and shown until it is sent back to the tabs in
 *  this browser. While the key's role is not known yet nothing is forced, as nothing is
 *  offered before `GET /access/me` answers (`useHasPreview`). */
export function useReviewSteps(): { offered: boolean; forced: boolean; shown: boolean; setShown: (on: boolean) => void } {
  const preview = usePreview(PREVIEW_REVIEW_STEPS);
  const access = useKeyAccess();
  const forced = access.status === "known" && access.role === "user";
  return { offered: forced || preview.offered, forced, shown: forced || preview.shown, setShown: preview.setShown };
}
