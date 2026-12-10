import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EligibilityBadge, PrescreenPanel } from "./scenario/review/Eligibility";
import { BulkExcludeDialog } from "./scenario/review/CorpusFilters";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import type { BulkExclusionPreview, CorpusArticle, EligibilityPrescreen } from "../lib/api";
import { corpusFilterQuery, hasCorpusFilter, makesExclusionRule, sameCorpusFilters } from "../lib/corpusFilters";

// The eligibility pre-screen (10 December 2026): each record against the review's own criteria
// (a period, languages, study designs), with no model and no cost. It suggests, the reviewer
// decides; an unknown is never a failure.

const SID = "usr-prescreen-0001";
const E = en.scenarioDetail.eligibility;
const CRITERIA = { year_min: 2015, year_max: 2024, languages: ["en" as const], study_designs: ["rct" as const, "cohort" as const] };

const ARTICLE = {
  id: 1, title: "A record", abstract: "An abstract", year: 2010, source: "pubmed", url: null, authors: null,
  doi: null, journal: null, keywords: null, language: "fre", language_iso: "fr", study_design: null,
  sample_size: null, country: null, citation_count: null, open_access: null, has_fulltext: false,
} as CorpusArticle;

const PRESCREEN: EligibilityPrescreen = {
  scenario_id: SID, criteria: CRITERIA, checks: ["period", "language", "design"],
  undecided: { total: 1200, meets: 700, fails: 300, uncertain: 200,
               by_check: { period: { fail: 40, unknown: 10 }, language: { fail: 260, unknown: 150 },
                           design: { fail: 0, unknown: 60 } } },
  queue: { total: 400, meets: 300, fails: 60, uncertain: 40, by_check: {} },
  languages_pending: 0, languages_classifying: false,
};

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
           clone() { return this; }, headers: new Headers() } as unknown as Response;
}

function wrap(lang: "en" | "fr", ui: React.ReactNode) {
  localStorage.setItem("literev-lang", lang);
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("a criterion of the review as a filter", () => {
  it("makes an exclusion rule and goes to the list's query", () => {
    const f = { abstract: null, language: null, fulltext: null, eligibility: "period" as const };
    expect(hasCorpusFilter(f)).toBe(true);
    expect(makesExclusionRule(f)).toBe(true);
    expect(corpusFilterQuery(f)).toEqual({ eligibility: "period" });
    expect(sameCorpusFilters(f, { ...f, eligibility: null })).toBe(false);
    expect(sameCorpusFilters({ ...f, eligibility: null }, { abstract: null, language: null, fulltext: null })).toBe(true);
  });
});

describe("the verdict beside a record", () => {
  it("names the criteria it fails, with the record's own values", () => {
    wrap("en", <EligibilityBadge article={{ ...ARTICLE, eligibility: {
      verdict: "fails", checks: { period: "fail", language: "fail", design: "unknown" }, design: "not_stated" } }} />);
    expect(screen.getByTestId("queue-eligibility")).toHaveTextContent(
      E.badgeFails.replace("{what}", `${E.whatPeriod.replace("{year}", "2010")}, French`));
  });

  it("says what nobody stated when it cannot be checked", () => {
    wrap("fr", <EligibilityBadge article={{ ...ARTICLE, year: null, eligibility: {
      verdict: "uncertain", checks: { period: "unknown", design: "unknown" }, design: "not_stated" } }} />);
    const F = fr.scenarioDetail.eligibility;
    expect(screen.getByTestId("queue-eligibility")).toHaveTextContent(
      F.badgeUncertain.replace("{what}", `${F.unknown_period}, ${F.unknown_design}`));
  });

  it("says so when it meets them, and nothing without criteria", () => {
    const { rerender } = wrap("en", <EligibilityBadge article={{ ...ARTICLE, eligibility: {
      verdict: "meets", checks: { period: "pass" }, design: null } }} />);
    expect(screen.getByTestId("queue-eligibility")).toHaveTextContent(E.badgeMeets);
    rerender(<LanguageProvider><EligibilityBadge article={{ ...ARTICLE, eligibility: null }} /></LanguageProvider>);
    expect(screen.queryByTestId("queue-eligibility")).toBeNull();
  });
});

describe("the pre-screen of the review", () => {
  it("counts the records still to decide and lists those that fail a criterion", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(PRESCREEN)));
    const onPick = vi.fn();
    wrap("en", <PrescreenPanel scenarioId={SID} value={null} onPick={onPick} />);
    expect(await screen.findByTestId("eligibility-summary")).toHaveTextContent(
      E.summary.replace("{total}", "1,200").replace("{meets}", "700").replace("{fails}", "300").replace("{uncertain}", "200"));
    expect(screen.getByText("period 2015-2024 · English · Randomized controlled trial, Cohort study")).toBeInTheDocument();
    // No chip for a criterion nothing fails.
    expect(screen.queryByText(E.fail_design.replace("{n}", "0"))).toBeNull();
    fireEvent.click(screen.getByText(E.fail_language.replace("{n}", "260")));
    expect(onPick).toHaveBeenCalledWith("language");
    expect(screen.getByText(E.unknownNote)).toBeInTheDocument();
  });

  it("clears the criterion picked when clicked again", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(PRESCREEN)));
    const onPick = vi.fn();
    wrap("en", <PrescreenPanel scenarioId={SID} value="period" onPick={onPick} />);
    const chip = await screen.findByText(E.fail_period.replace("{n}", "40"));
    expect(chip).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(chip);
    expect(onPick).toHaveBeenCalledWith(null);
  });

  it("says where to exclude them where the list decides nothing", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(PRESCREEN)));
    wrap("en", <PrescreenPanel scenarioId={SID} value={null} onPick={vi.fn()} canExclude={false} />);
    expect(await screen.findByText(E.pickHintRecords)).toBeInTheDocument();
    expect(screen.queryByText(E.pickHint)).toBeNull();
  });

  it("is not shown for a review created without criteria", async () => {
    const fetchMock = vi.fn(async () => answer({ scenario_id: SID, criteria: null, checks: [] }));
    vi.stubGlobal("fetch", fetchMock);
    wrap("en", <PrescreenPanel scenarioId={SID} value={null} onPick={vi.fn()} />);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByTestId("eligibility-prescreen")).toBeNull();
  });
});

describe("the bulk exclusion of a criterion", () => {
  it("names the criterion and leaves the unknowns to the reviewer", async () => {
    const preview: BulkExclusionPreview = {
      criteria: ["eligibility_language"], reason: "Language not among the review's languages: en", matching: 270,
      excludable: 260, kept_included: 6, already_excluded: 4, kept_votes: 0, relevant_now: 12,
      language_detected: 0, double_blind: false, languages_pending: 0, ready: true, blocked: null,
    };
    const fetchMock = vi.fn(async (..._args: unknown[]) => answer(preview));
    vi.stubGlobal("fetch", fetchMock);
    wrap("en", <BulkExcludeDialog scenarioId={SID}
      filters={{ abstract: null, language: null, fulltext: null, eligibility: "language" }}
      onClose={vi.fn()} onDone={vi.fn()} />);
    expect(await screen.findByText(en.scenarioDetail.corpus.bulkDialogEligibilityNote)).toBeInTheDocument();
    expect(screen.getByText(new RegExp(en.scenarioDetail.corpus.bulkCriterion.eligibility_language))).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0][0])).toContain("eligibility=language");
  });
});
