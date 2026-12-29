// The full-text stage: the records retained at title and abstract, read in full. By two
// reviewers, who vote again (queue, conflicts, kappa), or, while the review has no second seat,
// by one, whose decision counts at once and can be corrected or withdrawn
// (api/fulltext_stage.py).
import React from "react";
import { ExternalLink, FileText } from "lucide-react";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  errorText, fetchDocumentDetail, fetchFullTextConflicts, fetchFullTextKappa, fetchFullTextQueue,
  FULLTEXT_REASONS, resolveFullTextConflict, submitFullTextVote,
  type FullTextConflict, type FullTextKappa, type FullTextQueue, type FullTextQueueItem, type FullTextReason,
} from "../../../lib/api";
import { actorLabel } from "../../../lib/actor";
import { useIsScenarioOwner } from "../../../lib/access";
import { whyNoText } from "../../../lib/whyNoText";
import { NoticeBadge } from "./NoticeBadge";
import { FullTextSupply } from "./FullTextSupply";

const PUBMED = "https://pubmed.ncbi.nlm.nih.gov/";
const PMC = "https://www.ncbi.nlm.nih.gov/pmc/articles/";

/** A reason from the closed list, and its text for "other": what an exclusion must give. */
function ReasonPicker({ busy, confirmLabel, onConfirm, onCancel }: {
  busy: boolean;
  confirmLabel: string;
  onConfirm: (reason: FullTextReason, text?: string) => void;
  onCancel: () => void;
}) {
  const { t } = useI18n();
  const [reason, setReason] = React.useState<FullTextReason | "">("");
  const [other, setOther] = React.useState("");
  const ready = reason !== "" && (reason !== "other" || other.trim() !== "");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <select value={reason} aria-label={t("scenarioDetail.fullText.reasonLabel")}
        onChange={e => setReason(e.target.value as FullTextReason | "")}
        className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[10px] text-white/80 focus:outline-none">
        <option value="">{t("scenarioDetail.fullText.reasonPlaceholder")}</option>
        {FULLTEXT_REASONS.map(r => <option key={r} value={r}>{t(`scenarioDetail.fullText.reasons.${r}`)}</option>)}
      </select>
      {reason === "other" && (
        <input value={other} onChange={e => setOther(e.target.value)} maxLength={500}
          aria-label={t("scenarioDetail.fullText.otherText")} placeholder={t("scenarioDetail.fullText.otherText")}
          className="min-w-[12rem] flex-1 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[10px] text-white/80 focus:outline-none" />
      )}
      <button type="button" disabled={busy || !ready}
        onClick={() => reason && onConfirm(reason, reason === "other" ? other.trim() : undefined)}
        className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-2 py-1 text-[10px] text-rose-300 hover:bg-rose-500/20 disabled:opacity-40">
        {confirmLabel}
      </button>
      <button type="button" onClick={onCancel} className="text-[10px] text-faint hover:text-white/80">
        {t("scenarioDetail.fullText.cancel")}
      </button>
    </div>
  );
}

/** The full text LiteRev holds, read in the panel; the links say where else to read it. */
function FullTextLinks({ item, scenarioId, onSupplied }: {
  item: FullTextQueueItem; scenarioId: string; onSupplied: () => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = React.useState(false);
  const [text, setText] = React.useState<string | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const toggle = () => {
    setOpen(o => !o);
    if (text !== null || error) return;
    fetchDocumentDetail(item.id)
      .then(d => setText(d.chunks.filter(c => c.chunkType === "fulltext_section").map(c => c.content).join("\n\n")))
      .catch(e => setError(errorText(e)));
  };
  const doi = (item.doi ?? "").replace(/^https?:\/\/(dx\.)?doi\.org\//i, "");
  const links = [
    item.oa_url ? { key: "oa", href: item.oa_url, label: t("scenarioDetail.fullText.openAccess") } : null,
    doi ? { key: "doi", href: `https://doi.org/${doi}`, label: t("scenarioDetail.fullText.doi") } : null,
    item.pmcid ? { key: "pmc", href: `${PMC}${item.pmcid}/`, label: t("scenarioDetail.fullText.pmc") } : null,
    item.pmid ? { key: "pubmed", href: `${PUBMED}${item.pmid}/`, label: t("scenarioDetail.fullText.pubmed") } : null,
  ].filter((l): l is { key: string; href: string; label: string } => l !== null);
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-3 text-[10px]">
        {item.fulltext_held && (
          <button type="button" onClick={toggle} aria-expanded={open}
            className="inline-flex items-center gap-1 text-brand-300 underline hover:text-brand-200">
            <FileText size={10} />
            {open ? t("scenarioDetail.fullText.hideHeld") : t("scenarioDetail.fullText.readHeld")}
          </button>
        )}
        {links.map(l => (
          <a key={l.key} href={l.href} target="_blank" rel="noreferrer"
            className="inline-flex items-center gap-1 text-brand-300/90 underline hover:text-brand-200">
            <ExternalLink size={10} />{l.label}
          </a>
        ))}
      </div>
      {!item.fulltext_held && (
        <p className="text-[10px] text-muted">
          {whyNoText(t, { outcome: item.fulltext_outcome ?? null, refused_reason: item.fulltext_refused_reason ?? null })
            ?? t("scenarioDetail.fullText.noHeldText")}
        </p>
      )}
      <FullTextSupply scenarioId={scenarioId} articleId={item.id}
        onStored={() => { setOpen(false); setText(null); setError(null); onSupplied(); }} />
      {open && (
        <div className="max-h-[360px] overflow-y-auto rounded-lg border border-white/5 bg-white/2 p-2 text-[10px] leading-4 text-white/65 whitespace-pre-line">
          {error ?? text ?? t("scenarioDetail.fullText.loadingText")}
        </div>
      )}
    </div>
  );
}

export function FullTextStage({ scenarioId, reviewerCode, onDecided, onDoubleBlind }: {
  scenarioId: string;
  reviewerCode: string;
  /** A decision was written: the page's counts are read again. */
  onDecided?: () => void;
  /** Where a reviewer registers their code, when the stage is shown outside the double blind. */
  onDoubleBlind?: () => void;
}) {
  const { t } = useI18n();
  const [kappa, setKappa] = React.useState<FullTextKappa | null>(null);
  const [conflicts, setConflicts] = React.useState<FullTextConflict[]>([]);
  const [queue, setQueue] = React.useState<FullTextQueue | null>(null);
  const [busy, setBusy] = React.useState<number | null>(null);
  // The record whose exclusion (or arbitration as an exclusion) asks for its reason.
  const [excluding, setExcluding] = React.useState<{ id: number; arbitration: boolean } | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  // The note a lone reviewer writes beside their next decision on a record.
  const [notes, setNotes] = React.useState<Record<number, string>>({});
  const [correcting, setCorrecting] = React.useState<number | null>(null);
  const alone = kappa?.one_reviewer === true;
  // The owner arbitrates, and corrects what two votes decided; a reviewer does not read the
  // other's vote (the server refuses it).
  const owner = useIsScenarioOwner();

  const reload = React.useCallback(() => {
    // The stage says first whether one reviewer decides: their queue takes no code.
    fetchFullTextKappa(scenarioId).then(k => Promise.all([
      k,
      owner ? fetchFullTextConflicts(scenarioId) : [],
      k.one_reviewer ? fetchFullTextQueue(scenarioId, "")
        : reviewerCode ? fetchFullTextQueue(scenarioId, reviewerCode).catch(() => null) : null,
    ])).then(([k, c, q]) => { setKappa(k); setConflicts(c); setQueue(q); })
      .catch(e => setError(errorText(e)));
  }, [scenarioId, reviewerCode, owner]);
  React.useEffect(() => { reload(); }, [reload]);

  const act = async (id: number, run: () => Promise<unknown>) => {
    setBusy(id); setError(null);
    try {
      await run();
      setExcluding(null);
      setCorrecting(null);
      setNotes(({ [id]: _said, ...rest }) => rest);
      reload();
      onDecided?.();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  const vote = (id: number, status: "included" | "excluded" | "undecided", reason?: FullTextReason, text?: string) =>
    act(id, () => submitFullTextVote(scenarioId, {
      article_id: id, status, reviewer_code: alone ? undefined : reviewerCode, reason, reason_text: text,
      notes: alone ? notes[id]?.trim() || undefined : undefined }));
  const arbitrate = (id: number, status: "included" | "excluded", reason?: FullTextReason, text?: string) =>
    act(id, () => resolveFullTextConflict(scenarioId, id, status, reason, text, notes[id]?.trim() || undefined));

  const reasonOf = (r: string | null) => {
    if (!r) return "";
    const [code, ...rest] = r.split(":");
    const label = (FULLTEXT_REASONS as readonly string[]).includes(code)
      ? t(`scenarioDetail.fullText.reasons.${code}`) : code;
    return rest.length ? `${label}: ${rest.join(":").trim()}` : label;
  };
  const counts = kappa?.counts;
  // What waits for the arbitration, then what two votes, or an arbitration, already decided.
  const open = conflicts.filter(c => c.final_status == null);
  const settled = conflicts.filter(c => c.final_status != null);
  const [showSettled, setShowSettled] = React.useState(false);
  const decided = (alone && queue?.decided) || [];
  const noteField = (id: number, stored = "") => (
    <input value={notes[id] ?? stored} maxLength={2000} aria-label={t("scenarioDetail.fullText.note")}
      placeholder={t("scenarioDetail.fullText.note")}
      onChange={e => { const said = e.target.value; setNotes(n => ({ ...n, [id]: said })); }}
      className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[10px] text-white/80 focus:outline-none" />
  );
  const choices = (id: number) => (excluding?.id === id && !excluding.arbitration ? (
    <ReasonPicker busy={busy === id} confirmLabel={t("scenarioDetail.fullText.confirmExclude")}
      onConfirm={(r, x) => vote(id, "excluded", r, x)} onCancel={() => setExcluding(null)} />
  ) : (
    <div className="flex gap-2">
      <button type="button" disabled={busy === id} onClick={() => vote(id, "included")}
        className="flex-1 rounded-lg border border-brand-500/30 bg-brand-500/15 py-1.5 text-[10px] text-brand-300 hover:bg-brand-500/25 disabled:opacity-50">
        {t("scenarioDetail.fullText.include")}
      </button>
      <button type="button" disabled={busy === id} onClick={() => setExcluding({ id, arbitration: false })}
        className="flex-1 rounded-lg border border-rose-500/20 bg-rose-500/10 py-1.5 text-[10px] text-rose-300 hover:bg-rose-500/20 disabled:opacity-50">
        {t("scenarioDetail.fullText.exclude")}
      </button>
    </div>
  ));

  const pair = (c: FullTextConflict) => (
      <div key={c.id} className={`rounded-xl border ${c.final_status ? "border-white/5 bg-white/2" : "border-gold-500/20 bg-gold-500/5"} p-3 space-y-2`}>
        <p className="text-xs font-semibold text-white/80 leading-4">{c.title}</p>
        {([1, 2] as const).map(i => {
          const status = i === 1 ? c.reviewer_1_status : c.reviewer_2_status;
          const code = i === 1 ? c.reviewer_1_code : c.reviewer_2_code;
          const by = actorLabel(t, i === 1 ? c.reviewer_1_by_name : c.reviewer_2_by_name);
          const reason = reasonOf(i === 1 ? c.reviewer_1_reason : c.reviewer_2_reason);
          return (
            <p key={i} className="text-[10px] text-white/50">
              R{i} {code ? <span className="font-mono text-muted">[{code}]</span> : null} :{" "}
              <span className={status === "included" ? "text-brand-300" : "text-rose-300"}>
                {t(`scenarioDetail.fullText.status.${status}`)}
              </span>
              {reason ? <span className="text-white/60"> · {reason}</span> : null}
              {by ? <span className="text-faint"> · {by}</span> : null}
            </p>
          );
        })}
        {c.final_status && (
          <p className="text-[10px] text-gold-300">
            {t(c.reviewer_1_status === c.reviewer_2_status && c.reviewer_1_status === c.final_status
              ? "scenarioDetail.fullText.agreedOn" : "scenarioDetail.fullText.arbitrated").replace("{status}",
              t(`scenarioDetail.fullText.status.${c.final_status}`)
              + (c.final_reason ? ` · ${reasonOf(c.final_reason)}` : "")
              + (c.final_notes ? ` · ${c.final_notes}` : ""))}
          </p>
        )}
        {c.final_status && correcting !== c.id ? (
          <button type="button" onClick={() => { setNotes(n => ({ ...n, [c.id]: c.final_notes ?? "" })); setCorrecting(c.id); }}
            className="text-[10px] text-brand-300 underline hover:text-brand-200">
            {t("scenarioDetail.fullText.correct")}
          </button>
        ) : excluding?.id === c.id && excluding.arbitration ? (
          <ReasonPicker busy={busy === c.id} confirmLabel={t("scenarioDetail.fullText.confirmExclude")}
            onConfirm={(r, x) => arbitrate(c.id, "excluded", r, x)} onCancel={() => setExcluding(null)} />
        ) : (
          <div className="space-y-2">{noteField(c.id, c.final_notes ?? "")}<div className="flex gap-2">
            <button type="button" disabled={busy === c.id} onClick={() => arbitrate(c.id, "included")}
              className="flex-1 rounded-lg border border-brand-500/30 bg-brand-500/20 py-1.5 text-[10px] text-brand-300 hover:bg-brand-500/30 disabled:opacity-50">
              {t("scenarioDetail.fullText.includeArbitration")}
            </button>
            <button type="button" disabled={busy === c.id} onClick={() => setExcluding({ id: c.id, arbitration: true })}
              className="flex-1 rounded-lg border border-rose-500/20 bg-rose-500/10 py-1.5 text-[10px] text-rose-300 hover:bg-rose-500/20 disabled:opacity-50">
              {t("scenarioDetail.fullText.excludeArbitration")}
            </button>
          </div></div>
        )}
      </div>
  );

  return (
    <div className="space-y-4">
      <p className="text-[10px] text-faint leading-relaxed">{t(alone ? "scenarioDetail.fullText.introAlone" : "scenarioDetail.fullText.intro")}</p>
      {error && <p role="alert" className="text-[10px] text-rose-300">{error}</p>}

      {kappa && (
        <div className="space-y-2">
          {/* The agreement of two reviewers: nothing to measure with one. */}
          {!alone && <><p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.fullText.kappaTitle")}</p>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              { label: t("scenarioDetail.doubleBlind.statEvaluated"), value: kappa.n_evaluated },
              { label: t("scenarioDetail.doubleBlind.statKappa"), value: kappa.kappa != null ? kappa.kappa.toFixed(3) : "N/A" },
              { label: t("scenarioDetail.doubleBlind.statAgreement"), value: kappa.po_observed != null ? `${Math.round(kappa.po_observed * 100)}%` : "N/A" },
              { label: t("scenarioDetail.doubleBlind.statConflicts"), value: kappa.conflicts },
            ].map(s => (
              <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
                <div className="text-xl font-bold text-white">{s.value}</div>
                <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
              </div>
            ))}
          </div></>}
          {counts && (
            <p className="text-[10px] text-white/55">
              {t("scenarioDetail.fullText.counts")
                .replace("{assessed}", counts.assessed.toLocaleString())
                .replace("{included}", counts.included.toLocaleString())
                .replace("{excluded}", counts.excluded.toLocaleString())
                .replace("{awaiting}", counts.awaiting.toLocaleString())}
            </p>
          )}
          {!alone && (counts?.decided_alone ?? 0) > 0 && (
            <p className="text-[10px] text-gold-300">
              {t("scenarioDetail.fullText.toConfirm").replace("{n}", (counts?.decided_alone ?? 0).toLocaleString())}
            </p>
          )}
          {!kappa.started && <p className="text-[10px] text-faint">{t("scenarioDetail.fullText.notStarted")}</p>}
        </div>
      )}

      {kappa && !alone && !reviewerCode ? (
        <p className="flex flex-wrap items-center gap-2 text-[10px] text-gold-300">
          {t("scenarioDetail.fullText.enterCodeFirst")}
          {onDoubleBlind && (
            <button type="button" onClick={onDoubleBlind} className="underline hover:text-white">
              {t("scenarioDetail.fullText.openDoubleBlind")}
            </button>
          )}
        </p>
      ) : queue && (
        <div className="space-y-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-brand-300">
            {t("scenarioDetail.fullText.toRead").replace("{remaining}", queue.remaining.toLocaleString())}
          </p>
          {queue.articles.length === 0 ? (
            <p className="text-[10px] text-faint">{t("scenarioDetail.fullText.queueEmpty")}</p>
          ) : (
            <div className="space-y-2 max-h-[560px] overflow-y-auto">
              {queue.articles.map(a => (
                <div key={a.id} className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2">
                  <p className="text-xs font-semibold text-white/80 leading-4">{a.title}</p>
                  <NoticeBadge notice={a.notice} />
                  <div className="flex gap-3 text-[9px] text-faint font-mono">
                    {a.year ? <span>{a.year}</span> : null}
                    {a.journal ? <span className="font-sans">{a.journal}</span> : null}
                  </div>
                  {a.abstract && <p className="text-[10px] text-white/55 leading-4 line-clamp-4">{a.abstract}</p>}
                  <FullTextLinks item={a} scenarioId={scenarioId} onSupplied={reload} />
                  {alone && noteField(a.id)}
                  {choices(a.id)}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {decided.length > 0 && (
        <div className="space-y-2" data-testid="fulltext-decided">
          <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">
            {t("scenarioDetail.fullText.decidedTitle").replace("{n}", decided.length.toLocaleString())}
          </p>
          <div className="space-y-2 max-h-[400px] overflow-y-auto">
            {decided.map(d => (
              <div key={d.id} className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2">
                <p className="text-xs font-semibold text-white/80 leading-4">{d.title}</p>
                <p className="text-[10px] text-white/55">
                  <span className={d.final_status === "included" ? "text-brand-300" : "text-rose-300"}>
                    {t(`scenarioDetail.fullText.status.${d.final_status}`)}
                  </span>
                  {d.final_reason ? ` · ${reasonOf(d.final_reason)}` : ""}
                  {d.final_notes ? ` · ${d.final_notes}` : ""}
                </p>
                {correcting === d.id ? (
                  <>{noteField(d.id, d.final_notes ?? "")}{choices(d.id)}</>
                ) : (
                  <div className="flex gap-3 text-[10px]">
                    <button type="button" className="text-brand-300 underline hover:text-brand-200"
                      onClick={() => { setNotes(n => ({ ...n, [d.id]: d.final_notes ?? "" })); setCorrecting(d.id); }}>
                      {t("scenarioDetail.fullText.correct")}
                    </button>
                    <button type="button" disabled={busy === d.id} onClick={() => vote(d.id, "undecided")}
                      className="text-white/60 underline hover:text-white disabled:opacity-50">
                      {t("scenarioDetail.fullText.undo")}
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {open.length > 0 && (
        <div className="space-y-2">
          <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">
            {t("scenarioDetail.fullText.conflictsTitle").replace("{n}", String(open.length))}
          </p>
          <div className="space-y-2 max-h-[400px] overflow-y-auto">{open.map(pair)}</div>
        </div>
      )}
      {!owner && (counts?.conflicts_open ?? 0) > 0 && (
        <p className="text-[11px] text-muted">
          {t("scenarioDetail.doubleBlind.conflictsWaitForOwner").replace("{n}", counts!.conflicts_open.toLocaleString())}
        </p>
      )}
      {settled.length > 0 && (
        <div className="space-y-2">
          <button type="button" aria-expanded={showSettled} onClick={() => setShowSettled(v => !v)}
            className="text-[10px] font-bold uppercase tracking-wider text-white/60 underline hover:text-white">
            {t("scenarioDetail.fullText.settledTitle").replace("{n}", settled.length.toLocaleString())}
          </button>
          {showSettled && (
            <>
              <p className="text-[11px] text-muted">{t("scenarioDetail.fullText.settledHint")}</p>
              <div className="space-y-2 max-h-[400px] overflow-y-auto" data-testid="fulltext-settled">{settled.map(pair)}</div>
            </>
          )}
        </div>
      )}
    </div>
  );
}
