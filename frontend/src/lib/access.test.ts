import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  canWrite, canWriteIn, forgetKeyAccess, isMaster, isMasterIn, keyMayWrite, keyRole, loadKeyAccess,
  primeKeyAccess, roleOf,
} from "./access";

// The three kinds of key the server knows (api/core.py, `access_refusal`), read once from
// GET /access/me: the master key does everything, a user key writes on its own scenarios, a
// read-only key only reads. `hasApiKey()` was always true inside the app, so every button that
// asked it showed to every key, and answered 403 to two kinds of them.

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function stubMe(body: unknown, status = 200) {
  const fetchMock = vi.fn(async () => answer(body, status));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  forgetKeyAccess();
});

describe("the role a key has", () => {
  it("is read from `role`, or from `kind` and `read_only` on a server from before it", () => {
    expect(roleOf({ role: "master", kind: "master", read_only: false, name: null })).toBe("master");
    expect(roleOf({ role: "read_only", kind: "user", read_only: true, name: "Tour" })).toBe("read_only");
    expect(roleOf({ kind: "master", read_only: false, name: null })).toBe("master");
    expect(roleOf({ kind: "user", read_only: false, name: "Ula" })).toBe("user");
    expect(roleOf({ kind: "user", read_only: true, name: "Tour" })).toBe("read_only");
    expect(roleOf({ read_only: false })).toBe("user");
    expect(roleOf({ read_only: true })).toBe("read_only");
    expect(roleOf({})).toBeNull();
    expect(roleOf(null)).toBeNull();
  });

  it.each([
    ["master", true, true],
    ["user", true, false],
    ["read_only", false, false],
  ] as const)("a %s key: may write %s, master %s", async (role, write, master) => {
    stubMe({ role, kind: role === "master" ? "master" : "user", read_only: role === "read_only", name: null });
    await loadKeyAccess();
    expect(keyRole()).toBe(role);
    expect(canWrite()).toBe(write);
    expect(isMaster()).toBe(master);
    expect(await keyMayWrite()).toBe(write);
  });

  it("is asked once for every button of the page", async () => {
    const fetchMock = stubMe({ role: "user", kind: "user", read_only: false, name: "Ula" });
    await Promise.all([loadKeyAccess(), loadKeyAccess(), keyMayWrite()]);
    await loadKeyAccess();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(String((fetchMock.mock.calls[0] as unknown[])[0])).toBe("/api/access/me");
  });

  it("shows nothing that writes before the answer, not even for a moment", () => {
    expect(keyRole()).toBeNull();
    expect(canWrite()).toBe(false);
    expect(isMaster()).toBe(false);
  });

  it("lets a failed answer show the writes (the server still refuses) but never the master's, and asks again", async () => {
    // A 404 (a server older than the route): not retried, unlike a 5xx.
    const fetchMock = stubMe({ detail: "Not Found" }, 404);
    const state = await loadKeyAccess();
    expect(state.status).toBe("failed");
    expect(canWriteIn(state)).toBe(true);
    expect(isMasterIn(state)).toBe(false);
    stubMe({ role: "master", kind: "master", read_only: false, name: null });
    await loadKeyAccess();
    expect(isMaster()).toBe(true);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("can be set without asking, for the tests of the buttons", () => {
    const fetchMock = stubMe({});
    primeKeyAccess("read_only");
    expect(canWrite()).toBe(false);
    primeKeyAccess("master");
    expect(isMaster()).toBe(true);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
