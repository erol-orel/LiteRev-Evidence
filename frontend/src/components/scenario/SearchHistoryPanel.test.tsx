import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../i18n/LanguageProvider";
import { en } from "../../i18n/locales/en";

// What a methods section says of the search: the text each database received, the imported files
// and where they come from, the duplicates removed and the way back.
const api = vi.hoisted(() => ({
  fetchSearchHistory: vi.fn(), declareImport: vi.fn(), fetchRemovedDuplicates: vi.fn(), undoRemovedDuplicate: vi.fn(),
}));
const access = vi.hoisted(() => ({ write: true }));
vi.mock("../../lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("../../lib/api")>()), ...api }));
vi.mock("../../lib/access", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/access")>()), useCanWrite: () => access.write,
}));
import { SearchHistoryPanel } from "./SearchHistoryPanel";

const H = en.scenarioDetail.searchHistory;
const I = en.scenarioDetail.importSource;
const HISTORY = {
  searches: [
    { id: "r2", ran_at: "2026-06-15T10:00:00Z", kind: "search", by: "Ana", text_kept: true, sources: [
      { source: "pubmed", outcome: "ok", records: 10, total: 40, sent: [{ q: "flu[tiab] AND 2015:3000[dp]" }] },
      { source: "openalex", outcome: "cached", records: 5, sent: [{ q: "flu", in: "title_and_abstract.search", limits: "filter=publication_year:2015-" }],
        answered_at: "2026-06-14T10:00:00Z" }] },
    { id: null, ran_at: "2026-05-01T10:00:00Z", kind: "search", by: null, text_kept: false, sources: [] },
  ],
  imports: [{ id: "i1", filename: "embase.ris", origin: null, name: null, platform: null, searched_on: null, strategy: null,
              records: 12, added: 9, already: 3, failed: 0, imported_at: "2026-06-16T10:00:00Z", by: null }],
  duplicates: { removed: 1, undone: 0 },
};
const PAIR = { removed_id: 7, removed_title: "A copy", removed_year: 2020, removed_doi: null, removed_source: "crossref",
               kept_id: 3, kept_title: "The original", kept_year: 2020, kept_doi: "10.1/x", kept_source: "pubmed",
               rule: "title", undone_at: null };
const show = () => render(<LanguageProvider><SearchHistoryPanel scenarioId="usr-1" /></LanguageProvider>);

beforeEach(() => {
  localStorage.setItem("literev.lang", "en");
  access.write = true;
  api.fetchSearchHistory.mockReset().mockResolvedValue(HISTORY);
  api.declareImport.mockReset().mockResolvedValue(undefined);
  api.undoRemovedDuplicate.mockReset().mockResolvedValue(undefined);
  api.fetchRemovedDuplicates.mockReset().mockResolvedValue({ removed: 1, undone: 0, pairs: [PAIR] });
});
afterEach(() => localStorage.clear());

it("shows what each database received, and says when it is not known", async () => {
  show();
  expect(await screen.findByText("flu[tiab] AND 2015:3000[dp]")).toBeInTheDocument();
  expect(screen.getByText("title_and_abstract.search · filter=publication_year:2015-")).toBeInTheDocument();
  expect(screen.getByText(H.noText)).toBeInTheDocument();
});

it("asks where an imported file comes from, and wants the name of the database", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: H.declare }));
  fireEvent.click(screen.getByLabelText(I.choice.database));
  expect(screen.getByRole("button", { name: H.save })).toBeDisabled();
  fireEvent.change(screen.getByLabelText(I.database), { target: { value: "Embase" } });
  fireEvent.click(screen.getByRole("button", { name: H.save }));
  await waitFor(() => expect(api.declareImport).toHaveBeenCalledWith("usr-1", "i1",
    { origin: "database", name: "Embase", platform: "", searched_on: "", strategy: "" }));
  await waitFor(() => expect(api.fetchSearchHistory).toHaveBeenCalledTimes(2));
});

it("lists a removed duplicate beside the record kept, and puts it back", async () => {
  show();
  fireEvent.click(await screen.findByRole("button", { name: H.show }));
  const row = (await screen.findByText(/A copy/)).closest("li")!;
  expect(within(row).getByText(/The original/)).toBeInTheDocument();
  expect(within(row).getByText(H.rule.title)).toBeInTheDocument();
  fireEvent.click(within(row).getByRole("button", { name: H.undo }));
  await waitFor(() => expect(api.undoRemovedDuplicate).toHaveBeenCalledWith("usr-1", 7));
});

it("offers a reader nothing to change", async () => {
  access.write = false;
  show();
  await screen.findByText("embase.ris");
  expect(screen.queryByRole("button", { name: H.declare })).toBeNull();
});
