// The criteria of a review as fields: the period, the languages, the study designs. Asked by the
// creation wizard, corrected later at step 1 (scenario/CriteriaPanel.tsx).
import { ELIGIBILITY_DESIGNS, ELIGIBILITY_LANGUAGES, type CriteriaDraft } from "../lib/eligibility";
import { YEAR_FLOOR } from "../lib/newReview";
import { useI18n } from "../i18n/LanguageProvider";

const BOX = "w-28 rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-400 disabled:opacity-60";

function toggled<T>(list: readonly T[], value: T): T[] {
  return list.includes(value) ? list.filter((v) => v !== value) : [...list, value];
}

export function EligibilityFields({ value, onChange }: {
  value: CriteriaDraft; onChange: (next: CriteriaDraft) => void;
}) {
  const { t } = useI18n();
  const set = (patch: Partial<CriteriaDraft>) => onChange({ ...value, ...patch });
  return (
    <>
      <fieldset className="space-y-2">
        <legend className="text-xs font-medium text-white/80">{t("newReview.periodLabel")}</legend>
        <div className="flex flex-wrap gap-3">
          <label className="space-y-1 text-[11px] text-white/60">
            <span className="block">{t("newReview.yearFrom")}</span>
            <input type="number" inputMode="numeric" min={YEAR_FLOOR} max={new Date().getFullYear() + 1}
              value={value.yearFrom} onChange={(e) => set({ yearFrom: e.target.value })} className={BOX} />
          </label>
          <label className="space-y-1 text-[11px] text-white/60">
            <span className="block">{t("newReview.yearTo")}</span>
            <input type="number" inputMode="numeric" min={YEAR_FLOOR} max={new Date().getFullYear() + 1}
              value={value.yearTo} onChange={(e) => set({ yearTo: e.target.value })} className={BOX} />
          </label>
        </div>
        <p className="text-[11px] text-white/60">{t("newReview.periodHint")}</p>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-xs font-medium text-white/80">{t("newReview.languagesLabel")}</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {ELIGIBILITY_LANGUAGES.map((l) => (
            <label key={l} className="flex items-center gap-1.5 text-xs text-white/80">
              <input type="checkbox" checked={value.languages.includes(l)} className="accent-brand-500"
                onChange={() => set({ languages: toggled(value.languages, l) })} />
              {t(`newReview.languages.${l}`)}
            </label>
          ))}
        </div>
        <p className="text-[11px] text-white/60">{t("newReview.languagesHint")}</p>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-xs font-medium text-white/80">{t("newReview.designsLabel")}</legend>
        <div className="grid gap-x-4 gap-y-1 sm:grid-cols-2">
          {ELIGIBILITY_DESIGNS.map((d) => (
            <label key={d} className="flex items-start gap-1.5 text-xs text-white/80">
              <input type="checkbox" checked={value.designs.includes(d)} className="mt-0.5 accent-brand-500"
                onChange={() => set({ designs: toggled(value.designs, d) })} />
              {t(`newReview.designs.${d}`)}
            </label>
          ))}
        </div>
        <p className="text-[11px] text-white/60">{t("newReview.designsHint")}</p>
      </fieldset>
    </>
  );
}
