import { Globe, Microscope } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import type { DesignSource, Framing, PicoData } from "../../../lib/api";
import { countryName } from "../../../lib/countries";

const FRAMINGS: Framing[] = ["pico", "peco", "spider"];
/** The fields a framing shows: a qualitative study (SPIDER) has no comparator. */
const KEYS: Record<Framing, readonly ("P" | "I" | "C" | "O")[]> = {
  pico: ["P", "I", "C", "O"], peco: ["P", "I", "C", "O"], spider: ["P", "I", "O"],
};

/** One paper's reading card (api/pico_map.py): its question in the framing it answers (PICO,
 *  PECO for an exposure, SPIDER for a qualitative study), its design with where that design comes
 *  from, its main finding, and its study card: where the data were collected (never the authors'
 *  country), when, on how many units, in what setting, who funded it, and the risk of bias the
 *  AI read. The country of the bibliographic record, when there is one, is said apart. */
export function ReadingCard({ pico, design, designSource, recordCountry }: {
  pico: PicoData;
  design?: string | null;
  designSource?: DesignSource | null;
  recordCountry?: string | null;
}) {
  const { t, lang } = useI18n();
  const T = (k: string) => t(`scenarioDetail.readingCard.${k}`);
  const S = (k: string) => t(`scenarioDetail.studyCard.${k}`);
  const fill = (k: string, v: Record<string, string | number>) =>
    Object.entries(v).reduce((s, [key, val]) => s.replace(`{${key}}`, String(val)), T(k));
  const framing: Framing = FRAMINGS.includes(pico.framing as Framing) ? (pico.framing as Framing) : "pico";
  const card = pico.study_card;
  const shownDesign = design || pico.study_design;
  const direction = pico.finding_direction && pico.finding_direction !== "none" ? pico.finding_direction : null;
  const countries = card?.countries ?? [];
  const period = card?.period_start || card?.period_end
    ? (card.period_start && card.period_end && card.period_start !== card.period_end
      ? fill("period", { from: card.period_start, to: card.period_end })
      : fill("periodOne", { year: card.period_start ?? card.period_end ?? "" }))
    : null;
  const said = (v: string | undefined, unsaid: string) => (v && v !== unsaid ? v : null);
  const setting = said(card?.setting, "not_stated");
  const funding = said(card?.funding, "not_reported");
  const bias = said(card?.bias_risk, "unclear");

  return (
    <div className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2" data-testid="reading-card">
      <p className="text-[10px] font-semibold text-white/50 uppercase tracking-wider flex items-center gap-1">
        <Microscope size={10} />{T("title")}
        <span className="normal-case font-normal text-faint">· {T(`framing.${framing}`)}</span>
        {pico.pico_confidence != null && (
          <span className="ml-auto font-mono text-faint">{T("confidence")} {Math.round(pico.pico_confidence * 100)}%</span>
        )}
      </p>
      <div className="grid grid-cols-2 gap-2">
        {KEYS[framing].map((key) => {
          const label = T(`fields.${framing}.${key}`);
          const value = pico[key];
          if (!value) return null;
          return (
            <div key={key} className="rounded-lg bg-white/3 border border-white/5 p-2">
              <span className="text-[9px] font-bold text-brand-400 uppercase">{T(`letters.${framing}.${key}`)} : {label}</span>
              <p className="text-white/70 mt-0.5 leading-4">{value}</p>
            </div>
          );
        })}
      </div>
      {shownDesign && (
        <p className="text-[10px] text-faint">
          {T("design")} <span className="text-white/70">{shownDesign}</span>
          {designSource && <span> ({T(`designSource.${designSource}`)})</span>}
        </p>
      )}
      {pico.key_finding && (
        <p className="text-[10px] text-faint">
          {T("finding")}{direction && <span> ({T(`directions.${direction}`)})</span>} :{" "}
          <span className="text-white/70">{pico.key_finding}</span>
        </p>
      )}
      {card && (
        <dl className="flex flex-wrap gap-x-4 gap-y-1 text-[10px] text-faint" data-testid="reading-card-study">
          {countries.length > 0 && (
            <div title={T("studyCountriesHint")}>
              <dt className="inline">{T("studyCountries")} : </dt>
              <dd className="inline text-white/70">{countries.map((c) => countryName(c, lang)).join(", ")}</dd>
            </div>
          )}
          {card.region && (
            <div><dt className="inline">{T("region")} </dt><dd className="inline text-white/70">{card.region}</dd></div>
          )}
          {period && <div className="text-white/70">{period}</div>}
          {card.sample_size != null && (
            <div className="text-white/70">
              {fill("sample", { n: card.sample_size.toLocaleString(lang), unit: S(`units.${card.sample_unit}`) })}
            </div>
          )}
          {setting && (
            <div><dt className="inline">{T("setting")} </dt><dd className="inline text-white/70">{S(`settings.${setting}`)}</dd></div>
          )}
          {funding && (
            <div><dt className="inline">{T("funding")} </dt><dd className="inline text-white/70">{S(`fundings.${funding}`)}</dd></div>
          )}
          {bias && (
            <div><dt className="inline">{T("biasRisk")} </dt><dd className="inline text-white/70">{S(`biasRisks.${bias}`)}</dd></div>
          )}
        </dl>
      )}
      {recordCountry && (
        <p className="text-[10px] text-faint" title={T("recordCountryHint")}>
          <Globe size={9} className="inline mr-0.5" />{fill("recordCountry", { country: countryName(recordCountry, lang) })}
        </p>
      )}
    </div>
  );
}
