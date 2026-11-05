/** Why the AI calls are paused, said in the interface's language when the server's reason is
 *  one the interface knows.
 *
 *  The daily LLM cost ceiling (llm_usage.LLM_DAILY_COST_BUDGET_USD, 10 dollars a day by
 *  default) refuses every chat call, OpenAI's or Claude's, once the day's chat calls in Geneva
 *  have cost that much, until midnight there; it never refuses an embedding (the owner's decision
 *  of 29 October 2026). The server words its refusal in English, always the same way
 *  (llm_usage.COST_CEILING_MARKER):
 *
 *    daily LLM cost budget reached ($10.02 of $10.00 today); calls resume at midnight Geneva time
 *
 *  and the jobs report it as their paused reason, prefixed ("calls refused: ..."). A French
 *  screen showed that English sentence inside its own. Before the chat calls could go to Claude
 *  it said "daily OpenAI budget reached": a reason stored then still reads as the ceiling's.
 *  Any other reason is shown as the server wrote it: it names the cause (a switched-off server,
 *  a refused key) better than a guess would. */

const COST_CEILING = /daily (?:LLM cost|OpenAI) budget reached \(\$(\d+(?:\.\d+)?) of \$(\d+(?:\.\d+)?) today\)/;

/** The figures of the cost ceiling's refusal, or null when `reason` is another one. */
export function costCeilingOf(reason: string | null | undefined): { spent: string; budget: string } | null {
  const m = COST_CEILING.exec(reason ?? "");
  return m ? { spent: m[1], budget: m[2] } : null;
}

/** The words every refusal by the admin panel's emergency brake starts with
 *  (llm_usage.ADMIN_PAUSE_MARKER). */
const ADMIN_PAUSE = "OpenAI calls paused from the admin panel";

/** True when `reason` is, or reports, a refusal by the admin panel's emergency brake. */
export function isAdminPause(reason: string | null | undefined): boolean {
  return (reason ?? "").includes(ADMIN_PAUSE);
}

/** The paused reason to show: the cost ceiling and the admin panel's brake in the interface's
 *  language, anything else as the server wrote it. `t` is the translator of `useI18n`. */
export function pauseReasonText(reason: string | null | undefined, t: (key: string) => string): string {
  if (isAdminPause(reason)) return t("common.adminPaused");
  const hit = costCeilingOf(reason);
  if (!hit) return reason ?? "";
  return t("common.dailyCostCeiling").replace("{spent}", hit.spent).replace("{budget}", hit.budget);
}

/** A sentence of its own for a run the cost ceiling stopped, or null for any other reason.
 *  `key` names a template with `{spent}` and `{budget}`. The sentences written for a provider
 *  that stops answering ("the AI provider looked unavailable") gave the ceiling a false cause,
 *  and did not say when to start again. */
export function ceilingSentence(
  reason: string | null | undefined, t: (key: string) => string, key: string,
): string | null {
  const hit = costCeilingOf(reason);
  return hit ? t(key).replace("{spent}", hit.spent).replace("{budget}", hit.budget) : null;
}
