// The page an invitation link opens (`#invite=lri_...`, lib/api.ts `invitationLink`): which
// review, which role, who invited; then accept it with the key in this browser, or, without
// one, with a name, which makes a key of one's own, shown once (api/members.py).
import { useEffect, useState } from "react";
import { Check, Copy, KeyRound, Users } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import {
  acceptInvitation, previewInvitation, setApiKey,
  type InvitationAccepted, type InvitationPreview,
} from "../lib/api";
import { copyText } from "../lib/clipboard";
import { DATE, formatDate } from "../lib/formatDate";
import { useAction } from "../lib/useAction";
import { ActionError } from "./ActionError";

/** Where the review opens once the invitation is accepted: the app with `?scenario=`, the
 *  invitation out of the address. A forecast's (`lrf_`, api/forecast_sharing.py) opens on the
 *  services' front door, `#ops=<id>`. */
function openJoined(r: Pick<InvitationAccepted, "kind" | "scenario_id" | "forecast_id">): void {
  const loc = globalThis.location;
  if (!loc) return;
  if (r.kind === "forecast" && r.forecast_id) {
    loc.replace(`${loc.pathname}#ops=${encodeURIComponent(r.forecast_id)}`);
    loc.reload();
    return;
  }
  loc.replace(`${loc.pathname}?scenario=${encodeURIComponent(r.scenario_id ?? "")}`);
}

export function InvitePage({ token, hasKey }: {
  token: string;
  /** A key is in this browser, and the server has not refused it. */
  hasKey: boolean;
}) {
  const { t, lang } = useI18n();
  const [preview, setPreview] = useState<InvitationPreview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  // Without a key in this browser, or choosing not to use it: join with a name.
  const [byName, setByName] = useState(!hasKey);
  const [name, setName] = useState("");
  const [done, setDone] = useState<InvitationAccepted | null>(null);
  const [copied, setCopied] = useState(false);
  const [remember, setRemember] = useState(true);

  useEffect(() => {
    let alive = true;
    previewInvitation(token)
      .then((p) => { if (alive) setPreview(p); })
      .catch((e) => { if (alive) setLoadError(e instanceof Error ? e.message : String(e)); });
    return () => { alive = false; };
  }, [token]);

  const accept = useAction(async () => {
    const r = await acceptInvitation(token, byName ? { name: name.trim(), withKey: false } : { withKey: true });
    if (r.key) {
      setDone(r);                                   // the key, shown once, before anything else
    } else {
      openJoined(r);
    }
  });

  const forecast = preview?.kind === "forecast" || token.startsWith("lrf_");
  const roleName = (r: string) => t(forecast ? `forecast.share.role.${r}` : `members.role.${r}`);
  const roleHint = (r: string) => t(forecast ? `forecast.share.roleHint.${r}` : `members.roleHint.${r}`);

  return (
    <div className="min-h-screen flex items-center justify-center bg-[rgb(var(--surface))] px-4">
      <div className="w-full max-w-md space-y-4 rounded-2xl border border-white/10 bg-white/5 p-6" data-testid="invite-page">
        <h1 className="flex items-center gap-2 text-lg font-semibold text-white">
          <Users size={18} /> {t(forecast ? "invite.titleForecast" : "invite.title")}
        </h1>

        {loadError && <p role="alert" className="text-sm text-rose-300">{loadError}</p>}
        {!preview && !loadError && <p className="text-sm text-muted">{t("common.loadingEllipsis")}</p>}

        {preview && preview.state !== "open" && (
          <p role="alert" className="text-sm text-gold-300">{preview.message}</p>
        )}

        {preview && preview.state === "open" && !done && (
          <>
            <p className="text-sm text-white/80">
              {t("invite.body")
                .replace("{who}", preview.invited_by || t("members.ownerUnnamed"))
                .replace("{name}", preview.scenario_name)
                .replace("{role}", roleName(preview.role))}
            </p>
            <p className="text-xs leading-5 text-white/60">{roleHint(preview.role)}</p>
            {preview.expires_at && (
              <p className="text-xs text-muted">
                {t("invite.until").replace("{date}", formatDate(preview.expires_at, lang, DATE))}
              </p>
            )}
            <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); void accept.run(); }}>
              {byName ? (
                <>
                  <label className="block space-y-1">
                    <span className="text-xs text-white/70">{t("invite.nameLabel")}</span>
                    <input type="text" value={name} maxLength={80} required autoComplete="name"
                      onChange={(e) => setName(e.target.value)}
                      className="w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-sm text-white" />
                  </label>
                  <p className="text-[11px] leading-4 text-muted">{t(forecast ? "invite.nameNoteForecast" : "invite.nameNote")}</p>
                </>
              ) : (
                <p className="flex items-center gap-1.5 text-xs text-white/70">
                  <KeyRound size={12} /> {t("invite.withKey")}
                </p>
              )}
              <ActionError error={accept.error} className="block" />
              <button type="submit" disabled={accept.busy || (byName && !name.trim())}
                className="w-full rounded-lg bg-brand-500 px-3 py-2 text-sm font-medium text-onsolid disabled:opacity-40">
                {t("invite.accept")}
              </button>
              {hasKey && (
                <button type="button" onClick={() => setByName(!byName)}
                  className="w-full text-center text-xs text-brand-300 underline underline-offset-2">
                  {byName ? t("invite.useMyKey") : t("invite.joinByName")}
                </button>
              )}
            </form>
          </>
        )}

        {done?.key && (
          <div className="space-y-3" role="status" data-testid="invite-key">
            <p className="text-sm text-white/80">{t("invite.keyMade").replace("{name}", done.scenario_name)}</p>
            <div className="flex items-center gap-2">
              <input readOnly value={done.key} aria-label={t("invite.keyLabel")}
                onFocus={(e) => e.currentTarget.select()}
                className="min-w-0 flex-1 rounded-lg border border-white/15 bg-white/5 px-2 py-1.5 font-mono text-xs text-white" />
              <button type="button" onClick={async () => setCopied(await copyText(done.key ?? ""))}
                className="flex items-center gap-1 rounded-lg border border-white/15 px-2 py-1.5 text-xs text-white/80 hover:bg-white/10">
                {copied ? <Check size={12} /> : <Copy size={12} />} {copied ? t("members.copied") : t("members.copy")}
              </button>
            </div>
            <p className="text-xs leading-5 text-gold-300">{t("invite.keyNote")}</p>
            <label className="flex items-center gap-2 text-xs text-white/60">
              <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="accent-brand-500" />
              {t("accessKey.remember")}
            </label>
            <button type="button"
              onClick={() => { setApiKey(done.key ?? "", remember); openJoined(done); }}
              className="w-full rounded-lg bg-brand-500 px-3 py-2 text-sm font-medium text-onsolid">
              {t(done.kind === "forecast" ? "invite.openForecast" : "invite.open")}
            </button>
          </div>
        )}

        {(loadError || (preview && preview.state !== "open")) && (
          <button type="button" onClick={() => globalThis.location?.replace(globalThis.location.pathname)}
            className="w-full rounded-lg border border-white/15 px-3 py-2 text-sm text-white/80 hover:bg-white/10">
            {t("invite.toApp")}
          </button>
        )}
      </div>
    </div>
  );
}
