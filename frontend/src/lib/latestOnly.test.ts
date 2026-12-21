import { describe, expect, it } from "vitest";
import { latestOnly } from "./latestOnly";

// The search page's detail panel: an article clicked, then another before the first answer
// lands. The first answer, landing last, used to show its title, abstract and DOI under the
// second article.

describe("the answer to the last request only", () => {
  it("drops an older request's answer, even one for the same article asked again", () => {
    const latest = latestOnly();
    const a = latest.begin();
    const b = latest.begin();
    expect(a()).toBe(false);
    expect(b()).toBe(true);
    const a2 = latest.begin();
    expect(b()).toBe(false);
    expect(a2()).toBe(true);
  });

  it("drops every request in flight once the selection is cleared", () => {
    const latest = latestOnly();
    const a = latest.begin();
    latest.reset();
    expect(a()).toBe(false);
  });

  it("keeps a detail read in order when answers land out of order", async () => {
    const latest = latestOnly();
    let shown: string | null = null;
    const load = async (answer: Promise<string>) => {
      const mine = latest.begin();
      const detail = await answer;
      if (mine()) shown = detail;
    };
    let releaseA!: (v: string) => void;
    const slowA = new Promise<string>((r) => { releaseA = r; });
    const first = load(slowA);
    await load(Promise.resolve("detail of B"));
    releaseA("detail of A");
    await first;
    expect(shown).toBe("detail of B");
  });
});
