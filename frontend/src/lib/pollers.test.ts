import { describe, expect, it } from "vitest";

/** Every source of the app, as text (Vite's raw import: the app's tsconfig has no @types/node). */
const SOURCES = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw", import: "default", eager: true,
}) as Record<string, string>;

const source = (name: string) => {
  const hit = Object.entries(SOURCES).find(([file]) => file.endsWith(`/${name}`));
  if (!hit) throw new Error(`no source ${name}`);
  return hit[1];
};
const screens = () => Object.entries(SOURCES).filter(([file]) => !/\.test\.tsx?$/.test(file));

/** WP-23 (audit A9-26): four hand-written loops polled next to `pollJob`, each with its own
 *  stop rule (none, 40 reads, 120 reads, the first error). The behaviour of the ported ones
 *  is pinned where they live (App.test.tsx, Pollers.test.tsx, poll.test.ts); this pins that
 *  no new one comes back by the side door. */
describe("the pollers of the interface", () => {
  it("leave no setInterval reading the API: the one left counts the seconds of a search", () => {
    const found = screens().flatMap(([file, src]) =>
      [...src.matchAll(/setInterval\(([^\n]*)/g)].map((m) => `${file.split("/").pop()}: ${m[1].trim()}`));
    expect(found).toEqual([expect.stringMatching(/^App\.tsx: \(\) => setSearchElapsed/)]);
  });

  it("follow a job of the server with pollJob in every screen that waits for one", () => {
    // The scenario page is a shell and one module per section since WP-37: each section that
    // waits for a job is named here.
    for (const name of ["App.tsx", "ExtractionSection.tsx", "ReadinessStrip.tsx", "CorpusSection.tsx",
                        "ThresholdSection.tsx", "EvidencesSection.tsx", "ClusteringSection.tsx",
                        "KnowledgeGraphSection.tsx", "VariablesSection.tsx", "ModelMonitorSection.tsx",
                        "EnrichmentSection.tsx", "RecommendedActions.tsx", "useEmbeddingStatus.ts"]) {
      expect(source(name), name).toMatch(/\bpollJob\(/);
    }
    // The rebuild of the readiness strip: no loop of 120 reads of 4 s any more.
    expect(source("ReadinessStrip.tsx")).not.toMatch(/setTimeout\(r, ?\d+\)/);
  });

  it("wait in no loop of their own, but the search's, already on the rules of pollJob", () => {
    const sleeps = screens().flatMap(([file, src]) =>
      [...src.matchAll(/await new Promise\(\(?r\)? => setTimeout\(r, ([^\n]*)/g)]
        .map((m) => `${file.split("/").pop()}: ${m[1].trim()}`));
    expect(sleeps).toEqual([
      // The search's progress: `pollDelay` and POLL_MAX_ERRORS, with its own grace rules.
      expect.stringMatching(/^App\.tsx: pollDelay\(/),
      // One retry of the final read of the list.
      "App.tsx: 1500));",
    ]);
  });
});
