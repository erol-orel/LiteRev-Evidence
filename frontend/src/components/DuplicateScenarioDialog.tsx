// The dialog that makes a copy of a scenario for another reviewer: its name, and whether the
// screening decisions come with it.
import { useId, useState } from "react";
import { Copy } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { useAction } from "../lib/useAction";
import { useEscape } from "../lib/useEscape";
import { ActionError } from "./ActionError";
import { Backdrop } from "./Backdrop";

export interface DuplicateChoice {
  name: string;
  copyDecisions: boolean;
}

/** A copy is independent: the same articles and scores, screened from scratch unless the box
 *  is ticked. `onDuplicate` makes it (and the caller opens it); the dialog stays open, with the
 *  reason, when the server refuses. Escape and Cancel close it, never while the copy is made. */
export function DuplicateScenarioDialog({ name, onDuplicate, onClose }: {
  name: string;
  onDuplicate: (choice: DuplicateChoice) => Promise<unknown>;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const titleId = useId();
  const hintId = useId();
  const [draft, setDraft] = useState(() => t("scenarios.duplicateDefaultName").replace("{name}", name));
  const [copyDecisions, setCopyDecisions] = useState(false);
  const [empty, setEmpty] = useState(false);
  const make = useAction((choice: DuplicateChoice) => onDuplicate(choice));
  const close = () => { if (!make.busy) onClose(); };
  useEscape(true, close);

  const submit = () => {
    const next = draft.trim();
    if (!next) { setEmpty(true); return; }
    void make.run({ name: next, copyDecisions });
  };

  return (
    <Backdrop onClose={close} className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div role="dialog" aria-modal="true" aria-labelledby={titleId} className="w-full max-w-md">
        <form onSubmit={(e) => { e.preventDefault(); submit(); }}
          className="w-full space-y-3 rounded-2xl border border-white/10 bg-[rgb(var(--surface))] p-4 shadow-2xl">
          <h2 id={titleId} className="flex items-center gap-2 text-sm font-semibold text-white">
            <Copy size={14} className="shrink-0 text-brand-400" />
            <span className="min-w-0 break-words">{t("scenarios.duplicateTitle").replace("{name}", name)}</span>
          </h2>
          <label className="block space-y-1">
            <span className="text-[11px] text-white/60">{t("scenarios.duplicateName")}</span>
            {/* eslint-disable-next-line jsx-a11y/no-autofocus -- the dialog opens to name the copy */}
            <input type="text" value={draft} maxLength={255} autoFocus disabled={make.busy}
              aria-invalid={empty || undefined}
              onChange={(e) => { setDraft(e.target.value); setEmpty(false); }}
              className="w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-400 disabled:opacity-60" />
          </label>
          {empty && <p role="alert" className="text-[11px] text-rose-300">{t("scenarios.renameEmpty")}</p>}
          <label className="flex items-start gap-2 text-xs text-white/80">
            <input type="checkbox" checked={copyDecisions} disabled={make.busy} aria-describedby={hintId}
              onChange={(e) => setCopyDecisions(e.target.checked)} className="mt-0.5 accent-brand-500" />
            <span>
              {t("scenarios.duplicateCopyDecisions")}
              <span id={hintId} className="block text-[11px] leading-4 text-white/50">
                {t("scenarios.duplicateCopyDecisionsHint")}
              </span>
            </span>
          </label>
          <p className="text-[11px] leading-4 text-white/60">{t("scenarios.duplicateIndependent")}</p>
          <ActionError error={make.error} className="block" />
          <div className="flex justify-end gap-2">
            <button type="button" onClick={close} disabled={make.busy}
              className="rounded-lg border border-white/15 px-3 py-1.5 text-xs text-white/70 hover:bg-white/10 disabled:opacity-50">
              {t("common.cancel")}
            </button>
            <button type="submit" disabled={make.busy}
              className="rounded-lg bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
              {make.busy ? t("scenarios.duplicating") : t("scenarios.duplicateSubmit")}
            </button>
          </div>
        </form>
      </div>
    </Backdrop>
  );
}
