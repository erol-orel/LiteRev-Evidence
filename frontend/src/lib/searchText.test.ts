import { describe, expect, it } from "vitest";
import {
  combinedQueryText,
  compactQueryText,
  effectiveKind,
  looksBoolean,
  scenarioDisplayName,
  scenarioQueryText,
  searchQuestionText,
  yearBoundsFilter,
  yearRangeOf,
  yearSliderBounds,
} from "./searchText";

describe("scenarioQueryText", () => {
  // The list of scenarios no longer sends the full expression ready-made: the card
  // composes it from the row's query, facets and combinator, as the server did
  // (api/search.py: _combined_query_text, pinned in tests/test_pure.py).
  it("is the query of a single-query search, trimmed", () => {
    expect(scenarioQueryText({ query: "  A AND B ", sub_queries: null, combinator: null })).toBe("A AND B");
    expect(scenarioQueryText({ query: "flu" })).toBe("flu");
    expect(scenarioQueryText({})).toBe("");
  });

  it("is the full expression of a multi-facet search, with its operators", () => {
    const sub = [{ kind: "boolean" as const, text: "A AND B" }, { kind: "natural" as const, text: "C OR D" }];
    expect(scenarioQueryText({ query: "A AND B", sub_queries: sub, combinator: "union" }))
      .toBe("(A AND B) OR (C OR D)");
    expect(scenarioQueryText({ query: "A AND B", sub_queries: sub, combinator: "intersection" }))
      .toBe("(A AND B) AND (C OR D)");
    const three = [{ kind: "auto" as const, text: "A" }, { kind: "auto" as const, text: "B" },
                   { kind: "auto" as const, text: "C", op: "and" as const }];
    expect(scenarioQueryText({ query: "A", sub_queries: three, combinator: "union" })).toBe("((A) OR (B)) AND (C)");
  });

  it("falls back to the query when fewer than two facets carry text", () => {
    const sub = [{ kind: "auto" as const, text: "A" }, { kind: "auto" as const, text: "  " }];
    expect(scenarioQueryText({ query: "A", sub_queries: sub, combinator: "intersection" })).toBe("A");
  });
});

describe("combinedQueryText", () => {
  it("returns the only facet unchanged", () => {
    expect(combinedQueryText([{ kind: "auto", text: " influenza AND surveillance " }], "union"))
      .toBe("influenza AND surveillance");
  });

  it("returns an empty string when every facet is blank", () => {
    expect(combinedQueryText([{ kind: "auto", text: "  " }, { kind: "auto", text: "" }], "intersection")).toBe("");
  });

  it("joins the facets with the global combinator", () => {
    const sub = [{ kind: "boolean" as const, text: "A" }, { kind: "auto" as const, text: " B " }];
    expect(combinedQueryText(sub, "intersection")).toBe("(A) AND (B)");
    expect(combinedQueryText(sub, "union")).toBe("(A) OR (B)");
  });

  it("folds left to right and lets a facet override the operator", () => {
    const sub = [
      { kind: "auto" as const, text: "A" },
      { kind: "auto" as const, text: "B", op: "or" as const },
      { kind: "auto" as const, text: "C", op: "and" as const },
    ];
    expect(combinedQueryText(sub, "intersection")).toBe("((A) OR (B)) AND (C)");
  });

  it("skips blank facets so the operators stay attached to real text", () => {
    const sub = [
      { kind: "auto" as const, text: "A" },
      { kind: "auto" as const, text: "   " },
      { kind: "auto" as const, text: "C" },
    ];
    expect(combinedQueryText(sub, "intersection")).toBe("(A) AND (C)");
  });
});

describe("looksBoolean", () => {
  it("detects upper-case operators, field tags, quoted phrases and parentheses", () => {
    expect(looksBoolean("influenza AND surveillance")).toBe(true);
    expect(looksBoolean("influenza NOT vaccine")).toBe(true);
    expect(looksBoolean("influenza[tiab]")).toBe(true);
    expect(looksBoolean('"case counts"')).toBe(true);
    expect(looksBoolean("(influenza) surveillance")).toBe(true);
  });

  it("treats plain language as natural", () => {
    expect(looksBoolean("ambulance demand forecasting")).toBe(false);
    expect(looksBoolean("forecasting and surveillance of influenza")).toBe(false);
    expect(looksBoolean("a single \" quote")).toBe(false);
    expect(looksBoolean("")).toBe(false);
    expect(looksBoolean("   ")).toBe(false);
  });
});

describe("effectiveKind", () => {
  it("keeps an explicit kind", () => {
    expect(effectiveKind({ kind: "natural", text: "influenza AND surveillance" })).toBe("natural");
    expect(effectiveKind({ kind: "boolean", text: "ambulance demand" })).toBe("boolean");
  });

  it("detects the kind when it is automatic", () => {
    expect(effectiveKind({ kind: "auto", text: "influenza AND surveillance" })).toBe("boolean");
    expect(effectiveKind({ kind: "auto", text: "ambulance demand" })).toBe("natural");
  });
});

describe("scenarioDisplayName", () => {
  it("keeps a short query as it is", () => {
    expect(scenarioDisplayName("  influenza AND surveillance ")).toBe("influenza AND surveillance");
  });

  it("truncates a long query on a word boundary with an ellipsis", () => {
    const q = Array.from({ length: 40 }, (_, i) => `word${i}`).join(" ");
    const name = scenarioDisplayName(q, 60);
    expect(name.length).toBeLessThanOrEqual(61);
    expect(name.endsWith("…")).toBe(true);
    expect(name).not.toMatch(/ …$/);
    expect(q.startsWith(name.slice(0, -1))).toBe(true);
    expect(name.slice(0, -1).split(" ").every((w) => /^word\d+$/.test(w))).toBe(true);
  });

  it("cuts hard when there is no usable space", () => {
    const q = "x".repeat(200);
    expect(scenarioDisplayName(q, 50)).toBe("x".repeat(50) + "…");
  });
});

describe("yearSliderBounds", () => {
  it("ignores implausible years and ends at the current year", () => {
    const b = yearSliderBounds([{ value: "2005" }, { value: 12 }, { value: "n/a" }, { value: 1998 }]);
    expect(b).toEqual({ min: 1998, max: new Date().getFullYear() });
  });

  it("falls back to 1990 without any year", () => {
    expect(yearSliderBounds(null).min).toBe(1990);
    expect(yearSliderBounds([]).min).toBe(1990);
  });
});

describe("yearBoundsFilter", () => {
  const opts = [{ value: 1998 }, { value: 2010 }];
  const now = new Date().getFullYear();

  it("sends nothing while the slider spans every year", () => {
    // A bound also drops the articles without a year: an untouched slider must not.
    expect(yearBoundsFilter([1998, now], opts)).toEqual({});
  });

  it("sends only the bounds the slider narrowed", () => {
    expect(yearBoundsFilter([2015, now], opts)).toEqual({ year_min: 2015 });
    expect(yearBoundsFilter([1998, 2020], opts)).toEqual({ year_max: 2020 });
    expect(yearBoundsFilter([2015, 2020], opts)).toEqual({ year_min: 2015, year_max: 2020 });
  });
});

describe("yearRangeOf", () => {
  const opts = [{ value: 1998 }];
  const now = new Date().getFullYear();

  it("puts a replayed search's bounds back on the slider", () => {
    expect(yearRangeOf({ year_min: 2015, year_max: "2020" }, opts)).toEqual([2015, 2020]);
    expect(yearRangeOf({ year_min: 2015 }, opts)).toEqual([2015, now]);
  });

  it("leaves the slider open without bounds, and keeps it inside its own range", () => {
    expect(yearRangeOf({ projectContext: "literev" }, opts)).toEqual([1998, now]);
    expect(yearRangeOf(null, opts)).toEqual([1998, now]);
    expect(yearRangeOf({ year_min: 1900, year_max: now + 5 }, opts)).toEqual([1998, now]);
    expect(yearRangeOf({ year_min: "", year_max: "abc" }, opts)).toEqual([1998, now]);
  });

  it("round-trips with yearBoundsFilter", () => {
    const range: [number, number] = [2012, 2019];
    expect(yearRangeOf(yearBoundsFilter(range, opts), opts)).toEqual(range);
  });
});

// The ISS team's MPOX search: four facets joined by AND, the first a pasted strategy of
// thousands of characters. Its card read "Saved search: (((((((("risk perception"..." and
// nothing else: the whole expression was there, clamped after the first facet.
const RISK = "((((((((\"risk perception\" [tiab] OR 'Sex Behavior' [tiab] OR "
  + Array.from({ length: 80 }, (_, i) => `"risk term ${i}"[tiab]`).join(" OR ") + "))))))))";
const MPOX_FACETS = [
  { kind: "boolean" as const, text: RISK },
  { kind: "boolean" as const, text: "(\"Disease Transmission, Infectious\"[MH] OR superspreading[tiab])", op: "and" as const },
  { kind: "boolean" as const, text: "(\"contact tracing\"[tiab] OR fomite*[tiab])", op: "and" as const },
  { kind: "boolean" as const, text: "(Mpox[tiab] OR 'Monkey Pox*'[tiab] OR 'Monkeypox virus'[mh])", op: "and" as const },
];

describe("compactQueryText", () => {
  it("keeps every facet and every operator of a long multi-facet search in view", () => {
    const s = { query: RISK, sub_queries: MPOX_FACETS, combinator: "union" };
    expect(scenarioQueryText(s).length).toBeGreaterThan(2000);
    const compact = compactQueryText(s, 240);
    expect(compact.length).toBeLessThanOrEqual(260);
    expect(compact.match(/ AND /g)).toHaveLength(3);
    for (const marker of ["risk perception", "Transmission", "contact tracing", "Mpox"]) {
      expect(compact).toContain(marker);
    }
    // A cut facet gives its characters to its words, not to its opening parentheses.
    expect(compact).not.toContain("((((((");
  });

  it("leaves a short multi-facet search whole, and cuts a single query as the name did", () => {
    const sub = [{ kind: "auto" as const, text: "A" }, { kind: "auto" as const, text: "B", op: "and" as const }];
    expect(compactQueryText({ query: "A", sub_queries: sub, combinator: "union" })).toBe("(A) AND (B)");
    const long = Array.from({ length: 60 }, (_, i) => `word${i}`).join(" ");
    expect(compactQueryText({ query: long })).toBe(scenarioDisplayName(long));
    expect(compactQueryText({ query: " flu " })).toBe("flu");
  });

  it("gives the spare characters of a short facet to the long ones", () => {
    const sub = [
      { kind: "auto" as const, text: "x".repeat(400) },
      { kind: "auto" as const, text: "mpox", op: "and" as const },
    ];
    const compact = compactQueryText({ query: sub[0].text, sub_queries: sub, combinator: "union" }, 140);
    expect(compact.endsWith(") AND (mpox)")).toBe(true);
    expect(compact.length).toBeGreaterThan(120);
    expect(compact.length).toBeLessThanOrEqual(141);
  });
});

describe("searchQuestionText", () => {
  it("is the whole expression of the facets on screen", () => {
    const extra = MPOX_FACETS.slice(1);
    const text = searchQuestionText(RISK, extra, "union");
    expect(text).toBe(combinedQueryText(MPOX_FACETS, "union"));
    expect(text).toContain("Mpox");
  });

  it("is the query alone when no other facet has text", () => {
    expect(searchQuestionText(" flu AND RSV ", [], "union")).toBe("flu AND RSV");
    expect(searchQuestionText("flu", [{ kind: "auto", text: "  " }], "intersection")).toBe("flu");
  });
});
