// The concept filter of the Corpus tab (api/concept_table.py): the concepts picked, how they
// combine, and the request another tab (the concept map) makes to open the corpus filtered by
// a concept.
import { createContext, useContext } from "react";
import { conceptRefs, type ConceptMode, type ConceptRef, type CorpusConceptFilter } from "./api";

export const NO_CONCEPT_FILTER: CorpusConceptFilter = { concepts: [], mode: "any" };

/** Two concepts are one when their type and English label are (the key the server reads). */
export function sameConcept(a: ConceptRef, b: ConceptRef): boolean {
  return a.type === b.type && a.label.en.toLowerCase() === b.label.en.toLowerCase();
}

export function hasConcept(f: CorpusConceptFilter, c: ConceptRef): boolean {
  return f.concepts.some(x => sameConcept(x, c));
}

/** The filter with this concept added (once). Pure. */
export function addConcept(f: CorpusConceptFilter, c: ConceptRef): CorpusConceptFilter {
  return hasConcept(f, c) ? f : { ...f, concepts: [...f.concepts, { type: c.type, label: c.label }] };
}

/** The filter without this concept; back to "any" once fewer than two remain. Pure. */
export function removeConcept(f: CorpusConceptFilter, c: ConceptRef): CorpusConceptFilter {
  const concepts = f.concepts.filter(x => !sameConcept(x, c));
  return { concepts, mode: concepts.length > 1 ? f.mode : "any" };
}

/** The corpus list's query for this filter (`fetchScenarioCorpus`). Pure. */
export function conceptFilterQuery(f: CorpusConceptFilter): { concepts?: string[]; conceptMode?: ConceptMode } {
  const refs = conceptRefs(f);
  return refs.length ? { concepts: refs, ...(f.mode === "all" && refs.length > 1 ? { conceptMode: "all" as const } : {}) } : {};
}

/** A concept's label in the interface's language; a place is an ISO2 code, named by the
 *  browser in that language. */
export function conceptDisplayLabel(c: ConceptRef, lang: string): string {
  if (c.type === "place") {
    try {
      const name = new Intl.DisplayNames([lang], { type: "region" }).of(c.label.en);
      if (name) return name;
    } catch { /* an unknown code: keep it */ }
    return c.label.en;
  }
  const l = lang === "en" ? c.label.en : c.label.fr;
  return l || c.label.en || c.label.fr;
}

/** A request to open the Corpus tab with its list filtered by these concepts, combined by
 *  `mode` (any of them, or all: a cell of the gap map asks for the papers carrying both of its
 *  concepts). `nonce` tells two requests for the same concept apart. */
export interface CorpusConceptRequest {
  concepts: ConceptRef[];
  mode?: ConceptMode;
  nonce: number;
}

/** What the scenario page offers its tabs: the pending request, the way to make one (null
 *  outside a scenario page, where no Corpus tab exists), and the way to say it was applied. */
export interface CorpusNav {
  request: CorpusConceptRequest | null;
  filterCorpus: ((concepts: ConceptRef[], mode?: ConceptMode) => void) | null;
  consume: (nonce: number) => void;
}

export const CorpusNavContext = createContext<CorpusNav>({ request: null, filterCorpus: null, consume: () => {} });

export function useCorpusNav(): CorpusNav {
  return useContext(CorpusNavContext);
}
