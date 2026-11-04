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
