import { describe, expect, it } from "vitest";
import { pagerItems } from "./pager";

describe("the pager of a long list", () => {
  it("shows every page of a short list", () => {
    expect(pagerItems(0, 1)).toEqual([0]);
    expect(pagerItems(1, 3)).toEqual([0, 1, 2]);
  });

  it("keeps the first, the last and the neighbours of the page shown, with gaps between", () => {
    expect(pagerItems(0, 40)).toEqual([0, 1, "gap", 39]);
    expect(pagerItems(10, 40)).toEqual([0, "gap", 9, 10, 11, "gap", 39]);
    expect(pagerItems(39, 40)).toEqual([0, "gap", 38, 39]);
  });

  it("draws no gap where no page is skipped", () => {
    expect(pagerItems(2, 6)).toEqual([0, 1, 2, 3, "gap", 5]);
    expect(pagerItems(3, 6)).toEqual([0, "gap", 2, 3, 4, 5]);
  });
});
