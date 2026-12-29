/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// Double-blind screening: the reviewers' queue, their decisions, the conflicts and the kappa.
import React from "react";
import { NoticeBadge } from "./NoticeBadge";
import { useI18n } from "../../../i18n/LanguageProvider";
import { DATE_TIME, formatDate } from "../../../lib/formatDate";
import { tOr } from "../../../i18n/tOr";
import { useCrossEncoderOn } from "../../../lib/crossEncoder";
import { ChevronDown, ChevronUp, Users, X } from "lucide-react";
import {
  errorText, patchScenarioSettings, fetchKappaStats, fetchDoubleBlindConflicts,
  fetchDoubleBlindQueue, learnedSuggestionsExportUrl, screeningDecisionsExportUrl, type DoubleBlindQueue,
  registerDoubleBlindReviewer, resolveDoubleBlindConflict, submitDoubleBlindDecision,
  changeDoubleBlindDecision, fetchMyDoubleBlindDecisions, releaseReviewerSeat, type KappaStats, type MyDecisions,
} from "../../../lib/api";
import { withQueued, withoutQueued } from "../../../lib/doubleBlindQueue";
import {
  clearReviewerIdentity, legacyReviewerCode, readReviewerIdentity, saveReviewerIdentity,
} from "../../../lib/reviewerIdentity";
import { actorLabel } from "../../../lib/actor";
import { useIsScenarioOwner } from "../../../lib/access";
import { KeyedDownloadLink } from "../../KeyedDownloadLink";
import { ArticleIdChip } from "../../ArticleIdChip";
import { LoadingSpinner, SectionHeader } from "../shared";
import { FullTextStage } from "./FullTextStage";

// ─── Section: Double-aveugle Screening + Kappa ────────────────────────────────

/** Taille de l'échantillon d'audit quand on l'allume, MIROIR de `AUDIT_SAMPLE_DEFAULT`
 *  dans api/double_blind.py. */
const AUDIT_SAMPLE_SIZE = 100;

/** Les motifs d'exclusion d'un screening, ceux qu'un PRISMA attend. Le motif voyage en
    texte, comme celui qu'un import Rayyan apporte, donc rien n'oblige à cette liste :
    elle évite d'écrire le même motif de dix façons. */
const EXCLUSION_REASONS = ["population", "exposure", "outcome", "design",
                           "setting", "language", "duplicate", "notRetrievable", "retracted"] as const;

const voteColour = (status: string) =>
  status === "included" ? "text-brand-300" : status === "excluded" ? "text-rose-300" : "text-gold-300";

/** Each reviewer's decisions as one file (CSV or XLSX): every vote side by side, the final
 *  decision and who made it, the kappa. Reviewers are coded, for a public deposit; no abstract. */
export function ReviewerDecisionsExport({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  return (
    <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 space-y-1">
      <div className="flex flex-wrap items-center gap-3">
        <p className="text-xs font-semibold text-white/70">{t("scenarioDetail.decisionsExport.title")}</p>
        {(["csv", "xlsx"] as const).map(f => (
          <KeyedDownloadLink key={f} href={screeningDecisionsExportUrl(scenarioId, f)}
            fallback={`screening-decisions.${f}`}
            className="text-[10px] font-semibold text-brand-300 underline hover:text-brand-200">
            {t(`scenarioDetail.corpus.exportFormats.${f}`)}
          </KeyedDownloadLink>
        ))}
      </div>
      <p className="text-[10px] text-faint">{t("scenarioDetail.decisionsExport.note")}</p>
    </div>
  );
}

export function DoubleBlindSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // Le score de rerank d'un article de la file, seulement cross-encoder allumé.
  const ceOn = useCrossEncoderOn();
  // The owner arbitrates and reads both votes; a reviewer does not (the server refuses it).
  const owner = useIsScenarioOwner();
  const [kappa, setKappa] = React.useState<KappaStats | null>(null);
  const [conflicts, setConflicts] = React.useState<any[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [submitting, setSubmitting] = React.useState<number|null>(null);
  // Le motif demandé pour CET article, et le motif libre en cours de frappe.
  const [reasonFor, setReasonFor] = React.useState<number|null>(null);
  const [otherReason, setOtherReason] = React.useState("");
  // L'historique de CE relecteur : ce qu'il a décidé, et de quoi revenir dessus.
  const [myDecisions, setMyDecisions] = React.useState<MyDecisions | null>(null);
  const [showDecisions, setShowDecisions] = React.useState(false);

  // Reviewer identity system
  // The screening stage shown: the title-and-abstract double blind, or the full-text stage
  // of the records it retained (api/fulltext_stage.py). Same reviewers, same codes.
  const [stage, setStage] = React.useState<"title_abstract" | "full_text">("title_abstract");
  // The code and the role are kept PER SCENARIO (lib/reviewerIdentity): the server gives
  // the role per scenario, and one global pair showed, on a second review, the role of the
  // first and an empty panel.
  const [reviewerCode, setReviewerCode] = React.useState<string>(() => readReviewerIdentity(scenarioId).code);
  const [reviewerRole, setReviewerRole] = React.useState<1|2|null>(() => readReviewerIdentity(scenarioId).role);
  const [codeInput, setCodeInput] = React.useState(() => readReviewerIdentity(scenarioId).code ? '' : legacyReviewerCode());
  const [codeError, setCodeError] = React.useState('');
  const [queue, setQueue] = React.useState<DoubleBlindQueue | null>(null);
  // Why the queue could not be read (a code not registered on THIS review, a seat that is
  // another member's): said, instead of an empty panel.
  const [queueError, setQueueError] = React.useState<string | null>(null);
  React.useEffect(() => {
    const id = readReviewerIdentity(scenarioId);
    setReviewerCode(id.code); setReviewerRole(id.role);
    setCodeInput(id.code ? '' : legacyReviewerCode()); setCodeError('');
  }, [scenarioId]);
  const [auditError, setAuditError] = React.useState<string | null>(null);
  const reviewer: 1|2 = reviewerRole ?? 1;
  // Le relecteur vote sur le résumé ENTIER, que le serveur envoie : il était coupé à
  // trois lignes sans moyen de le déplier. Replier reste possible, article par article.
  const [collapsedAbstracts, setCollapsedAbstracts] = React.useState<Set<number>>(new Set());
  const toggleAbstract = (id: number) => setCollapsedAbstracts(prev => {
    const next = new Set(prev);
    if (next.has(id)) next.delete(id); else next.add(id);
    return next;
  });

  // Le rôle est demandé AU SERVEUR, qui le tient par scénario. Il était calculé ici,
  // à partir d'un `sessionStorage` propre à l'onglet : deux relecteurs sur deux
  // machines, ce qui est la définition même du double aveugle, recevaient tous les deux
  // le rôle 1, et le second écrasait les décisions du premier.
  const handleCodeSubmit = async () => {
    const code = codeInput.trim().toUpperCase();
    if (!/^R-?\d{4}$/.test(code) && !/^\d{4}$/.test(code)) {
      setCodeError(t("scenarioDetail.doubleBlind.invalidCodeFormat"));
      return;
    }
    const normalized = code.startsWith('R-') ? code : `R-${code}`;
    try {
      const res = await registerDoubleBlindReviewer(scenarioId, normalized);
      saveReviewerIdentity(scenarioId, normalized, res.reviewer);
      setReviewerCode(normalized);
      setReviewerRole(res.reviewer);
      setCodeError('');
    } catch (e) {
      setCodeError(errorText(e, t("scenarioDetail.doubleBlind.invalidCodeFormat")));
    }
  };

  const handleResetCode = () => {
    clearReviewerIdentity(scenarioId);
    setReviewerCode('');
    setReviewerRole(null);
    setCodeInput('');
  };

  // The panel's reads. Only the first one shows the spinner: after a vote the panel, its
  // queue and its scroll position stay on screen, and the kappa, the conflicts and the
  // history are read again behind them (audit A8-15). The answer of the latest read wins,
  // and a read asked before a vote cannot bring the article voted on back into the queue.
  const readSeq = React.useRef(0);
  const reload = React.useCallback(() => {
    const mine = ++readSeq.current;
    let queueFailed: string | null = null;
    Promise.all([
      fetchKappaStats(scenarioId),
      owner ? fetchDoubleBlindConflicts(scenarioId) : [],
      // Le lot à juger : sans lui, le panneau n'offrait aucun moyen de voter, donc
      // aucun conflit ne pouvait apparaître et aucun kappa ne pouvait être calculé.
      reviewerCode ? fetchDoubleBlindQueue(scenarioId, reviewerCode)
        .catch((e) => { queueFailed = errorText(e); return null; })
        : null,
      reviewerCode ? fetchMyDoubleBlindDecisions(scenarioId, reviewerCode).catch(() => null) : null,
    ]).then(([k, c, q, d]) => {
      if (readSeq.current !== mine) return;
      setKappa(k); setConflicts(c); setQueue(q); setMyDecisions(d); setQueueError(queueFailed);
    })
      .catch(() => {})
      .finally(() => { if (readSeq.current === mine) setLoading(false); });
  }, [scenarioId, reviewerCode, owner]);

  React.useEffect(() => { reload(); }, [reload]);

  // The code kept here, registered on this review (a code kept before the identity was kept
  // per review, or a registry emptied since): the server answers its role, or why not.
  const registerHere = async () => {
    try {
      const res = await registerDoubleBlindReviewer(scenarioId, reviewerCode);
      saveReviewerIdentity(scenarioId, reviewerCode, res.reviewer);
      setReviewerRole(res.reviewer);
      setQueueError(null);
      reload();
    } catch (e) {
      setQueueError(errorText(e));
    }
  };

  // What a vote, a change or an arbitration has to say, said in the section: it was an
  // `alert()`, which stopped the page until dismissed and left nothing on screen after.
  const [notice, setNotice] = React.useState<{ error: boolean; text: string } | null>(null);

  // A vote takes the article out of the queue at once (the panel used to give way to a
  // spinner, and came back at the top of the queue); a refused vote puts it back where it was.
  const decide = async (articleId: number, status: "included"|"excluded"|"pending", reason?: string | null) => {
    if (!reviewerCode) { setNotice({ error: true, text: t("scenarioDetail.doubleBlind.enterCodeFirst") }); return; }
    const index = queue?.articles.findIndex(a => a.id === articleId) ?? -1;
    const voted = index >= 0 ? queue!.articles[index] : null;
    readSeq.current += 1;   // a read already on its way describes the queue before this vote
    if (voted) setQueue(q => (q ? withoutQueued(q, voted) : q));
    setSubmitting(articleId);
    setNotice(null);
    try {
      await submitDoubleBlindDecision(scenarioId, {
        article_id: articleId, status, reason: reason ?? undefined, reviewer_code: reviewerCode });
      reload();
    } catch (e) {
      if (voted) setQueue(q => (q ? withQueued(q, voted, index) : q));
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  // Revenir sur sa propre décision. Le serveur dit ce que cela annule (un arbitrage rendu
  // sur l'ancienne paire de votes), et on le répète à l'écran plutôt que de le taire.
  const changeDecision = async (
    articleId: number, status: "included"|"excluded"|"pending"|"undecided",
  ) => {
    if (!reviewerCode) { setNotice({ error: true, text: t("scenarioDetail.doubleBlind.enterCodeFirst") }); return; }
    setSubmitting(articleId);
    setNotice(null);
    try {
      const r = await changeDoubleBlindDecision(scenarioId, {
        article_id: articleId, status, reviewer_code: reviewerCode });
      if (r.arbitration_cleared) setNotice({ error: false, text: t("scenarioDetail.doubleBlind.arbitrationCleared") });
      reload();
    } catch (e) {
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  // Why the arbitrator decided so, by record: kept with the decision.
  const [notes, setNotes] = React.useState<Record<number, string>>({});
  const arbitrate = async (articleId: number, finalStatus: "included"|"excluded") => {
    setSubmitting(articleId);
    setNotice(null);
    try {
      await resolveDoubleBlindConflict(scenarioId, articleId, finalStatus, notes[articleId]?.trim() || undefined);
      reload();
    } catch (e) {
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setSubmitting(null);
    }
  };

  // The seat of a reviewer who left, freed for the next one, after a confirmation in place.
  const [releasing, setReleasing] = React.useState<1|2|null>(null);
  const release = async (seat: 1|2) => {
    setNotice(null);
    try {
      await releaseReviewerSeat(scenarioId, seat);
      reload();
    } catch (e) {
      setNotice({ error: true, text: errorText(e) });
    } finally {
      setReleasing(null);
    }
  };

  // Allumer ou éteindre l'échantillon d'audit : une option du scénario, enregistrée par
  // le serveur (clé d'écriture), le même échantillon pour les deux relecteurs.
  const toggleAudit = async (on: boolean) => {
    setAuditError(null);
    try {
      await patchScenarioSettings(scenarioId, { double_blind_below_sample: on ? AUDIT_SAMPLE_SIZE : 0 });
      reload();
    } catch {
      setAuditError(t("scenarioDetail.doubleBlind.auditToggleFailed"));
    }
  };

  if (loading) return <LoadingSpinner text={t("scenarioDetail.doubleBlind.loading")} />;

  const kappaColor = !kappa?.kappa ? 'text-muted'
    : kappa.kappa >= 0.61 ? 'text-brand-300'
    : kappa.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';
  const audit = kappa?.strata?.audit_sample ?? null;
  const auditSize = kappa?.audit_sample_size ?? 0;
  const auditColor = !audit?.kappa ? 'text-muted'
    : audit.kappa >= 0.61 ? 'text-brand-300'
    : audit.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';
  // Les suggestions du modèle, servies sous le seuil : leur kappa est à part, sinon leurs
  // paires tombaient dans le sous-ensemble pertinent, dont le libellé les exclut.
  const suggested = kappa?.strata?.suggested ?? null;
  const suggestedColor = !suggested?.kappa ? 'text-muted'
    : suggested.kappa >= 0.61 ? 'text-brand-300'
    : suggested.kappa >= 0.41 ? 'text-gold-400'
    : 'text-rose-300';

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Users size={14} className="text-brand-400" />}
        title={t("scenarioDetail.doubleBlind.title")}
        subtitle={t("scenarioDetail.doubleBlind.subtitle")}
      />

      {notice && (
        <div role={notice.error ? "alert" : "status"}
          className={`flex items-start justify-between gap-3 rounded-xl border px-3 py-2 text-[11px] leading-5 ${
            notice.error ? "border-rose-500/25 bg-rose-500/5 text-rose-300" : "border-gold-500/25 bg-gold-500/5 text-gold-300"
          }`}>
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label={t("common.close")}
            className="shrink-0 opacity-70 hover:opacity-100"><X size={12} /></button>
        </div>
      )}

      {/* Identification reviewer */}
      {!reviewerCode ? (
        <div className="rounded-2xl border border-white/10 bg-white/3 p-5 space-y-3">
          <p className="text-xs font-semibold text-white/70">{t("scenarioDetail.doubleBlind.reviewerIdentification")}</p>
          <p className="text-[10px] text-muted leading-relaxed">
            {t("scenarioDetail.doubleBlind.reviewerIdentificationHint")}
          </p>
          <div className="flex gap-2">
            <input
              type="text"
              value={codeInput}
              onChange={e => { setCodeInput(e.target.value); setCodeError(''); }}
              onKeyDown={e => e.key === 'Enter' && handleCodeSubmit()}
              placeholder={t("scenarioDetail.doubleBlind.codePlaceholder")}
              aria-label={t("scenarioDetail.doubleBlind.codePlaceholder")}
              maxLength={7}
              className="flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-white placeholder-faint focus:outline-none focus:border-brand-500/50"
            />
            <button onClick={handleCodeSubmit}
              className="rounded-xl bg-brand-500 hover:brightness-90 text-onsolid font-semibold px-4 py-2 text-xs transition">
              {t("scenarioDetail.doubleBlind.confirm")}
            </button>
          </div>
          {codeError && <p className="text-[10px] text-red-400">{codeError}</p>}
          <p className="text-[9px] text-faint italic">{t("scenarioDetail.doubleBlind.codeSavedLocally")}</p>
        </div>
      ) : (
        <div className="flex items-center justify-between gap-3 rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3">
          <div className="flex items-center gap-3">
            <div className="h-8 w-8 rounded-xl bg-brand-500/20 flex items-center justify-center">
              <span className="text-xs font-bold text-brand-300">R{reviewer}</span>
            </div>
            <div>
              <p className="text-xs font-semibold text-white/80">{t("scenarioDetail.doubleBlind.reviewerPrefix")} {reviewer} : <span className="font-mono text-brand-300">{reviewerCode}</span></p>
              <p className="text-[9px] text-faint">{t("scenarioDetail.doubleBlind.identitySaved")}</p>
            </div>
          </div>
          <button onClick={handleResetCode} className="text-[9px] text-faint hover:text-white/80 transition">{t("scenarioDetail.doubleBlind.change")}</button>
        </div>
      )}

      {(kappa?.seats?.length ?? 0) > 0 && (
        <ul className="space-y-1.5 rounded-2xl border border-white/8 bg-white/2 px-4 py-3" data-testid="seats"
          aria-label={t("scenarioDetail.doubleBlind.seats")}>
          {kappa!.seats!.map(s => (
            <li key={s.reviewer} className="flex flex-wrap items-center gap-2 text-[11px] text-white/75">
              <span className="font-semibold">{t("scenarioDetail.doubleBlind.reviewerPrefix")} {s.reviewer}</span>
              {s.released ? <span className="text-gold-300">{t("scenarioDetail.doubleBlind.seatFree")}</span> : (
                <>
                  <span className="font-mono text-muted">{s.reviewer_code}</span>
                  {actorLabel(t, s.held_by_name) && <span className="text-muted">{actorLabel(t, s.held_by_name)}</span>}
                  {releasing === s.reviewer ? (
                    <>
                      <span>{t("scenarioDetail.doubleBlind.seatReleaseConfirm")}</span>
                      <button type="button" onClick={() => void release(s.reviewer)} className="font-semibold text-rose-300 underline">
                        {t("scenarioDetail.doubleBlind.seatReleaseYes")}
                      </button>
                      <button type="button" onClick={() => setReleasing(null)} className="text-muted underline hover:text-white">
                        {t("scenarioDetail.fullText.cancel")}
                      </button>
                    </>
                  ) : (
                    <button type="button" onClick={() => setReleasing(s.reviewer)}
                      className="text-brand-300 underline underline-offset-2 hover:text-brand-200">
                      {t("scenarioDetail.doubleBlind.seatRelease")}
                    </button>
                  )}
                </>
              )}
            </li>
          ))}
        </ul>
      )}

      {/* The stage: title and abstract, or the full text of what they retained. */}
      <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t("scenarioDetail.fullText.stageSwitch")}>
        {(["title_abstract", "full_text"] as const).map(st => (
          <button key={st} type="button" aria-pressed={stage === st} onClick={() => setStage(st)}
            className={`rounded-full border px-3 py-1 text-[10px] font-semibold transition ${
              stage === st ? "border-brand-500/40 bg-brand-500/20 text-brand-200"
                           : "border-white/10 bg-white/5 text-white/55 hover:bg-white/10"}`}>
            {t(st === "full_text" ? "scenarioDetail.fullText.stageFullText" : "scenarioDetail.fullText.stageTitleAbstract")}
          </button>
        ))}
      </div>

      {/* The record of every decision, for the review's deposit: one file, reviewers coded. */}
      <ReviewerDecisionsExport scenarioId={scenarioId} />

      {stage === "full_text" ? <FullTextStage scenarioId={scenarioId} reviewerCode={reviewerCode} /> : (<>
      {/* Score Kappa. Les chiffres de tête sont ceux du sous-ensemble pertinent : ils
          ne mesurent l'accord que sur ce que la machine a retenu, et le panneau le dit. */}
      {kappa && (
        <div className="space-y-0.5">
          <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.doubleBlind.strataRelevant")}</p>
          <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataRelevantNote")}</p>
        </div>
      )}
      {kappa && (
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          {[
            {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: kappa.n_evaluated, color: 'text-white'},
            {label: t("scenarioDetail.doubleBlind.statKappa"), value: kappa.kappa != null ? kappa.kappa.toFixed(3) : 'N/A', color: kappaColor},
            {label: t("scenarioDetail.doubleBlind.statAgreement"), value: kappa.po_observed != null ? Math.round(kappa.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
            {label: t("scenarioDetail.doubleBlind.statConflicts"), value: kappa.conflicts, color: kappa.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
          ].map(s => (
            <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
              <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
              <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
            </div>
          ))}
        </div>
      )}
      {kappa?.kappa != null && (
        <div className="rounded-xl border border-white/5 bg-white/2 p-3 flex items-center gap-3">
          <div className={`text-sm font-bold ${kappaColor}`}>{kappa.kappa.toFixed(3)}</div>
          <div>
            <div className="text-xs font-semibold text-white/70">
              {kappa.interpretation_code
                ? tOr(t, `scenarioDetail.doubleBlind.kappaBands.${kappa.interpretation_code}`, kappa.interpretation)
                : kappa.interpretation}
            </div>
            <div className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.expectedByChance")} {Math.round((kappa.pe_expected || 0) * 100)}%</div>
          </div>
        </div>
      )}
      {(kappa?.maybes ?? 0) > 0 && (
        <p className="text-[11px] text-muted">
          {t("scenarioDetail.doubleBlind.maybesLeftOut").replace("{n}", kappa!.maybes!.toLocaleString())}
        </p>
      )}
      {(kappa?.arbitrated_by_a_voter ?? 0) > 0 && (
        <p className="text-[11px] text-gold-300" data-testid="voter-arbitrations">
          {t("scenarioDetail.doubleBlind.arbitratedByAVoter")
            .replace("{n}", kappa!.arbitrated_by_a_voter!.toLocaleString())
            .replace("{total}", (kappa!.arbitrated ?? 0).toLocaleString())}
        </p>
      )}
      {!owner && (kappa?.open_conflicts ?? 0) > 0 && (
        <p className="text-[11px] text-muted" data-testid="conflicts-wait">
          {t("scenarioDetail.doubleBlind.conflictsWaitForOwner").replace("{n}", kappa!.open_conflicts!.toLocaleString())}
        </p>
      )}
      {kappa?.n_evaluated === 0 && (audit?.n_evaluated ?? 0) === 0 && (suggested?.n_evaluated ?? 0) === 0 && (
        <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-3 text-xs text-gold-300">
          {t("scenarioDetail.doubleBlind.noEvaluationYet")}
        </div>
      )}
      {suggested && suggested.n_evaluated > 0 && (
        <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 space-y-2">
          <div className="space-y-0.5">
            <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">{t("scenarioDetail.doubleBlind.strataSuggested")}</p>
            <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataSuggestedNote")}</p>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
            {[
              {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: suggested.n_evaluated, color: 'text-white'},
              {label: t("scenarioDetail.doubleBlind.statKappa"), value: suggested.kappa != null ? suggested.kappa.toFixed(3) : 'N/A', color: suggestedColor},
              {label: t("scenarioDetail.doubleBlind.statAgreement"), value: suggested.po_observed != null ? Math.round(suggested.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
              {label: t("scenarioDetail.doubleBlind.statConflicts"), value: suggested.conflicts, color: suggested.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
            ].map(s => (
              <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
                <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
                <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* L'échantillon d'audit : des articles que la machine a ÉCARTÉS, jugés aussi par
          les deux relecteurs. Sans lui, l'exclusion automatique n'était jamais contrôlée.
          Son kappa est à part : il ne porte pas sur la même population. */}
      {kappa && (
        <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 space-y-2">
          <label className="flex items-start gap-2 text-xs text-white/70 cursor-pointer">
            <input type="checkbox" checked={auditSize > 0}
              onChange={e => toggleAudit(e.target.checked)}
              className="accent-brand-500 mt-0.5 shrink-0" />
            <span>
              {t("scenarioDetail.doubleBlind.auditToggle").replace("{n}", String(auditSize || AUDIT_SAMPLE_SIZE))}
              <span className="block text-[10px] text-faint">{t("scenarioDetail.doubleBlind.auditToggleHint")}</span>
            </span>
          </label>
          {auditError && <p className="text-[10px] text-rose-400">{auditError}</p>}
          {audit && (auditSize > 0 || audit.n_evaluated > 0) && (
            <div className="space-y-2">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">
                {t("scenarioDetail.doubleBlind.strataAudit").replace("{n}", String(auditSize || AUDIT_SAMPLE_SIZE))}
              </p>
              {audit.n_evaluated === 0 ? (
                <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.strataAuditEmpty")}</p>
              ) : (
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                  {[
                    {label: t("scenarioDetail.doubleBlind.statEvaluated"), value: audit.n_evaluated, color: 'text-white'},
                    {label: t("scenarioDetail.doubleBlind.statKappa"), value: audit.kappa != null ? audit.kappa.toFixed(3) : 'N/A', color: auditColor},
                    {label: t("scenarioDetail.doubleBlind.statAgreement"), value: audit.po_observed != null ? Math.round(audit.po_observed * 100) + '%' : 'N/A', color: 'text-brand-300'},
                    {label: t("scenarioDetail.doubleBlind.statConflicts"), value: audit.conflicts, color: audit.conflicts > 0 ? 'text-gold-400' : 'text-muted'},
                  ].map(s => (
                    <div key={s.label} className="rounded-2xl border border-white/5 bg-white/3 p-3 text-center">
                      <div className={`text-xl font-bold ${s.color}`}>{s.value}</div>
                      <div className="text-[10px] text-faint mt-0.5">{s.label}</div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* ── Le lot à juger ──────────────────────────────────────────────────
          Il n'existait aucun moyen de voter : les deux seuls boutons du panneau
          étaient ceux d'arbitrage, et la liste des conflits ne se remplit que si les
          deux relecteurs ont voté. Le kappa affiché ne pouvait donc jamais exister. */}
      {reviewerCode && !queue && queueError && (
        <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-gold-500/25 bg-gold-500/5 px-3 py-2 text-[11px] leading-5 text-gold-300">
          <span>{queueError}</span>
          <button type="button" onClick={registerHere}
            className="shrink-0 rounded-lg border border-brand-500/30 bg-brand-500/15 px-3 py-1 text-[10px] font-semibold text-brand-300 hover:bg-brand-500/25 transition">
            {t("scenarioDetail.doubleBlind.registerHere").replace("{code}", reviewerCode)}
          </button>
        </div>
      )}
      {reviewerCode && queue && (
        <div className="space-y-3">
          <p className="text-[10px] font-bold uppercase tracking-wider text-brand-300">
            {t("scenarioDetail.doubleBlind.toScreen")
              .replace("{remaining}", queue.remaining.toLocaleString())}
            {(queue.remaining_audit ?? 0) > 0 && (
              <span className="ml-1 normal-case font-normal text-gold-300/80">
                ({t("scenarioDetail.doubleBlind.toScreenSplit")
                  .replace("{audit}", (queue.remaining_audit ?? 0).toLocaleString())})
              </span>
            )}
          </p>
          {/* Le lot apprend des décisions (api/learning.py) : dès que le scénario porte
              assez d'inclusions et d'exclusions, un modèle entraîné sur SES décisions
              ordonne la liste, dit ce qu'il attend encore, et désigne les articles sous
              le seuil qu'il inclurait. */}
          {queue.learning && (
            <div className="rounded-xl border border-brand-500/15 bg-brand-500/5 px-3 py-2 text-[10px] text-white/60 space-y-1">
              <p className="font-semibold text-brand-300/90">{t("scenarioDetail.doubleBlind.learningTitle")}</p>
              {queue.learning.trained ? (
                <>
                  {/* Ce qu'un relecteur fait de ce panneau : savoir quoi lire d'abord,
                      et de quel côté du seuil cela vient. Le reste (l'espérance du
                      nombre d'inclusions, la somme des probabilités) disait vrai et ne
                      servait à rien : deux nombres du même modèle, lus côte à côte, se
                      contredisaient à l'oeil. */}
                  <p>
                    {t("scenarioDetail.doubleBlind.learningToReadFirst")
                      .replace("{n}", ((queue.learning.above_threshold_suggested ?? 0)
                        + (queue.learning.below_threshold_suggested ?? 0)).toLocaleString())
                      .replace("{above}", (queue.learning.above_threshold_suggested ?? 0).toLocaleString())
                      .replace("{below}", (queue.learning.below_threshold_suggested ?? 0).toLocaleString())}
                  </p>
                  <p className="text-muted">
                    {t("scenarioDetail.doubleBlind.learningTrainedShort")
                      .replace("{included}", String(queue.learning.n_included))
                      .replace("{excluded}", String(queue.learning.n_excluded))}
                    {queue.learning.cv_auc != null
                      ? " " + t("scenarioDetail.doubleBlind.learningAuc")
                          .replace("{auc}", queue.learning.cv_auc.toFixed(2))
                      : ""}
                  </p>
                  <KeyedDownloadLink href={learnedSuggestionsExportUrl(scenarioId)}
                     className="inline-flex items-center gap-1 text-gold-300/90 underline hover:text-gold-200">
                    {t("scenarioDetail.doubleBlind.learningDownloadAll")}
                  </KeyedDownloadLink>
                </>
              ) : (
                <p>
                  {t("scenarioDetail.doubleBlind.learningNotYet")
                    .replace(/\{min\}/g, String(queue.learning.min_per_class ?? 3))
                    .replace("{included}", String(queue.learning.n_included))
                    .replace("{excluded}", String(queue.learning.n_excluded))}
                </p>
              )}
            </div>
          )}
          {queue.articles.length === 0 ? (
            <p className="text-[10px] text-faint">{t("scenarioDetail.doubleBlind.queueEmpty")}</p>
          ) : (
            <div className="space-y-2 max-h-[400px] overflow-y-auto">
              {queue.articles.map(art => (
                <div key={art.id} className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-2">
                  <p className="text-xs font-semibold text-white/80 leading-4">{art.title}</p>
                  <NoticeBadge notice={art.notice} />
                  <p className={`text-[10px] text-white/55 leading-4 whitespace-pre-line ${collapsedAbstracts.has(art.id) ? "line-clamp-3" : ""}`}>{art.abstract}</p>
                  {(art.abstract ?? "").length > 240 && (
                    <button type="button" onClick={() => toggleAbstract(art.id)}
                      className="flex items-center gap-1 text-[10px] text-brand-300/80 hover:text-brand-300">
                      {collapsedAbstracts.has(art.id)
                        ? <><ChevronDown size={10} />{t("scenarioDetail.doubleBlind.expandAbstract")}</>
                        : <><ChevronUp size={10} />{t("scenarioDetail.doubleBlind.collapseAbstract")}</>}
                    </button>
                  )}
                  <div className="flex items-center gap-3 text-[9px] text-faint font-mono">
                    <ArticleIdChip id={art.id} />
                    {art.year ? <span>{art.year}</span> : null}
                    {art.journal ? <span className="truncate">{art.journal}</span> : null}
                    {/* LES TROIS scores, pas un seul : le rerank seul s'affichait quand il
                        existait, et la similarité qui décide du seuil disparaissait. */}
                    {art.similarity_score != null
                      ? <span>sim {art.similarity_score.toFixed(3)}</span> : null}
                    {ceOn && art.rerank_score != null
                      ? <span>rerank {art.rerank_score.toFixed(3)}</span> : null}
                    {art.learned_score != null
                      ? <span className="text-brand-300/80">{t("scenarioDetail.doubleBlind.learningBadge").replace("{score}", art.learned_score.toFixed(2))}</span>
                      : null}
                    {art.audit_sample
                      ? <span className="rounded bg-gold-500/15 border border-gold-500/30 px-1.5 text-gold-300">{t("scenarioDetail.doubleBlind.auditBadge")}</span>
                      : null}
                    {/* De quel côté du seuil vient cet article, TOUJOURS dit. Seul celui
                        venu de dessous portait une pastille, donc l'absence de pastille
                        pouvait se lire comme « au-dessus » ou comme « on ne sait pas ». */}
                    {art.below_threshold
                      ? <span className="rounded bg-brand-500/15 border border-brand-500/30 px-1.5 text-brand-200">{t("scenarioDetail.doubleBlind.suggestedBadge")}</span>
                      : <span className="rounded bg-white/5 border border-white/10 px-1.5 text-muted">{t("scenarioDetail.doubleBlind.aboveBadge")}</span>}
                  </div>
                  <div className="flex gap-2">
                    <button onClick={() => decide(art.id, 'included')} disabled={submitting === art.id}
                      className="flex-1 rounded-lg bg-brand-500/20 border border-brand-500/30 text-brand-300 text-[10px] py-1.5 hover:bg-brand-500/30 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteInclude")}</button>
                    {/* Exclure DEMANDE POURQUOI : un PRISMA doit dire combien d'articles
                        ont été écartés et pour quel motif, et un vote sans motif ne peut
                        pas être relu. Le motif part avec la décision (reviewer_N_reason). */}
                    <button onClick={() => setReasonFor(v => v === art.id ? null : art.id)}
                      disabled={submitting === art.id}
                      className="flex-1 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-300 text-[10px] py-1.5 hover:bg-rose-500/20 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteExclude")}</button>
                    {/* Le « peut-être » d'un screening : l'article sort de la file sans
                        être tranché, et se retrouve dans l'historique, modifiable. */}
                    <button onClick={() => decide(art.id, 'pending')} disabled={submitting === art.id}
                      title={t("scenarioDetail.doubleBlind.voteMaybeHint")}
                      className="rounded-lg bg-white/5 border border-white/10 text-white/50 text-[10px] px-3 py-1.5 hover:bg-white/10 transition disabled:opacity-50"
                    >{t("scenarioDetail.doubleBlind.voteMaybe")}</button>
                  </div>
                  {reasonFor === art.id && (
                    <div className="rounded-lg border border-rose-500/20 bg-rose-500/5 p-2 space-y-1.5">
                      <p className="text-[10px] text-rose-200/80">{t("scenarioDetail.doubleBlind.reasonAsk")}</p>
                      <div className="flex flex-wrap gap-1">
                        {EXCLUSION_REASONS.map(key => (
                          <button key={key}
                            onClick={() => { void decide(art.id, 'excluded', t(`scenarioDetail.doubleBlind.reason.${key}`)); setReasonFor(null); }}
                            className="rounded-md border border-rose-500/25 bg-rose-500/10 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20">
                            {t(`scenarioDetail.doubleBlind.reason.${key}`)}
                          </button>
                        ))}
                      </div>
                      <div className="flex gap-1">
                        <input value={otherReason} onChange={e => setOtherReason(e.target.value)}
                          placeholder={t("scenarioDetail.doubleBlind.reasonOtherPlaceholder")}
                          aria-label={t("scenarioDetail.doubleBlind.reasonOtherPlaceholder")}
                          className="flex-1 rounded-md border border-white/10 bg-white/5 px-2 py-0.5 text-[10px] text-white/80" />
                        <button onClick={() => { void decide(art.id, 'excluded', otherReason.trim() || null); setOtherReason(""); setReasonFor(null); }}
                          className="rounded-md border border-rose-500/25 bg-rose-500/10 px-2 py-0.5 text-[10px] text-rose-200 hover:bg-rose-500/20">
                          {t("scenarioDetail.doubleBlind.reasonConfirm")}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ── Mon historique de décisions ─────────────────────────────────────────
          Un vote partait et disparaissait : la file ne montre que ce qui reste, donc
          rien ne disait ce qu'on avait déjà décidé, ni ne permettait d'y revenir. Un
          screening se relit, et une décision se corrige. */}
      {myDecisions && myDecisions.total > 0 && (
        <div className="space-y-2">
          <button onClick={() => setShowDecisions(v => !v)}
            className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider text-white/50 hover:text-white/80">
            {showDecisions ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
            {t("scenarioDetail.doubleBlind.myDecisions")
              .replace("{n}", myDecisions.total.toLocaleString())
              .replace("{included}", myDecisions.included.toLocaleString())
              .replace("{excluded}", myDecisions.excluded.toLocaleString())}
          </button>
          {showDecisions && (
            <div className="space-y-1.5 max-h-[420px] overflow-y-auto">
              {myDecisions.decisions.map(d => (
                <div key={d.id} className="rounded-xl border border-white/5 bg-white/2 p-2.5 space-y-1.5">
                  <p className="text-[11px] text-white/75 leading-4">{d.title}</p>
                  <div className="flex items-center gap-2 flex-wrap text-[9px] font-mono text-faint">
                    <ArticleIdChip id={d.id} />
                    <span className={d.my_status === "included" ? "text-brand-300"
                                     : d.my_status === "excluded" ? "text-rose-300" : "text-white/50"}>
                      {t(`scenarioDetail.doubleBlind.status.${d.my_status}`)}
                    </span>
                    {d.my_reason ? <span className="text-muted font-sans">{d.my_reason}</span> : null}
                    {d.decided_at ? <span>{formatDate(d.decided_at, lang, DATE_TIME)}</span> : null}
                    {d.changes ? <span className="text-gold-300/80 font-sans">
                      {t("scenarioDetail.doubleBlind.changedTimes").replace("{n}", String(d.changes))}
                    </span> : null}
                    {d.kappa_final_status
                      ? <span className="text-gold-300/70 font-sans">{t("scenarioDetail.doubleBlind.arbitrated")}</span>
                      : null}
                    <span className={d.above_threshold ? "text-faint" : "text-brand-200"}>
                      {t(d.above_threshold ? "scenarioDetail.doubleBlind.aboveBadge"
                                           : "scenarioDetail.doubleBlind.suggestedBadge")}
                    </span>
                  </div>
                  <div className="flex gap-1.5">
                    {(["included", "excluded", "pending", "undecided"] as const).map(st => (
                      <button key={st} disabled={submitting === d.id || st === d.my_status}
                        onClick={() => changeDecision(d.id, st)}
                        className={`rounded-md border px-2 py-0.5 text-[10px] transition disabled:opacity-40 ${
                          st === "included" ? "border-brand-500/25 bg-brand-500/10 text-brand-300 hover:bg-brand-500/20"
                          : st === "excluded" ? "border-rose-500/25 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20"
                          : "border-white/10 bg-white/5 text-white/50 hover:bg-white/10"}`}>
                        {t(`scenarioDetail.doubleBlind.changeTo.${st}`)}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Conflits */}
      {conflicts.length > 0 && (
        <div className="space-y-3">
          <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">
            {conflicts.length} {t("scenarioDetail.doubleBlind.conflictsToResolve")}
          </p>
          <div className="space-y-2 max-h-[400px] overflow-y-auto">
            {conflicts.map(art => (
              <div key={art.id} className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-3 space-y-2">
                <p className="text-xs font-semibold text-white/80 leading-4">{art.title}</p>
                <div className="flex flex-wrap items-center gap-4 text-[10px] text-white/50">
                  <ArticleIdChip id={art.id} />
                  <span>R1 {art.reviewer_1_code ? <span className="font-mono text-muted">[{art.reviewer_1_code}]</span> : ''} : <span className={voteColour(art.reviewer_1_status)}>{t(`scenarioDetail.doubleBlind.status.${art.reviewer_1_status}`)}</span>{art.reviewer_1_reason ? <span className="text-white/60"> · {art.reviewer_1_reason}</span> : null}{actorLabel(t, art.reviewer_1_by_name) ? <span className="text-faint"> · {actorLabel(t, art.reviewer_1_by_name)}</span> : null}</span>
                  <span>R2 {art.reviewer_2_code ? <span className="font-mono text-muted">[{art.reviewer_2_code}]</span> : ''} : <span className={voteColour(art.reviewer_2_status)}>{t(`scenarioDetail.doubleBlind.status.${art.reviewer_2_status}`)}</span>{art.reviewer_2_reason ? <span className="text-white/60"> · {art.reviewer_2_reason}</span> : null}{actorLabel(t, art.reviewer_2_by_name) ? <span className="text-faint"> · {actorLabel(t, art.reviewer_2_by_name)}</span> : null}</span>
                </div>
                <input value={notes[art.id] ?? ""} maxLength={2000}
                  onChange={e => { const said = e.target.value; setNotes(n => ({ ...n, [art.id]: said })); }}
                  placeholder={t("scenarioDetail.doubleBlind.arbitrationNote")}
                  aria-label={t("scenarioDetail.doubleBlind.arbitrationNote")}
                  className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-[11px] text-white/80 focus:outline-none" />
                {/* ARBITRAGE, pas un vote : ces boutons appelaient l'endpoint de
                    décision, qui réécrivait le vote d'un relecteur. r1 == r2 devenait
                    alors vrai et le kappa comptait une concordance que personne
                    n'avait exprimée. */}
                <div className="flex gap-2">
                  <button onClick={() => arbitrate(art.id, 'included')} disabled={submitting === art.id}
                    className="flex-1 rounded-lg bg-brand-500/20 border border-brand-500/30 text-brand-300 text-[10px] py-1.5 hover:bg-brand-500/30 transition disabled:opacity-50"
                  >{t("scenarioDetail.doubleBlind.includeArbitration")}</button>
                  <button onClick={() => arbitrate(art.id, 'excluded')} disabled={submitting === art.id}
                    className="flex-1 rounded-lg bg-rose-500/10 border border-rose-500/20 text-rose-300 text-[10px] py-1.5 hover:bg-rose-500/20 transition disabled:opacity-50"
                  >{t("scenarioDetail.doubleBlind.excludeArbitration")}</button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      </>)}
    </div>
  );
}
