import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AccessKeyScreen } from "./AccessKeyScreen";
import { ACCESS_REQUEST_EMAILS, accessRequestHref } from "../lib/accessRequest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";

function renderIn(lang: "en" | "fr") {
  localStorage.setItem("literev-lang", lang);
  render(
    <LanguageProvider>
      <AccessKeyScreen refused={false} onSubmit={vi.fn()} />
    </LanguageProvider>,
  );
}

afterEach(() => localStorage.clear());

describe("AccessKeyScreen", () => {
  it("offers a visitor without a key an email to request one, addressed to both and titled", () => {
    renderIn("en");
    const link = screen.getByRole("link", { name: en.accessKey.requestLink });
    const href = link.getAttribute("href") ?? "";
    expect(href.startsWith("mailto:erol.orel@unige.ch,Sara.BoteroMesa@unige.ch?")).toBe(true);
    const params = new URLSearchParams(href.split("?")[1]);
    expect(params.get("subject")).toBe(en.accessKey.requestSubject);
    expect(params.get("body")).toBe(en.accessKey.requestBody);
    expect(
      screen.getByText(en.accessKey.requestNote.replace("{emails}", "erol.orel@unige.ch and Sara.BoteroMesa@unige.ch")),
    ).toBeInTheDocument();
  });

  it("is in English even on a French page: it is read before anyone could choose", () => {
    renderIn("fr");
    expect(screen.getByRole("heading", { name: en.accessKey.title })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: en.accessKey.submit })).toBeInTheDocument();
    const link = screen.getByRole("link", { name: en.accessKey.requestLink });
    const params = new URLSearchParams((link.getAttribute("href") ?? "").split("?")[1]);
    expect(params.get("subject")).toBe(en.accessKey.requestSubject);
  });

  it("encodes the subject and body so a mail client reads them whole", () => {
    const to = ACCESS_REQUEST_EMAILS.join(",");
    expect(accessRequestHref("A & B?", "line 1\nline 2")).toBe(`mailto:${to}?subject=A%20%26%20B%3F&body=line%201%0Aline%202`);
  });
});
