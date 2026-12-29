// The history of a record's screening, the disagreements kept from a reviewer, the seat freed,
// and a decision refused by the server because the review moved under the queue.
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import { primeKeyAccess, ScenarioRoleContext } from "../../../lib/access";
import { DecisionHistory } from "./DecisionHistory";
import { DoubleBlindSection } from "./DoubleBlindSection";

const H = en.scenarioDetail.history;
const D = en.scenarioDetail.doubleBlind;
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
const event = (e: object) => ({ id: 1, document_id: 7, at: "2026-12-29T10:00:00Z", stage: "decision", from_status: null,
                                to_status: "included", reason: null, notes: null, via: "single", by_name: "Ana", ...e });
const KAPPA = {
  scenario_id: "usr-1", n_evaluated: 4, kappa: 0.5, po_observed: 0.75, pe_expected: 0.5, interpretation: "",
  conflicts: 1, agreements: {}, matrix: {}, strata: {}, audit_sample_size: 0,
  maybes: 2, open_conflicts: 3, arbitrated: 5, arbitrated_by_a_voter: 4,
  seats: [{ reviewer: 1, reviewer_code: "R-1111", released: false, held_by_name: "Ana" },
          { reviewer: 2, reviewer_code: null, released: true, held_by_name: null }],
};

let asked: string[];
beforeEach(() => {
  asked = [];
  localStorage.setItem("literev-lang", "en");
  primeKeyAccess("user");
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    asked.push(url);
    if (url.includes("/decision-log")) return json({ events: [
      event({ id: 2, from_status: "included", to_status: "excluded", reason: "wrong-outcome", notes: "seen twice" }), event({})] });
    if (url.includes("/double-blind/conflicts")) return json([]);
    if (url.includes("/double-blind/kappa")) return json(KAPPA);
    return json({});
  }));
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const panel = (role: "owner" | "reviewer") => render(
  <LanguageProvider><ScenarioRoleContext.Provider value={role}><DoubleBlindSection scenarioId="usr-1" /></ScenarioRoleContext.Provider></LanguageProvider>);

describe("the history of a record", () => {
  it("is read when asked, and says what was replaced, why, by whom and how", async () => {
    render(<LanguageProvider><DecisionHistory scenarioId="usr-1" articleId={7} status="excluded" /></LanguageProvider>);
    expect(asked).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: H.show }));
    const lines = within(await screen.findByTestId("decision-history")).getAllByRole("listitem");
    expect(lines).toHaveLength(2);
    for (const said of ["excluded", H.before.replace("{status}", "included"), "seen twice", "Ana", H.via.single,
                        en.scenarioDetail.articleRow.reasonWrongOutcome]) expect(lines[0]).toHaveTextContent(said);
  });
});

describe("the double-blind panel", () => {
  it("keeps the disagreements from a reviewer, and says they wait for the owner", async () => {
    panel("reviewer");
    expect(await screen.findByTestId("conflicts-wait")).toHaveTextContent("3");
    expect(asked.some(u => u.includes("/double-blind/conflicts"))).toBe(false);
  });

  it("shows the owner the seats, and frees one after a confirmation", async () => {
    panel("owner");
    const seats = await screen.findByTestId("seats");
    expect(seats).toHaveTextContent(D.seatFree);
    fireEvent.click(within(seats).getByRole("button", { name: D.seatRelease }));
    expect(asked.some(u => u.includes("/release"))).toBe(false);
    fireEvent.click(within(seats).getByRole("button", { name: D.seatReleaseYes }));
    await waitFor(() => expect(asked.some(u => u.endsWith("/double-blind/seats/1/release"))).toBe(true));
    expect(screen.getByTestId("voter-arbitrations")).toHaveTextContent("4 of 5");
    expect(screen.queryByTestId("conflicts-wait")).toBeNull();
  });
});
