import { useCallback, useEffect, useState } from "react";
import { Copy, KeyRound } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import {
  AdminKeyRefused,
  AdminNotConfigured,
  createApiUser,
  isRateLimited,
  fetchApiUsers,
  fetchScenarioOwners,
  renewApiUserKey,
  revokeApiUser,
  setApiUserPreviews,
  setScenarioOwner,
  setScenarioProfile,
  type ApiUser,
  type ExtractionProfile,
  type ScenarioOwnerRow,
} from "../lib/adminMonitor";
import { PREVIEW_FORECAST, PREVIEW_ONE_HEALTH, PREVIEW_REVIEW_STEPS } from "../lib/preview";

/** Users and their keys, in the admin panel.
 *
 *  Every API route needs a key since 31 October 2026, and each user has its own: it sees only
 *  the scenarios it creates or that the owner hands it, and the owner's key sees everything.
 *  A key is shown once, in the answer to its creation; the server keeps its hash only. To hand
 *  someone their key again, "New key" issues another one, shown the same way, and the old one
 *  stops working: everything else of the user stays. */
export function AdminUsers() {
  const { t, lang } = useI18n();
  const U = (k: string, vars?: Record<string, string | number>) => {
    let s = t(`admin.users.${k}`);
    for (const [name, v] of Object.entries(vars ?? {})) s = s.replace(`{${name}}`, String(v));
    return s;
  };
  const [users, setUsers] = useState<ApiUser[]>([]);
  const [scenarios, setScenarios] = useState<ScenarioOwnerRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const [issued, setIssued] = useState<{ name: string; key: string; renewed?: boolean } | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  // In the interface's language, as the rest of the panel says it (the server's text is
  // English); a refused or absent admin key is the monitor's to say, once, above.
  const say = useCallback((e: unknown) => {
    if (e instanceof AdminKeyRefused || e instanceof AdminNotConfigured) return;
    setError(isRateLimited(e) ? t("admin.tooManyRefused")
      : t("admin.readError").replace("{error}", e instanceof Error ? e.message : String(e)));
  }, [t]);

  const load = useCallback(async () => {
    try {
      const [u, s] = await Promise.all([fetchApiUsers(), fetchScenarioOwners()]);
      setUsers(u.users);
      setScenarios(s.scenarios);
      setError(null);
    } catch (e) {
      say(e);
    }
  }, [say]);
  useEffect(() => { void load(); }, [load]);

  const issue = async () => {
    if (!name.trim() || busy) return;
    setBusy(true);
    try {
      const r = await createApiUser(name.trim(), email.trim(), readOnly);
      setIssued({ name: r.user.name, key: r.key });
      setCopied(false);
      setName("");
      setEmail("");
      setReadOnly(false);
      await load();
    } catch (e) {
      say(e);
    } finally {
      setBusy(false);
    }
  };

  const renew = async (u: ApiUser) => {
    if (busy || !window.confirm(U("newKeyConfirm", { name: u.name }))) return;
    setBusy(true);
    try {
      const r = await renewApiUserKey(u.id);
      setIssued({ name: r.user.name, key: r.key, renewed: true });
      setCopied(false);
      await load();
    } catch (e) {
      say(e);
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (u: ApiUser) => {
    if (!window.confirm(U("revokeConfirm", { name: u.name }))) return;
    try {
      await revokeApiUser(u.id);
      await load();
    } catch (e) {
      say(e);
    }
  };

  // A preview switched on or off for one key: the line shows the server's answer.
  const togglePreview = async (u: ApiUser, name: string, on: boolean) => {
    const now = new Set(u.previews ?? []);
    if (on) now.add(name); else now.delete(name);
    try {
      const r = await setApiUserPreviews(u.id, [...now]);
      setUsers((list) => list.map((x) => (x.id === u.id ? { ...x, previews: r.user.previews ?? [] } : x)));
    } catch (e) {
      say(e);
    }
  };

  // How a review extracts: One Health (the T2.4 / T4.5 template) or the common study card and
  // its own grid. Nothing stored is deleted either way.
  const switchProfile = async (scenarioId: string, profile: ExtractionProfile) => {
    try {
      await setScenarioProfile(scenarioId, profile);
      setScenarios((list) => list.map((x) => (x.id === scenarioId ? { ...x, extraction_profile: profile } : x)));
    } catch (e) {
      say(e);
    }
  };

  const handOver = async (scenarioId: string, userId: string) => {
    try {
      await setScenarioOwner(scenarioId, userId || null);
      await load();
    } catch (e) {
      say(e);
    }
  };

  const active = users.filter((u) => !u.revoked_at);
  return (
    <div className="space-y-3 text-[12px]">
      <p className="text-white/60">{U("intro")}</p>
      {error && <p role="alert" className="text-rose-300">{error}</p>}
      <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); void issue(); }}>
        <input aria-label={U("name")} placeholder={U("name")} value={name} onChange={(e) => setName(e.target.value)}
          className="min-w-0 flex-1 rounded-lg border border-white/15 bg-white/5 px-2 py-1 text-white" />
        <input aria-label={U("email")} placeholder={U("email")} type="email" value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="min-w-0 flex-1 rounded-lg border border-white/15 bg-white/5 px-2 py-1 text-white" />
        <label className="inline-flex items-center gap-1 text-white/70" title={U("readOnlyHint")}>
          <input type="checkbox" checked={readOnly} onChange={(e) => setReadOnly(e.target.checked)} className="accent-brand-500" />
          {U("readOnly")}
        </label>
        <button type="submit" disabled={!name.trim() || busy}
          className="inline-flex items-center gap-1 rounded-lg bg-brand-500 px-3 py-1 text-onsolid disabled:opacity-40">
          <KeyRound size={12} /> {U("create")}
        </button>
      </form>
      {issued && (
        <div data-testid="issued-key" className="space-y-1 rounded-lg border border-amber-500/40 bg-amber-500/10 p-2">
          <p className="text-amber-200">{U(issued.renewed ? "newKeyOnce" : "keyOnce", { name: issued.name })}</p>
          <div className="flex items-center gap-2">
            <code className="min-w-0 flex-1 break-all rounded bg-white/5 px-2 py-1 text-white">{issued.key}</code>
            <button type="button"
              onClick={() => { void navigator.clipboard?.writeText(issued.key); setCopied(true); }}
              className="inline-flex items-center gap-1 rounded border border-white/15 px-2 py-1 text-white/80">
              <Copy size={12} /> {copied ? U("copied") : U("copy")}
            </button>
          </div>
        </div>
      )}
      {users.length === 0 ? (
        <p className="text-white/50">{U("empty")}</p>
      ) : (
        <ul className="divide-y divide-white/10">
          {users.map((u) => (
            <li key={u.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-1.5">
              <span className="font-medium text-white">{u.name}</span>
              {u.email && <span className="text-white/50">{u.email}</span>}
              <code className="text-muted">{u.key_prefix}…</code>
              {u.read_only && (
                <span className="rounded border border-sky-500/40 px-1.5 text-sky-300" title={U("readOnlyHint")}>
                  {U("readOnlyBadge")}
                </span>
              )}
              {u.guest && (
                <span className="rounded border border-brand-500/40 px-1.5 text-brand-300" title={U("guestHint")}>
                  {u.invited_by_name ? U("guestBy", { name: u.invited_by_name }) : U("guestBadge")}
                </span>
              )}
              <span className="text-white/50">{U("scenarios", { n: u.scenarios })}</span>
              {(u.member_of ?? 0) > 0 && <span className="text-white/50">{U("memberOf", { n: u.member_of ?? 0 })}</span>}
              {/* A key that works in the app always has the seven steps: the switch is left for
                  the read-only key of the demo tour, which films the tabs unless given them. */}
              {!u.revoked_at && u.read_only && (
                <label className="inline-flex items-center gap-1 text-white/70" title={U("previewStepsHint")}>
                  <input type="checkbox" className="accent-brand-500"
                    checked={(u.previews ?? []).includes(PREVIEW_REVIEW_STEPS)}
                    onChange={(e) => void togglePreview(u, PREVIEW_REVIEW_STEPS, e.target.checked)} />
                  {U("previewSteps")}
                </label>
              )}
              {!u.revoked_at && (
                <label className="inline-flex items-center gap-1 text-white/70" title={U("previewForecastHint")}>
                  <input type="checkbox" className="accent-brand-500"
                    checked={(u.previews ?? []).includes(PREVIEW_FORECAST)}
                    onChange={(e) => void togglePreview(u, PREVIEW_FORECAST, e.target.checked)} />
                  {U("previewForecast")}
                </label>
              )}
              {/* The reviews a key creates: One Health or the common study card. A read-only
                  key and an invited one create none. */}
              {!u.revoked_at && !u.read_only && !u.guest && (
                <label className="inline-flex items-center gap-1 text-white/70" title={U("oneHealthHint")}>
                  <input type="checkbox" className="accent-brand-500"
                    checked={(u.previews ?? []).includes(PREVIEW_ONE_HEALTH)}
                    onChange={(e) => void togglePreview(u, PREVIEW_ONE_HEALTH, e.target.checked)} />
                  {U("oneHealth")}
                </label>
              )}
              <span className="text-muted">
                {u.last_used_at ? U("lastUsed", { when: formatDate(u.last_used_at, lang, DATE_TIME) }) : U("never")}
              </span>
              {u.revoked_at ? (
                <span className="ml-auto text-rose-300">{U("revoked")}</span>
              ) : (
                <>
                <button type="button" onClick={() => void renew(u)} disabled={busy} title={U("newKeyHint")}
                  className="ml-auto inline-flex items-center gap-1 rounded border border-white/15 px-2 py-0.5 text-white/80 hover:bg-white/5 disabled:opacity-50">
                  <KeyRound size={12} /> {U("newKey")}
                </button>
                <button type="button" onClick={() => void revoke(u)}
                  className="rounded border border-rose-500/40 px-2 py-0.5 text-rose-300 hover:bg-rose-500/10">
                  {U("revoke")}
                </button>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
      <div className="space-y-1">
        <p className="font-medium text-white/80">{U("handTitle")}</p>
        <p className="text-white/50">{U("handIntro")}</p>
        <ul className="max-h-64 divide-y divide-white/10 overflow-y-auto">
          {scenarios.map((s) => (
            <li key={s.id} className="flex items-center gap-2 py-1">
              <span className="min-w-0 flex-1 truncate text-white/80" title={s.id}>{s.name}</span>
              <select aria-label={s.name} value={s.owner_user_id ?? ""}
                onChange={(e) => void handOver(s.id, e.target.value)}
                className="rounded border border-white/15 bg-white/5 px-1 py-0.5 text-white">
                <option value="">{U("masterOnly")}</option>
                {active.map((u) => <option key={u.id} value={u.id}>{u.name}</option>)}
              </select>
              <select aria-label={U("profileOf", { name: s.name })} title={U("profileHint")}
                value={s.extraction_profile ?? "one_health"}
                onChange={(e) => void switchProfile(s.id, e.target.value as ExtractionProfile)}
                className="rounded border border-white/15 bg-white/5 px-1 py-0.5 text-white">
                <option value="one_health">{U("profileOneHealth")}</option>
                <option value="generic">{U("profileGeneric")}</option>
              </select>
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}
