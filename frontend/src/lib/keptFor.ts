// What a tab read, kept between two activations. The Stats tab sent its five requests
// again each time it was shown, a few seconds apart when one goes back and forth between
// tabs, for library-wide figures that move by a few documents an hour (audit A9-25). Its
// payloads stay in the App's state: within `STATS_KEEP_MS` of the read, and in the same
// interface language, showing the tab again shows them and asks nothing.

/** How long the Stats tab's payloads are shown again without being read again (ms). */
export const STATS_KEEP_MS = 60_000;

export interface Kept {
  /** When the payloads were asked for (ms since the epoch). */
  at: number;
  /** What they depend on: the interface language (the scenario titles are localised). */
  key: string;
}

/** Whether payloads asked for at `kept.at` for `kept.key` may be shown again at `now`
 *  for `key`, without a read. A clock that went back reads as expired. Pure. */
export function stillKept(kept: Kept | null, key: string, now: number, keepMs = STATS_KEEP_MS): boolean {
  if (!kept || kept.key !== key) return false;
  const age = now - kept.at;
  return age >= 0 && age < keepMs;
}
