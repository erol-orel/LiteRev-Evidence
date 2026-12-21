// The answer to the LAST request only. A screen that reads one thing at a time (the detail
// of the article selected) can be asked again before the first answer lands; if the first
// lands last, it must not take the place of the second. Each request gets its own token
// (not its id: asking A, then B, then A again must still drop the first A), and `reset`
// drops every one in flight.

export interface LatestOnly {
  /** A new request: the function it returns says whether it is still the last one. */
  begin: () => () => boolean;
  /** No request is the last any more (the selection was cleared). */
  reset: () => void;
}

export function latestOnly(): LatestOnly {
  let current: object | null = null;
  return {
    begin: () => {
      const token = {};
      current = token;
      return () => current === token;
    },
    reset: () => { current = null; },
  };
}
