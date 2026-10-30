import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SearchRerankChip, SearchRerankNotice, type SearchRerankState } from "./SearchRerank";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";
import {
  crossEncoderOnIn, rerankStep, scoringSteps, searchScoreTooltip, waitsForRefinedRanking,
} from "../lib/crossEncoder";

// What the search page says of the cross-encoder: the step of its progress panel, the notice
// of a ranking still being refined, an article's rerank score and the score chip's tooltip.
// Off, none of it; on, as it was.

const RERANK = /rerank|cohere|cross-encoder/i;
const tEn = (key: string) => key.split(".").reduce<unknown>((o, k) => (o as Record<string, unknown>)?.[k], en) as string;
const tFr = (key: string) => key.split(".").reduce<unknown>((o, k) => (o as Record<string, unknown>)?.[k], fr) as string;

function show(on: boolean, state: SearchRerankState, score: number | null, onReload?: () => void) {
  localStorage.setItem("literev-lang", "en");
  return render(
    <LanguageProvider>
      <div>
        <SearchRerankNotice on={on} state={state} onReload={onReload} />
        <SearchRerankChip on={on} score={score} />
      </div>
    </LanguageProvider>,
  );
}

function mentions(root: HTMLElement): string[] {
  const hits: string[] = [];
  if (RERANK.test(root.textContent ?? "")) hits.push(`text: ${root.textContent}`);
  for (const el of Array.from(root.querySelectorAll("*"))) {
    for (const attr of Array.from(el.attributes)) {
      if (RERANK.test(attr.value)) hits.push(`${el.tagName} ${attr.name}="${attr.value}"`);
    }
  }
  return hits;
}

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the search page with the cross-encoder off", () => {
  it("shows no notice and no rerank score, whatever the job says and the article stores", () => {
    for (const state of ["running", "ready", "lost", null] as SearchRerankState[]) {
      const view = show(false, state, 0.83);
      expect(mentions(view.container)).toEqual([]);
      expect(view.container.textContent).toBe("");
      view.unmount();
    }
  });

  it("has no refining step, and a score tooltip that speaks of the semantic score alone", () => {
    expect(rerankStep(false, () => ({ label: tEn("search.stepRerank") }))).toEqual([]);
    for (const t of [tEn, tFr]) {
      expect(searchScoreTooltip(false, t)).not.toMatch(RERANK);
      expect(t("search.scoringQuestionHintSemantic")).not.toMatch(RERANK);
    }
    expect(searchScoreTooltip(false, tEn)).toBe(en.search.scoreTooltipSemantic);
  });

  it("keeps the scoring checked at the end of a search, finalizing or not, with no step after it", () => {
    const labels = { scoring: en.search.stepScoring, refine: () => en.search.stepRerank };
    // The server is done (rank 4): the scoring stays checked, even while a finalize wait runs.
    for (const finalizing of [false, true]) {
      const steps = scoringSteps(false, 4, finalizing, labels);
      expect(steps).toEqual([{ label: en.search.stepScoring, done: true, active: false }]);
      expect(steps.map((s) => s.label).join(" ")).not.toMatch(RERANK);
    }
    // While it scores (rank 3), the spinner is on the scoring.
    expect(scoringSteps(false, 3, false, labels))
      .toEqual([{ label: en.search.stepScoring, done: false, active: true }]);
    // And the end of a search does not wait for a refined ranking that will not come.
    expect(waitsForRefinedRanking(false)).toBe(false);
  });

  it("reads the switch from the payload, and only an explicit true turns it on", () => {
    expect(crossEncoderOnIn({ cross_encoder_enabled: true })).toBe(true);
    expect(crossEncoderOnIn({ cross_encoder_enabled: false })).toBe(false);
    expect(crossEncoderOnIn({})).toBe(false);                 // an older API
    expect(crossEncoderOnIn(null)).toBe(false);
  });
});

describe("the search page with the cross-encoder on", () => {
  it("says the ranking is still being refined, then that it is ready, with the reload button", () => {
    const onReload = vi.fn();
    let view = show(true, "running", null, onReload);
    expect(screen.getByText(en.search.rerankRunning)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: en.search.reloadList })).toBeNull();
    view.unmount();
    view = show(true, "ready", null, onReload);
    expect(screen.getByText(en.search.rerankReady)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: en.search.reloadList }));
    expect(onReload).toHaveBeenCalledTimes(1);
    view.unmount();
  });

  it("shows an article's rerank score with its tooltip, and the refining step", () => {
    show(true, null, 0.834);
    const chip = screen.getByText("⊕ Rerank 0.83");
    expect(chip).toHaveAttribute("title", en.search.rerankTooltip);
    expect(rerankStep(true, () => ({ label: tEn("search.stepRerank") })))
      .toEqual([{ label: en.search.stepRerank }]);
    expect(searchScoreTooltip(true, tEn)).toBe(en.search.scoreTooltipRerank);
  });

  it("hands the spinner from the scoring to the refining step while it waits, as before", () => {
    const labels = { scoring: en.search.stepScoring, refine: () => en.search.stepRerank };
    expect(scoringSteps(true, 4, true, labels)).toEqual([
      { label: en.search.stepScoring, done: false, active: false },
      { label: en.search.stepRerank, done: false, active: true },
    ]);
    expect(scoringSteps(true, 4, false, labels)).toEqual([
      { label: en.search.stepScoring, done: true, active: false },
      { label: en.search.stepRerank, done: false, active: false },
    ]);
    expect(scoringSteps(true, 3, false, labels)[0]).toEqual(
      { label: en.search.stepScoring, done: false, active: true });
    expect(waitsForRefinedRanking(true)).toBe(true);
  });
});
