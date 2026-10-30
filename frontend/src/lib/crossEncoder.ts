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

/** A step of the search's progress panel. */
export type SearchStep = { label: string; done: boolean; active: boolean; hint?: string };

/** The last steps of the search's progress panel: the scoring, then, while the cross-encoder
 *  is on, the wait for the refined ranking (`finalizing`). `rank` is the server's phase as a
 *  number: 3 while it scores, 4 once it is done.
 *
 *  While the refining step is shown, the scoring loses its check during that wait so that the
 *  spinner sits on the step that runs. Off, there is no refining step to take the spinner: the
 *  scoring keeps its check, finalizing or not, instead of falling back to a grey dot with no
 *  spinner anywhere at the end of every search. */
export function scoringSteps(
  on: boolean, rank: number, finalizing: boolean,
  labels: { scoring: string; refine: () => string },
): SearchStep[] {
  return [
    { label: labels.scoring, done: rank > 3 && !(on && finalizing), active: rank === 3 },
    ...rerankStep(on, () => ({ label: labels.refine(), done: false, active: finalizing })),
  ];
}

/** Does the end of a search wait for the refined ranking? Only while the cross-encoder is on:
 *  off, the server answers `skipped` at once, and the wait would cost a status request for
 *  nothing. */
export function waitsForRefinedRanking(on: boolean): boolean {
  return on;
}

/** The tooltip of an article's semantic score chip on the search page. */
export function searchScoreTooltip(on: boolean, t: (key: string) => string): string {
  return t(on ? "search.scoreTooltipRerank" : "search.scoreTooltipSemantic");
}

/** The completeness row of the cross-encoder's scores (api/outputs.py, key `rerank`). */
export const CROSS_ENCODER_OUTPUT = "rerank";

/** The completeness rows the scenario page shows (ReadinessStrip). While the cross-encoder
 *  is off the server still lists its row, as `not_applicable`, and the strip's detail table
 *  showed it: "Cross-encoder scores, not for this review", an "off" badge the interface must
 *  not carry, under a reason that was not even the right one (the switch, not the review).
 *  The row leaves the dots and the table alike; switched on, it is back as it was. */
export function outputsShown<O extends { key: string }>(outputs: O[], on: boolean): O[] {
  return on ? outputs : outputs.filter((o) => o.key !== CROSS_ENCODER_OUTPUT);
}
