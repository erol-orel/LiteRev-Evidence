import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { modelDataTemplateUrl, prismaExportUrl, type PooledEpidemicParameter } from "../../../lib/api";
import { EpiDrawNote, EpiMethodNote } from "./EpidemicParametersPanel";

/** A random-effects pool as seir_model.normalize_extracted_parameters stores it. */
const RANDOM: PooledEpidemicParameter = {
  value: 2.4, ci_low: 1.9, ci_high: 3.1, n_studies: 5, unit: "ratio", method: "random_effects",
  pi_low: 1.2, pi_high: 4.8,
  pooling: {
    method: "random_effects", k: 5, scale: "log", pi_low: 1.2, pi_high: 4.8,
    heterogeneity: { Q: 14.2, df: 4, p: 0.007, I2: 71.8, tau2: 0.06, band: "substantial" },
    quality: { role: "sensitivity", value: 2.21, ci_low: 1.8, ci_high: 2.7, shift_pct: -7.9 },
    n_interval_assumed: 2, n_without_uncertainty: 1,
  },
};

function show(p: Partial<PooledEpidemicParameter>, lang: "en" | "fr" = "en") {
  localStorage.setItem("literev-lang", lang);
  render(<LanguageProvider><EpiMethodNote p={p} /></LanguageProvider>);
}

describe("each parameter says how it was pooled", () => {
  it("a random-effects pool gives its studies, scale, I², prediction interval and quality sensitivity", () => {
    show(RANDOM);
    const note = screen.getByTestId("epi-method");
    expect(note.getAttribute("data-method")).toBe("random_effects");
    const text = note.textContent ?? "";
    expect(text).toContain("Random effects (DerSimonian-Laird, Hartung-Knapp interval), 5 studies, log scale");
    expect(text).toContain("I² 72%, heterogeneity substantial");
    expect(text).toContain("prediction interval [1.2 – 4.8]");
    expect(text).toContain("weighted by quality (sensitivity analysis): 2.21 [1.8 – 2.7]");
    expect(text).toContain("2 with an interval of unstated kind");
    expect(text).toContain("1 without an uncertainty");
  });

  it("the fallback says why it is not a meta-analysis", () => {
    show({ value: 4.1, n_studies: 4, unit: "days", method: "quality_weighted_mean",
           pooling: { method: "quality_weighted_mean", k_with_uncertainty: 2, min_studies: 3 } }, "fr");
    // Its interval is the spread of the studies, and it says so: not a 95% CI of the mean.
    expect(screen.getByTestId("epi-method").textContent).toBe(
      "Moyenne pondérée par la qualité : 2 études sur 4 disent leur incertitude, une méta-analyse en demande 3"
      + " · intervalle : la dispersion des études (moyenne ± 1,96 écart-type), pas un IC 95 % de la moyenne");
  });

  it("says how many studies had no quality score, and what they weigh", () => {
    show({ value: 3.4, n_studies: 3, unit: "ratio", method: "quality_weighted_mean",
           pooling: { method: "quality_weighted_mean", k_with_uncertainty: 0, min_studies: 3,
                      quality: { role: "weights", n_unscored: 1, unscored_weight: "median_of_scored" },
                      interval: "study_spread" } });
    expect(screen.getByTestId("epi-method").textContent).toContain(
      "interval: the spread of the studies (mean ± 1.96 SD), not a 95% CI of the mean"
      + " · 1 without a quality score, weighted at the median of the scored studies");
  });

  it("a proportion reads as a percentage, a narrative value says so, and no method says nothing", () => {
    show({ value: 0.09, n_studies: 3, unit: "proportion", method: "random_effects",
           pooling: { method: "random_effects", k: 3, scale: "logit", pi_low: 0.02, pi_high: 0.31 } });
    expect(screen.getByTestId("epi-method").textContent).toContain("logit scale · prediction interval [2 – 31] %");
    document.body.innerHTML = "";
    show({ value: 2.0, n_studies: 1, unit: "ratio", method: "narrative" });
    expect(screen.getByTestId("epi-method").textContent).toContain("not pooled from per-study values");
    document.body.innerHTML = "";
    show({ value: 2.0, n_studies: 1, unit: "ratio" });
    expect(screen.queryByTestId("epi-method")).toBeNull();
  });
});

describe("the SEIR tab says what the projection draws from", () => {
  it("a pooled parameter gives its draw interval, a typed value and a plain one say nothing", () => {
    localStorage.setItem("literev-lang", "en");
    render(<LanguageProvider><EpiDrawNote p={{ draw_low: 1.69, draw_high: 3.72, unit: "ratio" }} /></LanguageProvider>);
    expect(screen.getByTestId("epi-draw").textContent).toContain("The projection draws it within [1.69 – 3.72]");
    document.body.innerHTML = "";
    localStorage.setItem("literev-lang", "fr");
    render(<LanguageProvider><EpiDrawNote p={{ draw_low: 0.021, draw_high: 0.33, unit: "proportion" }} /></LanguageProvider>);
    expect(screen.getByTestId("epi-draw").textContent).toContain("La projection le tire dans [2.1 – 33] %");
    document.body.innerHTML = "";
    render(<LanguageProvider><EpiDrawNote p={{ draw_low: 1.2, draw_high: 4.8, overridden: true }} /></LanguageProvider>);
    expect(screen.queryByTestId("epi-draw")).toBeNull();
    render(<LanguageProvider><EpiDrawNote p={{ unit: "ratio" }} /></LanguageProvider>);
    expect(screen.queryByTestId("epi-draw")).toBeNull();
  });
});

describe("the PRISMA diagram and the blank data template have their address", () => {
  it("the PRISMA export and the blank data template", () => {
    expect(prismaExportUrl("usr-1", "png", "fr-CH")).toMatch(/\/user-scenarios\/usr-1\/prisma\/export\?format=png&lang=fr$/);
    expect(modelDataTemplateUrl("usr-1", "xlsx", "en")).toMatch(/\/scenarios\/usr-1\/model\/data\/template\?format=xlsx&lang=en$/);
  });
});
