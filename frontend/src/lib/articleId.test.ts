import { describe, expect, it } from "vitest";
import type { ExtractionArticle } from "./api";
import { ARTICLE_ID_PREFIX, articleRef, matchesArticleRef, parseArticleRef } from "./articleId";
import { filterArticles } from "./extraction";
import { picoRows } from "./picoRows";

// The ID a reviewer of the ISS could not find: the one every LiteRev export writes in its `ID`
// column (api/exports.py `article_ref`), shown beside each article and typed into the filters.

describe("the LiteRev ID of an article", () => {
  it("is LR and the article id, as the exports write it", () => {
    expect(ARTICLE_ID_PREFIX).toBe("LR");
    expect(articleRef(12345)).toBe("LR12345");
    expect(articleRef("7")).toBe("LR7");
    expect(articleRef(null)).toBe("");
    expect(articleRef(undefined)).toBe("");
  });

  it("is read back from a query in any case, and names one article only", () => {
    expect(parseArticleRef(" lr42 ")).toBe(42);
    expect(parseArticleRef("LR42")).toBe(42);
    expect(parseArticleRef("42")).toBeNull();
    expect(parseArticleRef("LR42 avian")).toBeNull();
    expect(matchesArticleRef("LR12", 12)).toBe(true);
    expect(matchesArticleRef("LR12", 123)).toBe(false);
  });
});

const ext = (id: number, title: string): ExtractionArticle => ({
  id, title, year: 2024, doi: null, journal: null, has_extraction: true, source: "fulltext", text_truncated: false,
  coverage: { sex_gender: id === 1 }, n_observations: 1, n_quote_found: 1, attempts: 1, n_reviewed: 0, n_rejected: 0,
  n_conflict: 0,
});

describe("the list filters find an article by its ID", () => {
  it("the extraction table: by title, or by ID", () => {
    const items = [ext(1, "Sex and H5N1"), ext(12, "Poultry workers"), ext(123, "Live bird markets")];
    const view = { filter: "all" as const, item: null, itemMode: "reports" as const };
    // LR12 is the ID of one article, and a prefix of another's: it finds the one.
    expect(filterArticles(items, { ...view, search: "lr12" }).map((a) => a.id)).toEqual([12]);
    expect(filterArticles(items, { ...view, search: "LR1" }).map((a) => a.id)).toEqual([1]);
    expect(filterArticles(items, { ...view, search: "poultry" }).map((a) => a.id)).toEqual([12]);
  });

  it("the PICO table: by title, or by ID", () => {
    const rows = [1, 2, 3].map((id) => ({ id, title: `Paper ${id}`, year: 2020 + id, has_pico: true,
                                         pico_confidence: null, study_design: null }));
    expect(picoRows(rows, "all", "LR2", "year").map((a) => a.id)).toEqual([2]);
    expect(picoRows(rows, "all", "paper", "year").map((a) => a.id)).toEqual([3, 2, 1]);
  });
});
