import { Eye, KeyRound, ShieldCheck } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { useKeyAccess } from "../lib/access";

/** The header's key button: which of the three kinds of key is in hand (master, a user's, a
 *  read-only one), read from the server (lib/access.ts), and a click that removes it from this
 *  device. It said "Access key" for every key, and its "Read-only" branch could never show: it
 *  meant "no key", which the access key screen never lets into the app. */
export function AccessKeyButton({ onRemove }: { onRemove: () => void }) {
  const { t } = useI18n();
  const { role } = useKeyAccess();
  const readOnly = role === "read_only";
  const label = role === "master" ? t("header.masterKey")
    : readOnly ? t("header.readOnly")
      : t("header.adminKeyActive");
  return (
    <button
      type="button"
      onClick={onRemove}
      title={readOnly ? t("header.readOnlyTooltip") : t("header.adminKeyActiveTooltip")}
      data-role={role ?? undefined}
      className={`flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-medium transition ${
        readOnly
          ? "border-white/10 bg-white/5 text-white/60 hover:text-white hover:bg-white/10"
          : "border-brand-500/40 bg-brand-700/30 text-brand-200 hover:bg-brand-700/50"
      }`}
    >
      {role === "master" ? <ShieldCheck size={13} /> : readOnly ? <Eye size={13} /> : <KeyRound size={13} />}
      {label}
    </button>
  );
}
