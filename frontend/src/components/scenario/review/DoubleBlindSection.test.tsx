import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DoubleBlindSection } from "./DoubleBlindSection";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";

// The reviewer's code and role are kept per review: the server gives the role per review, and
// one global pair showed, on a second review, the first review's role and an empty panel. A
// queue the server refuses is said, with a way to register the code here.

const D = en.scenarioDetail.doubleBlind;
const KAPPA = { scenario_id: "x", n_evaluated: 0, kappa: null, po_observed: 0, pe_expected: 0,
                interpretation: "", conflicts: 0, agreements: {}, matrix: {}, strata: {}, audit_sample_size: 0 };
const NOT_HERE = "The code R-1234 is not registered on this scenario: register it first.";

function reply(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
           headers: new Headers({ "content-type": "application/json" }) } as unknown as Response;
}

function server(registered: { value: boolean }) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/double-blind/register") && init?.method === "POST") {
      registered.value = true;
      return reply({ reviewer: 2, reviewer_code: "R-1234", registered: { 2: "R-1234" } });
    }
    if (url.includes("/double-blind/queue")) {
      return registered.value ? reply({ reviewer: 2, remaining: 0, remaining_audit: 0, articles: [] })
                              : reply({ detail: NOT_HERE }, 404);
    }
    if (url.includes("/double-blind/kappa")) return reply(KAPPA);
    if (url.includes("/double-blind/decisions")) return reply({ total: 0, included: 0, excluded: 0, decisions: [] });
    return reply([]);
  });
}

afterEach(() => { localStorage.clear(); vi.unstubAllGlobals(); });

describe("the reviewer identity of the double-blind panel", () => {
  it("shows the role kept for THIS review, not the one of another", async () => {
    localStorage.setItem("literev-lang", "en");
    localStorage.setItem("literev_reviewer_code:usr-a", "R-1234");
    localStorage.setItem("literev_reviewer_role:usr-a", "2");
    vi.stubGlobal("fetch", server({ value: true }));
    const { unmount } = render(<LanguageProvider><DoubleBlindSection scenarioId="usr-a" /></LanguageProvider>);
    expect(await screen.findByText("R2")).toBeInTheDocument();
    unmount();
    render(<LanguageProvider><DoubleBlindSection scenarioId="usr-b" /></LanguageProvider>);
    expect(await screen.findByText(D.reviewerIdentification)).toBeInTheDocument();
    expect(screen.queryByText("R2")).not.toBeInTheDocument();
  });

  it("says why the queue was refused and registers the code on this review", async () => {
    localStorage.setItem("literev-lang", "en");
    localStorage.setItem("literev_reviewer_code:usr-a", "R-1234");
    localStorage.setItem("literev_reviewer_role:usr-a", "1");
    const registered = { value: false };
    const fetchMock = server(registered);
    vi.stubGlobal("fetch", fetchMock);
    render(<LanguageProvider><DoubleBlindSection scenarioId="usr-a" /></LanguageProvider>);
    expect(await screen.findByText(NOT_HERE)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: D.registerHere.replace("{code}", "R-1234") }));
    await waitFor(() => expect(screen.queryByText(NOT_HERE)).not.toBeInTheDocument());
    expect(await screen.findByText("R2")).toBeInTheDocument();
    expect(localStorage.getItem("literev_reviewer_role:usr-a")).toBe("2");
  });
});
