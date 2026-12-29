// A reviewer attaches the PDF of a record, or a link: what is said before sending, the doubt
// that waits for a word, and the text nobody may replace.
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import { FullTextSupply } from "./FullTextSupply";

const S = en.scenarioDetail.supplyText;
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
const STATE = { article_id: 7, held: false, source: null, outcome: "refused", refused_reason: "landing_page",
                checked_at: null, shared: false, can_supply: true, can_replace: false };
let state: object;
let answers: object[];
let sent: FormData[];
beforeEach(() => {
  state = STATE; answers = [{ stored: true, to_confirm: null, reread_offered: false }]; sent = [];
  localStorage.setItem("literev-lang", "en");
  vi.stubGlobal("fetch", vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "POST") { sent.push(init.body as FormData); return json(answers.shift()); }
    return json(state);
  }));
});
afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const open = async (onStored = vi.fn()) => {
  render(<LanguageProvider><FullTextSupply scenarioId="usr-1" articleId={7} onStored={onStored} /></LanguageProvider>);
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: S.open }));
  return onStored;
};
const pdf = new File(["%PDF-1.4"], "paper.pdf", { type: "application/pdf" });

describe("the full text a reviewer supplies", () => {
  it("says why none is held, then sends the file and says what follows", async () => {
    const onStored = await open();
    await screen.findByText(S.why.refused.replace("{why}", S.doubt.landing_page));
    expect(screen.queryByText(S.shared)).toBeNull();
    expect(screen.getByRole("button", { name: S.send })).toBeDisabled();
    fireEvent.change(screen.getByLabelText(S.file), { target: { files: [pdf] } });
    expect(screen.queryByLabelText(S.link)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: S.send }));
    await screen.findByText(S.stored);
    expect(onStored).toHaveBeenCalledOnce();
    expect((sent[0].get("file") as File).name).toBe("paper.pdf");
    expect([sent[0].get("url"), sent[0].get("replace"), sent[0].get("confirmed")]).toEqual([null, "false", "false"]);
  });

  it("asks before keeping a text that does not read as the article, and warns that it is shared", async () => {
    state = { ...STATE, shared: true };
    answers = [{ stored: false, to_confirm: "not_the_paper" }, { stored: true, to_confirm: null, reread_offered: true }];
    const onStored = await open();
    await screen.findByText(S.shared);
    fireEvent.change(screen.getByLabelText(S.link), { target: { value: "https://example.org/a.pdf" } });
    fireEvent.click(screen.getByRole("button", { name: S.send }));
    fireEvent.click(await screen.findByRole("button", { name: S.confirmButton }));
    await screen.findByText(S.storedReread);
    expect(sent.map(f => [f.get("url"), f.get("confirmed")])).toEqual(
      [["https://example.org/a.pdf", "false"], ["https://example.org/a.pdf", "true"]]);
    await waitFor(() => expect(onStored).toHaveBeenCalledOnce());
  });

  it("offers no file for a text another review reads, and says it replaces the others", async () => {
    state = { ...STATE, held: true, outcome: "stored", shared: true, can_supply: false };
    await open();
    await screen.findByText(S.locked);
    expect(screen.queryByLabelText(S.file)).toBeNull();
  });

  it("asks for the replacement of a text held", async () => {
    state = { ...STATE, held: true, outcome: "stored", can_supply: false, can_replace: true };
    await open();
    await screen.findByText(S.replaceHint);
    fireEvent.change(screen.getByLabelText(S.file), { target: { files: [pdf] } });
    fireEvent.click(screen.getByRole("button", { name: S.replace }));
    await waitFor(() => expect(sent[0]?.get("replace")).toBe("true"));
  });
});
