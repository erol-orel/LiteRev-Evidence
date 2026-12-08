import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { WatchedSources } from "./AdminMonitor";

// The owner's monitor says what the background worker last saw of CORE: its state, since when,
// and CORE's own words, so an outage reads as CORE's and not as LiteRev's.

beforeEach(() => { localStorage.clear(); localStorage.setItem("literev-lang", "en"); });

describe("the sources the worker watches", () => {
  it("shows CORE down, since when, its own words, and that the owner was emailed", () => {
    render(<LanguageProvider><WatchedSources rows={[{
      source: "core", state: "down", since: "2026-11-30T08:00:00Z", checked_at: "2026-11-30T13:00:00Z",
      last_ok_at: "2026-11-12T10:00:00Z", last_http: 500, last_ms: 600, alerted_at: "2026-11-30T14:00:00Z",
      last_said: "HTTP 500: Azure search failed with status code: 503.",
    }]} /></LanguageProvider>);
    const row = screen.getByTestId("admin-sources").textContent ?? "";
    expect(row).toContain("does not answer");
    expect(row).toContain("HTTP 500: Azure search failed with status code: 503.");
    expect(row).toContain("last answer");
    expect(row).toContain("owner emailed");
  });

  it("says CORE answers, with nothing else to report", () => {
    render(<LanguageProvider><WatchedSources rows={[{
      source: "core", state: "up", since: "2026-11-30T08:00:00Z", checked_at: "2026-11-30T13:00:00Z",
      last_ok_at: "2026-11-30T13:00:00Z", last_http: 200, last_ms: 300, alerted_at: null, last_said: "4242 records",
    }]} /></LanguageProvider>);
    const row = screen.getByTestId("admin-sources").textContent ?? "";
    expect(row).toContain("answers");
    expect(row).not.toContain("last answer");
    expect(row).not.toContain("owner emailed");
  });

  it("says OpenAI refuses its calls for lack of credit", () => {
    render(<LanguageProvider><WatchedSources rows={[{
      source: "openai", state: "no_credit", since: "2026-12-01T21:23:54Z", checked_at: "2026-12-01T21:40:00Z",
      last_ok_at: "2026-12-01T21:23:03Z", last_http: null, last_ms: null, alerted_at: "2026-12-01T21:34:00Z",
      last_said: "Refused for lack of credit; its last answered call was at 2026-12-01T21:23:03+00:00.",
    }]} /></LanguageProvider>);
    const row = screen.getByTestId("admin-sources").textContent ?? "";
    expect(row).toContain("refuses its calls for lack of credit");
    expect(row).toContain("owner emailed");
  });
});
