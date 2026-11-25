import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { forgetKeyAccess, primeKeyAccess } from "../lib/access";
import { papersToRead } from "../lib/extractionTemplate";
import type { TemplateStatus } from "../lib/extractionTemplate";
import { ExtractionTemplatePanel } from "./ExtractionTemplatePanel";

// A review's own Excel extraction template: what was read of it is shown column by column and
// can be corrected before anything is paid; a trial reads a few papers, the run all of them.

const SID = "usr-xt";

const STATUS: TemplateStatus = {
  scenario_id: SID,
  template: {
    id: 1, name: "ISS mental health", filename: "ISS mental health.xlsx", spec_sha: "abc",
    created_at: "2026-11-25T08:00:00Z", updated_at: null, created_by_name: "Anna", fields_to_extract: 2,
    run_requested_at: null, run_finished_at: null,
    spec: { sheets: [{
      name: "Mental health", include: true, rows_per_paper: "one", header_row: 2, first_data_row: 4,
      fields: [
        { col: "A", header: "Study ID", label: "Study ID", role: "record:id", type: "text", options: [], description: null },
        { col: "C", header: "Country", label: "Country", role: "extract", type: "choice",
          options: ["Italy", "Switzerland"], description: "Country of the study" },
        { col: "E", header: "Outcome", label: "Outcome", role: "extract", type: "text", options: [], description: null },
      ],
    }] },
  },
  counts: { relevant: 12, done: 0, stale: 0, pending: 10, waiting_fulltext: 2, given_up: 0, nothing_to_read: 0 },
  job: null,
};

function stub(status: TemplateStatus | { template: null; counts: null; job: null; scenario_id: string }) {
  const calls: Array<{ url: string; method: string; body: unknown }> = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    let body: unknown = null;
    if (typeof init?.body === "string") body = JSON.parse(init.body);
    calls.push({ url: String(url), method, body });
    const out = String(url).includes("/papers") ? { total: 0, papers: [] } : status;
    return new Response(JSON.stringify(out), { status: 200, headers: { "Content-Type": "application/json" } });
  }));
  return calls;
}

function wrap() {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider><ExtractionTemplatePanel scenarioId={SID} /></LanguageProvider>);
}

beforeEach(() => { forgetKeyAccess(); localStorage.clear(); });
afterEach(() => { vi.unstubAllGlobals(); });

describe("the review's own extraction template", () => {
  it("offers the upload when the review has none", async () => {
    primeKeyAccess("master");
    stub({ scenario_id: SID, template: null, counts: null, job: null });
    wrap();
    await waitFor(() => expect(screen.getByRole("button", { name: /Upload extraction template/ })).toBeTruthy());
  });

  it("shows what was read, saves a correction, and tries the template on five papers", async () => {
    primeKeyAccess("master");
    const calls = stub(STATUS);
    wrap();
    await waitFor(() => expect(screen.getByText("ISS mental health")).toBeTruthy());
    expect(screen.getByText(/12 relevant papers: 0 read with this template, 10 not read yet, 2 waiting/)).toBeTruthy();
    expect(screen.getByText("Allowed values: Italy | Switzerland")).toBeTruthy();
    expect((screen.getByRole("combobox", { name: "What fills Study ID" }) as HTMLSelectElement).value).toBe("record:id");
    fireEvent.change(screen.getByRole("textbox", { name: "Instruction for Outcome" }), { target: { value: "Only depression" } });
    expect(screen.getByText("Save the corrections first.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save the corrections" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PATCH")).toBe(true));
    expect(calls.find((c) => c.method === "PATCH")?.body).toEqual(
      { sheets: [{ name: "Mental health", fields: [{ col: "E", description: "Only depression" }] }] });
    await waitFor(() => expect(screen.getByRole("button", { name: "Try on 5 papers" })).toBeTruthy());
    fireEvent.click(screen.getByRole("button", { name: "Try on 5 papers" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/run?max_articles=5"))).toBe(true));
    expect(screen.getByRole("button", { name: "Fill from the 12 papers not read yet" })).toBeTruthy();
    expect(screen.getByText(/2 of these papers wait for their full text: the run looks for it first/)).toBeTruthy();
  });

  it("counts the papers a run reads", () => {
    expect(papersToRead(STATUS.counts)).toBe(12);
    expect(papersToRead({ ...STATUS.counts!, stale: 3 }, true)).toBe(15);
    expect(papersToRead(null)).toBe(0);
  });
});
