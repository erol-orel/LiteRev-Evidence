import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SeuilSection } from "./ThresholdSection";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";

// The step "Records" sets the threshold, and the slider says what it moves (Lot C): under it,
// the records left to screen, how many enter or leave next to the saved threshold, and the
// records on each side of the edge, the threshold drawn between them.

const SID = "usr-edge-0001";
const E = en.scenarioDetail.seuil.edge;

const rec = (id: number, score: number, moves = false) =>
  ({ id, title: `Record ${id}`, year: 2024, similarity_score: score, moves });

function edgeAt(at: number) {
  if (at < 0.6) {
    return { scenario_id: SID, threshold: at, saved: 0.6, saved_chosen: true, to_screen: 4, to_screen_saved: 2,
      entering: 2, leaving: 0, decided_in_band: 1,
      just_above: [rec(9854, 0.52, true), rec(9852, 0.58, true), rec(9851, 0.62)],
      just_below: [rec(9856, 0.48), rec(9857, 0.4)] };
  }
  return { scenario_id: SID, threshold: at, saved: 0.6, saved_chosen: true, to_screen: 2, to_screen_saved: 2,
    entering: 0, leaving: 0, decided_in_band: 0,
    just_above: [rec(9851, 0.62), rec(9850, 0.8)], just_below: [rec(9852, 0.58)] };
}

function answer(body: unknown) {
  return { ok: true, status: 200, json: async () => body, headers: new Headers() } as unknown as Response;
}

function stubServer() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/threshold-edge")) {
      return answer(edgeAt(Number(new URL(url, "http://x").searchParams.get("at"))));
    }
    if (url.includes("/settings")) {
      return answer({ scenario_id: SID, similarity_threshold: 0.6, threshold_chosen: true, rerank_threshold: 0 });
    }
    if (url.includes("/rerank/status")) return answer({ status: "idle", scorable: 9, missing: 0, unscorable: 0 });
    return answer({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the edge of the threshold", () => {
  it("says what is left to screen, then what a lower threshold brings in, and which records", async () => {
    localStorage.setItem("literev-lang", "en");
    const fetchMock = stubServer();
    render(<LanguageProvider><SeuilSection scenarioId={SID} /></LanguageProvider>);

    const head = await screen.findByTestId("threshold-edge-head");
    expect(head).toHaveTextContent(E.atSaved.replace("{n}", "2"));
    // The records above, farthest first, so that the nearest sits on the line.
    const above = within(screen.getByTestId("threshold-edge-above")).getAllByRole("listitem");
    expect(above.map((li) => li.textContent)).toEqual([
      expect.stringContaining("Record 9850"), expect.stringContaining("Record 9851")]);

    fireEvent.change(screen.getByLabelText(en.scenarioDetail.seuil.thresholdLabel), { target: { value: "0.5" } });
    await waitFor(() => expect(screen.getByTestId("threshold-edge-head")).toHaveTextContent(
      E.entering.replace("{at}", "0.5").replace("{n}", "2").replace("{total}", "4").replace("{before}", "2")));
    expect(screen.getByTestId("threshold-edge-head")).toHaveTextContent(E.decidedHoldOne);
    const entering = within(screen.getByTestId("threshold-edge-above")).getAllByText(E.enters);
    expect(entering).toHaveLength(2);
    // One read for the slider's last place, not one per position.
    const reads = fetchMock.mock.calls.filter((c) => String(c[0]).includes("/threshold-edge"));
    expect(reads.map((c) => new URL(String(c[0]), "http://x").searchParams.get("at"))).toEqual(["0.6", "0.5"]);
  });

  it("reads again after a decision on this scenario, and not on another", async () => {
    localStorage.setItem("literev-lang", "en");
    const fetchMock = stubServer();
    render(<LanguageProvider><SeuilSection scenarioId={SID} /></LanguageProvider>);
    await screen.findByTestId("threshold-edge-head");
    const before = fetchMock.mock.calls.filter((c) => String(c[0]).includes("/threshold-edge")).length;
    const { noteApiWrite } = await import("../../../lib/scenarioResource");
    act(() => noteApiWrite(`/user-scenarios/${SID}/articles/7/screening`));
    act(() => noteApiWrite(`/user-scenarios/${SID}/articles/8/screening`));
    // Two decisions in a row, one read once they pause.
    await waitFor(() => expect(fetchMock.mock.calls.filter((c) => String(c[0]).includes("/threshold-edge")).length)
      .toBe(before + 1), { timeout: 4000 });
    act(() => noteApiWrite(`/user-scenarios/usr-other/articles/9/screening`));
    await new Promise((r) => setTimeout(r, 2000));
    expect(fetchMock.mock.calls.filter((c) => String(c[0]).includes("/threshold-edge")).length).toBe(before + 1);
  }, 12000);
});
