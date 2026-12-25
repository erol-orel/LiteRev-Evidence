// The options of a search as the server reads them in a scenario's filters: only what differs
// from the default is written, so a plain search keeps the same filters as before. Pure.
export interface SearchOptions {
  excludePreprints: boolean;
  /** The articles LiteRev already holds join the review too (`databases_only: false`). */
  includeLibrary: boolean;
  /** Europe PMC reads the full texts, not titles and abstracts alone. */
  epmcFullText: boolean;
}

export function searchOptionFilters(o: SearchOptions): Record<string, boolean> {
  return {
    ...(o.excludePreprints ? { exclude_preprints: true } : {}),
    ...(o.includeLibrary ? { databases_only: false } : {}),
    ...(o.epmcFullText ? { europepmc_full_text: true } : {}),
  };
}
