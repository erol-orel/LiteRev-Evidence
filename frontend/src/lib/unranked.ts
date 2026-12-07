import { localeOf } from "./formatDate";
import type { UnrankedScoring } from "./api";

/** The pauses the interface says entirely in its own language (`pause_kind`, from
 *  api/relevance.OPENAI_PAUSE_KINDS; `token_budget` only on a reason recorded before #422, since
 *  the daily token budget no longer refuses an embedding). A pause's reason (`detail`) is an English sentence
 *  written by whoever set the pause, and the French page used to copy it in the middle of
 *  its own. A refused key or model, and a pause of no known kind, keep it, framed as a
 *  technical detail: only it says which key, which model, which pause. */
const PAUSE_SENTENCES = new Map<string, string>([
  ["quota", "openaiPausedQuota"],
  ["disabled", "openaiPausedDisabled"],
  ["token_budget", "openaiPausedTokenBudget"],
]);

/** A dollar amount the way the interface's language writes it: "10,02" in French, as the
 *  rest of the French interface does ("AUC 0,585"), "10.02" in English. */
function usd(amount: number, lang: string): string {
  return amount.toLocaleString(localeOf(lang),
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** Why a search's corpus came back built but not ranked, in the interface's language.
 *
 *  The warning used to guess ("OpenAI key unavailable?") whatever had happened. On
 *  28 October 2026 it was the daily OpenAI cost ceiling refusing the embeddings: the page
 *  sent people to check a key that worked, and never said that waiting for midnight in
 *  Geneva was enough. The server now names the cause it knows (`reason_code`, from
 *  api/relevance.empty_scoring_reason) and this says it; a code it does not know, or no
 *  answer at all, says that the server could not identify the cause, never a guess. `t` is
 *  the translator of `useI18n`, `lang` its language. */
export function unrankedCause(scoring: UnrankedScoring | null | undefined, t: (key: string) => string,
  lang: string): string {
  const k = (name: string) => t(`search.unrankedCause.${name}`);
  const detail = (scoring?.detail ?? "").trim();
  switch (scoring?.reason_code) {
    case "nothing_to_embed":
      return k("nothingToEmbed");
    case "no_openai_key":
      return k("noOpenaiKey");
    case "brake":
      return k("brake");
    // A reason recorded before #422, when the daily ceiling still refused the embeddings: the
    // server no longer gives it, a search unranked then still carries it.
    case "cost_ceiling": {
      const spent = scoring.spent, ceiling = scoring.ceiling;
      if (typeof spent === "number" && typeof ceiling === "number"
          && Number.isFinite(spent) && Number.isFinite(ceiling)) {
        return k("costCeiling").replace("{spent}", usd(spent, lang)).replace("{budget}", usd(ceiling, lang));
      }
      return k("costCeilingNoFigures");
    }
    case "openai_paused": {
      const said = PAUSE_SENTENCES.get(scoring.pause_kind ?? "");
      if (said) return k(said);
      if (!detail) return k("noScores");
      return k(scoring.pause_kind === "refused" ? "openaiPausedRefused" : "openaiPaused")
        .replace("{detail}", detail);
    }
    default:
      return detail ? k("noScoresDetail").replace("{detail}", detail) : k("noScores");
  }
}

/** The whole warning of an unranked corpus: the sentence of `search.corpusUnranked` with its
 *  cause, in the interface's language `lang`. */
export function unrankedWarning(scoring: UnrankedScoring | null | undefined, t: (key: string) => string,
  lang: string): string {
  return t("search.corpusUnranked").replace("{cause}", unrankedCause(scoring, t, lang));
}
