import { describe, expect, it } from "vitest";

/** Every source of the app, as text: Vite's raw import, since the app's tsconfig has no
 *  @types/node (the same reading as the locale check of i18n.test.tsx). */
const SOURCES = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw", import: "default", eager: true,
}) as Record<string, string>;

// Vite names a file of this folder "./api.ts", whatever the pattern.
const API = Object.keys(SOURCES).find((f) => f === "./api.ts" || f.endsWith("/lib/api.ts")) ?? "";
const api = SOURCES[API];

const isTest = (file: string) => /\.test\.tsx?$/.test(file);
const count = (src: string, name: string) =>
  (src.match(new RegExp(`(?<![\\w$])${name.replace(/\$/g, "\\$")}(?![\\w$])`, "g")) ?? []).length;

function exported(kinds: string): string[] {
  const re = new RegExp(`^export\\s+(?:async\\s+)?(?:${kinds})\\s+([A-Za-z_$][\\w$]*)`, "gm");
  return [...api.matchAll(re)].map((m) => m[1]);
}

/** WP-29 (audit A9-31): `api.ts` exported functions no screen called (eight of them, and
 *  the types of their answers), and helpers only the file itself used. An export is now
 *  read by another module, and a function serves the application, not only its tests. */
describe("what api.ts exports is used", () => {
  it("finds the client module and its exports", () => {
    expect(api).toBeTruthy();
    expect(exported("function").length).toBeGreaterThan(100);
  });

  const values = exported("function|const|let|class");

  it("exports no function that only api.ts itself reads", () => {
    const unread = values.filter((name) => Object.entries(SOURCES)
      .every(([file, src]) => file === API || count(src, name) === 0));
    expect(unread).toEqual([]);
  });

  it("keeps no function that only a test calls", () => {
    const testOnly = values.filter((name) => {
      const inApi = count(api, name) - 1;   // its own declaration is not a use
      const inScreens = Object.entries(SOURCES)
        .filter(([file]) => file !== API && !isTest(file))
        .reduce((n, [, src]) => n + count(src, name), 0);
      return inApi + inScreens === 0;
    });
    expect(testOnly).toEqual([]);
  });

  it("exports no type that nothing reads", () => {
    const unread = exported("interface|type").filter((name) =>
      Object.values(SOURCES).reduce((n, src) => n + count(src, name), 0) <= 1);
    expect(unread).toEqual([]);
  });
});
