import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { isActivationKey, moveFocusAmongTabs } from "./a11y";
import { useEscape } from "./useEscape";

// The keyboard half of WP-24: Escape closes a dialog, the arrow keys move along a tab list,
// Enter and Space press what acts as a button.

function Dialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  useEscape(open, onClose);
  return null;
}

function Tabs() {
  return (
    <div role="tablist" aria-label="pages">
      {["one", "two", "three"].map((k, i) => (
        <button key={k} type="button" role="tab" aria-selected={i === 0} tabIndex={i === 0 ? 0 : -1}
          onKeyDown={moveFocusAmongTabs}>{k}</button>
      ))}
    </div>
  );
}

describe("useEscape", () => {
  it("closes what is open, and listens to nothing once it is closed", () => {
    const onClose = vi.fn();
    const view = render(<Dialog open onClose={onClose} />);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    fireEvent.keyDown(window, { key: "Enter" });
    expect(onClose).toHaveBeenCalledTimes(1);
    view.rerender(<Dialog open={false} onClose={onClose} />);
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("moveFocusAmongTabs", () => {
  it("moves the focus with the arrows, Home and End, and wraps at both ends", () => {
    render(<Tabs />);
    const [one, two, three] = screen.getAllByRole("tab");
    one.focus();
    fireEvent.keyDown(one, { key: "ArrowRight" });
    expect(two).toHaveFocus();
    fireEvent.keyDown(two, { key: "End" });
    expect(three).toHaveFocus();
    fireEvent.keyDown(three, { key: "ArrowRight" });
    expect(one).toHaveFocus();
    fireEvent.keyDown(one, { key: "ArrowLeft" });
    expect(three).toHaveFocus();
    fireEvent.keyDown(three, { key: "Home" });
    expect(one).toHaveFocus();
  });
});

describe("isActivationKey", () => {
  it("answers Enter and Space on the element itself, not on a control inside it", () => {
    const pressed = vi.fn();
    render(
      <div role="button" tabIndex={0} data-testid="zone"
        onKeyDown={(e) => { if (isActivationKey(e)) pressed(); }}>
        <input aria-label="inner" />
      </div>);
    const zone = screen.getByTestId("zone");
    fireEvent.keyDown(zone, { key: "Enter" });
    fireEvent.keyDown(zone, { key: " " });
    fireEvent.keyDown(zone, { key: "a" });
    fireEvent.keyDown(screen.getByLabelText("inner"), { key: "Enter" });
    expect(pressed).toHaveBeenCalledTimes(2);
  });
});
