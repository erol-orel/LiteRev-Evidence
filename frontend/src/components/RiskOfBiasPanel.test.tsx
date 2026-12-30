import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { RobTool, RobView } from "../lib/api";
import { RiskOfBiasPanel } from "./RiskOfBiasPanel";

const { fetchRiskOfBias, runRiskOfBias, saveRiskOfBias, fetchAnalysisSettings, saveAnalysisSettings } = vi.hoisted(() => ({
  fetchRiskOfBias: vi.fn(), runRiskOfBias: vi.fn(), saveRiskOfBias: vi.fn(),
  fetchAnalysisSettings: vi.fn(), saveAnalysisSettings: vi.fn(),
}));
vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  fetchRiskOfBias, runRiskOfBias, saveRiskOfBias, fetchAnalysisSettings, saveAnalysisSettings,
}));

const R = en.scenarioDetail.riskOfBias;
const SETTINGS = { reviewed_only: false, verified_only: true, split_disease: true, min_studies: 3,
                   rob_question_kind: "exposure" as const, rob_prefer_nos: false };

const ROB2: RobTool = {
  key: "rob2", name: "RoB 2 (randomised trials)", source: "Cochrane RoB 2 (2019).", overall: "algorithm",
  answers: [{ key: "y", label: "Yes" }, { key: "n", label: "No" }, { key: "ni", label: "No information" }],
  judgements: [{ key: "low", label: "Low risk of bias" }, { key: "some_concerns", label: "Some concerns" },
               { key: "high", label: "High risk of bias" }],
  domains: [{ key: "randomisation", label: "Bias arising from the randomisation process",
              questions: [{ key: "allocation_sequence", label: "Was the allocation sequence random?" }] }],
};

function view(over: Partial<RobView> = {}): RobView {
  return {
    scenario_id: "s", settings: { question_kind: "exposure", prefer_nos: false }, tools: [ROB2],
    n_studies: 2, n_with_tool: 1, n_no_tool: 1, n_proposed: 1, n_validated: 0, n_pending: 0,
    studies: [
      {
        article_id: 11, title: "A vaccine trial", design: "Randomized controlled trial", tool: "rob2",
        why: "A randomised trial is appraised with RoB 2.", status: "proposed", attempts: 0,
        assessment: {
          article_id: 11, tool: "rob2", design: "rct", status: "proposed",
          answers: { randomisation: { allocation_sequence: {
            answer: "y", justification: "a computer-generated sequence",
            quote: "Allocation followed a computer-generated sequence.", quote_verified: false, by: "model" } } },
          domains: { randomisation: { judgement: "low", justification: "reported in full", by: "model", validated: false } },
          computed: { overall: "low", complete: true, missing: [], rule: "RoB 2: low risk of bias in every domain." },
          override: null, override_reason: null, overall: "low", overall_is_override: false, proposed_by: "model",
        },
      },
      {
        article_id: 12, title: "A systematic review", design: "Systematic review", tool: null,
        why: "No tool of this app appraises a systematic review: AMSTAR 2 or ROBIS does.",
        status: "no_tool", attempts: 0, assessment: null,
      },
    ],
    request: null, running: false, job: null,
    ...over,
  };
}

function show(v: RobView = view()) {
  fetchRiskOfBias.mockResolvedValue(v);
  fetchAnalysisSettings.mockResolvedValue({ settings: SETTINGS, defaults: SETTINGS });
  render(<LanguageProvider><RiskOfBiasPanel scenarioId="s" /></LanguageProvider>);
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.setItem("literev-lang", "en");
  saveRiskOfBias.mockResolvedValue({ article_id: 11, assessment: null });
  saveAnalysisSettings.mockResolvedValue({ settings: SETTINGS });
  runRiskOfBias.mockResolvedValue({ status: "started" });
});

describe("the risk of bias of every included study", () => {
  it("names the tool of each study, and says plainly when no tool covers one", async () => {
    show();
    expect(await screen.findByText(/A vaccine trial/)).toBeTruthy();
    expect(screen.getByText("RoB 2 (randomised trials)")).toBeTruthy();
    expect(screen.getByText(R.noTool)).toBeTruthy();
    expect(screen.getByText(/AMSTAR 2 or ROBIS/)).toBeTruthy();
  });

  it("a proposal says nobody has read it yet", async () => {
    show();
    expect(await screen.findByText(R.awaitsAReader)).toBeTruthy();
  });

  it("opening a study shows each question, its justification and its quote, and flags a quote that is not in the article", async () => {
    show();
    fireEvent.click(await screen.findByText(/A vaccine trial/));
    expect(screen.getByText("Was the allocation sequence random?")).toBeTruthy();
    expect(screen.getByText("a computer-generated sequence")).toBeTruthy();
    expect(screen.getByText(new RegExp(R.quoteNotFound))).toBeTruthy();
    // The tool's own judgement and the rule it applied are shown, not a judgement of the model's.
    expect(screen.getByText(/RoB 2: low risk of bias in every domain/)).toBeTruthy();
  });

  it("a reviewer changes a domain judgement and it is sent with the tool", async () => {
    show();
    fireEvent.click(await screen.findByText(/A vaccine trial/));
    fireEvent.change(screen.getByLabelText(/Bias arising from the randomisation process: judgement/),
                     { target: { value: "high" } });
    await waitFor(() => expect(saveRiskOfBias).toHaveBeenCalledWith(
      "s", 11, { tool: "rob2", domains: { randomisation: { judgement: "high" } } }));
  });

  it("an overall judgement of the reviewer's carries their reason", async () => {
    show();
    fireEvent.click(await screen.findByText(/A vaccine trial/));
    fireEvent.change(screen.getByLabelText(R.overrideReason), { target: { value: "stopped early" } });
    fireEvent.change(screen.getByLabelText(R.override), { target: { value: "high" } });
    await waitFor(() => expect(saveRiskOfBias).toHaveBeenCalledWith(
      "s", 11, { tool: "rob2", override: "high", override_reason: "stopped early" }));
    expect(screen.getByText(R.overrideNote)).toBeTruthy();
  });

  it("the kind of question the review asks is a setting, and it is saved with the analysis settings", async () => {
    show();
    fireEvent.change(await screen.findByLabelText(R.questionKind), { target: { value: "intervention" } });
    await waitFor(() => expect(saveAnalysisSettings).toHaveBeenCalledWith(
      "s", expect.objectContaining({ robQuestionKind: "intervention", robPreferNos: false })));
  });

  it("the pass is offered only while studies are left, and the counts say where the review stands", async () => {
    show(view({ n_pending: 3, n_validated: 1, n_proposed: 1 }));
    const button = await screen.findByText(R.run.replace("{n}", "3"));
    fireEvent.click(button);
    await waitFor(() => expect(runRiskOfBias).toHaveBeenCalledWith("s"));
    expect(screen.getByText(/Judged: 1 · awaiting a reader: 1 · studies with a tool: 1/)).toBeTruthy();
  });

  it("a reading that stopped says it resumes on its own", async () => {
    show(view({ request: { stop: "ceiling", reason: "daily ceiling reached", remaining: 2, gave_up: false } }));
    expect(await screen.findByText(new RegExp(R.willResume))).toBeTruthy();
  });
});
