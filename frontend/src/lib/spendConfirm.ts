// The confirmation of a paid action (Lot D): asked only from CONFIRM_ABOVE_USD up, with the
// action's estimated cost in its question; below, the action runs at once. Asked of the master
// key only: LiteRev is free for a user key, whose actions run at once and which is never shown a
// cost.
import { useCallback } from "react";
import { useI18n } from "../i18n/LanguageProvider";
import { asksBeforeSpending, type CallPart, formatUsdEstimate, sumUsd, useCallPrices } from "./costs";
import { useIsMaster } from "./access";
import { useReviewSteps } from "./preview";

/** `confirm(spend, question)`: true when the action may start. `spend` is its calls, or an
 *  amount the server estimated; `question` the action's own question, if it had one. */
export function useSpendConfirm(): (spend: readonly CallPart[] | number | null, question?: string) => boolean {
  const { t } = useI18n();
  const master = useIsMaster();
  const offered = useReviewSteps().offered;
  const prices = useCallPrices(master && offered);
  return useCallback((spend, question) => {
    if (!master) return true;
    const usd = typeof spend === "number" || spend === null ? spend : sumUsd(prices, spend);
    if (!asksBeforeSpending(usd, question !== undefined)) return true;
    const cost = usd !== null ? formatUsdEstimate(usd) : null;
    const text = question !== undefined
      ? (cost ? `${question}\n\n${t("costs.confirmAbout").replace("{usd}", cost)}` : question)
      : t("costs.confirmGeneric").replace("{usd}", cost ?? "");
    return window.confirm(text);
  }, [master, prices, t]);
}
