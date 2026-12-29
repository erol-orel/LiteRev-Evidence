// The fields that say where an imported file comes from: the upload dialog's, and the search
// history's to declare or correct it later.
import { useId } from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import type { ImportSource } from "./importSource";

const field = "w-full rounded-lg border border-white/15 bg-white/[0.03] px-2 py-1 text-[11px] text-white/85 outline-none focus:border-brand-400/50";

export function ImportSourceFields({ value, onChange }: { value: ImportSource; onChange: (v: ImportSource) => void }) {
  const { t } = useI18n();
  const id = useId();
  const f = (k: string) => t(`scenarioDetail.importSource.${k}`);
  const set = (part: Partial<ImportSource>) => onChange({ ...value, ...part });
  return (
    <div className="space-y-2">
      <fieldset className="flex flex-wrap items-center gap-3 text-[11px] text-white/70">
        <legend className="text-[11px] text-white/80">{f("legend")}</legend>
        {(["database", "other", null] as const).map((o) => (
          <label key={o ?? "none"} className="flex cursor-pointer items-center gap-1.5">
            <input type="radio" name={`${id}-origin`} checked={value.origin === o} onChange={() => set({ origin: o })} className="accent-brand-500" />
            {f(`choice.${o ?? "none"}`)}
          </label>
        ))}
      </fieldset>
      {value.origin && (
        <div className="grid gap-2 sm:grid-cols-3">
          <label className="space-y-1 text-[10px] text-muted">{f(value.origin === "database" ? "database" : "method")}
            <input type="text" value={value.name} maxLength={200} onChange={(e) => set({ name: e.target.value })} className={field}
              placeholder={f(value.origin === "database" ? "databaseExample" : "methodExample")} /></label>
          {value.origin === "database" && (
            <label className="space-y-1 text-[10px] text-muted">{f("platform")}
              <input type="text" value={value.platform} maxLength={200} onChange={(e) => set({ platform: e.target.value })} className={field} /></label>
          )}
          <label className="space-y-1 text-[10px] text-muted">{f("date")}
            <input type="date" value={value.searched_on} onChange={(e) => set({ searched_on: e.target.value })} className={field} /></label>
          {value.origin === "database" && (
            <label className="space-y-1 text-[10px] text-muted sm:col-span-3">{f("strategy")}
              <textarea rows={3} value={value.strategy} spellCheck={false} onChange={(e) => set({ strategy: e.target.value })} className={`${field} font-mono`} /></label>
          )}
        </div>
      )}
    </div>
  );
}
