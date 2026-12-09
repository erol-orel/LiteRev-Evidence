import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ReadingCard } from "./ReadingCard";
import { LanguageProvider } from "../../../i18n/LanguageProvider";
import { en } from "../../../i18n/locales/en";
import { fr } from "../../../i18n/locales/fr";
import type { PicoData } from "../../../lib/api";
import { countryName } from "../../../lib/countries";

const R = en.scenarioDetail.readingCard;
const S = en.scenarioDetail.studyCard;

const BASE: PicoData = {
  P: "Poultry workers", I: "Contact with sick birds", C: "Workers without contact", O: "Seroconversion",
  study_design: "Cohort study", pico_confidence: 0.8, pico_notes: null, framing: "peco",
  key_finding: "Seroconversion was higher in exposed workers (4.2% vs 1.1%).", finding_direction: "increase",
  study_card: {
    countries: ["IT", "FR"], region: "Lombardy", period_start: 2019, period_end: 2021, sample_size: 1500,
    sample_unit: "participants", setting: "farm", funding: "public", bias_risk: "moderate", v: 2,
  },
};

function show(pico: PicoData, extra: Partial<Parameters<typeof ReadingCard>[0]> = {}) {
  render(<LanguageProvider><ReadingCard pico={pico} {...extra} /></LanguageProvider>);
}

beforeEach(() => localStorage.setItem("literev-lang", "en"));
afterEach(() => localStorage.clear());

describe("the reading card", () => {
  it("is called a reading card in both languages", () => {
    expect(R.title).toBe("Reading card");
    expect(fr.scenarioDetail.readingCard.title).toBe("Fiche de lecture");
  });

  it("labels an exposure study in PECO and says where its design comes from", () => {
    show(BASE, { design: "Cohort study", designSource: "refined" });
    expect(screen.getByText(R.title)).toBeInTheDocument();
    expect(screen.getByText(`E : ${R.fields.peco.I}`)).toBeInTheDocument();
    expect(screen.queryByText(`I : ${R.fields.pico.I}`)).not.toBeInTheDocument();
    expect(screen.getByText(`(${R.designSource.refined})`, { exact: false })).toBeInTheDocument();
    expect(screen.getByText(BASE.key_finding!)).toBeInTheDocument();
    expect(screen.getByText(`(${R.directions.increase})`, { exact: false })).toBeInTheDocument();
  });

  it("shows the study countries apart from the record's country, and every fact the card says", () => {
    show(BASE, { recordCountry: "US" });
    const study = screen.getByTestId("reading-card-study");
    expect(study).toHaveTextContent(`${countryName("IT", "en")}, ${countryName("FR", "en")}`);
    expect(study).toHaveTextContent(R.studyCountries);
    expect(study).not.toHaveTextContent(countryName("US", "en"));
    expect(screen.getByText(R.recordCountry.replace("{country}", countryName("US", "en")))).toBeInTheDocument();
    expect(study).toHaveTextContent(R.period.replace("{from}", "2019").replace("{to}", "2021"));
    expect(study).toHaveTextContent(R.sample.replace("{n}", (1500).toLocaleString("en")).replace("{unit}", S.units.participants));
    expect(study).toHaveTextContent(S.settings.farm);
    expect(study).toHaveTextContent(S.fundings.public);
    expect(study).toHaveTextContent(S.biasRisks.moderate);
  });

  it("drops the comparator of a qualitative study and leaves unsaid what the card does not say", () => {
    show({
      ...BASE, framing: "spider", C: "", study_card: {
        countries: [], region: "", period_start: null, period_end: null, sample_size: null,
        sample_unit: "not_stated", setting: "not_stated", funding: "not_reported", bias_risk: "unclear", v: 2,
      },
    });
    expect(screen.getByText(`S : ${R.fields.spider.P}`)).toBeInTheDocument();
    expect(screen.getByText(`PI : ${R.fields.spider.I}`)).toBeInTheDocument();
    const study = screen.getByTestId("reading-card-study");
    for (const unsaid of [R.studyCountries, R.setting, R.funding, R.biasRisk]) {
      expect(study).not.toHaveTextContent(unsaid);
    }
  });

  it("reads an older card without a framing as PICO", () => {
    const { framing: _f, ...old } = BASE;
    void _f;
    show(old);
    expect(screen.getByText(`I : ${R.fields.pico.I}`)).toBeInTheDocument();
  });
});
