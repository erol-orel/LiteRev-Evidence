import React from "react";
import { Download, Loader2 } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { downloadUrl, errorText, extractionItemExportUrl, type ItemExportWhich } from "../lib/api";
import type { CoverageKey } from "../lib/extraction";

type Choice = [ItemExportWhich, "xlsx" | "csv"];

/** One item: the papers that report it or not, each in both formats, and every extracted paper
 *  with its Y/N. Every item: one sheet per item, or one table. */
const ONE_ITEM: Choice[] = [["reports", "xlsx"], ["reports", "csv"], ["missing", "xlsx"], ["missing", "csv"],
                            ["both", "xlsx"], ["both", "csv"]];
const ALL_ITEMS: Choice[] = [["reports", "xlsx"], ["missing", "xlsx"], ["both", "xlsx"], ["both", "csv"]];

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** The locale key of a choice: `reportsXlsx`, `missingCsv`, `allBothXlsx`... */
function optionKey(all: boolean, which: ItemExportWhich, format: "xlsx" | "csv"): string {
  return `${all ? `all${cap(which)}` : which}${cap(format)}`;
}

/** The export of a card of "What the papers report", or of every card at once (`item="all"`).
 *  The server writes the file over every relevant extracted paper, never the page on screen,
 *  with the ID each paper carries in the app and in every other export. */
export function ItemExportMenu({ scenarioId, item, itemLabel, compact = false }: {
  scenarioId: string;
  item: CoverageKey | "all";
  itemLabel?: string;
  compact?: boolean;
}) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.extraction.itemExport.${k}`);
  const [busy, setBusy] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);
  const all = item === "all";
  const title = all ? T("allTitle") : T("menu").replace("{item}", itemLabel ?? item);
  const go = async (value: string) => {
    const [which, format] = value.split(":") as Choice;
    setBusy(true);
    setError(null);
    try {
      await downloadUrl(extractionItemExportUrl(scenarioId, item, which, format), `extraction_${item}_${which}.${format}`);
    } catch (e) {
      setError(errorText(e, T("failed")));
    } finally {
      setBusy(false);
    }
  };
  return (
    <span className="flex flex-wrap items-center gap-1.5" title={`${title}. ${T("hint")}`}>
      {busy ? <Loader2 size={11} className="animate-spin text-brand-300" /> : <Download size={11} className="text-brand-300" />}
      <select value="" disabled={busy} aria-label={title}
        onChange={(e) => { if (e.target.value) void go(e.target.value); }}
        className={`max-w-full rounded-lg border border-brand-500/30 bg-brand-500/10 px-1.5 text-brand-300 focus:outline-none disabled:opacity-40 ${
          compact ? "py-0.5 text-[9px]" : "py-1 text-[10px]"}`}>
        <option value="">{busy ? T("exporting") : all ? T("allPlaceholder") : T("placeholder")}</option>
        {(all ? ALL_ITEMS : ONE_ITEM).map(([which, format]) => (
          <option key={`${which}:${format}`} value={`${which}:${format}`}>{T(optionKey(all, which, format))}</option>
        ))}
      </select>
      {error && <span role="alert" className="text-[10px] text-rose-300">{error}</span>}
    </span>
  );
}
