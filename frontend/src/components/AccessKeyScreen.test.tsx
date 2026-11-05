import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AccessKeyScreen } from "./AccessKeyScreen";
import { ACCESS_REQUEST_EMAIL, accessRequestHref } from "../lib/accessRequest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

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
  it("offers a visitor without a key an email to request one, addressed and titled", () => {
    renderIn("en");
    const link = screen.getByRole("link", { name: en.accessKey.requestLink });
    const href = link.getAttribute("href") ?? "";
    expect(href.startsWith(`mailto:${ACCESS_REQUEST_EMAIL}?`)).toBe(true);
    const params = new URLSearchParams(href.split("?")[1]);
    expect(params.get("subject")).toBe(en.accessKey.requestSubject);
    expect(params.get("body")).toBe(en.accessKey.requestBody);
    expect(screen.getByText(en.accessKey.requestNote.replace("{email}", ACCESS_REQUEST_EMAIL))).toBeInTheDocument();
  });

  it("writes the request in the visitor's language", () => {
    renderIn("fr");
    const link = screen.getByRole("link", { name: fr.accessKey.requestLink });
    const params = new URLSearchParams((link.getAttribute("href") ?? "").split("?")[1]);
    expect(params.get("subject")).toBe(fr.accessKey.requestSubject);
    expect(params.get("body")).toBe(fr.accessKey.requestBody);
  });

  it("encodes the subject and body so a mail client reads them whole", () => {
    const href = accessRequestHref("A & B?", "line 1\nline 2");
    expect(href).toBe(`mailto:${ACCESS_REQUEST_EMAIL}?subject=A%20%26%20B%3F&body=line%201%0Aline%202`);
  });
});
