import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { ArticleIdChip } from "./ArticleIdChip";

// The chip beside every article: the ID of the exports, copied on a click, with a short
// "Copied" in its place, and a click that does not reach the row it sits in.

function chip(lang: "en" | "fr", onRow = vi.fn(), id: number | null = 42) {
  localStorage.setItem("literev-lang", lang);
  render(
    <LanguageProvider>
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- a row that opens on a click, as the lists have */}
      <div onClick={onRow}><ArticleIdChip id={id} /></div>
    </LanguageProvider>);
  return onRow;
}

/** Lets the copy's promise settle. */
const settle = () => act(async () => { await Promise.resolve(); await Promise.resolve(); });

afterEach(() => {
  vi.useRealTimers();
  Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
});

describe("ArticleIdChip", () => {
  it("shows the ID of the exports in monospace, and says what it is", () => {
    chip("en");
    const button = screen.getByRole("button", { name: en.articleId.copyLabel.replace("{id}", "LR42") });
    expect(button).toHaveTextContent("LR42");
    expect(button.className).toContain("font-mono");
    expect(button).toHaveAttribute("title", en.articleId.copyHint.replace("{id}", "LR42"));
  });

  it("copies the ID, says so for a moment, and leaves the row closed", async () => {
    vi.useFakeTimers();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const onRow = chip("en");
    fireEvent.click(screen.getByRole("button"));
    await settle();
    expect(writeText).toHaveBeenCalledWith("LR42");
    expect(onRow).not.toHaveBeenCalled();
    expect(screen.getByRole("button")).toHaveTextContent(en.articleId.copied);
    act(() => { vi.advanceTimersByTime(1500); });
    expect(screen.getByRole("button")).toHaveTextContent("LR42");
  });

  it("copies without the clipboard API, and says when it could not", async () => {
    const exec = vi.fn(() => true);
    Object.defineProperty(document, "execCommand", { value: exec, configurable: true });
    chip("fr");
    fireEvent.click(screen.getByRole("button", { name: fr.articleId.copyLabel.replace("{id}", "LR42") }));
    await settle();
    expect(exec).toHaveBeenCalledWith("copy");
    expect(screen.getByRole("button")).toHaveTextContent(fr.articleId.copied);

    exec.mockReturnValue(false);
    fireEvent.click(screen.getByRole("button"));
    await settle();
    expect(screen.getByRole("button")).toHaveTextContent(fr.articleId.copyFailed);
  });

  it("draws nothing for an article without an id", () => {
    chip("en", vi.fn(), null);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
