import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, primeKeyAccess } from "../lib/access";
import type { LibraryOverview } from "../lib/api";
import { StatsView } from "./StatsView";

// The Library page, the owner's (10 December 2026): what the reviews read, counted over their
// relevant papers, and what still waits, review by review, with the reason. It counted the whole
// library before, and said 14 % of reading cards when every relevant paper had its card.

const O = en.stats.overview;

const REVIEW = (name: string, over: Partial<LibraryOverview["reviews"][number]> = {}) => ({
  scenario_id: `id-${name}`, name, threshold_chosen: true,
  relevant: 100, card_done: 100, card_todo: 0, ft_held: 40, ft_none: 10, ft_never: 0, ft_retry: 0, ...over,
});

const OVERVIEW: LibraryOverview = {
  relevant: { relevant: 71315, card_done: 70783, card_todo: 0, card_unreadable: 532,
              ft_held: 28324, ft_none: 9737, ft_never: 32040, ft_retry: 1214 },
  reviews: [
    REVIEW("Malaria in Ghana", { ft_never: 9000, threshold_chosen: false }),
    REVIEW("Rabies vaccines", { ft_retry: 12 }),
  ],
  library: { documents: 2581540, in_a_review: 703491, in_no_review: 1878049, links_to_no_review: 1128260,
             reviews: 74, chunks_pending_embedding: 0 },
  fulltext_worker: { last_pass: { at: "2026-12-10T09:00:00Z", asked: 500, rechecked: 20, fetched: 180, reviews: 3, left: 31540 },
                     every_s: 900, per_pass: 500, recheck_after_days: 60 },
  computed_at: "2026-12-10T09:05:00Z",
};

function stubOverview(payload: unknown, ok = true) {
  const fetchMock = vi.fn(async (url: string) => (String(url).includes("/library/overview")
    ? { ok, status: ok ? 200 : 500, json: async () => payload, text: async () => JSON.stringify(payload) }
    : { ok: true, status: 200, json: async () => ({}) }));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function show() {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider><StatsView corpusStats={null} fulltextStats={null} /></LanguageProvider>);
}

beforeEach(() => { forgetKeyAccess(); primeKeyAccess("master"); });
afterEach(() => { vi.unstubAllGlobals(); forgetKeyAccess(); });

describe("the owner's Library page", () => {
  it("counts the relevant papers of the reviews, not the whole library", async () => {
    stubOverview(OVERVIEW);
    show();
    expect(screen.getByText(O.computing)).toBeTruthy();
    const read = await screen.findByTestId("library-relevant");
    expect(within(read).getByText((71315).toLocaleString("en"))).toBeTruthy();
    expect(within(read).getByText("99.2 %")).toBeTruthy();
    expect(within(read).getByText(O.ftNever.replace("{n}", (32040).toLocaleString("en")))).toBeTruthy();
    expect(within(read).getByText(O.indexDone)).toBeTruthy();
    // No more library-wide coverage of the reading cards.
    expect(screen.queryByText(/14\.4/)).toBeNull();
  });

  it("says what waits, review by review, and which wait for their threshold", async () => {
    stubOverview(OVERVIEW);
    show();
    const waiting = await screen.findByTestId("library-waiting");
    const rows = within(waiting).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText("Malaria in Ghana")).toBeTruthy();
    expect(within(rows[1]).getByText(O.thresholdNotChosen)).toBeTruthy();
    expect(within(rows[2]).getByText(O.thresholdChosen)).toBeTruthy();
    expect(within(waiting).getByText(O.thresholdNote)).toBeTruthy();
  });

  it("shows the twelve reviews that wait most, then all of them on request", async () => {
    stubOverview({ ...OVERVIEW, reviews: Array.from({ length: 15 }, (_, i) => REVIEW(`Review ${i}`, { card_todo: 15 - i })) });
    show();
    const waiting = await screen.findByTestId("library-waiting");
    expect(within(waiting).getAllByRole("row")).toHaveLength(13);
    fireEvent.click(within(waiting).getByText(en.lists.showAll.replace("{n}", "15")));
    expect(within(waiting).getAllByRole("row")).toHaveLength(16);
    expect(within(waiting).queryByText(O.thresholdNote)).toBeNull();
  });

  it("says when nothing waits", async () => {
    stubOverview({ ...OVERVIEW, reviews: [] });
    show();
    const waiting = await screen.findByTestId("library-waiting");
    expect(within(waiting).getByText(O.waitingNone)).toBeTruthy();
  });

  it("tells the pace of the automatic work and its last pass", async () => {
    stubOverview(OVERVIEW);
    show();
    const worker = await screen.findByTestId("library-worker");
    expect(within(worker).getByText(O.workerPace.replace("{minutes}", "15").replace("{n}", "500").replace("{days}", "60"))).toBeTruthy();
    expect(within(worker).getByText(/500 looked for \(20 of them again\), 180 found, 31,540 left/)).toBeTruthy();
  });

  it("names the records in no review apart", async () => {
    stubOverview(OVERVIEW);
    show();
    const shape = await screen.findByTestId("library-shape");
    expect(within(shape).getByText((1878049).toLocaleString("en"))).toBeTruthy();
    expect(within(shape).getByText(O.libLinksToNoReview.replace("{n}", (1128260).toLocaleString("en")))).toBeTruthy();
  });

  it("says when the overview failed, and asks again", async () => {
    const fetchMock = stubOverview({ detail: "boom" }, false);
    show();
    const alert = await screen.findByRole("alert");
    const asked = fetchMock.mock.calls.filter(([u]) => String(u).includes("/library/overview")).length;
    stubOverview(OVERVIEW);
    fireEvent.click(within(alert).getByText(O.retry));
    await screen.findByTestId("library-relevant");
    expect(asked).toBeGreaterThan(0);
  });
});
