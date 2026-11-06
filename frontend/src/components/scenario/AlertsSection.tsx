/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The alerts tab of the scenario page: the subscription and the living review.
import React from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import { ActionError } from "../ActionError";
import { RefreshCw, CheckCircle2, Loader2, Bell, BellOff, Rss } from "lucide-react";
import { errorText, subscribeAlerts, triggerLivingReview, unsubscribeAlerts } from "../../lib/api";
import { useCanWrite, useIsKnownNotMaster, useIsMaster, useIsReadOnly } from "../../lib/access";
import { SectionHeader } from "./shared";

// ─── Section: Alertes & Living Review ────────────────────────────────────────

export function AlertsSection({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  // A subscription is a write (a user key subscribes to its own scenario); the living review's
  // run is the master key's (lib/access.ts).
  const mayWrite = useCanWrite();
  const master = useIsMaster();
  // The notes about a missing button wait for the server's answer: never shown to a key
  // that may write while its role is still being asked.
  const readOnly = useIsReadOnly();
  const notMaster = useIsKnownNotMaster();
  const [email, setEmail] = React.useState('');
  const [frequency, setFrequency] = React.useState<'daily'|'weekly'|'immediate'>('weekly');
  const [subscribed, setSubscribed] = React.useState(false);
  const [ownerCovered, setOwnerCovered] = React.useState(false);
  const [subscribing, setSubscribing] = React.useState(false);
  const [lrStatus, setLrStatus] = React.useState<any>(null);
  const [lrLoading, setLrLoading] = React.useState(false);

  // A refusal is said next to its button: it was an `alert()` that stopped the page.
  const [subscribeError, setSubscribeError] = React.useState<string | null>(null);
  const [dryRunError, setDryRunError] = React.useState<string | null>(null);
  // The way out of the alerts from the app: what a digest without an unsubscribe link names.
  const [unsubscribing, setUnsubscribing] = React.useState(false);
  const [unsubscribed, setUnsubscribed] = React.useState(false);

  const handleSubscribe = async () => {
    if (!email.trim()) return;
    setSubscribing(true);
    setSubscribeError(null);
    setUnsubscribed(false);
    try {
      const res = await subscribeAlerts(email, scenarioId, frequency);
      setSubscribed(true);
      setOwnerCovered(!!res.owner_set);
    } catch (e) {
      setSubscribeError(errorText(e));
    } finally {
      setSubscribing(false);
    }
  };

  const handleUnsubscribe = async () => {
    if (!email.trim()) return;
    setUnsubscribing(true);
    setSubscribeError(null);
    try {
      await unsubscribeAlerts(email, scenarioId);
      setSubscribed(false);
      setOwnerCovered(false);
      setUnsubscribed(true);
    } catch (e) {
      setSubscribeError(errorText(e));
    } finally {
      setUnsubscribing(false);
    }
  };

  const unsubscribeButton = (
    <button onClick={handleUnsubscribe} disabled={unsubscribing || !email.trim()}
      className="flex items-center gap-1.5 rounded-lg px-2 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/8 transition disabled:opacity-50"
    >
      {unsubscribing ? <Loader2 size={11} className="animate-spin"/> : <BellOff size={11}/>}
      {t("scenarioDetail.alerts.unsubscribeButton")}
    </button>
  );

  const handleDryRun = async () => {
    setLrLoading(true);
    setDryRunError(null);
    try {
      const res = await triggerLivingReview(scenarioId, true);
      setLrStatus(res);
    } catch (e) {
      setDryRunError(errorText(e));
    } finally {
      setLrLoading(false);
    }
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        icon={<Bell size={14} className="text-brand-400" />}
        title={t("scenarioDetail.alerts.title")}
        subtitle={t("scenarioDetail.alerts.subtitle")}
      />

      {/* Alertes email */}
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Bell size={13} className="text-gold-400"/>
          <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.emailAlerts")}</h4>
        </div>
        <p className="text-xs text-white/50">{t("scenarioDetail.alerts.emailAlertsHint")}</p>
        {!mayWrite ? (
          readOnly ? <p className="text-[11px] text-muted">{t("scenarioDetail.alerts.readOnlyNote")}</p> : null
        ) : subscribed ? (
          <div className="space-y-2">
            <div className="rounded-xl border border-brand-500/20 bg-brand-500/5 p-3 flex items-center gap-2 text-xs text-brand-300">
              <CheckCircle2 size={13}/>
              {t("scenarioDetail.alerts.subscriptionConfirmedPrefix")} <strong>{email}</strong> {t("scenarioDetail.alerts.subscriptionFrequency")} {frequency}
            </div>
            {ownerCovered && (
              <div className="rounded-xl border border-gold-500/20 bg-gold-500/5 p-2.5 flex items-start gap-2 text-[11px] text-gold-300">
                <Rss size={12} className="mt-0.5 shrink-0"/>
                {t("scenarioDetail.alerts.ownerCovered")}
              </div>
            )}
            {unsubscribeButton}
          </div>
        ) : (
          <div className="space-y-3">
            <input
              type="email" value={email} onChange={e => { setEmail(e.target.value); setUnsubscribed(false); }}
              placeholder={t("scenarioDetail.alerts.emailPlaceholder")}
              aria-label={t("scenarioDetail.alerts.emailPlaceholder")}
              className="w-full rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-500/50"
            />
            <div className="flex gap-2">
              {(['immediate','daily','weekly'] as const).map(f => (
                <button key={f} onClick={() => setFrequency(f)} aria-pressed={frequency === f}
                  className={`px-3 py-1.5 rounded-lg text-[10px] font-medium transition ${
                    frequency === f
                      ? 'bg-pill text-onpill font-semibold'
                      : 'text-white/60 hover:text-white hover:bg-white/8'
                  }`}
                >{f === 'immediate' ? t("scenarioDetail.alerts.frequencyImmediate") : f === 'daily' ? t("scenarioDetail.alerts.frequencyDaily") : t("scenarioDetail.alerts.frequencyWeekly")}</button>
              ))}
            </div>
            <button onClick={handleSubscribe} disabled={subscribing || !email.trim()}
              className="flex items-center gap-2 rounded-xl bg-brand-500 hover:brightness-90 text-onsolid font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
            >
              {subscribing ? <Loader2 size={12} className="animate-spin"/> : <Bell size={12}/>}
              {t("scenarioDetail.alerts.subscribeButton")}
            </button>
            {unsubscribed ? (
              <p className="text-[11px] text-white/60" role="status">{t("scenarioDetail.alerts.unsubscribed")}</p>
            ) : unsubscribeButton}
          </div>
        )}
        <ActionError error={subscribeError} className="block" />
      </div>

      {/* Living Review */}
      <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Rss size={13} className="text-brand-400"/>
          <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.livingReviewPipeline")}</h4>
        </div>
        <p className="text-xs text-white/50">
          {t("scenarioDetail.alerts.livingReviewDesc")}
        </p>
        <div className="rounded-xl border border-white/5 bg-white/2 p-3 space-y-1.5 text-[10px] text-muted">
          {/* Les étapes que la veille FAIT. Le panneau en annonçait sept, dont les
              embeddings, le PICO, les textes intégraux, le clustering et le rerank : le
              planificateur en fait deux (interroger PubMed, insérer), plus
              l'invalidation des vues. Les cinq autres sont faites ailleurs, et la
              dernière ligne le dit au lieu de les promettre ici. */}
          {[
            t("scenarioDetail.alerts.stepMultiSource"),
            t("scenarioDetail.alerts.stepInsert"),
            t("scenarioDetail.alerts.stepInvalidate"),
            t("scenarioDetail.alerts.stepAfterwards"),
          ].map((step, i) => (
            <div key={i} className="flex items-center gap-2">
              <span className="h-1 w-1 rounded-full bg-brand-400"/>
              {step}
            </div>
          ))}
        </div>
        {/* POST /gesica/living-review/trigger acts on the server's watch: the master key's,
            even for a dry run of this scenario. */}
        {master ? (
          <button onClick={handleDryRun} disabled={lrLoading}
            className="flex items-center gap-2 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
          >
            {lrLoading ? <Loader2 size={12} className="animate-spin"/> : <RefreshCw size={12}/>}
            {t("scenarioDetail.alerts.simulateDryRun")}
          </button>
        ) : notMaster ? (
          <p className="text-[11px] text-muted">{t("scenarioDetail.alerts.dryRunMasterOnly")}</p>
        ) : null}
        <ActionError error={dryRunError} className="block" />
        {lrStatus && (
          <div className="rounded-xl border border-brand-500/20 bg-brand-500/5 p-3 text-xs text-brand-300 space-y-1">
            <div className="font-semibold">{lrStatus.message}</div>
            {lrStatus.scenarios?.map((s: any, i: number) => (
              <div key={i} className="text-[10px] text-white/50">• {s.title} · {s.action}</div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
