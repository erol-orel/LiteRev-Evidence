import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ThemeProvider, chartColors, currentThemeChoice, resolveTheme, useTheme } from "./ThemeProvider";
import { ThemeSwitch } from "../components/ThemeSwitch";
import { LanguageProvider } from "../i18n/LanguageProvider";

/** Le réglage du système, que le composant lit avec matchMedia. */
function systemPrefers(light: boolean) {
  vi.stubGlobal("matchMedia", (q: string) => ({
    matches: light && q.includes("light"),
    media: q,
    addEventListener: () => {},
    removeEventListener: () => {},
  }));
}

function Probe() {
  const { choice, theme, toggle } = useTheme();
  return (
    <div>
      <span data-testid="choice">{choice}</span>
      <span data-testid="theme">{theme}</span>
      <button type="button" onClick={toggle}>flip</button>
    </div>
  );
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the theme the app starts in", () => {
  it("follows the system, and the system is what decides", () => {
    systemPrefers(true);
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByTestId("choice").textContent).toBe("system");
    expect(screen.getByTestId("theme").textContent).toBe("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("is dark when the system says nothing, because dark is the interface as it was", () => {
    systemPrefers(false);
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByTestId("theme").textContent).toBe("dark");
    expect(document.documentElement.getAttribute("data-theme")).toBe("dark");
  });

  it("obeys a stored choice over the system", () => {
    systemPrefers(true);
    localStorage.setItem("literev-theme", "dark");
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByTestId("theme").textContent).toBe("dark");
  });

  it("ignores a stored value it does not understand", () => {
    localStorage.setItem("literev-theme", "sepia");
    expect(currentThemeChoice()).toBe("system");
  });

  it("still reads a choice when the storage throws, as in a private window", () => {
    vi.stubGlobal("localStorage", {
      getItem: () => { throw new Error("denied"); },
      setItem: () => { throw new Error("denied"); },
    });
    expect(currentThemeChoice()).toBe("system");
  });
});

describe("changing the theme", () => {
  it("keeps the choice for the next visit", () => {
    systemPrefers(false);
    render(<ThemeProvider><Probe /></ThemeProvider>);
    fireEvent.click(screen.getByText("flip"));
    expect(screen.getByTestId("theme").textContent).toBe("light");
    expect(localStorage.getItem("literev-theme")).toBe("light");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("flips from what is SHOWN, not from the word system", () => {
    // Sur « système » résolu en clair, un clic doit donner sombre : partir du choix
    // donnerait « clair », c'est-à-dire aucun changement visible.
    systemPrefers(true);
    render(<ThemeProvider><Probe /></ThemeProvider>);
    expect(screen.getByTestId("theme").textContent).toBe("light");
    fireEvent.click(screen.getByText("flip"));
    expect(screen.getByTestId("theme").textContent).toBe("dark");
  });

  it("goes back to following the system from the switch", () => {
    systemPrefers(true);
    localStorage.setItem("literev-theme", "dark");
    render(
      <ThemeProvider>
        <LanguageProvider><ThemeSwitch /></LanguageProvider>
      </ThemeProvider>,
    );
    const auto = document.querySelector('[data-theme-choice="system"]') as HTMLElement;
    fireEvent.click(auto);
    expect(localStorage.getItem("literev-theme")).toBe("system");
    expect(document.documentElement.getAttribute("data-theme")).toBe("light");
  });

  it("marks the chosen button for a screen reader", () => {
    systemPrefers(false);
    render(
      <ThemeProvider>
        <LanguageProvider><ThemeSwitch /></LanguageProvider>
      </ThemeProvider>,
    );
    fireEvent.click(document.querySelector('[data-theme-choice="light"]') as HTMLElement);
    expect(document.querySelector('[data-theme-choice="light"]')!.getAttribute("aria-pressed"))
      .toBe("true");
    expect(document.querySelector('[data-theme-choice="dark"]')!.getAttribute("aria-pressed"))
      .toBe("false");
  });
});

describe("what the charts read", () => {
  it("gives a stroke that contrasts with each theme's chart background", () => {
    expect(chartColors("dark").ink).toBe("#ffffff");
    expect(chartColors("light").ink).not.toBe("#ffffff");
    // Le gris du groupe « restes » est plus foncé sur fond clair, sinon il s'efface.
    expect(chartColors("light").noise).not.toBe(chartColors("dark").noise);
  });

  it("draws the SEIR series at 3:1 at least, and its text in ink at 4.5:1, on both chart surfaces", () => {
    const lum = (hex: string) => {
      const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
        .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const ratio = (a: string, b: string) => {
      const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
      return (hi + 0.05) / (lo + 0.05);
    };
    for (const theme of ["light", "dark"] as const) {
      const c = chartColors(theme);
      // A line and a marker: 3:1 (WCAG 1.4.11). The 400 shades were 1.7 to 2.1:1 on white.
      for (const [series, colour] of Object.entries({ ...c.seir, observed: c.observed })) {
        expect(ratio(colour, c.surface), `${theme} ${series}`).toBeGreaterThanOrEqual(3);
      }
      // The date of the peak is text, in ink.
      expect(ratio(c.ink, c.surface)).toBeGreaterThanOrEqual(4.5);
    }
    expect(chartColors("light").seir.quarantined).not.toBe(chartColors("dark").seir.quarantined);
  });

  it("resolves a plain choice without asking the system", () => {
    expect(resolveTheme("light")).toBe("light");
    expect(resolveTheme("dark")).toBe("dark");
  });
});
