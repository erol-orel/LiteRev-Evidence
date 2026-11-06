import { createContext, useContext, useEffect, useSyncExternalStore } from "react";
import { fetchKeyAccess, type KeyAccess } from "./api";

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
  | { status: "known"; role: KeyRole }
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

/** Asks the server once (later calls share the answer). A failed answer is not kept: the next
 *  call asks again. */
export function loadKeyAccess(): Promise<KeyAccessState> {
  // Through a promise from the start: whatever the call throws becomes a failed answer.
  asked ??= Promise.resolve().then(() => fetchKeyAccess()).then(
    (a) => {
      const role = roleOf(a);
      if (role) return settle({ status: "known", role });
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
export function primeKeyAccess(role: KeyRole): void {
  const next = settle({ status: "known", role });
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

/** Who may change the scenario a page shows: "any" key that writes (a user scenario, which a
 *  user key reaches only when it owns it), or the "master" key alone (a built-in scenario,
 *  which every key reads and only the master changes). Outside a scenario's page: "any". */
export type ScenarioWriters = "any" | "master";
export const ScenarioWritersContext = createContext<ScenarioWriters>("any");

export function useCanWrite(): boolean {
  const s = useKeyAccess();
  return useContext(ScenarioWritersContext) === "master" ? isMasterIn(s) : canWriteIn(s);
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
