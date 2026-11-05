import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { ExtractionArticlesResponse, ExtractionDigest, ExtractionStatus } from "../lib/api";
import { COVERAGE_KEYS } from "../lib/extraction";
import { ExtractionSection } from "./ExtractionSection";

// The extraction view as the reviewers of the ISS asked for it: the ID of every export beside
// each paper, and on each card of "What the papers report" (and on the list a card opens) the
// papers that report the item, or not, as a file the server writes over every extracted paper.

const { api } = vi.hoisted(() => ({
  api: {
    fetchExtractionStatus: vi.fn(), fetchExtractionDigest: vi.fn(), fetchAllExtractionArticles: vi.fn(),
    downloadUrl: vi.fn(async () => undefined), hasApiKey: vi.fn(() => false),
  },
}));
vi.mock("../lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("../lib/api")>()), ...api }));
// The panels below the cards read their own routes; they are not what this file tests.
vi.mock("./CodebookPanel", () => ({ CodebookPanel: () => null }));
vi.mock("./GeographyPanel", () => ({ GeographyPanel: () => null }));
vi.mock("./ReviewSummaryCard", () => ({ ReviewSummaryCard: () => null }));
vi.mock("./PooledPanel", () => ({ PooledPanel: () => null }));

const SID = "usr-iss-0001";
const E = en.scenarioDetail.extraction;
const X = E.itemExport;

const status = {
  scenario_id: SID, n_relevant: 3, n_extracted: 2, n_from_fulltext: 1, n_from_abstract: 1, n_pending: 0,
  n_observations: 3, n_given_up: 0, running: false,
} as unknown as ExtractionStatus;
const digest = {
  complete: true, n_relevant: 3, n_extracted: 2, n_fulltext: 1, n_abstract: 1, n_unread: 1,
  coverage: { sex_gender: 1, age: 2 }, coverage_fulltext: { sex_gender: 1, age: 1 },
  by_sheet: [], top_groups: [], crude_counts: [],
} as unknown as ExtractionDigest;
const article = (id: number, title: string, coverage: Record<string, boolean> | null) => ({
  id, title, year: 2024, doi: null, journal: null, has_extraction: coverage !== null,
  source: coverage ? "fulltext" : null, text_truncated: false, coverage, n_observations: coverage ? 2 : 0,
  n_quote_found: coverage ? 2 : 0, attempts: 1, n_reviewed: 0, n_rejected: 0, n_conflict: 0,
});
const list = {
  scenario_id: SID, total: 3, extracted: 2, offset: 0, limit: 5000, returned: 3, truncated: false, next_offset: null,
  articles: [article(101, "Sex and avian influenza", { sex_gender: true, age: true }),
             article(102, "Age of poultry workers", { sex_gender: false, age: true }),
             article(103, "Not read yet", null)],
} as unknown as ExtractionArticlesResponse;

const exportUrl = (item: string, which: string, format: string) =>
  `/user-scenarios/${SID}/extraction/coverage/export?item=${item}&which=${which}&format=${format}`;

async function open() {
  localStorage.setItem("literev-lang", "en");
  api.fetchExtractionStatus.mockResolvedValue(status);
  api.fetchExtractionDigest.mockResolvedValue(digest);
  api.fetchAllExtractionArticles.mockResolvedValue(list);
  api.downloadUrl.mockClear();
  render(<LanguageProvider><ExtractionSection scenarioId={SID} /></LanguageProvider>);
  await screen.findByText(E.coverageTitle);
}

const lastDownload = () => String((api.downloadUrl.mock.calls.at(-1) as unknown[] | undefined)?.[0] ?? "");

describe("the ID beside each paper of the extraction table", () => {
  beforeEach(open);

  it("is in a column of its own, the first, as in the workbooks", () => {
    const table = screen.getByRole("table");
    expect(within(table).getAllByRole("columnheader")[0]).toHaveTextContent(en.articleId.column);
    for (const id of ["LR101", "LR102", "LR103"]) {
      expect(within(table).getByRole("button", { name: en.articleId.copyLabel.replace("{id}", id) })).toBeInTheDocument();
    }
  });

  it("is what the search box finds", () => {
    fireEvent.change(screen.getByRole("textbox", { name: E.searchPlaceholder }), { target: { value: "lr102" } });
    const table = screen.getByRole("table");
    expect(within(table).getByText("Age of poultry workers")).toBeInTheDocument();
    expect(within(table).queryByText("Sex and avian influenza")).toBeNull();
  });
});

describe("the exports of What the papers report", () => {
  beforeEach(open);

  it("puts an export on every card, and one for every item at once", () => {
    for (const k of COVERAGE_KEYS) {
      const label = X.menu.replace("{item}", (E.cov as Record<string, string>)[k]);
      expect(screen.getByRole("combobox", { name: label })).toBeInTheDocument();
    }
    const all = screen.getByRole("combobox", { name: X.allTitle });
    expect(within(all).getAllByRole("option").map((o) => o.textContent)).toEqual(
      [X.allPlaceholder, X.allReportsXlsx, X.allMissingXlsx, X.allBothXlsx, X.allBothCsv]);
  });

  it("downloads the papers that report an item, or the ones that do not, from the server", () => {
    const sex = screen.getByRole("combobox", { name: X.menu.replace("{item}", E.cov.sex_gender) });
    expect(within(sex).getAllByRole("option").map((o) => o.textContent)).toEqual(
      [X.placeholder, X.reportsXlsx, X.reportsCsv, X.missingXlsx, X.missingCsv, X.bothXlsx, X.bothCsv]);
    fireEvent.change(sex, { target: { value: "missing:csv" } });
    expect(lastDownload()).toContain(exportUrl("sex_gender", "missing", "csv"));
    fireEvent.change(screen.getByRole("combobox", { name: X.allTitle }), { target: { value: "reports:xlsx" } });
    expect(lastDownload()).toContain(exportUrl("all", "reports", "xlsx"));
  });

  it("downloads the list a card opens, on the side it shows", () => {
    // The card itself still filters the table.
    fireEvent.click(screen.getByRole("button", { pressed: false, name: new RegExp(E.cov.sex_gender) }));
    const bar = () => screen.getByText(X.listLabel.replace("{n}", "1")).parentElement as HTMLElement;
    fireEvent.click(within(bar()).getByRole("link", { name: X.excel }));
    expect(lastDownload()).toContain(exportUrl("sex_gender", "reports", "xlsx"));

    fireEvent.click(screen.getByRole("button", { name: E.modeMissing }));
    fireEvent.click(within(bar()).getByRole("link", { name: X.csv }));
    expect(lastDownload()).toContain(exportUrl("sex_gender", "missing", "csv"));
    const table = screen.getByRole("table");
    expect(within(table).getByText("Age of poultry workers")).toBeInTheDocument();
    expect(within(table).queryByText("Sex and avian influenza")).toBeNull();
  });

  it("says when the server refused the file", async () => {
    api.downloadUrl.mockRejectedValueOnce(new Error("Missing or invalid API key"));
    fireEvent.change(screen.getByRole("combobox", { name: X.menu.replace("{item}", E.cov.age) }),
      { target: { value: "both:xlsx" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("Missing or invalid API key");
  });
});
