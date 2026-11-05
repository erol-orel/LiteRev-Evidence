import { describe, expect, it, vi } from "vitest";
import { STALE_CHUNK_WINDOW_MS, reloadOnStaleChunk } from "./staleChunk";

/** A window with its own event target, session storage and reload. */
function fakeWindow(storage: Storage | null) {
  const target = new EventTarget();
  const reload = vi.fn();
  const win = {
    addEventListener: target.addEventListener.bind(target),
    removeEventListener: target.removeEventListener.bind(target),
    get sessionStorage(): Storage {
      if (!storage) throw new DOMException("denied", "SecurityError");
      return storage;
    },
    location: { reload },
  } as unknown as Window;
  const fail = () => target.dispatchEvent(new Event("vite:preloadError", { cancelable: true }));
  return { win, reload, fail };
}

function memoryStorage(): Storage {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
    clear: () => m.clear(),
    key: () => null,
    get length() { return m.size; },
  };
}

describe("a page that cannot load its file after a deploy (WP-37)", () => {
  it("reloads the tab once, then leaves a second failure within the minute to the page", () => {
    let clock = 1_000_000;
    const { win, reload, fail } = fakeWindow(memoryStorage());
    const stop = reloadOnStaleChunk(win, () => clock);
    fail();
    expect(reload).toHaveBeenCalledTimes(1);
    clock += STALE_CHUNK_WINDOW_MS - 1;
    fail();
    expect(reload).toHaveBeenCalledTimes(1);
    clock += 1;
    fail();
    expect(reload).toHaveBeenCalledTimes(2);
    stop();
    clock += STALE_CHUNK_WINDOW_MS;
    fail();
    expect(reload).toHaveBeenCalledTimes(2);
  });

  it("reloads nothing when it cannot remember having reloaded", () => {
    const { win, reload, fail } = fakeWindow(null);
    reloadOnStaleChunk(win, () => 5);
    fail();
    expect(reload).not.toHaveBeenCalled();
  });
});
