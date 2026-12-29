import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import { ScreeningQueue } from "./ScreeningQueue";

// Step 3 screens the records one at a time (Lot C): Include, Exclude with its reason, Later,
// each with its key, and the last decisions undone.

const SID = "usr-queue-0001";
const Q = en.scenarioDetail.queue;

const article = (id: number, title: string) => ({
  id, title, abstract: `Abstract of ${title}.`, year: 2024, source: "pubmed", url: null, authors: "Doe J, Roe K",
  doi: `10.1/${id}`, journal: "Journal", keywords: null, language: "en", study_design: null, sample_size: null,
  country: null, citation_count: null, open_access: null, has_fulltext: false, similarity_score: 0.8,
  screening_status: "pending",
});

function answer(body: unknown, status = 200) {
  return { ok: status >= 200 && status < 300, status, json: async () => body,
           text: async () => JSON.stringify(body), headers: new Headers() } as unknown as Response;
}

let storedAuthors: string | null = null;
let decisions: Array<{ id: number; status: string; reason: string | null }>;
let cue: Record<string, unknown> | null = null;
let batches: string[] = [];
/** The records the server refuses to let this reviewer decide (409). */
let refused: number[] = [];
let expected: Array<string | null> = [];

const CUE = { ordering: "learned", min_per_class: 3, decided: 260, included: 12, excluded: 248, left: 3, titles_left: 0,
              since_last_inclusion: 210, expected_left: 0.4, recall_target: 0.95, confidence: 0.95,
              level: "run", one_reviewer: true };

function stubServer() {
  refused = [];
  expected = [];
  decisions = [];
  const queue = [article(1, "First paper"), article(2, "Second paper"), article(3, "Third paper")];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://x");
    const screened = url.pathname.match(/\/articles\/(\d+)\/screen$/);
    if (screened) {
      expected.push(url.searchParams.get("expected"));
      if (refused.includes(Number(screened[1]))) return answer({ detail: "Another decision was written" }, 409);
      decisions.push({ id: Number(screened[1]), status: url.searchParams.get("status") ?? "",
                       reason: url.searchParams.get("reason") });
      return answer({ id: Number(screened[1]), status: url.searchParams.get("status"), updated: true });
    }
    if (url.pathname.endsWith("/articles/1/same-title")) {
      return answer({ total: 1, records: [{ id: 41, ref: "LR41", title: "First paper", year: 2021, journal: "Blood",
        doi: "10.1182/x", pmid: null, url: null, status: "excluded", reason: null, similarity_score: 0.5, relevant: false }] });
    }
    if (url.pathname.endsWith("/screening-stop")) {
      if (init?.method === "POST") {
        batches.push(String(init.body));
        queue.length = 0;
        return answer({ batch_id: 7, excluded: 3 });
      }
      return cue ? answer(cue) : answer({ detail: "not here" }, 404);
    }
    if (url.pathname.endsWith("/bulk-exclusions/7/undo")) {
      queue.push(article(1, "First paper"));
      return answer({ restored: 3, kept: 0 });
    }
    if (url.pathname.endsWith("/corpus") && url.searchParams.get("no_abstract") === "true") {
      return answer({ scenario_id: SID, filtered_total: 1, articles: [{ ...article(9, "A title alone"), abstract: null }] });
    }
    if (url.pathname.endsWith("/corpus") && url.searchParams.get("to_screen") === "true") {
      const decided = new Set(decisions.filter((d) => d.status !== "pending").map((d) => d.id));
      if (storedAuthors) queue[0].authors = storedAuthors;
      const rows = queue.filter((a) => !decided.has(a.id));
      return answer({ scenario_id: SID, total: 10, filtered_total: rows.length, articles: rows,
                      year_distribution: [], source_distribution: [] });
    }
    return answer({ detail: "not here" }, 404);
  }));
}

const shown = () => within(screen.getByTestId("queue-article")).getByRole("heading").textContent;

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  stubServer();
});

afterEach(() => {
  storedAuthors = null;
  cue = null;
  batches = [];
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the screening queue", () => {
  it.each([
    ["Kandeel, Amr; Gomaa, Mokhtar R", "Kandeel, Amr; Gomaa, Mokhtar R"],
    ["Li, X; Müller, T; Wang, Y; de Souza, A", "Li, X; Müller, T; Wang, Y et al."],
    ["Smith, John", "Smith, John"],
    ["Doe J, Roe K, Poe L, Low M", "Doe J; Roe K; Poe L et al."],
  ])("counts the authors of %s as people, not as name parts", async (stored, shownAs) => {
    storedAuthors = stored;
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} onDecided={vi.fn()} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    expect(screen.getByTestId("queue-article")).toHaveTextContent(`Journal · ${shownAs}`);
  });

  it("says when another record has the same title, with what was decided for it", async () => {
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} onDecided={vi.fn()} /></LanguageProvider>);
    const note = await screen.findByTestId("queue-same-title");
    expect(note).toHaveTextContent("LR41 · 2021 · Blood · 10.1182/x (excluded)");
    // The next record has none, and the answer that fails (404 here) says nothing.
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    expect(screen.queryByTestId("queue-same-title")).not.toBeInTheDocument();
  });

  it("shows one record at a time and includes it with I", async () => {
    const onDecided = vi.fn();
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} onDecided={onDecided} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    expect(screen.getByTestId("queue-left")).toHaveTextContent(Q.leftMany.replace("{n}", "3"));
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    expect(decisions).toEqual([{ id: 1, status: "included", reason: null }]);
    expect(screen.getByTestId("queue-left")).toHaveTextContent(Q.leftMany.replace("{n}", "2"));
    expect(screen.getByTestId("queue-last")).toHaveTextContent(Q.lastIncluded.replace("{title}", "First paper"));
    expect(onDecided).toHaveBeenCalledTimes(1);
  });

  it("excludes with E then the number of the reason, and with a click on a reason", async () => {
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    fireEvent.keyDown(window, { key: "e" });
    expect(screen.getByTestId("queue-reasons")).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "2" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    expect(decisions).toEqual([{ id: 1, status: "excluded", reason: "wrong-intervention" }]);
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${Q.exclude}`) }));
    fireEvent.click(screen.getByRole("button", {
      name: new RegExp(`^${en.scenarioDetail.articleRow.reasonDuplicate}`) }));
    await waitFor(() => expect(shown()).toBe("Third paper"));
    expect(decisions[1]).toEqual({ id: 2, status: "excluded", reason: "duplicate" });
  });

  it("puts a record off to the end with L, and brings it back once the others are screened", async () => {
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    fireEvent.keyDown(window, { key: "l" });
    expect(shown()).toBe("Second paper");
    expect(screen.getByText(Q.laterCount.replace("{n}", "1"))).toBeInTheDocument();
    expect(decisions).toEqual([]);
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Third paper"));
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("First paper"));
    expect(screen.getByText(Q.laterBack)).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "i" });
    expect(await screen.findByTestId("queue-done")).toHaveTextContent(Q.done);
  });

  it("undoes the last decision with Z: the record is to screen again, first", async () => {
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    fireEvent.keyDown(window, { key: "z" });
    await waitFor(() => expect(shown()).toBe("First paper"));
    expect(decisions.at(-1)).toEqual({ id: 1, status: "pending", reason: null });
    expect(screen.getByTestId("queue-left")).toHaveTextContent(Q.leftMany.replace("{n}", "3"));
  });

  it("leaves the keys to a field being typed in", async () => {
    render(<LanguageProvider><input aria-label="note" /><ScreeningQueue scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    fireEvent.keyDown(screen.getByLabelText("note"), { key: "i" });
    await new Promise((r) => setTimeout(r, 30));
    expect(decisions).toEqual([]);
    expect(shown()).toBe("First paper");
  });

  const show = () => render(<LanguageProvider><ScreeningQueue scenarioId={SID} /></LanguageProvider>);

  it("says which order it follows, and no cue before there is one", async () => {
    cue = { ...CUE, ordering: "relevance", level: null, included: 1, excluded: 1 };
    show();
    expect(await screen.findByTestId("queue-order")).toHaveTextContent(Q.orderRelevance.replaceAll("{min}", "3"));
    expect(screen.queryByTestId("queue-stop")).toBeNull();
  });

  it("offers to stop, asks first, leaves the rest out, and resumes", async () => {
    cue = CUE;
    show();
    const box = await screen.findByTestId("queue-stop");
    expect(box).toHaveTextContent("210 exclusions in a row");
    expect(box).toHaveTextContent("fewer than one");
    fireEvent.click(within(box).getByRole("button", { name: Q.stopButton }));
    expect(batches).toEqual([]);
    fireEvent.click(within(box).getByRole("button", { name: Q.stopYes.replace("{n}", "3") }));
    expect(await screen.findByTestId("queue-stopped")).toHaveTextContent("3 records left out");
    expect(batches).toEqual([JSON.stringify({ expected: 3 })]);
    expect(await screen.findByTestId("queue-done")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: Q.stopUndo }));
    await waitFor(() => expect(shown()).toBe("First paper"));
    expect(screen.queryByTestId("queue-stopped")).toBeNull();
  });

  it("gives the records without an abstract a queue of their own, on their title", async () => {
    cue = { ...CUE, level: null, titles_left: 1 };
    show();
    fireEvent.click(await screen.findByRole("button", { name: Q.whichTitles.replace("{n}", "1") }));
    await waitFor(() => expect(shown()).toBe("A title alone"));
    expect(screen.getByTestId("queue-article")).toHaveTextContent(Q.noAbstract);
    fireEvent.keyDown(window, { key: "i" });
    expect(await screen.findByTestId("queue-done")).toHaveTextContent(Q.doneTitles);
    expect(decisions).toEqual([{ id: 9, status: "included", reason: null }]);
  });

  it("says what it saw, and leaves aside a record the review decided meanwhile", async () => {
    refused = [1];
    render(<LanguageProvider><ScreeningQueue scenarioId={SID} /></LanguageProvider>);
    await waitFor(() => expect(shown()).toBe("First paper"));
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    expect(screen.getByText(/Another decision was written/)).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "i" });
    await waitFor(() => expect(shown()).toBe("Third paper"));
    fireEvent.keyDown(window, { key: "z" });
    await waitFor(() => expect(shown()).toBe("Second paper"));
    expect(expected).toEqual(["pending", "pending", "included"]);
    expect(decisions.map((d) => d.id)).toEqual([2, 2]);
  });
});
