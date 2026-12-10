// The corpus filters on a record's own properties (an abstract, its language, a full text
// held) and on the review's criteria it fails (the eligibility pre-screen), as the screen
// holds them and as the list asks them (api/bulk_screening.py).
import type { CorpusFilterState } from "./api";

/** Is a filter set (any of the three properties, or a criterion of the review). */
export function hasCorpusFilter(f: CorpusFilterState): boolean {
  return f.abstract !== null || f.language !== null || f.fulltext !== null || !!f.eligibility;
}

/** Does this set of filters make an exclusion criterion: something a record lacks, or a
 *  language other than English, or none known, or a criterion of the review it fails (the
 *  server's `bulk_criteria`). A filter on what a record HAS only narrows what a criterion
 *  reaches. */
export function makesExclusionRule(f: CorpusFilterState): boolean {
  return f.abstract === false || f.language === "other" || f.language === "unknown" || f.fulltext === false
    || !!f.eligibility;
}

/** The two rules the screen offers in one click. */
export const RULE_NO_ABSTRACT: CorpusFilterState = { abstract: false, language: null, fulltext: null };
export const RULE_NOT_ENGLISH: CorpusFilterState = { abstract: null, language: "other", fulltext: null };

export function sameCorpusFilters(a: CorpusFilterState, b: CorpusFilterState): boolean {
  return a.abstract === b.abstract && a.language === b.language && a.fulltext === b.fulltext
    && (a.eligibility ?? null) === (b.eligibility ?? null);
}

/** The filters as the corpus list's query (`fetchScenarioCorpus`): the same conditions the
 *  bulk exclusion counts on the server. */
export function corpusFilterQuery(f: CorpusFilterState): {
  noAbstract?: boolean; withAbstract?: boolean; language?: CorpusFilterState["language"] & string;
  fulltextOnly?: boolean; noFulltext?: boolean; eligibility?: NonNullable<CorpusFilterState["eligibility"]>;
} {
  return {
    ...(f.abstract === false ? { noAbstract: true } : f.abstract === true ? { withAbstract: true } : {}),
    ...(f.language ? { language: f.language } : {}),
    ...(f.fulltext === true ? { fulltextOnly: true } : f.fulltext === false ? { noFulltext: true } : {}),
    ...(f.eligibility ? { eligibility: f.eligibility } : {}),
  };
}
