// Sharing: who reads this forecast and who decides on it, how people join it, and who receives
// an email when one of its alert levels changes (api/forecast_sharing.py). Its owner invites a
// viewer or a decider by a link, changes a role or removes a member; a member sees who else
// shares it, and may leave. Anyone who opens it may ask for the email, levels only.
import { useCallback, useEffect, useState } from "react";
import { Check, Copy, Link2, LogOut, Mail, Trash2 } from "lucide-react";
import { type Lang, useI18n } from "../../i18n/LanguageProvider";
import { errorText, invitationLink } from "../../lib/api";
import { copyText } from "../../lib/clipboard";
import { DATE, formatDate } from "../../lib/formatDate";
import type { ForecastMemberRole, ForecastMembers, ForecastSubscriptions } from "../../lib/forecasts";
import {
  createForecastInvitation, FORECAST_MEMBER_ROLES, fetchForecastMembers, fetchForecastSubscriptions,
  leaveForecast, removeForecastMember, revokeForecastInvitation, setForecastMemberRole, subscribeForecast,
  unsubscribeForecast,
} from "../../lib/forecasts";
import { useFT } from "../../lib/forecastView";
import { useAction } from "../../lib/useAction";
import { ActionError } from "../ActionError";

function Emails({ forecastId, canWrite }: { forecastId: string; canWrite: boolean }) {
  const T = useFT();
  const { lang } = useI18n();
  const [subs, setSubs] = useState<ForecastSubscriptions | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  // The emails' language starts as the interface's.
  const [mailLang, setMailLang] = useState<Lang>(lang);
  useEffect(() => {
    fetchForecastSubscriptions(forecastId).then(setSubs, (e) => setError(errorText(e)));
  }, [forecastId]);
  const add = useAction(async () => {
    setSubs(await subscribeForecast(forecastId, email.trim(), mailLang));
    setEmail("");
  });
  const drop = useAction(async (id: number) => setSubs(await unsubscribeForecast(forecastId, id)));
  return (
    <section className="space-y-2 rounded-xl border border-white/10 p-3" aria-labelledby="fc-emails">
      <h3 id="fc-emails" className="flex items-center gap-1.5 font-semibold text-white/90">
        <Mail size={13} /> {T("share.emailsTitle")}
      </h3>
      <p className="text-muted">{T("share.emailsIntro")}</p>
      {error && <p className="text-rose-300">{error}</p>}
      {subs && !subs.delivery.smtp_configured && (
        <p className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-1 text-amber-300">{T("share.noSmtp")}</p>
      )}
      {subs && (
        <ul className="space-y-1" aria-label={T("share.emailsTitle")}>
          {[...subs.mine, ...subs.others].map((s) => (
            <li key={s.id} data-testid="subscription-row"
              className="flex flex-wrap items-center gap-2 rounded-lg border border-white/8 px-2.5 py-1">
              <span className="flex-1 min-w-0 break-words text-white/85">
                {s.email} · {s.lang.toUpperCase()}
                {!s.mine && s.by && <span className="ml-1.5 text-muted">{T("share.addedBy", { who: s.by })}</span>}
              </span>
              {s.last_sent_at && (
                <span className="text-muted">{T("share.lastSent", { date: formatDate(s.last_sent_at, lang, DATE) })}</span>
              )}
              {canWrite && (
                <button type="button" disabled={drop.busy} onClick={() => void drop.run(s.id)}
                  aria-label={T("share.stopEmails", { email: s.email })}
                  className="rounded-lg p-1 text-muted hover:bg-white/10 hover:text-rose-300 disabled:opacity-50">
                  <Trash2 size={12} />
                </button>
              )}
            </li>
          ))}
          {subs.mine.length === 0 && subs.others.length === 0 && <li className="text-muted">{T("share.noEmails")}</li>}
          {subs.others.length === 0 && subs.others_count > 0 && (
            <li className="text-muted">{T("share.othersCount", { n: subs.others_count })}</li>
          )}
        </ul>
      )}
      <ActionError error={drop.error} className="block" />
      {canWrite && (
        <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void add.run(); }}>
          <label className="flex-1 min-w-[12rem] space-y-1">
            <span className="block text-white/60">{T("share.emailLabel")}</span>
            <input type="email" required value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email"
              className="w-full rounded-lg border border-white/15 bg-white/5 px-2.5 py-1.5 text-white" />
          </label>
          <label className="space-y-1">
            <span className="block text-white/60">{T("share.emailLang")}</span>
            <select value={mailLang} onChange={(e) => setMailLang(e.target.value as Lang)}
              className="rounded-lg border border-white/15 bg-[rgb(var(--surface))] px-2 py-1.5 text-white">
              <option value="fr">Français</option>
              <option value="en">English</option>
            </select>
          </label>
          <button type="submit" disabled={add.busy || !email.trim()}
            className="rounded-lg bg-brand-500 px-3 py-1.5 font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
            {T("share.subscribe")}
          </button>
        </form>
      )}
      <ActionError error={add.error} className="block" />
    </section>
  );
}

function People({ forecastId, forecastName, canWrite, onLeft }: { forecastId: string; forecastName: string;
  canWrite: boolean; onLeft: () => void }) {
  const T = useFT();
  const { t, lang } = useI18n();
  const [data, setData] = useState<ForecastMembers | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [made, setMade] = useState<{ link: string; role: ForecastMemberRole } | null>(null);
  const [copied, setCopied] = useState(false);
  const [role, setRole] = useState<ForecastMemberRole>("viewer");
  const [label, setLabel] = useState("");
  const load = useCallback(() => {
    fetchForecastMembers(forecastId).then((d) => { setData(d); setError(null); }, (e) => setError(errorText(e)));
  }, [forecastId]);
  useEffect(load, [load]);
  const invite = useAction(async () => {
    const r = await createForecastInvitation(forecastId, { role, label: label.trim() || undefined });
    setMade({ link: invitationLink(r.token), role });
    setCopied(false);
    setLabel("");
    load();
  });
  const change = useAction(async (userId: string, next: ForecastMemberRole) =>
    setData(await setForecastMemberRole(forecastId, userId, next)));
  const remove = useAction(async (userId: string, name: string | null) => {
    if (!window.confirm(T("share.removeConfirm", { name: name || "?" }))) return;
    setData(await removeForecastMember(forecastId, userId));
  });
  const revoke = useAction(async (id: number) => { await revokeForecastInvitation(forecastId, id); load(); });
  const leave = useAction(async () => {
    if (!window.confirm(T("share.leaveConfirm", { name: forecastName }))) return;
    await leaveForecast(forecastId);
    onLeft();
  });
  const owner = data?.my_role === "owner";
  const roleName = (r: string) => T(`share.role.${r}`);
  return (
    <section className="space-y-2 rounded-xl border border-white/10 p-3" aria-labelledby="fc-people">
      <h3 id="fc-people" className="font-semibold text-white/90">{T("share.peopleTitle")}</h3>
      {error && <p className="text-rose-300">{error}</p>}
      {!data && !error && <p className="text-muted">{T("loading")}</p>}
      {data && (
        <>
          <ul className="space-y-1" aria-label={T("share.peopleTitle")}>
            <li className="flex items-center gap-2 rounded-lg border border-white/8 px-2.5 py-1">
              <span className="flex-1 text-white/85">
                {data.owner.master ? T("share.ownerMaster") : data.owner.name || t("members.ownerUnnamed")}
              </span>
              <span className="text-muted">{roleName("owner")}{owner ? ` · ${t("members.you")}` : ""}</span>
            </li>
            {data.members.map((m) => (
              <li key={m.user_id} data-testid="forecast-member-row"
                className="flex flex-wrap items-center gap-2 rounded-lg border border-white/8 px-2.5 py-1">
                <span className="flex-1 min-w-0 break-words text-white/85">
                  {m.name || m.user_id}
                  {m.guest && <span className="ml-1.5 text-[10px] text-muted">{t("members.guest")}</span>}
                  {m.revoked && <span className="ml-1.5 text-[10px] text-rose-300">{t("members.revoked")}</span>}
                </span>
                {owner && canWrite ? (
                  <>
                    <select value={m.role} disabled={change.busy}
                      aria-label={T("share.roleOf", { name: m.name || m.user_id })}
                      onChange={(e) => void change.run(m.user_id, e.target.value as ForecastMemberRole)}
                      className="rounded-lg border border-white/15 bg-[rgb(var(--surface))] px-2 py-1 text-white">
                      {FORECAST_MEMBER_ROLES.map((r) => <option key={r} value={r}>{roleName(r)}</option>)}
                    </select>
                    <button type="button" disabled={remove.busy} onClick={() => void remove.run(m.user_id, m.name)}
                      aria-label={T("share.remove", { name: m.name || m.user_id })}
                      className="rounded-lg p-1 text-muted hover:bg-white/10 hover:text-rose-300 disabled:opacity-50">
                      <Trash2 size={12} />
                    </button>
                  </>
                ) : (
                  <span className="text-muted">{roleName(m.role)}</span>
                )}
              </li>
            ))}
            {data.members.length === 0 && <li className="text-muted">{T("share.noMembers")}</li>}
          </ul>
          <ActionError error={change.error ?? remove.error} className="block" />
          <dl className="space-y-0.5 text-[11px] leading-4 text-white/60">
            {FORECAST_MEMBER_ROLES.map((r) => (
              <div key={r}><dt className="inline font-semibold text-white/80">{roleName(r)}: </dt>
                <dd className="inline">{T(`share.roleHint.${r}`)}</dd></div>
            ))}
          </dl>
          {owner && canWrite && (
            <div className="space-y-2 border-t border-white/10 pt-2">
              <h4 className="font-semibold text-white/85">{T("share.inviteTitle")}</h4>
              <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => { e.preventDefault(); void invite.run(); }}>
                <label className="space-y-1">
                  <span className="block text-white/60">{T("share.inviteRole")}</span>
                  <select value={role} onChange={(e) => setRole(e.target.value as ForecastMemberRole)} disabled={invite.busy}
                    className="rounded-lg border border-white/15 bg-[rgb(var(--surface))] px-2 py-1.5 text-white">
                    {FORECAST_MEMBER_ROLES.map((r) => <option key={r} value={r}>{roleName(r)}</option>)}
                  </select>
                </label>
                <label className="flex-1 min-w-[10rem] space-y-1">
                  <span className="block text-white/60">{t("members.inviteLabel")}</span>
                  <input type="text" value={label} maxLength={120} disabled={invite.busy}
                    onChange={(e) => setLabel(e.target.value)} placeholder={T("share.inviteLabelPlaceholder")}
                    className="w-full rounded-lg border border-white/15 bg-white/5 px-2.5 py-1.5 text-white placeholder:text-muted" />
                </label>
                <button type="submit" disabled={invite.busy}
                  className="flex items-center gap-1.5 rounded-lg bg-brand-500 px-3 py-1.5 font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
                  <Link2 size={12} /> {t("members.inviteSubmit")}
                </button>
              </form>
              <ActionError error={invite.error} className="block" />
              {made && (
                <div role="status" data-testid="forecast-invitation-link"
                  className="space-y-1.5 rounded-lg border border-brand-500/30 bg-brand-500/10 p-2.5">
                  <p className="text-white/80">{T("share.linkMade", { role: roleName(made.role) })}</p>
                  <div className="flex items-center gap-2">
                    <input readOnly value={made.link} aria-label={t("members.linkLabel")} onFocus={(e) => e.currentTarget.select()}
                      className="min-w-0 flex-1 rounded-lg border border-white/15 bg-white/5 px-2 py-1 font-mono text-[11px] text-white" />
                    <button type="button" onClick={async () => setCopied(await copyText(made.link))}
                      className="flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1 text-white/80 hover:bg-white/10">
                      {copied ? <Check size={11} /> : <Copy size={11} />} {copied ? t("members.copied") : t("members.copy")}
                    </button>
                  </div>
                  <p className="text-[11px] leading-4 text-muted">{t("members.linkNote")}</p>
                </div>
              )}
              {data.invitations.length > 0 && (
                <ul className="space-y-1" aria-label={t("members.waiting")}>
                  {data.invitations.map((i) => (
                    <li key={i.id} className="flex flex-wrap items-center gap-2 rounded-lg border border-white/8 px-2.5 py-1">
                      <span className="flex-1 min-w-0 break-words text-white/80">{i.label || t("members.noLabel")} · {roleName(i.role)}</span>
                      <span className="text-muted">{t("members.until").replace("{date}", formatDate(i.expires_at, lang, DATE))}</span>
                      <button type="button" disabled={revoke.busy} onClick={() => void revoke.run(i.id)}
                        className="rounded-lg border border-white/15 px-2 py-0.5 text-white/70 hover:bg-white/10 disabled:opacity-50">
                        {t("members.revoke")}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
              <ActionError error={revoke.error} className="block" />
            </div>
          )}
          {!owner && canWrite && (
            <div className="border-t border-white/10 pt-2">
              <button type="button" onClick={() => void leave.run()} disabled={leave.busy}
                className="inline-flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1 text-white/80 hover:bg-white/10 disabled:opacity-50">
                <LogOut size={12} /> {T("share.leave")}
              </button>
              <ActionError error={leave.error} className="block" />
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function SharingScreen({ forecastId, forecastName, canWrite, onLeft }: { forecastId: string;
  forecastName: string; canWrite: boolean; onLeft: () => void }) {
  return (
    <div className="space-y-3 text-[12px]">
      <Emails forecastId={forecastId} canWrite={canWrite} />
      <People forecastId={forecastId} forecastName={forecastName} canWrite={canWrite} onLeft={onLeft} />
    </div>
  );
}
