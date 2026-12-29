// The articles kept that were retracted since: named, never excluded; the corrections apart;
// and what is said when there is none, or when nothing was checked yet.
import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import type { ArticleNotice } from "../../../lib/api";
import { NoticeBadge } from "./NoticeBadge";
import { NoticesPanel } from "./NoticesPanel";

const S = en.scenarioDetail.notices;
const row = (id: number, kind: ArticleNotice["kind"]) => ({
  id, title: `Trial ${id}`, year: 2019, screening_status: "included", notice: { kind, doi: `10.1/n${id}`, date: "2021-12-15" } });
let answer: object;
beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(answer), { status: 200 })));
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });
const show = (sayNone = false) =>
  render(<LanguageProvider><NoticesPanel scenarioId="usr-1" sayNone={sayNone} /></LanguageProvider>);

describe("the notices published against the articles kept", () => {
  it("names the retracted ones with a link to the notice, and folds the corrections", async () => {
    answer = { checked_at: "2026-12-30T03:00:00Z", articles: [row(1, "retracted"), row(2, "concern"), row(3, "corrected")] };
    show();
    await screen.findByText(`${S.title} : 2`);
    expect(screen.getByText(S.explain)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Retracted · / })).toHaveAttribute("href", "https://doi.org/10.1/n1");
    expect(screen.getByText(`${S.corrected} : 1`).closest("details")).not.toHaveAttribute("open");
  });

  it("says it looked and found none only where asked", async () => {
    answer = { checked_at: "2026-12-30T03:00:00Z", articles: [row(3, "corrected")] };
    const { container, unmount } = show();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(container.textContent).toBe("");
    unmount();
    show(true);
    await screen.findByText(/^No article kept is reported as retracted/);
  });

  it("does not say there is none before the first check", async () => {
    answer = { checked_at: null, articles: [] };
    show(true);
    await screen.findByText(S.notYet);
  });

  it("shows no badge without a notice, and no link without its DOI", () => {
    const { container, rerender } = render(<LanguageProvider><NoticeBadge notice={null} /></LanguageProvider>);
    expect(container.textContent).toBe("");
    rerender(<LanguageProvider><NoticeBadge notice={{ kind: "retracted", doi: null, date: null }} /></LanguageProvider>);
    expect(screen.getByText(S.kind.retracted)).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});
