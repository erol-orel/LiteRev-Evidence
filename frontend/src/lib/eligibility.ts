/** The eligibility criteria the creation wizard offers: the same closed lists as the server
 *  (api/eligibility.py), so that each criterion is a value a record can be compared with.
 *  `tests/test_a_review_is_created_in_three_screens.py` pins that the two lists match. */
import { parseYear } from "./newReview";

/** The languages the detector reads in a title and an abstract (api/languages.py). */
export const ELIGIBILITY_LANGUAGES = ["en", "fr", "de", "es", "it", "pt", "nl"] as const;
export type EligibilityLanguage = (typeof ELIGIBILITY_LANGUAGES)[number];

/** The study designs of the application's vocabulary (api/study_design.py, STUDY_TYPES), without
 *  "design not stated". */
export const ELIGIBILITY_DESIGNS = [
  "synthesis", "rct", "clinical_trial", "nonrandomised_trial", "cohort", "case_control",
  "cross_sectional", "surveillance", "observational", "case_report", "narrative_review",
  "guideline", "modelling", "qualitative", "preclinical",
] as const;
export type EligibilityDesign = (typeof ELIGIBILITY_DESIGNS)[number];

/** A review's criteria as the server stores them: a bound left null is open, an empty list
 *  means "any". */
export interface Eligibility {
  year_min: number | null;
  year_max: number | null;
  languages: EligibilityLanguage[];
  study_designs: EligibilityDesign[];
}

/** The criteria as sent, or null when nothing is said (the server stores none then). */
export function eligibilityPayload(e: Eligibility): Eligibility | null {
  const said = e.year_min !== null || e.year_max !== null || e.languages.length > 0 || e.study_designs.length > 0;
  return said ? e : null;
}

/** The criteria as they are typed: the years are text until they are read. */
export interface CriteriaDraft {
  yearFrom: string;
  yearTo: string;
  languages: EligibilityLanguage[];
  designs: EligibilityDesign[];
}
export const NO_CRITERIA: CriteriaDraft = { yearFrom: "", yearTo: "", languages: [], designs: [] };

export function draftOf(e: Eligibility | null | undefined): CriteriaDraft {
  return e ? { yearFrom: String(e.year_min ?? ""), yearTo: String(e.year_max ?? ""),
               languages: [...(e.languages ?? [])], designs: [...(e.study_designs ?? [])] } : NO_CRITERIA;
}

/** The criteria a draft says, in the order of the lists, two years typed backwards put right. */
export function criteriaOf(d: CriteriaDraft): Eligibility {
  const from = parseYear(d.yearFrom);
  const to = parseYear(d.yearTo);
  const both = from !== null && to !== null;
  return {
    year_min: both ? Math.min(from, to) : from,
    year_max: both ? Math.max(from, to) : to,
    languages: ELIGIBILITY_LANGUAGES.filter((l) => d.languages.includes(l)),
    study_designs: ELIGIBILITY_DESIGNS.filter((x) => d.designs.includes(x)),
  };
}
