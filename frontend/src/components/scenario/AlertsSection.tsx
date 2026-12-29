/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The alerts tab of the scenario page: the subscription and the living review.
import React from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import { ActionError } from "../ActionError";
import { RefreshCw, CheckCircle2, Loader2, Bell, BellOff, Rss, CalendarClock, Snowflake } from "lucide-react";
import {
  errorText, freezeReviewVersion, getLivingReviewStatus, listReviewVersions, setLivingWatch,
  subscribeAlerts, triggerLivingReview, unsubscribeAlerts,
  type LivingReviewStatus, type ReviewVersion, type ScheduledRun,
} from "../../lib/api";
import { PrismaUpdate } from "./PrismaUpdate";
import { useCanWrite, useIsMaster, useIsReadOnly, useIsScenarioOwner } from "../../lib/access";
import { DATE_TIME, formatDate } from "../../lib/formatDate";
import { SectionHeader } from "./shared";

// ─── The daily watch: its last run, the next, what it found ─────────────────
// The living review runs every day from the API's own worker (api/scheduled_jobs.py). It ran
// from a crontab on the server, stopped silently once, and nobody noticed for weeks: its status
// route existed and no screen read it. This panel reads it.

const STATE_TEXT: Record<string, string> = {
  running: "text-sky-300", done: "text-brand-300", partial: "text-amber-300",
  error: "text-rose-300", interrupted: "text-amber-300",
};

function RunLine({ run }: { run: ScheduledRun }) {
  const { t, lang } = useI18n();
  const said = (k: string, fallback: string) => {
    const v = t(k);
    return v === k ? fallback : v;
  };
  return (
    <span>
      {formatDate(run.finished_at ?? run.started_at, lang, DATE_TIME, "-")}
      {" · "}
      <span className={STATE_TEXT[run.state] ?? "text-white/60"}>
        {said(`scenarioDetail.alerts.watchStates.${run.state}`, run.state)}
      </span>
      {" · "}
      {said(`scenarioDetail.alerts.watchBy.${run.triggered_by}`, run.triggered_by)}
    </span>
  );
}

/** `version`: bumped by the subscription above, which can bring the scenario into the watch. */
export function DailyWatchPanel({ scenarioId, version = 0 }: { scenarioId: string; version?: number }) {
  const { t, lang } = useI18n();
  const [status, setStatus] = React.useState<LivingReviewStatus | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  // When the status was read: "due now" compares the next run with it, not with the render.
  const [readAt, setReadAt] = React.useState(0);
  // The owner's switch "Watch this review every day" (PUT /living-watch): the owner's alone,
  // as the server's gate decides; the others read the status.
  const mayWrite = useCanWrite();
  const owner = useIsScenarioOwner();
  const maySwitch = mayWrite && owner;
  const [switching, setSwitching] = React.useState(false);
  const [switchError, setSwitchError] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    setError(null);
    // Read again in the language of the interface: the reason a scenario is left out is the
    // server's sentence. An answer without its schedule or runs (an older server, a stub)
    // reads as an empty watch rather than throwing in the render.
    getLivingReviewStatus(scenarioId).then(
      (s) => {
        if (!alive) return;
        setStatus({ ...s, schedule: s?.schedule ?? { enabled: false, at: null, days: 0 },
                    runs: Array.isArray(s?.runs) ? s.runs : [] } as LivingReviewStatus);
        setReadAt(Date.now());
      },
      (e) => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId, lang, version]);

  const last = status?.last_run ?? null;
  const next = status?.next_run_at ?? null;
  const due = next != null && readAt > 0 && new Date(next).getTime() <= readAt;
  const digests = status?.alerts?.last_run ?? null;
  const said = (k: string, fallback: string) => {
    const v = t(k);
    return v === k ? fallback : v;
  };
  const watchOn = !!status?.living_watch;
  const fullDay = status?.schedule?.full_search_day ?? null;

  const handleSwitch = async () => {
    setSwitching(true);
    setSwitchError(null);
    try {
      const s = await setLivingWatch(scenarioId, !watchOn);
      setStatus({ ...s, schedule: s?.schedule ?? { enabled: false, at: null, days: 0 },
                  runs: Array.isArray(s?.runs) ? s.runs : [] } as LivingReviewStatus);
      setReadAt(Date.now());
    } catch (e) {
      setSwitchError(errorText(e));
    } finally {
      setSwitching(false);
    }
  };

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-3" data-testid="daily-watch">
      <div className="flex items-center gap-2">
        <CalendarClock size={13} className="text-brand-400"/>
        <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.watchTitle")}</h4>
      </div>
      {error && (
        <p className="text-[11px] text-rose-300" role="status">
          {t("scenarioDetail.alerts.watchUnreadable").replace("{error}", error)}
        </p>
      )}
      {!status && !error && <Loader2 size={12} className="animate-spin text-muted"/>}
      {status && (
        <>
          <p className="text-xs text-white/50">
            {status.schedule.enabled && status.schedule.at
              ? t("scenarioDetail.alerts.watchSchedule")
                  .replace("{time}", status.schedule.at).replace("{days}", String(status.schedule.days))
              : t("scenarioDetail.alerts.watchOff")}
          </p>
          {/* What the watch searches: PubMed every night, the full search once a week. */}
          <p className="text-[11px] text-white/50" data-testid="daily-watch-scope">
            {fullDay
              ? t("scenarioDetail.alerts.watchScope")
                  .replace("{day}", said(`scenarioDetail.alerts.weekdays.${fullDay}`, fullDay))
              : t("scenarioDetail.alerts.watchScopePubmedOnly")}
          </p>
          {status.covered && status.full_search_due && fullDay && (
            <p className="text-[11px] text-white/50" data-testid="daily-watch-full-due">
              {t("scenarioDetail.alerts.watchFullDue")}
            </p>
          )}
          {maySwitch && (
            <div className="space-y-1">
              <button type="button" role="switch" aria-checked={watchOn} data-testid="living-watch-switch"
                onClick={handleSwitch} disabled={switching}
                className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/70 hover:text-white hover:bg-white/10 transition disabled:opacity-50">
                <span aria-hidden className={`relative inline-block h-3.5 w-6 rounded-full transition ${
                  watchOn ? "bg-brand-500" : "bg-white/30"}`}>
                  <span className={`absolute top-0.5 h-2.5 w-2.5 rounded-full bg-onsolid shadow transition-all ${
                    watchOn ? "left-3" : "left-0.5"}`} />
                </span>
                {t("scenarioDetail.alerts.watchSwitch")}
                {switching && <Loader2 size={11} className="animate-spin"/>}
              </button>
              {/* Off, a review stays in the watch while an address is subscribed to its alerts. */}
              {!watchOn && status.email_subscribed && (
                <p className="text-[10px] text-white/50" data-testid="living-watch-by-email">
                  {t("scenarioDetail.alerts.watchByEmail")}
                </p>
              )}
              <ActionError error={switchError} className="block" />
            </div>
          )}
          {!status.covered && (
            <p className="rounded-xl border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-[11px] text-amber-300"
              data-testid="daily-watch-not-covered">
              {status.reason_text ?? t("scenarioDetail.alerts.watchNotCovered")}
            </p>
          )}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 text-[11px]">
            <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2 space-y-0.5" data-testid="daily-watch-last">
              <div className="text-muted">{t("scenarioDetail.alerts.watchLastRun")}</div>
              {last ? (
                <>
                  <div className="text-white/80"><RunLine run={last}/></div>
                  {last.new_papers != null && (
                    <div className="font-mono text-white/70">
                      {t("scenarioDetail.alerts.watchNewPapers").replace("{n}", String(last.new_papers))}
                      {last.linked != null && ` · ${t("scenarioDetail.alerts.watchLinked").replace("{n}", String(last.linked))}`}
                    </div>
                  )}
                  {last.error && (
                    <div className="break-words text-rose-300">
                      {t("scenarioDetail.alerts.watchError").replace("{error}", last.error)}
                    </div>
                  )}
                </>
              ) : (
                <div className="text-white/50">{t("scenarioDetail.alerts.watchNever")}</div>
              )}
            </div>
            <div className="rounded-xl border border-white/5 bg-white/2 px-3 py-2 space-y-0.5" data-testid="daily-watch-next">
              <div className="text-muted">{t("scenarioDetail.alerts.watchNextRun")}</div>
              <div className="text-white/80">
                {formatDate(next, lang, DATE_TIME, "-")}
                {due && <span className="text-amber-300"> · {t("scenarioDetail.alerts.watchDue")}</span>}
              </div>
            </div>
          </div>
          {status.runs.length > 1 && (
            <div className="text-[10px] text-white/50 space-y-0.5">
              <div className="text-muted">{t("scenarioDetail.alerts.watchEarlier")}</div>
              {status.runs.slice(1, 6).map((r) => (
                <div key={r.id}>
                  <RunLine run={r}/>
                  {r.new_papers != null && <span className="font-mono"> · +{r.new_papers}</span>}
                </div>
              ))}
            </div>
          )}
          <p className="text-[10px] text-white/50">
            {digests
              ? t("scenarioDetail.alerts.watchDigests")
                  .replace("{time}", formatDate(digests.finished_at ?? digests.started_at, lang, DATE_TIME, "-"))
                  .replace("{state}", said(`scenarioDetail.alerts.watchStates.${digests.state}`, digests.state))
              : t("scenarioDetail.alerts.watchDigestsNever")}
          </p>
        </>
      )}
    </div>
  );
}

// ─── The frozen versions of the review ──────────────────────────────────────
// A living review changes every night; an update is reported against the version published
// before it. The owner freezes the review as it is (api/review_versions.py); any member reads
// the list, and compares a version with the review of now (PrismaUpdate).

export function VersionsPanel({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // Freezing is the owner's (the server refuses the others): a key that writes, in its own review.
  const mayWrite = useCanWrite();
  const owner = useIsScenarioOwner();
  const mayFreeze = mayWrite && owner;
  const [versions, setVersions] = React.useState<ReviewVersion[] | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [label, setLabel] = React.useState("");
  const [freezing, setFreezing] = React.useState(false);
  const [compared, setCompared] = React.useState<number | null>(null);
  const [freezeError, setFreezeError] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    listReviewVersions(scenarioId).then(
      (v) => { if (alive) setVersions(v); },
      (e) => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId]);

  const handleFreeze = async () => {
    setFreezing(true);
    setFreezeError(null);
    try {
      const v = await freezeReviewVersion(scenarioId, label);
      setVersions((old) => [v, ...(old ?? [])]);
      setLabel("");
    } catch (e) {
      setFreezeError(errorText(e));
    } finally {
      setFreezing(false);
    }
  };

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-3" data-testid="review-versions">
      <div className="flex items-center gap-2">
        <Snowflake size={13} className="text-brand-400"/>
        <h4 className="text-sm font-semibold text-white">{t("scenarioDetail.alerts.versionsTitle")}</h4>
      </div>
      <p className="text-xs text-white/50">{t("scenarioDetail.alerts.versionsHint")}</p>
      {mayFreeze && (
        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text" value={label} onChange={(e) => setLabel(e.target.value)} maxLength={200}
            placeholder={t("scenarioDetail.alerts.versionLabel")}
            aria-label={t("scenarioDetail.alerts.versionLabel")}
            className="min-w-0 flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-white focus:outline-none focus:border-brand-500/50"
          />
          <button onClick={handleFreeze} disabled={freezing}
            className="flex items-center gap-2 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
          >
            {freezing ? <Loader2 size={12} className="animate-spin"/> : <Snowflake size={12}/>}
            {t("scenarioDetail.alerts.versionFreeze")}
          </button>
        </div>
      )}
      <ActionError error={freezeError} className="block" />
      {error && (
        <p className="text-[11px] text-rose-300" role="status">
          {t("scenarioDetail.alerts.versionsUnreadable").replace("{error}", error)}
        </p>
      )}
      {!versions && !error && <Loader2 size={12} className="animate-spin text-muted"/>}
      {versions && versions.length === 0 && (
        <p className="text-[11px] text-white/50">{t("scenarioDetail.alerts.versionNone")}</p>
      )}
      {versions && versions.length > 0 && (
        <ul className="space-y-1 text-[11px]">
          {versions.map((v) => (
            <li key={v.id} className="rounded-xl border border-white/5 bg-white/2 px-3 py-2">
              <div className="text-white/80">
                {formatDate(v.created_at, lang, DATE_TIME, "-")}
                {v.label && <span className="font-semibold"> · {v.label}</span>}
                {v.created_by_name && (
                  <span className="text-white/50"> · {t("scenarioDetail.alerts.versionBy").replace(
                    "{name}", v.created_by_name === "master" ? t("header.masterKey") : v.created_by_name)}</span>
                )}
              </div>
              <div className="font-mono text-white/60">
                {t("scenarioDetail.alerts.versionLine")
                  .replace("{n_relevant}", String(v.n_relevant))
                  .replace("{n_included}", String(v.n_included))
                  .replace("{threshold}", v.threshold != null ? v.threshold.toFixed(2) : "-")}
                {v.has_brief && ` · ${t("scenarioDetail.alerts.versionBrief")}`}
              </div>
              <button type="button" aria-expanded={compared === v.id}
                onClick={() => setCompared((c) => (c === v.id ? null : v.id))}
                className="mt-1 font-semibold text-brand-300 underline hover:text-brand-200">
                {t(compared === v.id ? "scenarioDetail.alerts.versionCompareHide" : "scenarioDetail.alerts.versionCompare")}
              </button>
              {compared === v.id && <PrismaUpdate scenarioId={scenarioId} versionId={v.id} />}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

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
  // Read the watch's status again after a subscription: owning a scenario brings it in.
  const [watchVersion, setWatchVersion] = React.useState(0);

  const handleSubscribe = async () => {
    if (!email.trim()) return;
    setSubscribing(true);
    setSubscribeError(null);
    setUnsubscribed(false);
    try {
      const res = await subscribeAlerts(email, scenarioId, frequency);
      setSubscribed(true);
      setOwnerCovered(!!res.owner_set);
      setWatchVersion((v) => v + 1);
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

      {/* The daily watch: the last run, the next, what it found, any error. */}
      <DailyWatchPanel scenarioId={scenarioId} version={watchVersion} />

      {/* The frozen versions: what an update is reported against. */}
      <VersionsPanel scenarioId={scenarioId} />

      {/* Living Review: how the server's watch works, and its dry run. Both are the master
          key's (POST /living-review/trigger serves every scenario of the server): a user key
          read a description of workers and "only the master key runs the watch", which it
          could do nothing with. It keeps its alerts and the daily watch above. */}
      {master && (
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
        {/* POST /living-review/trigger acts on the server's watch: the master key's,
            even for a dry run of this scenario. */}
        <button onClick={handleDryRun} disabled={lrLoading}
          className="flex items-center gap-2 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-semibold px-4 py-2 text-xs transition disabled:opacity-50"
        >
          {lrLoading ? <Loader2 size={12} className="animate-spin"/> : <RefreshCw size={12}/>}
          {t("scenarioDetail.alerts.simulateDryRun")}
        </button>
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
      )}
    </div>
  );
}
