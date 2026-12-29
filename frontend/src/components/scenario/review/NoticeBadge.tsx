// Retracted, under an expression of concern, corrected: what was published against an article
// after it (api/notices.py), with a link to the notice. It informs; a reviewer decides.
import { AlertTriangle } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { DATE, formatDate } from "../../../lib/formatDate";
import type { ArticleNotice } from "../../../lib/api";

const TONE: Record<ArticleNotice["kind"], string> = {
  retracted: "bg-rose-500/15 border-rose-500/40 text-rose-300",
  concern: "bg-gold-500/10 border-gold-500/30 text-gold-300",
  corrected: "bg-white/5 border-white/15 text-white/60",
};

export function NoticeBadge({ notice }: { notice?: ArticleNotice | null }) {
  const { t, lang } = useI18n();
  if (!notice) return null;
  const tone = `inline-flex w-fit items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${TONE[notice.kind]}`;
  const label = (
    <>
      {notice.kind !== "corrected" && <AlertTriangle size={10} aria-hidden="true" />}
      {t(`scenarioDetail.notices.kind.${notice.kind}`)}{notice.date ? ` · ${formatDate(notice.date, lang, DATE)}` : ""}
    </>
  );
  return notice.doi ? (
    <a href={`https://doi.org/${encodeURI(notice.doi)}`} target="_blank" rel="noopener noreferrer"
      title={t("scenarioDetail.notices.open")} onClick={e => e.stopPropagation()} className={`${tone} hover:underline`}>
      {label}
    </a>
  ) : <span className={tone}>{label}</span>;
}
