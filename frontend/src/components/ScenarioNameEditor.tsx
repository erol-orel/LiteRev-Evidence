// A scenario's name, renamed where it is shown: on its card and in the header of its page.
import { useEffect, useRef, useState } from "react";
import { Check, Pencil, X } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { useAction } from "../lib/useAction";
import { ActionError } from "./ActionError";

/** The name, and a pencil that opens a field in its place: Enter saves, Escape gives the field
 *  up, and an empty name is refused before anything is sent. Without `onRename` (a key that
 *  only reads, a built-in scenario) the name alone. Inside a card whose header opens on a
 *  click, a click in the field or on its buttons stays theirs. */
export function ScenarioNameEditor({ name, onRename, headingClassName, as: Heading = "h3" }: {
  name: string;
  onRename?: (name: string) => Promise<unknown>;
  headingClassName: string;
  as?: "h2" | "h3";
}) {
  const { t } = useI18n();
  // null: the name is shown; a string: the field, with what has been typed.
  const [draft, setDraft] = useState<string | null>(null);
  const [empty, setEmpty] = useState(false);
  const field = useRef<HTMLInputElement>(null);
  const save = useAction(async (next: string) => {
    await onRename?.(next);
    setDraft(null);
  });
  const editing = draft !== null;
  useEffect(() => {
    if (editing) { field.current?.focus(); field.current?.select(); }
  }, [editing]);

  const open = () => { save.clear(); setEmpty(false); setDraft(name); };
  const cancel = () => { if (!save.busy) { setDraft(null); setEmpty(false); save.clear(); } };
  const submit = () => {
    const next = (draft ?? "").trim();
    if (!next) { setEmpty(true); return; }
    if (next === name) { setDraft(null); return; }
    void save.run(next);
  };

  if (!editing) {
    return (
      <span className="inline-flex items-center gap-1.5 min-w-0">
        <Heading className={headingClassName}>{name}</Heading>
        {onRename && (
          <button type="button" onClick={(e) => { e.stopPropagation(); open(); }}
            className="rounded-lg p-1 text-faint hover:text-white hover:bg-white/10 transition"
            title={t("scenarios.renameScenario")} aria-label={t("scenarios.renameScenario")}>
            <Pencil size={11} />
          </button>
        )}
      </span>
    );
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5 min-w-0">
      <input ref={field} type="text" value={draft} maxLength={255} disabled={save.busy}
        aria-label={t("scenarios.renameLabel")} aria-invalid={empty || undefined}
        onClick={(e) => e.stopPropagation()}
        onChange={(e) => { setDraft(e.target.value); setEmpty(false); }}
        onKeyDown={(e) => {
          if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); submit(); }
          else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancel(); }
        }}
        className="min-w-[12rem] rounded-lg border border-white/15 bg-white/5 px-2 py-1 text-sm text-white focus:outline-none focus:border-brand-400 disabled:opacity-60" />
      <button type="button" disabled={save.busy} onClick={(e) => { e.stopPropagation(); submit(); }}
        className="rounded-lg border border-brand-500/30 bg-brand-500/10 p-1 text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
        title={t("scenarios.renameSave")} aria-label={t("scenarios.renameSave")}>
        <Check size={12} />
      </button>
      <button type="button" disabled={save.busy} onClick={(e) => { e.stopPropagation(); cancel(); }}
        className="rounded-lg border border-white/10 p-1 text-faint hover:text-white transition disabled:opacity-50"
        title={t("common.cancel")} aria-label={t("common.cancel")}>
        <X size={12} />
      </button>
      {empty && <span role="alert" className="text-[11px] text-rose-300">{t("scenarios.renameEmpty")}</span>}
      <ActionError error={save.error} />
    </span>
  );
}
