import { describe, expect, it } from "vitest";
import type { ExtractionArticle } from "./api";
import { COVERAGE_KEYS, editIsValid, editPayload, filterArticles, kappaBand, listProgressKey, quotesToCheck, share, shouldReloadList, sortArticles } from "./extraction";

const art = (id: number, over: Partial<ExtractionArticle> = {}): ExtractionArticle => ({
  id, title: `Paper ${id}`, year: 2020 + id, doi: null, journal: null, has_extraction: true,
  source: "fulltext", text_truncated: false,
  coverage: Object.fromEntries(COVERAGE_KEYS.map((k) => [k, false])),
  n_observations: 4, n_quote_found: 4, attempts: 0, n_reviewed: 0, n_rejected: 0, n_conflict: 0, ...over,
});

const view = { filter: "all" as const, search: "", item: null, itemMode: "reports" as const };

describe("share", () => {
  it("is a whole percentage and never NaN", () => {
    expect(share(34, 120)).toBe(28);
    expect(share(0, 0)).toBe(0);
    expect(share(5, 0)).toBe(0);
    expect(share(150, 100)).toBe(100);
    expect(share(Number.NaN, 10)).toBe(0);
  });
});

describe("filterArticles", () => {
  const items = [
    art(1, { coverage: { ...art(1).coverage!, sex_gender: true } }),
    art(2),
    art(3, { has_extraction: false, source: null, coverage: null, n_observations: 0, n_quote_found: 0 }),
    art(4, { n_quote_found: 1 }),
  ];

  it("splits extracted from pending", () => {
    expect(filterArticles(items, { ...view, filter: "extracted" }).map((a) => a.id)).toEqual([1, 2, 4]);
    expect(filterArticles(items, { ...view, filter: "pending" }).map((a) => a.id)).toEqual([3]);
  });

  it("lists the articles whose quotes need a check", () => {
    expect(quotesToCheck(items[3])).toBe(3);
    expect(filterArticles(items, { ...view, filter: "quote_missing" }).map((a) => a.id)).toEqual([4]);
  });

  it("filters by an item reported, or not reported, and never counts an unread article either way", () => {
    expect(filterArticles(items, { ...view, item: "sex_gender" }).map((a) => a.id)).toEqual([1]);
    const missing = filterArticles(items, { ...view, item: "sex_gender", itemMode: "missing" }).map((a) => a.id);
    expect(missing).toEqual([2, 4]);
    expect(missing).not.toContain(3);
  });

  it("searches the title without caring about case", () => {
    expect(filterArticles(items, { ...view, search: "PAPER 2" }).map((a) => a.id)).toEqual([2]);
  });
});

describe("sortArticles", () => {
  it("sorts by year, rows or quotes to check, without touching the input", () => {
    const items = [art(1, { n_observations: 9, n_quote_found: 9 }), art(2, { n_observations: 2, n_quote_found: 2 }), art(3, { n_quote_found: 0 })];
    const before = items.map((a) => a.id);
    expect(sortArticles(items, "year").map((a) => a.id)).toEqual([3, 2, 1]);
    expect(sortArticles(items, "rows").map((a) => a.id)).toEqual([1, 3, 2]);
    expect(sortArticles(items, "quotes")[0].id).toBe(3);
    expect(items.map((a) => a.id)).toEqual(before);
  });

  it("puts the papers that were read before the ones that were not, in every sort", () => {
    const items = [art(9, { has_extraction: false, source: null, coverage: null, n_observations: 0, n_quote_found: 0 }), art(1)];
    for (const by of ["year", "rows", "quotes"] as const) {
      expect(sortArticles(items, by).map((a) => a.id)).toEqual([1, 9]);
    }
  });
});

describe("review filters", () => {
  const items = [
    art(1, { n_reviewed: 4 }),
    art(2, { n_reviewed: 1, n_conflict: 1 }),
    art(3, { has_extraction: false, source: null, coverage: null, n_observations: 0, n_quote_found: 0 }),
    art(4),
  ];
  const v = { filter: "all" as const, search: "", item: null, itemMode: "reports" as const };

  it("lists the papers that still have rows to review, and only extracted ones", () => {
    expect(filterArticles(items, { ...v, filter: "to_review" }).map((a) => a.id)).toEqual([2, 4]);
  });
  it("lists the papers with a disagreement between reviewers", () => {
    expect(filterArticles(items, { ...v, filter: "conflict" }).map((a) => a.id)).toEqual([2]);
  });
});

describe("kappaBand", () => {
  it("puts a score in the usual words and never guesses when it is undefined", () => {
    expect(kappaBand(null)).toBe("undefined");
    expect(kappaBand(Number.NaN)).toBe("undefined");
    expect(kappaBand(-0.1)).toBe("poor");
    expect(kappaBand(0.4)).toBe("moderate");
    expect(kappaBand(0.7)).toBe("substantial");
    expect(kappaBand(0.9)).toBe("almost");
  });
});

describe("edit payload", () => {
  const f = { value: "4,5", n_cases: "", pop_risk: "12", covariate: " male " };
  it("reads a decimal comma, clears an empty number and trims the label", () => {
    expect(editPayload(f)).toEqual({ value: 4.5, n_cases: null, pop_risk: 12, covariate: "male" });
  });
  it("rejects a typed value that is not a number, or an empty label", () => {
    expect(editIsValid(f)).toBe(true);
    expect(editIsValid({ ...f, value: "abc" })).toBe(false);
    expect(editIsValid({ ...f, covariate: "  " })).toBe(false);
  });
});

describe("listProgressKey and shouldReloadList (audit A9-21)", () => {
  const st = (n: number, done: number, running = true) =>
    ({ n_extracted: n, running, job: { total: 50, done, failed: 0 } });

  it("refetches the list only when the run moved, at most every third tick", () => {
    const key = listProgressKey(st(10, 4));
    expect(shouldReloadList(key, st(10, 4), 3)).toBe(false);          // nothing moved: no 5,000-row page
    expect(shouldReloadList(key, st(11, 5), 2)).toBe(false);          // moved, not the third tick yet
    expect(shouldReloadList(key, st(11, 5), 3)).toBe(true);
    expect(shouldReloadList(key, st(10, 5), 6)).toBe(true);           // a re-read moved a row
  });

  it("always refetches once the run has ended", () => {
    const key = listProgressKey(st(10, 4));
    expect(shouldReloadList(key, st(10, 4, false), 1)).toBe(true);
    expect(shouldReloadList(null, { n_extracted: 0, running: true, job: null }, 3)).toBe(true);
  });
});
