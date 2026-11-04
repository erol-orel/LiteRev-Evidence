/** The pages loaded on demand (WP-37) are files named after a hash of their content, and a
 *  deploy replaces them all: a tab opened before it asks, for the first scenario it opens, for
 *  a file that no longer exists. Vite says so with the `vite:preloadError` event, and the tab
 *  reloads once to read the new index and its files. A second failure within the minute is not
 *  a deploy: it is left to the error boundary of the page, which says so, rather than a loop
 *  of reloads. Without session storage, nothing is reloaded, for the same reason. */
const RELOADED_AT = "literev-stale-chunk-reload";
export const STALE_CHUNK_WINDOW_MS = 60_000;

export function reloadOnStaleChunk(win: Window = window, now: () => number = Date.now): () => void {
  const onError = () => {
    try {
      const last = Number(win.sessionStorage.getItem(RELOADED_AT)) || 0;
      if (now() - last < STALE_CHUNK_WINDOW_MS) return;
      win.sessionStorage.setItem(RELOADED_AT, String(now()));
    } catch {
      return;
    }
    win.location.reload();
  };
  win.addEventListener("vite:preloadError", onError);
  return () => win.removeEventListener("vite:preloadError", onError);
}
