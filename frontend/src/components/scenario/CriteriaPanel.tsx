// The criteria the screening judges by, at step 1: shown, and corrected by whoever may write. They
// were asked by the creation wizard and could never be read or changed again.
import { ListChecks } from "lucide-react";
import { useState } from "react";
import { patchUserScenario } from "../../lib/api";
import { useCanWrite } from "../../lib/access";
import { criteriaOf, draftOf, eligibilityPayload, type CriteriaDraft, type Eligibility } from "../../lib/eligibility";
import { useAction } from "../../lib/useAction";
import { useI18n } from "../../i18n/LanguageProvider";
import { ActionError } from "../ActionError";
import { EligibilityFields } from "../EligibilityFields";

export function CriteriaPanel({ scenarioId, saved }: { scenarioId: string; saved: Eligibility | null }) {
  const { t } = useI18n();
  const mayWrite = useCanWrite();
  const [kept, setKept] = useState(saved);
  const [draft, setDraft] = useState<CriteriaDraft | null>(null);
  const [changed, setChanged] = useState<"period" | "criteria" | null>(null);
  const c = (k: string) => t(`scenarioDetail.criteria.${k}`);
  const save = useAction(async (d: CriteriaDraft) => {
    const next = eligibilityPayload(criteriaOf(d));
    await patchUserScenario(scenarioId, { eligibility: next });
    setChanged((kept?.year_min ?? null) !== (next?.year_min ?? null) || (kept?.year_max ?? null) !== (next?.year_max ?? null)
      ? "period" : "criteria");
    setKept(next);
    setDraft(null);
  });
  const years = kept?.year_min || kept?.year_max
    ? c(kept.year_min && kept.year_max ? "between" : kept.year_min ? "since" : "until")
      .replace("{from}", String(kept.year_min ?? "")).replace("{to}", String(kept.year_max ?? ""))
    : t("newReview.anyPeriod");
  const lines: [string, string][] = [
    ["periodLabel", years],
    ["languagesLabel", kept?.languages?.map((l) => t(`newReview.languages.${l}`)).join(", ") || t("newReview.anyLanguage")],
    ["designsLabel", kept?.study_designs?.map((d) => t(`newReview.designs.${d}`)).join(", ") || t("newReview.anyDesign")],
  ];
  return (
    <section aria-label={c("title")} data-testid="criteria" className="rounded-2xl border border-white/10 bg-white/3 p-3 space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <ListChecks size={12} className="text-brand-400" />
        <h3 className="text-xs font-semibold text-brand-300 uppercase tracking-wider">{c("title")}</h3>
        {mayWrite && draft === null && (
          <button type="button" onClick={() => { setDraft(draftOf(kept)); setChanged(null); }}
            className="ml-auto rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition">
            {c("edit")}
          </button>
        )}
      </div>
      {draft === null ? (
        <dl className="space-y-1 text-xs">
          {lines.map(([k, v]) => (
            <div key={k} className="flex flex-wrap gap-x-2">
              <dt className="text-muted">{t(`newReview.${k}`)}</dt><dd className="text-white/80">{v}</dd>
            </div>
          ))}
        </dl>
      ) : (
        <div className="space-y-3">
          <EligibilityFields value={draft} onChange={setDraft} />
          <div className="flex gap-2">
            <button type="button" disabled={save.busy} onClick={() => void save.run(draft)}
              className="rounded-lg bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
              {c("save")}
            </button>
            <button type="button" disabled={save.busy} onClick={() => setDraft(null)}
              className="rounded-lg border border-white/15 px-3 py-1.5 text-xs text-white/70 hover:bg-white/10 disabled:opacity-50">
              {t("common.cancel")}
            </button>
          </div>
          <ActionError error={save.error} />
        </div>
      )}
      <p className="text-[11px] leading-5 text-muted">{c("hint")}</p>
      {changed && <p role="status" className="text-[11px] leading-5 text-brand-300">{c(changed === "period" ? "savedPeriod" : "saved")}</p>}
    </section>
  );
}
