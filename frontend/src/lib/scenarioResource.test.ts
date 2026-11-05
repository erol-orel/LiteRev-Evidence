import { describe, expect, it, vi } from "vitest";
import { GLOBAL_KEY, ResourceCache, noteApiWrite, urlNamesScenario } from "./scenarioResource";
import { safeFetch } from "./api";

// The cache of a scenario page (WP-26, audit A8-13): sibling tabs share one read, a tab round
// trip reads nothing again while the answer is fresh, and a write to the scenario forgets
// what was kept for it.

function clock(start = 1_000_000) {
  let now = start;
  return { now: () => now, advance: (ms: number) => { now += ms; } };
}

describe("the scenario page's cache", () => {
  it("serves a fresh answer again without a read, and reads again once it is stale", async () => {
    const c = clock();
    const cache = new ResourceCache("usr-a", c.now);
    const fetcher = vi.fn(async () => ({ v: fetcher.mock.calls.length }));
    expect(await cache.read("spec", fetcher, 1000)).toEqual({ v: 1 });
    c.advance(999);
    expect(await cache.read("spec", fetcher, 1000)).toEqual({ v: 1 });
    expect(fetcher).toHaveBeenCalledTimes(1);
    c.advance(1);
    expect(cache.peek("spec", 1000)).toEqual({ value: { v: 1 }, fresh: false });
    expect(await cache.read("spec", fetcher, 1000)).toEqual({ v: 2 });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("gives two readers of the same key one read", async () => {
    const cache = new ResourceCache("usr-a");
    let release!: (v: string) => void;
    const fetcher = vi.fn(() => new Promise<string>((r) => { release = r; }));
    const a = cache.read("connectors", fetcher);
    const b = cache.read("connectors", fetcher);
    release("list");
    expect(await a).toBe("list");
    expect(await b).toBe("list");
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it("does not keep a failed read", async () => {
    const cache = new ResourceCache("usr-a");
    await expect(cache.read("spec", async () => { throw new Error("down"); })).rejects.toThrow("down");
    expect(cache.peek("spec")).toBeUndefined();
    expect(await cache.read("spec", async () => "up")).toBe("up");
  });

  it("forgets the scenario's answers at a write the API accepts for it, and keeps the global ones", async () => {
    const cache = new ResourceCache("usr-a");
    const stop = cache.followWrites();
    cache.put("spec:usr-a:en", "spec");
    cache.put(`${GLOBAL_KEY}connectors`, "connectors");
    noteApiWrite("/api/scenarios/usr-b/screen");             // another scenario
    expect(cache.peek("spec:usr-a:en")).toBeDefined();
    noteApiWrite("/api/scenarios/usr-a/double-blind/decision?x=1");
    expect(cache.peek("spec:usr-a:en")).toBeUndefined();
    expect(cache.peek(`${GLOBAL_KEY}connectors`)?.value).toBe("connectors");
    stop();
    cache.put("spec:usr-a:en", "spec");
    noteApiWrite("/api/scenarios/usr-a/settings");
    expect(cache.peek("spec:usr-a:en")).toBeDefined();         // no longer followed
  });

  it("does not keep an answer asked before a write landed", async () => {
    const cache = new ResourceCache("usr-a");
    const stop = cache.followWrites();
    let release!: (v: string) => void;
    const reading = cache.read("corpus:saved", () => new Promise<string>((r) => { release = r; }));
    noteApiWrite("/api/scenarios/usr-a/screen");
    release("before the write");
    expect(await reading).toBe("before the write");
    expect(cache.peek("corpus:saved")).toBeUndefined();
    stop();
  });

  it("hears the writes safeFetch sends, and only the accepted writes", async () => {
    const cache = new ResourceCache("usr-a");
    const stop = cache.followWrites();
    const ok = { ok: true, status: 200, headers: new Headers() } as unknown as Response;
    const refused = { ok: false, status: 403, headers: new Headers() } as unknown as Response;
    const fetchMock = vi.fn(async () => ok);
    vi.stubGlobal("fetch", fetchMock);

    cache.put("spec", "kept");
    await safeFetch("/api/scenarios/usr-a/model/spec");                    // a read
    expect(cache.peek("spec")).toBeDefined();
    fetchMock.mockResolvedValueOnce(refused);
    await safeFetch("/api/scenarios/usr-a/model/spec", { method: "PATCH" });   // refused
    expect(cache.peek("spec")).toBeDefined();
    await safeFetch("/api/scenarios/usr-a/model/spec", { method: "PATCH" });   // accepted
    expect(cache.peek("spec")).toBeUndefined();
    stop();
  });

  it("finds the scenario among the path's segments only", () => {
    expect(urlNamesScenario("/api/user-scenarios/usr-a/counts", "usr-a")).toBe(true);
    expect(urlNamesScenario("/api/scenarios/usr-a", "usr-a")).toBe(true);
    expect(urlNamesScenario("/api/scenarios/usr-ab/screen", "usr-a")).toBe(false);
    expect(urlNamesScenario("/api/search?scenario=usr-a", "usr-a")).toBe(false);
  });
});
