// What the tabs of the scenario page share that is not a component: the default threshold,
// the keys of the page's cache, the connectors' hook and the units of a parameter.
import { currentLang } from "../../i18n/LanguageProvider";
import { tOr } from "../../i18n/tOr";
import { listDataConnectors, type DataConnector } from "../../lib/api";
import { GLOBAL_KEY, useScenarioResource } from "../../lib/scenarioResource";

// ─── Helpers ──────────────────────────────────────────────────────────────────

/** Seuil de similarité par défaut, MIROIR de `DEFAULT_SIMILARITY_THRESHOLD` dans
 *  api/scenario_store.py. Repli uniquement : dès que le scénario a répondu, c'est SON
 *  seuil qui compte. À éparpiller la valeur en littéraux, un scénario passé à 0.60
 *  affichait encore ses articles comme « pertinents » à partir de 0.45. */
export const DEFAULT_SIMILARITY_THRESHOLD = 0.45;
/** A unit the API writes in English ("days", "ratio"), in the interface language. */
export function unitLabel(t: (k: string) => string, unit: string): string {
  return tOr(t, `scenarioDetail.epiParams.units.${unit}`, unit);
}

/** The key of the model spec in the page's cache: it is read in the interface's language. */
export const specKey = (scenarioId: string) => `spec:${scenarioId}:${currentLang()}`;

/** The public-data connectors do not depend on the scenario: kept for ten minutes. */
const CONNECTORS_FRESH_MS = 10 * 60_000;
const NO_CONNECTORS: DataConnector[] = [];

/** The list of public-data connectors, read once for the page and shared by the SEIR tab and
 *  the auto-fetch panel, which read it on their own at every visit (audit A8-13). An empty
 *  list until read, and when it cannot be read. */
export function useDataConnectors(): DataConnector[] {
  const { data } = useScenarioResource(`${GLOBAL_KEY}connectors`, listDataConnectors,
    { maxAgeMs: CONNECTORS_FRESH_MS });
  return data ?? NO_CONNECTORS;
}
// The first page of the corpus kept by the page (lib/scenarioResource.ts), per threshold
// tried ("saved" for the scenario's own).
export const CORPUS_KEY = "corpus:";
export const corpusKey = (threshold?: number) => `${CORPUS_KEY}${threshold ?? "saved"}`;
