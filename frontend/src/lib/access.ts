import { useEffect, useState } from "react";
import { fetchKeyAccess } from "./api";

// What the key in hand may do, asked once per page load (GET /access/me): a read-only key, the
// public demo tour's, is shown no action the server would refuse it.
let asked: Promise<boolean> | null = null;

/** Resolves true when the key may write. A failed answer reads true: the server still refuses a
 *  write it would not take, and the action says why next to its button. */
export function keyMayWrite(): Promise<boolean> {
  asked ??= fetchKeyAccess().then((a) => !a.read_only, () => true);
  return asked;
}

/** Forgets the answer: the tests, and a key that changed. */
export function forgetKeyAccess(): void {
  asked = null;
}

/** False until the server has answered, then whether the key may write: an action a read-only
 *  key would be refused never shows, not even for a moment. */
export function useKeyMayWrite(): boolean {
  const [may, setMay] = useState(false);
  useEffect(() => {
    let alive = true;
    void keyMayWrite().then((v) => { if (alive) setMay(v); });
    return () => { alive = false; };
  }, []);
  return may;
}
