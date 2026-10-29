import type { UnrankedScoring } from "./api";

/** Why a search's corpus came back built but not ranked, in the interface's language.
 *
 *  The warning used to guess ("OpenAI key unavailable?") whatever had happened. On
 *  28 October 2026 it was the daily OpenAI cost ceiling refusing the embeddings: the page
 *  sent people to check a key that worked, and never said that waiting for midnight in
 *  Geneva was enough. The server now names the cause it knows (`reason_code`, from
 *  api/relevance.empty_scoring_reason) and this says it; a code it does not know, or no
 *  answer at all, falls back to "no score", never to a guess. `t` is the translator of
 *  `useI18n`. */
export function unrankedCause(scoring: UnrankedScoring | null | undefined, t: (key: string) => string): string {
  const k = (name: string) => t(`search.unrankedCause.${name}`);
  const detail = (scoring?.detail ?? "").trim();
  switch (scoring?.reason_code) {
    case "nothing_to_embed":
      return k("nothingToEmbed");
    case "no_openai_key":
      return k("noOpenaiKey");
    case "cost_ceiling": {
      const spent = scoring.spent, ceiling = scoring.ceiling;
      if (typeof spent === "number" && typeof ceiling === "number"
          && Number.isFinite(spent) && Number.isFinite(ceiling)) {
        return k("costCeiling").replace("{spent}", spent.toFixed(2)).replace("{budget}", ceiling.toFixed(2));
      }
      return k("costCeilingNoFigures");
    }
    case "openai_paused":
      return detail ? k("openaiPaused").replace("{detail}", detail) : k("noScores");
    default:
      return detail ? k("noScoresDetail").replace("{detail}", detail) : k("noScores");
  }
}

/** The whole warning of an unranked corpus: the sentence of `search.corpusUnranked` with its
 *  cause. */
export function unrankedWarning(scoring: UnrankedScoring | null | undefined, t: (key: string) => string): string {
  return t("search.corpusUnranked").replace("{cause}", unrankedCause(scoring, t));
}
