import { tOr } from "../i18n/tOr";
import type { FullTextWhy } from "./api";

/** Why LiteRev holds no full text: what its last search for a copy met. Null when it never
 *  looked, or holds one. */
export function whyNoText(t: (key: string) => string, w: FullTextWhy): string | null {
  if (!w.outcome || w.outcome === "stored") return null;
  if (w.outcome === "refused") {
    return t("scenarioDetail.supplyText.why.refused").replace("{why}",
      tOr(t, `scenarioDetail.supplyText.doubt.${w.refused_reason}`, t("scenarioDetail.supplyText.doubt.not_the_paper")));
  }
  return tOr(t, `scenarioDetail.supplyText.why.${w.outcome}`, "") || null;
}
