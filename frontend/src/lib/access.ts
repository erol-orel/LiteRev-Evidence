import { createContext, useContext, useEffect, useSyncExternalStore } from "react";
import { fetchKeyAccess, type KeyAccess, type ScenarioRole } from "./api";

// What the key in hand may do, asked once per page load (GET /access/me) and read by every
// button that writes. Inside the app a key is always set (the access key screen stands in front
// of it otherwise), so "a key is set" said nothing: the server knows three kinds of key
// (api/core.py, `access_refusal`), and each button shows for the keys the server would serve.
//
//   master     everything, the whole server's maintenance included;
//   user       the shared library and its own scenarios, read and write (the only scenarios
//              it can open: another user's answers 404);
//   read_only  GET only (the public demo tour's key).
export type KeyRole = "master" | "user" | "read_only";

/** Where the answer stands: not asked or on its way, known, or failed (network, old server). */
export type KeyAccessState =
  | { status: "pending"; role: null }
  | { status: "known"; role: KeyRole; previews?: readonly string[]; guest?: boolean }
  | { status: "failed"; role: null };

const PENDING: KeyAccessState = { status: "pending", role: null };
let state: KeyAccessState = PENDING;
let asked: Promise<KeyAccessState> | null = null;
const listeners = new Set<() => void>();

function settle(next: KeyAccessState): KeyAccessState {
  state = next;
  listeners.forEach((l) => l());
  return next;
}

/** The role an answer of `GET /access/me` names: its `role`, or the one its `kind` and
 *  `read_only` make (a server from before `role`). Null for an answer that names neither. */
export function roleOf(a: Partial<KeyAccess> | null | undefined): KeyRole | null {
  if (!a) return null;
  if (a.role === "master" || a.role === "user" || a.role === "read_only") return a.role;
  if (a.kind === "master") return "master";
  if (a.kind === "user") return a.read_only ? "read_only" : "user";
  // `read_only` alone says what a key may do on its scenarios, never that it is the master.
  if (typeof a.read_only === "boolean") return a.read_only ? "read_only" : "user";
  return null;
}

/** The previews an answer of `GET /access/me` names: its list of names, or none (a server
 *  from before them, an answer that is not a list). */
export function previewsOf(a: Partial<KeyAccess> | null | undefined): readonly string[] {
  const p = a?.previews;
  return Array.isArray(p) ? p.filter((x): x is string => typeof x === "string") : [];
}

/** Asks the server once (later calls share the answer). A failed answer is not kept: the next
 *  call asks again. */
export function loadKeyAccess(): Promise<KeyAccessState> {
  // Through a promise from the start: whatever the call throws becomes a failed answer.
  asked ??= Promise.resolve().then(() => fetchKeyAccess()).then(
    (a) => {
      const role = roleOf(a);
      if (role) return settle({ status: "known", role, previews: previewsOf(a), guest: a?.guest === true });
      asked = null;
      return settle({ status: "failed", role: null });
    },
    () => {
      asked = null;
      return settle({ status: "failed", role: null });
    },
  );
  return asked;
}

/** Forgets the answer: the tests, and a key that changed. */
export function forgetKeyAccess(): void {
  asked = null;
  settle(PENDING);
}

/** Sets the answer without asking the server: the tests of the buttons, which then need no
 *  `/access/me` among the calls they count. */
export function primeKeyAccess(role: KeyRole, previews: readonly string[] = [], guest = false): void {
  const next = settle({ status: "known", role, previews, guest });
  asked = Promise.resolve(next);
}

/** The role, once the server has said it; null before, or when it could not be read. */
export function keyRole(): KeyRole | null {
  return state.role;
}

/** Whether the key may write: on its own scenarios for a user key, everywhere for the master.
 *  False until the server has answered, so that an action a read-only key would be refused
 *  never shows, not even for a moment. A failed answer reads true: the server still refuses a
 *  write it would not take, and the action says why next to its button. */
export function canWriteIn(s: KeyAccessState): boolean {
  if (s.status === "failed") return true;
  return s.status === "known" && s.role !== "read_only";
}

/** Whether the server has said this key tries the preview `name`. False until it has
 *  answered, and when it could not: a preview never shows by default. */
export function hasPreviewIn(s: KeyAccessState, name: string): boolean {
  return s.status === "known" && (s.previews ?? []).includes(name);
}

/** Whether the key is the master key: the actions on the whole server (the library's
 *  maintenance, the NUTS list, the enrichment batches, the living review's run). False until
 *  the server has said so, and when it could not. */
export function isMasterIn(s: KeyAccessState): boolean {
  return s.status === "known" && s.role === "master";
}

/** Whether the server has said the key only reads: what a note about a missing write
 *  button waits for, so that the note never shows to a key that may write while its role is
 *  still being asked. */
export function isReadOnlyIn(s: KeyAccessState): boolean {
  return s.status === "known" && s.role === "read_only";
}

/** Whether the server has said the key is not the master: what a note about a master-only
 *  action waits for. */
export function isKnownNotMasterIn(s: KeyAccessState): boolean {
  return s.status === "known" && s.role !== "master";
}

export function canWrite(): boolean {
  return canWriteIn(state);
}

export function isMaster(): boolean {
  return isMasterIn(state);
}

/** Resolves true when the key may write (`canWrite`, once the server has answered). */
export function keyMayWrite(): Promise<boolean> {
  return loadKeyAccess().then(canWriteIn);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

const snapshot = () => state;

/** The state of the answer, for a component: asked at its first mount, shared by every other. */
export function useKeyAccess(): KeyAccessState {
  const s = useSyncExternalStore(subscribe, snapshot, snapshot);
  useEffect(() => {
    if (s.status !== "known") void loadKeyAccess();
  }, [s.status]);
  return s;
}

/** May this key change what it is shown: any key that writes. A scenario's page shows a
 *  scenario the key owns (a user key reaches no other), so the same answer holds there; the
 *  built-in scenarios, which every key read and only the master changed, were removed on
 *  7 November 2026, and the context that told a page so went with them. */
export function useCanWrite(): boolean {
  // Inside a review, a viewer's key writes nothing there, whatever it may do elsewhere.
  const role = useContext(ScenarioRoleContext);
  return canWriteIn(useKeyAccess()) && role !== "viewer";
}

/** The role of the key in the review the page shows (`UserScenario.my_role`), provided by the
 *  scenario's page; null outside a review. A reviewer writes the review's work (its decisions,
 *  votes, extraction review), and the server refuses it the rest with a sentence saying so; a
 *  viewer writes nothing there (`useCanWrite`). */
export const ScenarioRoleContext = createContext<ScenarioRole | null>(null);

export function useScenarioRole(): ScenarioRole | null {
  return useContext(ScenarioRoleContext);
}

/** Whether the key owns the review the page shows (or no review is shown): what its search,
 *  settings, generations, members and deletion wait for. */
export function useIsScenarioOwner(): boolean {
  const role = useContext(ScenarioRoleContext);
  return role === null || role === "owner";
}

/** Whether the server has said the key was made by an invitation: it works inside the reviews
 *  it was invited to, and starts none of its own (no new search). */
export function isGuestIn(s: KeyAccessState): boolean {
  return s.status === "known" && s.guest === true;
}

export function useIsGuest(): boolean {
  return isGuestIn(useKeyAccess());
}

/** Whether this key tries the preview `name` (lib/preview.ts names them). */
export function useHasPreview(name: string): boolean {
  return hasPreviewIn(useKeyAccess(), name);
}

export function useIsMaster(): boolean {
  return isMasterIn(useKeyAccess());
}

/** The name `useCanWrite` had first. */
export function useIsReadOnly(): boolean {
  return isReadOnlyIn(useKeyAccess());
}

export function useIsKnownNotMaster(): boolean {
  return isKnownNotMasterIn(useKeyAccess());
}

export const useKeyMayWrite = useCanWrite;
