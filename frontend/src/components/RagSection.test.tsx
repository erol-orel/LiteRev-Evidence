import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import type { RagStreamCallbacks, ScenarioDetail } from "../lib/api";
import { RagSection } from "./scenario/RagSection";

// The assistant's stream is driven by hand: the test holds the callbacks the section passes.
const { askScenarioRagStreamFiltered, saveScenarioQuestion } = vi.hoisted(() => ({
  askScenarioRagStreamFiltered: vi.fn(),
  saveScenarioQuestion: vi.fn(),
}));
vi.mock("../lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/api")>()),
  askScenarioRagStreamFiltered,
  saveScenarioQuestion,
  fetchUserScenarioEmbeddingStatus: vi.fn(() => new Promise(() => {})),
  fetchScenarioQuestionsUpTo: vi.fn(() => new Promise(() => {})),
}));

const R = en.scenarioDetail.rag;
const detail = { nl_queries: [], capabilities: ["model_spec"] } as unknown as ScenarioDetail;

function ask(): RagStreamCallbacks {
  render(<LanguageProvider><RagSection scenarioId="s" detail={detail} /></LanguageProvider>);
  fireEvent.change(screen.getByPlaceholderText(R.questionPlaceholder), { target: { value: "PB2 mutations?" } });
  fireEvent.click(screen.getByRole("button", { name: R.ask }));
  expect(askScenarioRagStreamFiltered).toHaveBeenCalledTimes(1);
  return askScenarioRagStreamFiltered.mock.calls[0][2] as RagStreamCallbacks;
}

describe("the assistant's answer", () => {
  beforeEach(() => {
    localStorage.setItem("literev-lang", "en");
    askScenarioRagStreamFiltered.mockReset().mockReturnValue(() => {});
    saveScenarioQuestion.mockReset().mockResolvedValue({});
  });

  it("drops the partial text when the model declines mid-stream, and archives nothing", () => {
    const cb = ask();
    act(() => { cb.onToken("Les mutations PB2"); });
    expect(screen.getByText("Les mutations PB2")).toBeInTheDocument();
    act(() => { cb.onError(en.errors.assistantDeclined); });
    expect(screen.getByText(en.errors.assistantDeclined)).toBeInTheDocument();
    expect(screen.queryByText(/Les mutations PB2/)).toBeNull();
    expect(screen.queryByText(R.answerTitle)).toBeNull();
    expect(saveScenarioQuestion).not.toHaveBeenCalled();
  });

  it("keeps and archives a finished answer", () => {
    const cb = ask();
    act(() => { cb.onToken("Une réponse complète."); });
    act(() => { cb.onDone(); });
    expect(screen.getByText("Une réponse complète.")).toBeInTheDocument();
    expect(saveScenarioQuestion).toHaveBeenCalledTimes(1);
    expect(saveScenarioQuestion.mock.calls[0][1].answer).toBe("Une réponse complète.");
  });
});
