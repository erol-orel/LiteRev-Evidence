import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { ReviewSummary } from "../lib/api";

const summary: { current: ReviewSummary } = { current: null as unknown as ReviewSummary };
vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  fetchReviewSummary: () => Promise.resolve(summary.current),
}));

import { ReviewSummaryCard } from "./ReviewSummaryCard";

const R = en.scenarioDetail.extraction.review;

function make(accepted: number, edited: number): ReviewSummary {
  return { scenario_id: "usr-x", n_observations: 10, n_reviewed: accepted + edited, share_reviewed: (accepted + edited) / 10,
           counts: { accepted, edited, rejected: 0, conflict: 0, unreviewed: 10 - accepted - edited },
           reviewers: [], agreement: [], n_stale_decisions: 0 };
}

function show() {
  localStorage.setItem("literev-lang", "en");
  render(<LanguageProvider><ReviewSummaryCard scenarioId="usr-x" reviewer="" onReviewer={() => undefined} tick={0} /></LanguageProvider>);
}

afterEach(() => vi.restoreAllMocks());

describe("the annotated dataset", () => {
  it("says it would be empty while nothing is reviewed, and offers the rows as extracted", async () => {
    summary.current = make(0, 0);
    show();
    const box = await screen.findByTestId("dataset-nothing-reviewed");
    expect(box).toHaveTextContent(R.datasetEmpty);
    expect(screen.getByText(R.datasetUnreviewed).closest("a")?.getAttribute("href")).toContain("include_unreviewed=true");
  });

  it("offers the labelled rows once some are reviewed", async () => {
    summary.current = make(2, 1);
    show();
    expect(await screen.findByText(R.dataset)).toBeInTheDocument();
    expect(screen.queryByTestId("dataset-nothing-reviewed")).toBeNull();
  });
});
