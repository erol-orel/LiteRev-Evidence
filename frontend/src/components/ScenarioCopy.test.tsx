import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { forgetKeyAccess, keyMayWrite } from "../lib/access";
import { duplicateUserScenario, type UserScenario } from "../lib/api";
import { DuplicateScenarioDialog } from "./DuplicateScenarioDialog";
import { ScenarioNameEditor } from "./ScenarioNameEditor";
import { ScenariosView } from "./ScenariosView";

// The ISS team's two questions (5 November 2026): how to rename a scenario, and how to give a
// second reviewer the same scenario to screen independently. The rename is in place, on the
// card and the page; the copy is a dialog that names it and says whether the decisions come.
// A read-only key (the demo tour's) is shown neither.

// The page of a scenario, opened after a copy: its id is all this file looks at.
vi.mock("./ScenarioDetailPage", () => ({
  ScenarioDetailPage: ({ scenarioId }: { scenarioId: string }) => <div data-testid="detail-page">{scenarioId}</div>,
}));

const S = en.scenarios;

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

function card(over: Partial<UserScenario> = {}): UserScenario {
  return {
    id: "usr-hpai", title: "HPAI review", name: "HPAI review", cluster: "user", description: "",
    articleCount: 120, query: "avian influenza", mode: "boolean", filters: {}, result_count: 120,
    resultCount: 120, pinned: true, created_at: "2026-11-01T10:00:00", is_user_scenario: true,
    kind: "review", folder_id: null, duplicated_from: null, ...over,
  } as unknown as UserScenario;
}

function stubAccess(readOnly: boolean) {
  const fetchMock = vi.fn(async (url: RequestInfo | URL) =>
    String(url).includes("/access/me") ? answer({ kind: "user", read_only: readOnly, name: "Elena" }) : answer({}));
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function wrap(ui: React.ReactNode) {
  localStorage.setItem("literev-lang", "en");
  return render(<LanguageProvider>{ui}</LanguageProvider>);
}

beforeEach(() => {
  forgetKeyAccess();
});

describe("ScenarioNameEditor", () => {
  it("opens a field on the pencil, saves the trimmed name on Enter and closes", async () => {
    const onRename = vi.fn().mockResolvedValue(undefined);
    wrap(<ScenarioNameEditor name="HPAI review" headingClassName="" onRename={onRename} />);
    fireEvent.click(screen.getByRole("button", { name: S.renameScenario }));
    const field = screen.getByRole("textbox", { name: S.renameLabel });
    expect(field).toHaveValue("HPAI review");
    fireEvent.change(field, { target: { value: "  T4.5 Elena  " } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(onRename).toHaveBeenCalledWith("T4.5 Elena"));
    await waitFor(() => expect(screen.queryByRole("textbox")).not.toBeInTheDocument());
  });

  it("gives the field up on Escape, and refuses an empty name without sending it", () => {
    const onRename = vi.fn().mockResolvedValue(undefined);
    wrap(<ScenarioNameEditor name="HPAI review" headingClassName="" onRename={onRename} />);
    fireEvent.click(screen.getByRole("button", { name: S.renameScenario }));
    const field = screen.getByRole("textbox", { name: S.renameLabel });
    fireEvent.change(field, { target: { value: "   " } });
    fireEvent.keyDown(field, { key: "Enter" });
    expect(screen.getByRole("alert")).toHaveTextContent(S.renameEmpty);
    expect(onRename).not.toHaveBeenCalled();
    fireEvent.keyDown(field, { key: "Escape" });
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByText("HPAI review")).toBeInTheDocument();
    expect(onRename).not.toHaveBeenCalled();
  });

  it("keeps the field open with the reason when the server refuses", async () => {
    const onRename = vi.fn().mockRejectedValue(new Error("refused"));
    wrap(<ScenarioNameEditor name="HPAI review" headingClassName="" onRename={onRename} />);
    fireEvent.click(screen.getByRole("button", { name: S.renameScenario }));
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "New" } });
    fireEvent.click(screen.getByRole("button", { name: S.renameSave }));
    expect(await screen.findByRole("alert")).toHaveTextContent("refused");
    expect(screen.getByRole("textbox")).toHaveValue("New");
  });

  it("shows the name alone without a rename", () => {
    wrap(<ScenarioNameEditor name="HPAI review" headingClassName="" />);
    expect(screen.getByRole("heading", { name: "HPAI review" })).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });
});

describe("DuplicateScenarioDialog", () => {
  it("names the copy after its original and leaves the decisions behind by default", async () => {
    const onDuplicate = vi.fn().mockResolvedValue(undefined);
    wrap(<DuplicateScenarioDialog name="HPAI review" onDuplicate={onDuplicate} onClose={() => {}} />);
    expect(screen.getByRole("dialog")).toHaveTextContent(S.duplicateIndependent);
    expect(screen.getByRole("textbox")).toHaveValue("HPAI review (copy)");
    const box = screen.getByRole("checkbox", { name: new RegExp(S.duplicateCopyDecisions) });
    expect(box).not.toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: S.duplicateSubmit }));
    await waitFor(() => expect(onDuplicate).toHaveBeenCalledWith({ name: "HPAI review (copy)", copyDecisions: false }));
  });

  it("copies the decisions when asked, and refuses an empty name", async () => {
    const onDuplicate = vi.fn().mockResolvedValue(undefined);
    wrap(<DuplicateScenarioDialog name="HPAI review" onDuplicate={onDuplicate} onClose={() => {}} />);
    fireEvent.change(screen.getByRole("textbox"), { target: { value: " " } });
    fireEvent.click(screen.getByRole("button", { name: S.duplicateSubmit }));
    expect(screen.getByRole("alert")).toHaveTextContent(S.renameEmpty);
    expect(onDuplicate).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole("textbox"), { target: { value: "T4.5" } });
    fireEvent.click(screen.getByRole("checkbox"));
    fireEvent.click(screen.getByRole("button", { name: S.duplicateSubmit }));
    await waitFor(() => expect(onDuplicate).toHaveBeenCalledWith({ name: "T4.5", copyDecisions: true }));
  });

  it("closes on Escape and says why the server refused", async () => {
    const onClose = vi.fn();
    const onDuplicate = vi.fn().mockRejectedValue(new Error("a search is running"));
    wrap(<DuplicateScenarioDialog name="HPAI review" onDuplicate={onDuplicate} onClose={onClose} />);
    fireEvent.click(screen.getByRole("button", { name: S.duplicateSubmit }));
    expect(await screen.findByRole("alert")).toHaveTextContent("a search is running");
    expect(onClose).not.toHaveBeenCalled();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});

describe("ScenariosView: rename and copy on the card", () => {
  it("renames from the card and opens the copy it made", async () => {
    stubAccess(false);
    const copy = card({ id: "usr-copy", title: "T4.5", duplicated_from: "usr-hpai" });
    const onRenameScenario = vi.fn().mockResolvedValue(card({ title: "T2.4" }));
    const onDuplicateScenario = vi.fn().mockResolvedValue(copy);
    wrap(<ScenariosView scenarios={[]} userScenarios={[card()]}
      onRenameScenario={onRenameScenario} onDuplicateScenario={onDuplicateScenario} />);
    fireEvent.click(await screen.findByRole("button", { name: S.renameScenario }));
    const field = screen.getByRole("textbox", { name: S.renameLabel });
    fireEvent.change(field, { target: { value: "T2.4" } });
    fireEvent.keyDown(field, { key: "Enter" });
    await waitFor(() => expect(onRenameScenario).toHaveBeenCalledWith("usr-hpai", "T2.4"));

    fireEvent.click(screen.getByRole("button", { name: S.duplicateTooltip }));
    fireEvent.change(screen.getByRole("textbox", { name: S.duplicateName }), { target: { value: "T4.5" } });
    fireEvent.click(screen.getByRole("button", { name: S.duplicateSubmit }));
    await waitFor(() => expect(onDuplicateScenario).toHaveBeenCalledWith(
      "usr-hpai", { name: "T4.5", copyDecisions: false }));
    expect(await screen.findByTestId("detail-page")).toHaveTextContent("usr-copy");
  });

  it("shows a read-only key neither the rename nor the copy", async () => {
    const fetchMock = stubAccess(true);
    wrap(<ScenariosView scenarios={[]} userScenarios={[card()]}
      onRenameScenario={vi.fn()} onDuplicateScenario={vi.fn()} />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    // The page's own wait on the answer runs first: once this one resolves, it has shown or not.
    await act(async () => { expect(await keyMayWrite()).toBe(false); });
    expect(screen.getByText("HPAI review")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: S.renameScenario })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: S.duplicateTooltip })).not.toBeInTheDocument();
  });

  it("does not hide a copy, nor its unpinned original, behind each other as one repeated search", async () => {
    stubAccess(false);
    wrap(<ScenariosView scenarios={[]} userScenarios={[
      card({ id: "usr-orig", title: "Original", pinned: false }),
      card({ id: "usr-copy", title: "Original (copy)", pinned: true, duplicated_from: "usr-orig" }),
    ]} />);
    expect(await screen.findByText("Original")).toBeInTheDocument();
    expect(screen.getByText("Original (copy)")).toBeInTheDocument();
  });

  it("does not hide a recent search with decisions behind its saved twin, only a plain one", async () => {
    stubAccess(false);
    wrap(<ScenariosView scenarios={[]} userScenarios={[
      card({ id: "usr-saved", title: "Saved", pinned: true }),
      card({ id: "usr-worked", title: "Screened", pinned: false, included_count: 2 }),
      card({ id: "usr-plain", title: "Plain repeat", pinned: false }),
    ]} />);
    expect(await screen.findByText("Saved")).toBeInTheDocument();
    expect(screen.getByText("Screened")).toBeInTheDocument();
    expect(screen.queryByText("Plain repeat")).not.toBeInTheDocument();
  });
});

describe("duplicateUserScenario", () => {
  it("posts the name and the choice on the decisions, in the interface language", async () => {
    localStorage.setItem("literev-lang", "en");
    const fetchMock = vi.fn().mockResolvedValue(answer({ id: "usr-copy", name: "T4.5", article_count: 120 }, 201));
    vi.stubGlobal("fetch", fetchMock);
    const copy = await duplicateUserScenario("usr-hpai", { name: "T4.5", copyDecisions: true });
    expect(copy.id).toBe("usr-copy");
    expect(copy.title).toBe("T4.5");
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/user-scenarios\/usr-hpai\/duplicate\?lang=en$/);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ name: "T4.5", copy_decisions: true });
  });
});
