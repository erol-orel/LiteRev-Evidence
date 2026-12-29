// The PRISMA 2020 flow of the review's update: a frozen version against the review of now
// (api/prisma_update.py). The boxes and their lines are the server's, the very ones the exported
// file draws: nothing is counted or worded here.
import { useEffect, useState } from "react";
import { Loader2 } from "lucide-react";
import { useI18n } from "../../i18n/LanguageProvider";
import {
  errorText, fetchPrismaUpdate, prismaUpdateExportUrl, type PrismaFlowLine, type PrismaUpdate as Update,
} from "../../lib/api";
import { ExportButton } from "../ExportButton";
import { ErrorBox } from "./shared";

const INDENT = ["", "pl-3", "pl-6"];

function Box({ lines, side = false }: { lines: PrismaFlowLine[]; side?: boolean }) {
  const { lang } = useI18n();
  return (
    <div className={`rounded-xl border border-white/10 px-3 py-2 space-y-0.5 ${side ? "bg-white/[0.03]" : "bg-white/5"}`}>
      {lines.map((ln, i) => (
        <p key={i} className={`flex justify-between gap-3 ${INDENT[ln.level] ?? "pl-6"} ${ln.bold ? "font-semibold text-white" : "text-white/70"}`}>
          <span>{ln.text}</span>
          {ln.n != null && <span className="font-mono tabular-nums">{ln.n.toLocaleString(lang)}</span>}
        </p>
      ))}
    </div>
  );
}

export function PrismaUpdate({ scenarioId, versionId }: { scenarioId: string; versionId: number }) {
  const { t, lang } = useI18n();
  const [data, setData] = useState<Update | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    setData(null);
    setError(null);
    fetchPrismaUpdate(scenarioId, versionId, lang).then(
      (d) => { if (live) setData(d); },
      (e) => { if (live) setError(errorText(e)); });
    return () => { live = false; };
  }, [scenarioId, versionId, lang]);
  if (error) return <ErrorBox message={error} />;
  if (!data) return <Loader2 size={12} className="animate-spin text-muted" />;
  return (
    <div className="space-y-2 pt-2 text-[11px]" data-testid="prisma-update">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h5 className="text-xs font-semibold text-white">{data.flow.title}</h5>
        <div className="flex flex-wrap items-center gap-2">
          {(["svg", "png", "docx"] as const).map((f) => (
            <ExportButton key={f} href={prismaUpdateExportUrl(scenarioId, versionId, f, lang)}
              label={t(f === "svg" ? "scenarioDetail.prisma.exportSvg"
                : f === "png" ? "scenarioDetail.prisma.exportPng" : "scenarioDetail.prisma.exportDocx")} />
          ))}
        </div>
      </div>
      <ol className="space-y-2">
        {data.flow.stages.map((s, i) => (
          <li key={i} className="space-y-1">
            <p className="text-[10px] font-semibold uppercase tracking-wide text-muted">{s.label}</p>
            <div className="grid items-start gap-2 md:grid-cols-2">
              <Box lines={s.main} />
              {s.side.length > 0 && <Box lines={s.side} side />}
            </div>
          </li>
        ))}
      </ol>
      {data.flow.notes.map((n) => <p key={n} className="text-muted">{n}</p>)}
    </div>
  );
}
