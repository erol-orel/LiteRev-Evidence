// The corpus filters on a record's own properties (an abstract, its language, a full text
// held), as the screen holds them and as the list asks them (api/bulk_screening.py).
import type { CorpusFilterState } from "./api";

/** Is a filter set (any of the three properties). */
export function hasCorpusFilter(f: CorpusFilterState): boolean {
  return f.abstract !== null || f.language !== null || f.fulltext !== null;
}

/** Does this set of filters make an exclusion criterion: something a record lacks, or a
 *  language other than English, or none known (the server's `bulk_criteria`). A filter on
 *  what a record HAS only narrows what a criterion reaches. */
export function makesExclusionRule(f: CorpusFilterState): boolean {
  return f.abstract === false || f.language === "other" || f.language === "unknown" || f.fulltext === false;
}

/** The two rules the screen offers in one click. */
export const RULE_NO_ABSTRACT: CorpusFilterState = { abstract: false, language: null, fulltext: null };
export const RULE_NOT_ENGLISH: CorpusFilterState = { abstract: null, language: "other", fulltext: null };

export function sameCorpusFilters(a: CorpusFilterState, b: CorpusFilterState): boolean {
  return a.abstract === b.abstract && a.language === b.language && a.fulltext === b.fulltext;
}

/** The filters as the corpus list's query (`fetchScenarioCorpus`): the same conditions the
 *  bulk exclusion counts on the server. */
export function corpusFilterQuery(f: CorpusFilterState): {
  noAbstract?: boolean; withAbstract?: boolean; language?: CorpusFilterState["language"] & string;
  fulltextOnly?: boolean; noFulltext?: boolean;
} {
  return {
    ...(f.abstract === false ? { noAbstract: true } : f.abstract === true ? { withAbstract: true } : {}),
    ...(f.language ? { language: f.language } : {}),
    ...(f.fulltext === true ? { fulltextOnly: true } : f.fulltext === false ? { noFulltext: true } : {}),
  };
}
