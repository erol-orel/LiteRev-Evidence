import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { ScenarioDetailPage } from "./ScenarioDetailPage";

// The header of a scenario's page renames it in place and makes a copy of it, as its card does
// (ScenarioCopy.test.tsx); without the two callbacks (a key that only reads), neither shows.

const SID = "usr-header-0001";
const S = en.scenarios;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function stubServer() {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/detail")) {
      return answer({
        id: SID, title: "HPAI review", kind: "review", description: "", cluster: "user", query: "avian flu",
        recommended_actions: [], boolean_queries: [], nl_queries: [], evidence_extraction_prompt: "",
        keywords: [], corpus_stats: { total: 3, with_fulltext: 0, years_covered: 1, journals_count: 0 },
      });
    }
    return answer({ detail: "not here" }, 404);
  }));
}

beforeEach(() => {
  localStorage.setItem("literev-lang", "en");
  vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  stubServer();
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("the scenario page's header", () => {
  it("renames the scenario in place and shows the name the server kept", async () => {
    const onRename = vi.fn().mockResolvedValue({ title: "T2.4 Marco" });
    render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} onRename={onRename} /></LanguageProvider>);
    fireEvent.click(await screen.findByRole("button", { name: S.renameScenario }));
    const field = screen.getByRole("textbox", { name: S.renameLabel });
    fireEvent.change(field, { target: { value: "T2.4 Marco" } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(await screen.findByRole("heading", { level: 2, name: "T2.4 Marco" })).toBeInTheDocument();
    expect(onRename).toHaveBeenCalledWith("T2.4 Marco");
  });

  it("makes a copy from the header", async () => {
    const onDuplicate = vi.fn().mockResolvedValue(undefined);
    render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} onDuplicate={onDuplicate} /></LanguageProvider>);
    fireEvent.click(await screen.findByRole("button", { name: S.duplicate }));
    const dialog = screen.getByRole("dialog");
    fireEvent.click(within(dialog).getByRole("checkbox"));
    fireEvent.click(within(dialog).getByRole("button", { name: S.duplicateSubmit }));
    await waitFor(() => expect(onDuplicate).toHaveBeenCalledWith({ name: "HPAI review (copy)", copyDecisions: true }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("offers neither without the two actions", async () => {
    render(<LanguageProvider><ScenarioDetailPage scenarioId={SID} onBack={() => {}} /></LanguageProvider>);
    expect(await screen.findByRole("heading", { level: 2, name: "HPAI review" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: S.renameScenario })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: S.duplicate })).not.toBeInTheDocument();
  });
});
