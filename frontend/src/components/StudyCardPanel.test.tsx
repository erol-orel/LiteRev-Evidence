import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StudyCardPanel } from "./StudyCardPanel";
import { countryName } from "../lib/countries";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { clearApiKey, setApiKey } from "../lib/api";
import type { StudyCardData } from "../lib/api";
import { forgetKeyAccess, primeKeyAccess } from "../lib/access";

const S = en.scenarioDetail.studyCard;

function answer(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const CARD: StudyCardData = {
  scenario_id: "usr-abc", complete: true, n_relevant: 40, n_with_pico: 38, n_with_card: 30,
  n_pending: 6, n_given_up: 2, n_without_pico: 2, n_no_country: 3, n_multi_country: 4,
  n_with_region: 10, n_with_period: 25, period_min: 1998, period_max: 2024, n_with_size: 20,
  countries_total: 3, by_country: [{ value: "IT", n: 20 }, { value: "FR", n: 6 }],
  regions_total: 1, by_region: [{ value: "Lombardy", country: "IT", n: 9 }],
  by_decade: [{ value: 1990, n: 2 }, { value: 2010, n: 23 }],
  by_unit: [{ value: "participants", n: 12, p25: 120, median: 350, p75: 1200, min: 15, max: 50000 }],
  running: false, job: null, request: null, max_articles: 0,
};

function show(data: Partial<StudyCardData> = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/study-card/run") && init?.method === "POST") return answer({ status: "started" });
    if (url.endsWith("/study-card")) return answer({ ...CARD, ...data });
    return answer({ detail: "not here" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<LanguageProvider><StudyCardPanel scenarioId="usr-abc" /></LanguageProvider>);
  return fetchMock;
}

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  forgetKeyAccess();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
  clearApiKey();
  forgetKeyAccess();
});

describe("the study card", () => {
  it("says what the cards say over the whole relevant subset, and how many carry theirs", async () => {
    primeKeyAccess("read_only");
    const fetchMock = show();
    expect(await screen.findByText(S.coverage.replace("{n}", "30").replace("{total}", "40"))).toBeInTheDocument();
    const countries = screen.getByRole("list", { name: S.countries });
    expect(within(countries).getAllByRole("listitem").map((li) => li.textContent))
      .toEqual([`${countryName("IT", "en")}20`, `${countryName("FR", "en")}6`]);
    expect(screen.getByText(S.more.replace("{n}", "1"))).toBeInTheDocument();
    expect(screen.getByText(`Lombardy (${countryName("IT", "en")})`)).toBeInTheDocument();
    expect(screen.getByText(S.units.participants)).toBeInTheDocument();
    // A read-only key reads; the paid pass is not offered, and nothing was started.
    expect(screen.queryByRole("button", { name: S.run.replace("{n}", "6") })).not.toBeInTheDocument();
    expect(screen.getByText(S.needsKey)).toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit | undefined)?.method === "POST")).toBe(false);
  });

  it("starts the pass only on request, after saying what it costs", async () => {
    setApiKey("secret");
    primeKeyAccess("master");
    const fetchMock = show();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    fireEvent.click(await screen.findByRole("button", { name: S.run.replace("{n}", "6") }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) =>
      String(u).endsWith("/user-scenarios/usr-abc/study-card/run") && (i as RequestInit).method === "POST")).toBe(true));
    expect(window.confirm).toHaveBeenCalledWith(S.confirm.replace("{n}", "6"));
  });

  it("starts it at once for a user key, for whom LiteRev is free", async () => {
    setApiKey("secret");
    primeKeyAccess("user");
    const fetchMock = show();
    vi.spyOn(window, "confirm").mockReturnValue(false);
    fireEvent.click(await screen.findByRole("button", { name: S.run.replace("{n}", "6") }));
    await waitFor(() => expect(fetchMock.mock.calls.some(([u, i]) =>
      String(u).endsWith("/user-scenarios/usr-abc/study-card/run") && (i as RequestInit).method === "POST")).toBe(true));
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it("says when a request it keeps resumes by itself", async () => {
    primeKeyAccess("user");
    show({ request: { requested_at: null, stop: "brake", reason: null, resume_at: null, remaining: 6, resumes: 0,
                      gave_up: false } });
    expect(await screen.findByText(S.request.brake.replace("{n}", "6"))).toBeInTheDocument();
  });

  it("says nothing of a figure no paper gives", async () => {
    primeKeyAccess("user");
    show({ n_with_card: 0, by_country: [], by_region: [], by_decade: [], by_unit: [], n_with_period: 0 });
    expect(await screen.findByText(S.coverage.replace("{n}", "0").replace("{total}", "40"))).toBeInTheDocument();
    expect(screen.queryByRole("list", { name: S.countries })).not.toBeInTheDocument();
  });

  it("draws the setting, the funding and the risk of bias each from its own field, on the cards that say them", async () => {
    primeKeyAccess("read_only");
    show({
      n_with_appraisal: 12,
      by_setting: [{ value: "hospital", n: 8 }, { value: "community", n: 4 }],
      by_funding: [{ value: "public", n: 10 }],
      by_bias_risk: [{ value: "low", n: 5 }, { value: "high", n: 7 }],
    });
    const setting = await screen.findByRole("list", { name: S.setting });
    expect(within(setting).getByText(S.settings.hospital)).toBeInTheDocument();
    expect(within(setting).getByText(S.settings.community)).toBeInTheDocument();
    const funding = screen.getByRole("list", { name: S.funding });
    expect(within(funding).getByText(S.fundings.public)).toBeInTheDocument();
    const bias = screen.getByRole("list", { name: S.biasRisk });
    expect(within(bias).getByText(S.biasRisks.high)).toBeInTheDocument();
    expect(within(bias).queryByText(S.settings.hospital)).not.toBeInTheDocument();
    expect(screen.getAllByText(S.appraisalNote.replace("{n}", "12"))).toHaveLength(3);
  });

  it("draws no appraisal for cards read before it was asked", async () => {
    primeKeyAccess("read_only");
    show({ n_with_appraisal: 0, by_setting: [], by_funding: [], by_bias_risk: [] });
    await screen.findByRole("list", { name: S.countries });
    expect(screen.queryByTestId("study-card-setting")).not.toBeInTheDocument();
  });
});
