import { describe, expect, it } from "vitest";
import { STATS_KEEP_MS, stillKept } from "./keptFor";

describe("stillKept: the Stats tab keeps its payloads a minute between activations", () => {
  const kept = { at: 1_000_000, key: "fr" };

  it("keeps them within the minute, in the same language", () => {
    expect(STATS_KEEP_MS).toBe(60_000);
    expect(stillKept(kept, "fr", kept.at)).toBe(true);
    expect(stillKept(kept, "fr", kept.at + 59_999)).toBe(true);
  });

  it("reads them again after the minute", () => {
    expect(stillKept(kept, "fr", kept.at + 60_000)).toBe(false);
    expect(stillKept(kept, "fr", kept.at + 3_600_000)).toBe(false);
  });

  it("reads them again in another language, and when nothing was read", () => {
    expect(stillKept(kept, "en", kept.at + 1)).toBe(false);
    expect(stillKept(null, "fr", kept.at)).toBe(false);
  });

  it("reads them again when the clock went back", () => {
    expect(stillKept(kept, "fr", kept.at - 1)).toBe(false);
  });
});
