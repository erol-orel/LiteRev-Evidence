// The full text a reviewer supplies for one record: its PDF, or a link to it
// (api/fulltext_supply.py). Opened on demand: what LiteRev holds is asked then.
import React from "react";
import { FileUp } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { tOr } from "../../../i18n/tOr";
import { whyNoText } from "../../../lib/whyNoText";
import { useAction } from "../../../lib/useAction";
import {
  errorText, fetchArticleFullTextState, supplyArticleFullText,
  type FullTextState, type FullTextSupplied,
} from "../../../lib/api";

export function FullTextSupply({ scenarioId, articleId, onStored }: {
  scenarioId: string; articleId: number; onStored?: () => void;
}) {
  const { t } = useI18n();
  const s = (k: string) => t(`scenarioDetail.supplyText.${k}`);
  const [open, setOpen] = React.useState(false);
  const [stored, setStored] = React.useState<FullTextSupplied | null>(null);
  return (
    <div className="space-y-2">
      <button type="button" aria-expanded={open} onClick={() => { setOpen(o => !o); setStored(null); }}
        className="inline-flex items-center gap-1 text-[11px] text-brand-300 underline underline-offset-2 hover:text-brand-200">
        <FileUp size={11} aria-hidden="true" /> {s(open ? "close" : "open")}
      </button>
      {!open && stored && (
        <p role="status" className="text-[11px] text-brand-300">{s(stored.reread_offered ? "storedReread" : "stored")}</p>
      )}
      {open && (
        <SupplyForm scenarioId={scenarioId} articleId={articleId}
          onStored={r => { setStored(r); setOpen(false); onStored?.(); }} />
      )}
    </div>
  );
}

/** Mounted once opened: a closed button costs its row nothing. */
function SupplyForm({ scenarioId, articleId, onStored }: {
  scenarioId: string; articleId: number; onStored: (r: FullTextSupplied) => void;
}) {
  const { t } = useI18n();
  const s = (k: string) => t(`scenarioDetail.supplyText.${k}`);
  const id = React.useId();
  const [state, setState] = React.useState<FullTextState | null>(null);
  const [loadError, setLoadError] = React.useState<string | null>(null);
  const [file, setFile] = React.useState<File | null>(null);
  const [url, setUrl] = React.useState("");
  const [answer, setAnswer] = React.useState<FullTextSupplied | null>(null);
  React.useEffect(() => {
    let live = true;
    fetchArticleFullTextState(scenarioId, articleId)
      .then(r => { if (live) { setState(r); setLoadError(null); } })
      .catch(e => { if (live) setLoadError(errorText(e)); });
    return () => { live = false; };
  }, [scenarioId, articleId]);
  const send = useAction(async (confirmed: boolean) => {
    setAnswer(null);
    const r = await supplyArticleFullText(scenarioId, articleId,
      { file, url: file ? "" : url.trim(), replace: state?.held === true, confirmed });
    if (r.stored) onStored(r);
    else setAnswer(r);
  });
  const ready = (file !== null || url.trim() !== "") && !send.busy;
  const locked = state !== null && !state.can_supply && !state.can_replace;
  const changed = () => { setAnswer(null); send.clear(); };
  const field = "w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/80";
  return (
    <div className="space-y-2">
      {loadError && <p role="alert" className="text-[11px] text-rose-300">{loadError}</p>}
      {!state && !loadError && <p className="text-[11px] text-muted">{s("loading")}</p>}
      {state && (
        <div className="space-y-2 rounded-lg border border-white/10 p-3">
          <p className="text-[11px] text-white/75">
            {state.held ? s("held") : whyNoText(t, state) ?? s("notLooked")}
          </p>
          {locked ? <p className="text-[11px] text-gold-300">{s("locked")}</p> : (
            <>
              {state.shared && <p className="text-[11px] text-gold-300">{s("shared")}</p>}
              {state.can_replace && <p className="text-[11px] text-gold-300">{s("replaceHint")}</p>}
              <div>
                <label htmlFor={`${id}-file`} className="block text-[11px] text-muted">{s("file")}</label>
                <input id={`${id}-file`} type="file" accept=".pdf,application/pdf" className={field}
                  onChange={e => { setFile(e.target.files?.[0] ?? null); changed(); }} />
              </div>
              {!file && (
                <div>
                  <label htmlFor={`${id}-url`} className="block text-[11px] text-muted">{s("link")}</label>
                  <input id={`${id}-url`} type="url" value={url} maxLength={2000} placeholder="https://" className={field}
                    onChange={e => { setUrl(e.target.value); changed(); }} />
                </div>
              )}
              {answer?.to_confirm ? (
                <div role="alert" className="space-y-2">
                  <p className="text-[11px] text-gold-300">
                    {s("confirm").replace("{why}", tOr(t, `scenarioDetail.supplyText.doubt.${answer.to_confirm}`, s("doubt.not_the_paper")))}
                  </p>
                  <button type="button" disabled={!ready} onClick={() => void send.run(true)}
                    className="rounded-lg border border-gold-500/30 bg-gold-500/10 px-3 py-1.5 text-[11px] text-gold-300 hover:bg-gold-500/20 disabled:opacity-50">
                    {s("confirmButton")}
                  </button>
                </div>
              ) : (
                <button type="button" disabled={!ready} onClick={() => void send.run(false)}
                  className="rounded-lg border border-brand-500/30 bg-brand-500/15 px-3 py-1.5 text-[11px] text-brand-300 hover:bg-brand-500/25 disabled:opacity-50">
                  {s(send.busy ? "sending" : state.held ? "replace" : "send")}
                </button>
              )}
              {send.error && <p role="alert" className="text-[11px] text-rose-300">{send.error}</p>}
            </>
          )}
        </div>
      )}
    </div>
  );
}
