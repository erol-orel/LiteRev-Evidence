import { useEffect, useSyncExternalStore } from "react";
import { fetchCallPrices, type CallKind, type CallPrices } from "./api";

// What one call of each paid action costs, on the models in force (`GET /costs/per-call`,
// api/costs.py), asked once per page load and shared by every button that pays. A button
// multiplies it by the calls it would make (the articles to extract, the clusters to
// summarise, one brief) and shows the estimate beside it (components/CostHint.tsx): nothing
// paid without its cost first (delivery 2).

let prices: CallPrices | null = null;
let asked: Promise<CallPrices | null> | null = null;
const listeners = new Set<() => void>();

function settle(next: CallPrices | null): CallPrices | null {
  prices = next;
  listeners.forEach((l) => l());
  return next;
}

/** Asks the server once; a failed answer is not kept, the next call asks again. */
export function loadCallPrices(): Promise<CallPrices | null> {
  asked ??= Promise.resolve().then(() => fetchCallPrices()).then(
    (p) => settle(p),
    () => { asked = null; return null; },
  );
  return asked;
}

/** The tests, and a key that changed. */
export function forgetCallPrices(next: CallPrices | null = null): void {
  asked = next ? Promise.resolve(next) : null;
  settle(next);
}

function subscribe(l: () => void): () => void {
  listeners.add(l);
  return () => { listeners.delete(l); };
}

/** The prices, once the server has answered; null before, or when it could not. Asked only
 *  when `enabled` (a key that sees no estimate asks nothing). */
export function useCallPrices(enabled = true): CallPrices | null {
  const p = useSyncExternalStore(subscribe, () => prices, () => prices);
  useEffect(() => { if (enabled && !p) void loadCallPrices(); }, [enabled, p]);
  return p;
}

/** What `calls` calls of `kind` cost, in dollars; null when the price is unknown or nothing
 *  would be called. Pure. */
export function estimateUsd(p: CallPrices | null | undefined, kind: CallKind, calls: number): number | null {
  const one = p?.kinds?.[kind]?.usd;
  if (one === null || one === undefined || !Number.isFinite(one) || !(calls > 0)) return null;
  return one * calls;
}

/** "$0.42", "$12.5", "< $0.01": an estimate, with no false precision. Pure. */
export function formatUsdEstimate(usd: number): string {
  if (usd < 0.01) return "< $0.01";
  if (usd < 10) return `$${usd.toFixed(2)}`;
  if (usd < 100) return `$${usd.toFixed(1)}`;
  return `$${Math.round(usd).toLocaleString("en")}`;
}

/** Calls of one kind an action makes. */
export interface CallPart { kind: CallKind; calls: number }

/** The amount from which a paid action asks before it starts (Lot D, 10 December 2026). Below
 *  it, the action runs at once: a confirmation for every few cents taught to click "OK"
 *  without reading, and the one that mattered was read like the others. */
export const CONFIRM_ABOVE_USD = 1;

/** What the calls of `parts` cost together, in dollars: 0 when nothing would be called, null
 *  when a price is unknown. Pure. */
export function sumUsd(p: CallPrices | null | undefined, parts: readonly CallPart[]): number | null {
  let usd = 0;
  for (const part of parts) {
    if (!(part.calls > 0)) continue;
    const one = estimateUsd(p, part.kind, part.calls);
    if (one === null) return null;
    usd += one;
  }
  return usd;
}

/** Whether an action that costs `usd` asks first. An action that already asked asks when its
 *  cost is unknown, as it did; one that never asked does not start asking for it. Pure. */
export function asksBeforeSpending(usd: number | null, hadQuestion: boolean): boolean {
  if (usd === null) return hadQuestion;
  return usd >= CONFIRM_ABOVE_USD;
}
