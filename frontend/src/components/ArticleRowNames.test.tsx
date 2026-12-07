import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ArticleRow } from "./scenario/review/ArticleRow";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import type { CorpusArticle } from "../lib/api";

// The article row says what each of its controls does (WP-24, audit A8-16, A0-10). Its chevron
// was a button with an icon and nothing else: on a scenario page of 200 rows, a screen reader
// read "button" 200 times, and the open state was a change of icon. The fields of a decision
// had a label beside them that named nothing, and the decision buttons said which one was in
// force by colour only.

const SID = "usr-names-0001";
const ARTICLE = {
  id: 5150, title: "Avian influenza among poultry workers", abstract: "A cohort.", year: 2021,
  source: "pubmed", url: null, authors: "Doe J", doi: null, journal: null, keywords: null,
  language: null, study_design: null, sample_size: null, country: null, citation_count: null,
  open_access: null, has_fulltext: false, similarity_score: 0.61, rerank_score: null,
  screening_status: "included",
} as unknown as CorpusArticle;

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body, text: async () => JSON.stringify(body),
           headers: new Headers() } as unknown as Response;
}

function row(lang: "en" | "fr", props: { isExpanded: boolean; onToggle?: () => void }) {
  localStorage.setItem("literev-lang", lang);
  vi.stubGlobal("fetch", vi.fn(async () => answer({ pico: null })));
  return render(
    <LanguageProvider>
      <ArticleRow article={ARTICLE} scenarioId={SID} threshold={0.45}
        isExpanded={props.isExpanded} onToggle={props.onToggle ?? (() => {})} />
    </LanguageProvider>);
}

describe("the article row's accessible names", () => {
  it("names its chevron after the article, says it is closed, and opens the row", () => {
    const onToggle = vi.fn();
    row("en", { isExpanded: false, onToggle });
    const chevron = screen.getByRole("button", {
      name: en.a11y.expandArticle.replace("{title}", ARTICLE.title),
    });
    expect(chevron).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(chevron);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("says it is open, and points at the details it opened", () => {
    row("en", { isExpanded: true });
    const chevron = screen.getByRole("button", {
      name: en.a11y.collapseArticle.replace("{title}", ARTICLE.title),
    });
    expect(chevron).toHaveAttribute("aria-expanded", "true");
    const details = document.getElementById(chevron.getAttribute("aria-controls") ?? "");
    expect(details).not.toBeNull();
    expect(within(details!).getByLabelText(en.scenarioDetail.articleRow.exclusionReasonLabel))
      .toBeInstanceOf(HTMLSelectElement);
    expect(within(details!).getByLabelText(en.scenarioDetail.articleRow.screeningNotesLabel))
      .toBeInstanceOf(HTMLInputElement);
  });

  it("gives every button of an open row a name, and says which decision is in force", () => {
    row("en", { isExpanded: true });
    for (const button of screen.getAllByRole("button")) {
      expect(button).toHaveAccessibleName();
    }
    const R = en.scenarioDetail.articleRow;
    expect(screen.getByRole("button", { name: new RegExp(R.includeInFinalCorpus) }))
      .toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: new RegExp(R.excludeArticle) }))
      .toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: R.pending }))
      .toHaveAttribute("aria-pressed", "false");
  });

  it("shows the ID of the exports, which copies without opening the row", () => {
    const onToggle = vi.fn();
    Object.defineProperty(navigator, "clipboard", { value: { writeText: vi.fn(async () => undefined) }, configurable: true });
    row("en", { isExpanded: false, onToggle });
    const id = screen.getByRole("button", { name: en.articleId.copyLabel.replace("{id}", "LR5150") });
    expect(id).toHaveTextContent("LR5150");
    fireEvent.click(id);
    expect(onToggle).not.toHaveBeenCalled();
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
  });

  it("reads its names in the interface's language", () => {
    row("fr", { isExpanded: false });
    expect(screen.getByRole("button", { name: fr.a11y.expandArticle.replace("{title}", ARTICLE.title) }))
      .toBeInTheDocument();
  });
});
