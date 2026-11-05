import { useEffect, useRef } from "react";

/** Escape closes what is open. One listener while `active`, none otherwise; the latest
 *  `onEscape` is read through a ref, so a parent that passes a new arrow at every render
 *  does not add and remove the listener each time. Every dialog and drawer of the interface
 *  goes through it: two of them had their own copy, and the others did not close at all. */
export function useEscape(active: boolean, onEscape: () => void): void {
  const latest = useRef(onEscape);
  useEffect(() => {
    latest.current = onEscape;
  });
  useEffect(() => {
    if (!active) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") latest.current();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [active]);
}
