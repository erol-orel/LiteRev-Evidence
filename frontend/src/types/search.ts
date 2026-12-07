// One article of the search page's list. The request and response types of the retired
// `/search` route, its modes and its project contexts left with it: the list is read
// from the scenario's corpus (`fetchScenarioCorpus`, `corpusToResults`).

export interface SearchResult {
  id: string; // e.g., "12-3"
  documentId: number;
  chunkId?: number;
  chunkIndex?: number;
  content: string;
  score?: number;
  title: string;
  abstract?: string | null;
  source?: string | null;
  year?: number | null;
  url?: string | null;
  projectContext?: string | null;
  sourceType?: string | null;
  diseaseOrCondition?: string | null;
  scenarioType?: string | null;
  geographicScope?: string | null;
  evidenceCategory?: string | null;
  highlight?: string | null;
  chunkType?: string | null;
  semanticScore?: number | null;
  lexicalScore?: number | null;
  rerankScore?: number | null;
  hasFulltext?: boolean | null;
  isEmbedded?: boolean | null;
  isLive?: boolean | null;
  isNew?: boolean | null;
  inLocalDb?: boolean | null;
  [key: string]: unknown;
}

// The sort of the search page's list; those by year are the server's (`serverSortOf`,
// App.tsx).
export type SearchSort = "relevance" | "semantic" | "lexical" | "year_desc" | "year_asc";

// The article opened beside the search page's list.
export type DetailView = {
  id: number | null;
  title: string;
  abstract: string;
  excerpt: string;
  source: string;
  year: string;
  url: string;
  externalId: string;
  projectContext: string;
  sourceType: string;
  disease: string;
  scenario: string;
  geography: string;
  evidence: string;
  chunkCount: number;
  // Métadonnées « santé publique » + types normalisés (backend, vocabulaire contrôlé).
  articleType: string;
  studyDesign: string;
  authors: string;
  journal: string;
  doi: string;
  country: string;
};
