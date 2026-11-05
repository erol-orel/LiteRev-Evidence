import React from "react";
import { useI18n } from "../i18n/LanguageProvider";
import { articleRef } from "../lib/articleId";

/** How long "Copied" stays in place of the ID. */
const COPIED_MS = 1500;

/** The text on the clipboard: the asynchronous API where the page may use it, the old copy
 *  command otherwise (a page served over plain http has no `navigator.clipboard`). */
async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* refused: try the old way */ }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const done = document.execCommand?.("copy") ?? false;
    area.remove();
    return done;
  } catch {
    return false;
  }
}

/** The article's LiteRev ID (`LR12345`), the value of the ID column of every LiteRev export,
 *  in a small monospace chip. A click copies it and says so for a moment; the click stays on
 *  the chip, so a row that opens on a click does not open. */
export function ArticleIdChip({ id, className = "" }: { id: number | string | null | undefined; className?: string }) {
  const { t } = useI18n();
  const [state, setState] = React.useState<"idle" | "copied" | "failed">("idle");
  const timer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  React.useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);
  const ref = articleRef(id);
  if (!ref) return null;
  const copy = async (e: React.MouseEvent) => {
    e.stopPropagation();
    e.preventDefault();
    const ok = await copyText(ref);
    setState(ok ? "copied" : "failed");
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => setState("idle"), COPIED_MS);
  };
  return (
    <button type="button" onClick={copy} data-article-id={ref}
      title={t("articleId.copyHint").replace("{id}", ref)}
      aria-label={t("articleId.copyLabel").replace("{id}", ref)}
      className={`inline-flex shrink-0 items-center rounded border border-white/10 bg-white/5 px-1 py-px font-mono text-[9px] leading-4 text-white/60 hover:border-brand-500/40 hover:text-brand-300 transition ${className}`}>
      <span aria-live="polite">
        {state === "copied" ? t("articleId.copied") : state === "failed" ? t("articleId.copyFailed") : ref}
      </span>
    </button>
  );
}
