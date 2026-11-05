import type React from "react";

/** Arrow keys, Home and End move the focus along a tab list: the ARIA tabs pattern, with
 *  manual activation (Enter or Space opens the focused tab, as on any button), because
 *  opening a tab here starts requests and an arrow held down would start one per tab.
 *  Put it on each element with role="tab"; it moves among the tabs of the nearest
 *  role="tablist". Only the open tab is in the Tab order (tabIndex 0, the others -1). */
export function moveFocusAmongTabs(e: React.KeyboardEvent<HTMLElement>): void {
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
  const list = e.currentTarget.closest('[role="tablist"]');
  if (!list) return;
  const tabs = Array.from(list.querySelectorAll<HTMLElement>('[role="tab"]'))
    .filter((el) => !el.hasAttribute("disabled"));
  const at = tabs.indexOf(e.currentTarget);
  if (at < 0) return;
  e.preventDefault();
  const last = tabs.length - 1;
  const next = e.key === "Home" ? 0
    : e.key === "End" ? last
    : e.key === "ArrowLeft" || e.key === "ArrowUp" ? (at === 0 ? last : at - 1)
    : (at === last ? 0 : at + 1);
  tabs[next].focus();
}

/** True for Enter or Space pressed on an element that is not a button but acts as one
 *  (role="button" with tabIndex 0): the caller then does what a click does, the way a button
 *  reacts to those keys. A key pressed on a control inside it is that control's own, and
 *  Space does not scroll the page. */
export function isActivationKey(e: React.KeyboardEvent<HTMLElement>): boolean {
  if (e.target !== e.currentTarget) return false;
  if (e.key !== "Enter" && e.key !== " ") return false;
  e.preventDefault();
  return true;
}
