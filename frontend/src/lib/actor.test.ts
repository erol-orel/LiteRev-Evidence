import { describe, expect, it } from "vitest";
import { actorLabel } from "./actor";

const WORDS: Record<string, string> = { "accessKey.byUser": "by {name}", "accessKey.masterKey": "the master key" };
const t = (path: string) => WORDS[path] ?? path;

describe("actorLabel: the key behind a reviewer's write (WP-39)", () => {
  it("names the user, or the master key", () => {
    expect(actorLabel(t, "Alice")).toBe("by Alice");
    expect(actorLabel(t, "master")).toBe("by the master key");
  });

  it("says nothing for a write made before the authors were recorded", () => {
    expect(actorLabel(t, null)).toBeNull();
    expect(actorLabel(t, undefined)).toBeNull();
    expect(actorLabel(t, "")).toBeNull();
  });
});
