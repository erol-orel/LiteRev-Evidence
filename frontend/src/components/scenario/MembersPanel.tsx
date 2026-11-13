// Who works on a review, and how people join it (api/members.py): the owner invites for a role
// by a link, changes a role or removes a member; a member sees who else works on it, and may
// leave. Opened from the review's header ("Share" for its owner, the role chip for a member).
import { useCallback, useEffect, useId, useState } from "react";
import { Check, Copy, Link2, LogOut, Trash2, Users, X } from "lucide-react";
import { useI18n } from "../../i18n/LanguageProvider";
import {
  createScenarioInvitation, getScenarioMembers, invitationLink, leaveScenario, removeScenarioMember,
  revokeScenarioInvitation, setScenarioMemberRole,
  type MemberRole, type ScenarioMembers,
} from "../../lib/api";
import { copyText } from "../../lib/clipboard";
import { DATE, formatDate } from "../../lib/formatDate";
import { useAction } from "../../lib/useAction";
import { useEscape } from "../../lib/useEscape";
import { ActionError } from "../ActionError";
import { Backdrop } from "../Backdrop";

const ROLES: readonly MemberRole[] = ["reviewer", "viewer"];

export function MembersPanel({ scenarioId, scenarioName, onClose, onLeft }: {
  scenarioId: string;
  scenarioName: string;
  onClose: () => void;
  /** After the member left the review: it no longer exists for this key. */
  onLeft?: () => void;
}) {
  const { t, lang } = useI18n();
  const titleId = useId();
  const [data, setData] = useState<ScenarioMembers | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // The link of the invitation just made: shown once, as the server shows its token once.
  const [made, setMade] = useState<{ link: string; role: MemberRole } | null>(null);
  const [copied, setCopied] = useState(false);
  const [role, setRole] = useState<MemberRole>("reviewer");
  const [label, setLabel] = useState("");
  useEscape(true, onClose);

  const load = useCallback(() => {
    getScenarioMembers(scenarioId)
      .then((d) => { setData(d); setLoadError(null); })
      .catch((e) => setLoadError(e instanceof Error ? e.message : String(e)));
  }, [scenarioId]);
  useEffect(() => { load(); }, [load]);

  const invite = useAction(async () => {
    const r = await createScenarioInvitation(scenarioId, { role, label: label.trim() || undefined });
    setMade({ link: invitationLink(r.token), role });
    setCopied(false);
    setLabel("");
    load();
  });
  const change = useAction(async (userId: string, next: MemberRole) => {
    setData(await setScenarioMemberRole(scenarioId, userId, next));
  });
  const remove = useAction(async (userId: string, name: string | null) => {
    if (!window.confirm(t("members.removeConfirm").replace("{name}", name || "?"))) return;
    setData(await removeScenarioMember(scenarioId, userId));
  });
  const revoke = useAction(async (id: number) => {
    await revokeScenarioInvitation(scenarioId, id);
    load();
  });
  const leave = useAction(async () => {
    if (!window.confirm(t("members.leaveConfirm").replace("{name}", scenarioName))) return;
    await leaveScenario(scenarioId);
    onLeft?.();
  });

  const owner = data?.my_role === "owner";
  const roleName = (r: string) => t(`members.role.${r}`);

  return (
    <Backdrop onClose={onClose} className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4">
      <div role="dialog" aria-modal="true" aria-labelledby={titleId} data-testid="members-panel"
        className="w-full max-w-lg max-h-[90vh] overflow-y-auto space-y-4 rounded-2xl border border-white/10 bg-[rgb(var(--surface))] p-4 shadow-2xl">
        <div className="flex items-start gap-2">
          <h2 id={titleId} className="flex flex-1 items-center gap-2 text-sm font-semibold text-white">
            <Users size={14} className="shrink-0 text-brand-400" />
            <span className="min-w-0 break-words">{t("members.title").replace("{name}", scenarioName)}</span>
          </h2>
          <button type="button" onClick={onClose} aria-label={t("common.close")}
            className="rounded-lg p-1 text-muted hover:bg-white/10 hover:text-white">
            <X size={14} />
          </button>
        </div>

        {loadError && <p role="alert" className="text-xs text-rose-300">{loadError}</p>}
        {!data && !loadError && <p className="text-xs text-muted">{t("common.loadingEllipsis")}</p>}

        {data && (
          <>
            <ul className="space-y-1.5 text-xs" aria-label={t("members.listLabel")}>
              <li className="flex items-center gap-2 rounded-lg border border-white/8 bg-white/3 px-2.5 py-1.5">
                <span className="flex-1 text-white">{data.owner.name || t("members.ownerUnnamed")}</span>
                <span className="text-muted">{roleName("owner")}{owner ? ` · ${t("members.you")}` : ""}</span>
              </li>
              {data.members.map((m) => (
                <li key={m.user_id} data-testid="member-row"
                  className="flex flex-wrap items-center gap-2 rounded-lg border border-white/8 bg-white/3 px-2.5 py-1.5">
                  <span className="flex-1 min-w-0 break-words text-white">
                    {m.name || m.user_id}
                    {m.guest && <span className="ml-1.5 text-[10px] text-muted">{t("members.guest")}</span>}
                    {m.revoked && <span className="ml-1.5 text-[10px] text-rose-300">{t("members.revoked")}</span>}
                  </span>
                  {owner ? (
                    <>
                      <select value={m.role} disabled={change.busy}
                        aria-label={t("members.roleOf").replace("{name}", m.name || m.user_id)}
                        onChange={(e) => void change.run(m.user_id, e.target.value as MemberRole)}
                        className="rounded-lg border border-white/15 bg-white/5 px-2 py-1 text-[11px] text-white">
                        {ROLES.map((r) => <option key={r} value={r}>{roleName(r)}</option>)}
                      </select>
                      <button type="button" disabled={remove.busy}
                        onClick={() => void remove.run(m.user_id, m.name)}
                        aria-label={t("members.remove").replace("{name}", m.name || m.user_id)}
                        className="rounded-lg p-1 text-muted hover:bg-white/10 hover:text-rose-300 disabled:opacity-50">
                        <Trash2 size={12} />
                      </button>
                    </>
                  ) : (
                    <span className="text-muted">{roleName(m.role)}</span>
                  )}
                </li>
              ))}
              {data.members.length === 0 && <li className="text-muted">{t("members.none")}</li>}
            </ul>
            <ActionError error={change.error ?? remove.error} className="block" />

            <dl className="space-y-1 text-[11px] leading-4 text-white/60">
              {ROLES.map((r) => (
                <div key={r}><dt className="inline font-semibold text-white/80">{roleName(r)}: </dt>
                  <dd className="inline">{t(`members.roleHint.${r}`)}</dd></div>
              ))}
            </dl>

            {owner && (
              <section className="space-y-2 border-t border-white/10 pt-3" aria-label={t("members.inviteTitle")}>
                <h3 className="text-xs font-semibold text-white">{t("members.inviteTitle")}</h3>
                <form className="flex flex-wrap items-end gap-2"
                  onSubmit={(e) => { e.preventDefault(); void invite.run(); }}>
                  <label className="space-y-1">
                    <span className="block text-[11px] text-white/60">{t("members.inviteRole")}</span>
                    <select value={role} onChange={(e) => setRole(e.target.value as MemberRole)} disabled={invite.busy}
                      className="rounded-lg border border-white/15 bg-white/5 px-2 py-1.5 text-xs text-white">
                      {ROLES.map((r) => <option key={r} value={r}>{roleName(r)}</option>)}
                    </select>
                  </label>
                  <label className="flex-1 min-w-[10rem] space-y-1">
                    <span className="block text-[11px] text-white/60">{t("members.inviteLabel")}</span>
                    <input type="text" value={label} maxLength={120} disabled={invite.busy}
                      onChange={(e) => setLabel(e.target.value)} placeholder={t("members.inviteLabelPlaceholder")}
                      className="w-full rounded-lg border border-white/15 bg-white/5 px-2.5 py-1.5 text-xs text-white placeholder:text-muted" />
                  </label>
                  <button type="submit" disabled={invite.busy}
                    className="flex items-center gap-1.5 rounded-lg bg-brand-500 px-3 py-1.5 text-xs font-semibold text-onsolid hover:brightness-90 disabled:opacity-50">
                    <Link2 size={12} /> {t("members.inviteSubmit")}
                  </button>
                </form>
                <ActionError error={invite.error} className="block" />
                {made && (
                  <div role="status" data-testid="invitation-link"
                    className="space-y-1.5 rounded-lg border border-brand-500/30 bg-brand-500/10 p-2.5">
                    <p className="text-[11px] text-white/80">
                      {t("members.linkMade").replace("{role}", roleName(made.role))}
                    </p>
                    <div className="flex items-center gap-2">
                      <input readOnly value={made.link} aria-label={t("members.linkLabel")}
                        onFocus={(e) => e.currentTarget.select()}
                        className="min-w-0 flex-1 rounded-lg border border-white/15 bg-white/5 px-2 py-1 font-mono text-[11px] text-white" />
                      <button type="button"
                        onClick={async () => setCopied(await copyText(made.link))}
                        className="flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1 text-[11px] text-white/80 hover:bg-white/10">
                        {copied ? <Check size={11} /> : <Copy size={11} />} {copied ? t("members.copied") : t("members.copy")}
                      </button>
                    </div>
                    <p className="text-[11px] leading-4 text-muted">{t("members.linkNote")}</p>
                  </div>
                )}
                {data.invitations.length > 0 && (
                  <ul className="space-y-1 text-[11px]" aria-label={t("members.waiting")}>
                    {data.invitations.map((i) => (
                      <li key={i.id} data-testid="invitation-row"
                        className="flex flex-wrap items-center gap-2 rounded-lg border border-white/8 px-2.5 py-1">
                        <span className="flex-1 min-w-0 break-words text-white/80">
                          {i.label || t("members.noLabel")} · {roleName(i.role)}
                        </span>
                        <span className="text-muted">
                          {t("members.until").replace("{date}", formatDate(i.expires_at, lang, DATE))}
                        </span>
                        <button type="button" disabled={revoke.busy} onClick={() => void revoke.run(i.id)}
                          className="rounded-lg border border-white/15 px-2 py-0.5 text-white/70 hover:bg-white/10 disabled:opacity-50">
                          {t("members.revoke")}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <ActionError error={revoke.error} className="block" />
              </section>
            )}

            {!owner && (
              <div className="flex items-center justify-between gap-2 border-t border-white/10 pt-3">
                <p className="text-[11px] text-white/70">
                  {t("members.yourRole").replace("{role}", roleName(data.my_role))}
                </p>
                <button type="button" disabled={leave.busy} onClick={() => void leave.run()}
                  className="flex items-center gap-1.5 rounded-lg border border-white/15 px-2.5 py-1 text-[11px] text-white/70 hover:bg-white/10 disabled:opacity-50">
                  <LogOut size={11} /> {t("members.leave")}
                </button>
              </div>
            )}
            <ActionError error={leave.error} className="block" />
          </>
        )}
      </div>
    </Backdrop>
  );
}
