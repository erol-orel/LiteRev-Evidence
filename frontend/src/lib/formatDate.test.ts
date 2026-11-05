import { afterEach, describe, expect, it } from "vitest";
import { DATE, DATE_TIME, LONG_DATE, SHORT_DAY, TIME, formatDate, localeOf } from "./formatDate";
import { codedReason } from "./api";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

// One way to write a date (WP-25, audit A8-31): the interface's language, the place's options,
// and nothing on the screen for a date the server did not send.
describe("formatDate", () => {
  const iso = "2026-10-28T14:03:00Z";

  it("writes the date in the interface's language, whatever the browser's", () => {
    expect(formatDate(iso, "fr", LONG_DATE)).toBe("28 octobre 2026");
    expect(formatDate(iso, "en", LONG_DATE)).toBe("October 28, 2026");
    expect(formatDate(iso, "fr", SHORT_DAY)).toBe("28 oct.");
    expect(formatDate(iso, "en", SHORT_DAY)).toBe("Oct 28");
    expect(formatDate(iso, "en")).toBe("Oct 28, 2026");
  });

  it("writes a time and a date with a time", () => {
    expect(formatDate(iso, "fr", DATE_TIME)).toMatch(/^28 oct\. 2026/);
    expect(formatDate(iso, "en", DATE_TIME)).toMatch(/^Oct 28, 2026/);
    expect(formatDate(new Date(2026, 9, 28, 9, 5), "fr", TIME)).toBe("09:05");
  });

  it("gives the fallback, never Invalid Date, for a missing or unreadable value", () => {
    expect(formatDate(null, "fr")).toBe("");
    expect(formatDate(undefined, "en", DATE_TIME, "-")).toBe("-");
    expect(formatDate("", "en", DATE, "?")).toBe("?");
    expect(formatDate("not a date", "fr", DATE, "?")).toBe("?");
  });

  it("names each language's locale once", () => {
    expect(localeOf("fr")).toBe("fr-FR");
    expect(localeOf("en")).toBe("en-US");
  });
});


// A refusal of the predictive routes arrives as a code the interface translates (audit A6-26).
describe("codedReason", () => {
  afterEach(() => localStorage.clear());

  it("translates a code into the interface's language, its placeholders filled", () => {
    localStorage.setItem("literev-lang", "en");
    expect(codedReason({ code: "no_trained_model", message: "Aucun modèle entraîné disponible." }))
      .toBe(en.errors.api.no_trained_model);
    expect(codedReason({ code: "seir_out_of_range", message: "x", params: { name: "population", range: "]0, 1e+10]" } }))
      .toBe("population: a finite number in ]0, 1e+10] is expected.");
    localStorage.setItem("literev-lang", "fr");
    expect(codedReason({ code: "no_trained_model", message: "x" })).toBe(fr.errors.api.no_trained_model);
  });

  it("says nothing for a sentence or a code it does not know, so the API's message speaks", () => {
    expect(codedReason("Une phrase")).toBe("");
    expect(codedReason({ code: "a_code_from_a_newer_api", message: "x" })).toBe("");
    expect(codedReason(null)).toBe("");
  });
});
