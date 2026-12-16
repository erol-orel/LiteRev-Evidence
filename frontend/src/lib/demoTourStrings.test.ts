import { describe, expect, it } from "vitest";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

/** The demo tour (frontend/demo) finds the interface by its strings, `T.scenarioDetail...`.
 *  A string the interface no longer has made `getByText(undefined)` throw, and the site's video
 *  failed every run for days (the reading card replaced the PICO's strings): each one the tour
 *  reads must exist in both languages, so that such a change fails here, on its own pull request. */
describe("the demo tour's strings", () => {
  const sources = import.meta.glob<string>("../../demo/*.ts", { query: "?raw", import: "default", eager: true });
  const keys = new Set<string>();
  for (const text of Object.values(sources)) {
    for (const m of text.matchAll(/\bT\.([A-Za-z0-9_.]+)/g)) keys.add(m[1]);
  }

  it("finds the strings the tour reads", () => {
    expect(keys.size).toBeGreaterThan(20);
  });

  it.each([["en", en], ["fr", fr]] as const)("are all in the %s interface", (_, L) => {
    const missing = [...keys].filter((k) => {
      let v: unknown = L;
      for (const part of k.split(".")) v = v && typeof v === "object" ? (v as Record<string, unknown>)[part] : undefined;
      return v === undefined;
    });
    expect(missing).toEqual([]);
  });
});
