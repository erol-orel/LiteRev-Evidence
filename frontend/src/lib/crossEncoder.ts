import { createContext, useContext } from "react";

/** Is the cross-encoder (Cohere's rerank) switched on on the server?
 *
 *  ONE source of truth: the server's switch (`COHERE_RERANK_ENABLED`, read by
 *  `api/scenario_store.cross_encoder_enabled`), served as `cross_encoder_enabled` in the
 *  payloads the pages already load: the scenario's detail for the scenario page,
 *  `/search/limits` for the search page. The scenario page used to guess it from a field of
 *  `/rerank/status`, a second read that arrived after the rest of the page, and between the
 *  two it showed a rerank slider that cut nothing.
 *
 *  While it is off, the interface says nothing of a rerank: no line, no column, no slider,
 *  no tooltip, no step, no notice, and no "off" badge either. The scores already stored stay
 *  in the database, untouched; only what is shown changes. An answer that does not carry the
 *  field (an older API) reads as off, which is the server's default. */
export const CrossEncoderContext = createContext<boolean>(false);

/** The switch as the scenario page provides it (`CrossEncoderContext`). */
export function useCrossEncoderOn(): boolean {
  return useContext(CrossEncoderContext);
}

/** The switch from a payload that carries it: only an explicit `true` turns it on. */
export function crossEncoderOnIn(payload: { cross_encoder_enabled?: boolean } | null | undefined): boolean {
  return payload?.cross_encoder_enabled === true;
}

/** The step of the search's progress panel that waits for the refined ranking: one step
 *  while on, none while off. */
export function rerankStep<S>(on: boolean, step: () => S): S[] {
  return on ? [step()] : [];
}

/** The tooltip of an article's semantic score chip on the search page. */
export function searchScoreTooltip(on: boolean, t: (key: string) => string): string {
  return t(on ? "search.scoreTooltipRerank" : "search.scoreTooltipSemantic");
}
