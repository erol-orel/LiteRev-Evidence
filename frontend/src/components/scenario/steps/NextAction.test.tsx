import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import type { ReviewTodo } from "../../../lib/nextActions";
import { NextAction } from "./NextAction";

// A review starts over 0.45 before anybody chose it (audit of 26 December 2026): the head says
// so, and the value can be kept in one click instead of being asked as if nothing had begun.
const START: ReviewTodo = { key: "thresholdStart", vars: { threshold: 0.45 }, place: "records", go: "threshold" };
const show = (keep?: (n: number) => Promise<void>) =>
  render(<LanguageProvider><NextAction todos={[START]} onPlace={() => undefined} onKeepThreshold={keep} /></LanguageProvider>);

beforeEach(() => localStorage.setItem("literev-lang", "en"));

describe("the starting threshold in the next action", () => {
  it("is kept in one click", async () => {
    const keep = vi.fn(async () => undefined);
    show(keep);
    expect(screen.getByTestId("next-action-text")).toHaveTextContent("Keep or change the starting threshold, 0.45");
    fireEvent.click(screen.getByRole("button", { name: "Keep 0.45" }));
    await waitFor(() => expect(keep).toHaveBeenCalledWith(0.45));
  });

  it("says why it could not be kept, and offers nothing to a key that only reads", async () => {
    const { unmount } = show(async () => { throw new Error("no network"); });
    fireEvent.click(screen.getByRole("button", { name: "Keep 0.45" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no network");
    unmount();
    show();
    expect(screen.queryByRole("button", { name: "Keep 0.45" })).not.toBeInTheDocument();
  });
});
