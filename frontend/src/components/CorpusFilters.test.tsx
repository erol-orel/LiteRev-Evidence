import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  BulkExcludeDialog, BulkExclusionBar, CorpusFilterBar, RelevanceExplanation,
} from "./scenario/review/CorpusFilters";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import { NO_CORPUS_FILTER, type BulkExclusionPreview, type CorpusFacets } from "../lib/api";
import {
  RULE_NO_ABSTRACT, RULE_NOT_ENGLISH, corpusFilterQuery, hasCorpusFilter, makesExclusionRule,
} from "../lib/corpusFilters";

// The corpus filters, the line that says what "relevant" holds, and the confirmation of a
// bulk exclusion (api/bulk_screening.py). The ISS team asked to exclude at once every record
// without an abstract or not in English, and thought only full texts were relevant.

const SID = "usr-filters-0001";
const C = en.scenarioDetail.corpus;

const FACETS: CorpusFacets = {
  scenario_id: SID, threshold: 0.45, total: 1200,
  abstract: { yes: 1000, no: 200 },
  language: { en: 900, other: 250, unknown: 50, unclassified: 0, classifying: false, detected: 120 },
  fulltext: { yes: 300, no: 900 },
  relevant: { total: 410, by_hand: 10, by_threshold: 400, fulltext: 110, abstract_only: 297, title_only: 3 },
  excluded: 20, excluded_by_rule: 0, double_blind: false,
};

const PREVIEW: BulkExclusionPreview = {
  criteria: ["no_abstract"], reason: "No abstract", matching: 200, excludable: 187,
  kept_included: 8, already_excluded: 4, kept_votes: 1, relevant_now: 0, language_detected: 0,
  double_blind: false, languages_pending: 0, ready: true, blocked: null,
};

function answer(body: unknown, status = 200) {
  return { ok: status < 400, status, json: async () => body, text: async () => JSON.stringify(body),
           clone() { return this; }, headers: new Headers() } as unknown as Response;
}

function wrap(lang: "en" | "fr", ui: React.ReactNode) {
  localStorage.setItem("literev-lang", lang);
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

const fill = (s: string, v: Record<string, string>) =>
  Object.entries(v).reduce((out, [k, x]) => out.split(`{${k}}`).join(x), s);

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the filter values", () => {
  it("are pure and say which make an exclusion rule", () => {
    expect(hasCorpusFilter(NO_CORPUS_FILTER)).toBe(false);
    expect(makesExclusionRule(RULE_NO_ABSTRACT)).toBe(true);
    expect(makesExclusionRule(RULE_NOT_ENGLISH)).toBe(true);
    expect(makesExclusionRule({ abstract: true, language: "en", fulltext: true })).toBe(false);
    expect(corpusFilterQuery({ abstract: false, language: "other", fulltext: true }))
      .toEqual({ noAbstract: true, language: "other", fulltextOnly: true });
    expect(corpusFilterQuery({ abstract: true, language: null, fulltext: false }))
      .toEqual({ withAbstract: true, noFulltext: true });
  });
});

describe("the corpus filter chips", () => {
  it("show the count of each value and toggle one filter at a time", () => {
    const onChange = vi.fn();
    wrap("en", <CorpusFilterBar facets={FACETS} value={NO_CORPUS_FILTER} onChange={onChange} />);
    const notEnglish = screen.getByRole("button", { name: C.filterNotEnglish.replace("{n}", "250") });
    expect(notEnglish).toHaveAttribute("aria-pressed", "false");
    for (const [label, n] of [[C.filterWithoutAbstract, "200"], [C.filterEnglish, "900"],
                              [C.filterLanguageUnknown, "50"], [C.filterWithFulltext, "300"],
                              [C.filterWithoutFulltext, "900"]]) {
      expect(screen.getByRole("button", { name: label.replace("{n}", n) })).toBeInTheDocument();
    }
    fireEvent.click(notEnglish);
    expect(onChange).toHaveBeenLastCalledWith({ abstract: null, language: "other", fulltext: null });
    fireEvent.click(screen.getByRole("button", { name: C.filterWithoutAbstract.replace("{n}", "200") }));
    expect(onChange).toHaveBeenLastCalledWith({ abstract: false, language: null, fulltext: null });
  });

  it("clear a value clicked again, and say how a language is known", () => {
    const onChange = vi.fn();
    wrap("en", <CorpusFilterBar facets={{ ...FACETS, language: { ...FACETS.language, unclassified: 40, classifying: true } }}
      value={{ abstract: null, language: "other", fulltext: null }} onChange={onChange} />);
    const notEnglish = screen.getByRole("button", { name: C.filterNotEnglish.replace("{n}", "250") });
    expect(notEnglish).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(notEnglish);
    expect(onChange).toHaveBeenLastCalledWith(NO_CORPUS_FILTER);
    expect(screen.getByText(C.filterLanguageClassifying.replace("{n}", "40"))).toBeInTheDocument();
    expect(screen.getByText(new RegExp(C.filterLanguageNote.split("(")[0].trim()))).toBeInTheDocument();
  });

  it("speak French on a French page", () => {
    wrap("fr", <CorpusFilterBar facets={FACETS} value={NO_CORPUS_FILTER} onChange={() => {}} />);
    expect(screen.getByRole("button", {
      name: fr.scenarioDetail.corpus.filterNotEnglish.replace("{n}", (250).toLocaleString()),
    })).toBeInTheDocument();
  });
});

describe("what relevant holds", () => {
  it("names the threshold, the hand, and how many are read from an abstract alone", () => {
    wrap("en", <RelevanceExplanation facets={FACETS} />);
    const line = screen.getByTestId("relevance-explained").textContent ?? "";
    expect(line).toContain(fill(C.relevantExplained, {
      total: "410", threshold: "400", hand: "10", fulltext: "110", abstract: "297" }));
    expect(line).toContain(C.relevantExplainedTitleOnly.replace("{title}", "3").trim());
  });
});

describe("the confirmation of a bulk exclusion", () => {
  it("states the exact number, what it leaves alone, and sends the number it stated", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url: String(url), init });
      if (String(url).includes("/bulk-exclusions/preview")) return answer(PREVIEW);
      return answer({ batch_id: 7, excluded: 187, was_relevant: 0, reason: "No abstract",
                      criteria: ["no_abstract"], double_blind: false });
    }));
    const onDone = vi.fn();
    wrap("en", <BulkExcludeDialog scenarioId={SID} filters={RULE_NO_ABSTRACT} onClose={() => {}} onDone={onDone} />);
    expect(await screen.findByRole("heading", { name: C.bulkDialogTitle.replace("{n}", "187") })).toBeInTheDocument();
    expect(screen.getByRole("dialog")).toHaveAccessibleName(C.bulkDialogTitle.replace("{n}", "187"));
    expect(screen.getByText(C.bulkDialogReason.replace("{reason}", C.bulkCriterion.no_abstract))).toBeInTheDocument();
    expect(screen.getByText(fill(C.bulkDialogKept, { n: "13", included: "8", excluded: "4", votes: "1" })))
      .toBeInTheDocument();
    expect(screen.getByText(C.bulkDialogNoAbstractNote)).toBeInTheDocument();
    expect(calls[0].url).toContain(`/user-scenarios/${SID}/bulk-exclusions/preview?abstract=false`);
    fireEvent.click(screen.getByRole("button", { name: C.bulkDialogConfirm.replace("{n}", "187") }));
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    const post = calls.find((c) => c.init?.method === "POST")!;
    expect(post.url).toContain(`/user-scenarios/${SID}/bulk-exclusions`);
    expect(JSON.parse(String(post.init!.body))).toEqual({ abstract: false, language: null, fulltext: null, expected: 187 });
  });

  it("reads the count again when the corpus moved, and writes nothing meanwhile", async () => {
    let previews = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).includes("/preview")) {
        previews += 1;
        return answer({ ...PREVIEW, excludable: previews === 1 ? 187 : 190 });
      }
      expect(init?.method).toBe("POST");
      return answer({ detail: { code: "bulk_count_changed", message: "changed", params: { n: 190, expected: 187 } } }, 409);
    }));
    const onDone = vi.fn();
    wrap("en", <BulkExcludeDialog scenarioId={SID} filters={RULE_NO_ABSTRACT} onClose={() => {}} onDone={onDone} />);
    fireEvent.click(await screen.findByRole("button", { name: C.bulkDialogConfirm.replace("{n}", "187") }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      fill(en.errors.api.bulk_count_changed, { n: "190", expected: "187" }));
    expect(await screen.findByRole("button", { name: C.bulkDialogConfirm.replace("{n}", "190") })).toBeEnabled();
    expect(onDone).not.toHaveBeenCalled();
  });

  it("waits while the languages are being determined, and says double-blind is a pre-screening", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({
      ...PREVIEW, criteria: ["language_other"], reason: "Language other than English",
      excludable: 30, language_detected: 12, double_blind: true,
      languages_pending: 400, ready: false, blocked: "languages_pending" })));
    wrap("en", <BulkExcludeDialog scenarioId={SID} filters={RULE_NOT_ENGLISH} onClose={() => {}} onDone={() => {}} />);
    expect(await screen.findByText(C.bulkDialogLanguagesPending.replace("{n}", "400"))).toBeInTheDocument();
    expect(screen.getByText(C.bulkDialogDoubleBlind)).toBeInTheDocument();
    expect(screen.getByText(C.bulkDialogLanguageNote.replace("{n}", "12"))).toBeInTheDocument();
    expect(screen.getByRole("button", { name: C.bulkDialogConfirm.replace("{n}", "30") })).toBeDisabled();
  });

  it("closes on Escape and on Cancel", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer(PREVIEW)));
    const onClose = vi.fn();
    wrap("en", <BulkExcludeDialog scenarioId={SID} filters={RULE_NO_ABSTRACT} onClose={onClose} onDone={() => {}} />);
    await screen.findByRole("heading", { name: C.bulkDialogTitle.replace("{n}", "187") });
    fireEvent.keyDown(window, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: C.bulkDialogCancel }));
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});

describe("the bulk exclusion bar", () => {
  it("offers the two rules and the filters on screen, and undoes the last exclusion", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => answer({ restored: 180, kept: 7 })));
    const onChanged = vi.fn();
    wrap("en", <BulkExclusionBar scenarioId={SID} facets={FACETS}
      filters={{ abstract: false, language: "other", fulltext: null }} onChanged={onChanged}
      last={{ id: 7, criteria: ["no_abstract"], reason: "No abstract", excluded: 187,
              created_at: "2026-11-05T10:00:00", created_by: "master", created_by_name: "master",
              undone_at: null, restored: null, still_excluded: 187 }} />);
    expect(screen.getByRole("button", { name: C.bulkExcludeNoAbstract })).toBeEnabled();
    expect(screen.getByRole("button", { name: C.bulkExcludeNotEnglish })).toBeEnabled();
    expect(screen.getByRole("button", { name: C.bulkExcludeMatching })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: C.bulkUndo }));
    expect(await screen.findByRole("status")).toHaveTextContent(fill(C.bulkUndone, { restored: "180", kept: "7" }));
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("opens the confirmation with the rule asked", async () => {
    const urls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => { urls.push(String(url)); return answer(PREVIEW); }));
    wrap("en", <BulkExclusionBar scenarioId={SID} facets={FACETS} filters={NO_CORPUS_FILTER}
      onChanged={() => {}} last={null} />);
    expect(screen.queryByRole("button", { name: C.bulkExcludeMatching })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: C.bulkExcludeNotEnglish }));
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(urls[0]).toContain("bulk-exclusions/preview?language=other");
  });
});
