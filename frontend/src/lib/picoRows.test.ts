import { describe, expect, it } from "vitest";
import { picoRows } from "./picoRows";

const row = (id: number, title: string, year: number | null, has_pico: boolean,
             pico_confidence: number | null = null, study_design: string | null = null) =>
  ({ id, title, year, has_pico, pico_confidence, study_design });

const ROWS = [
  row(1, "Avian flu in poultry workers", 2019, true, 0.4, "cohort"),
  row(2, "Seroprevalence of H5N1", 2023, false, null, "cross-sectional"),
  row(3, "Backyard POULTRY and exposure", 2021, true, 0.9, "case-control"),
  row(4, "Untitled survey", null, false),
];

describe("the rows of the PICO table (WP-23)", () => {
  it("keeps the filter and the title search, case aside", () => {
    expect(picoRows(ROWS, "with_pico", "", "year").map((a) => a.id)).toEqual([3, 1]);
    expect(picoRows(ROWS, "without_pico", "", "year").map((a) => a.id)).toEqual([2, 4]);
    expect(picoRows(ROWS, "all", "poultry", "year").map((a) => a.id)).toEqual([3, 1]);
  });

  it("sorts newest first, most confident first, or by study design", () => {
    expect(picoRows(ROWS, "all", "", "year").map((a) => a.id)).toEqual([2, 3, 1, 4]);
    expect(picoRows(ROWS, "all", "", "confidence").map((a) => a.id)).toEqual([3, 1, 2, 4]);
    expect(picoRows(ROWS, "all", "", "design").map((a) => a.id)).toEqual([4, 3, 1, 2]);
  });

  it("never reorders the rows it reads", () => {
    const before = ROWS.map((a) => a.id);
    picoRows(ROWS, "all", "", "confidence");
    expect(ROWS.map((a) => a.id)).toEqual(before);
  });
});
