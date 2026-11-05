import React from "react";
import { KeyRound, Mail } from "lucide-react";
import { FixedLanguage, useI18n } from "../i18n/LanguageProvider";
import { ACCESS_REQUEST_EMAILS, accessRequestHref } from "../lib/accessRequest";

/** The screen LiteRev shows without a key, or after a key was refused.
 *
 *  Every API route needs a key since 31 October 2026, and each user has its own (one key per
 *  user, the scenarios not shared): without one the application has nothing it may show. The
 *  key stays in this browser, kept across visits only when asked. A visitor without one asks for
 *  it by email, from the link under the form. */
export function AccessKeyScreen(props: {
  refused: boolean;
  onSubmit: (key: string, remember: boolean) => void;
}) {
  // In English for every visitor: it is read before anyone could choose a language.
  return (
    <FixedLanguage lang="en">
      <KeyForm {...props} />
    </FixedLanguage>
  );
}

function KeyForm({ refused, onSubmit }: {
  refused: boolean;
  onSubmit: (key: string, remember: boolean) => void;
}) {
  const { t } = useI18n();
  const [key, setKey] = React.useState("");
  const [remember, setRemember] = React.useState(true);
  return (
    <div className="min-h-screen flex items-center justify-center bg-[rgb(var(--surface))] px-4">
      <form
        className="w-full max-w-md rounded-2xl border border-white/10 bg-white/5 p-6 space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          if (key.trim()) onSubmit(key.trim(), remember);
        }}
      >
        <h1 className="flex items-center gap-2 text-lg font-semibold text-white">
          <KeyRound size={18} /> {t("accessKey.title")}
        </h1>
        <p className="text-sm text-white/70">{t("accessKey.body")}</p>
        {refused && <p role="alert" className="text-sm text-rose-300">{t("accessKey.refused")}</p>}
        <input
          type="password"
          autoComplete="off"
          aria-label={t("accessKey.placeholder")}
          placeholder={t("accessKey.placeholder")}
          value={key}
          onChange={(e) => setKey(e.target.value)}
          className="w-full rounded-lg border border-white/15 bg-white/5 px-3 py-2 text-sm text-white placeholder:text-muted"
        />
        <label className="flex items-center gap-2 text-xs text-white/60">
          <input type="checkbox" checked={remember} onChange={(e) => setRemember(e.target.checked)} className="accent-brand-500" />
          {t("accessKey.remember")}
        </label>
        <button
          type="submit"
          disabled={!key.trim()}
          className="w-full rounded-lg bg-brand-500 px-3 py-2 text-sm font-medium text-onsolid disabled:opacity-40"
        >
          {t("accessKey.submit")}
        </button>
        <p className="flex flex-wrap items-center gap-x-1.5 border-t border-white/10 pt-4 text-sm text-white/70">
          <span>{t("accessKey.noKey")}</span>
          <a
            href={accessRequestHref(t("accessKey.requestSubject"), t("accessKey.requestBody"))}
            className="inline-flex items-center gap-1 font-medium text-brand-300 underline underline-offset-2 hover:text-brand-200"
          >
            <Mail size={14} aria-hidden="true" /> {t("accessKey.requestLink")}
          </a>
        </p>
        <p className="text-xs text-white/50">{t("accessKey.requestNote").replace("{emails}", ACCESS_REQUEST_EMAILS.join(t("accessKey.and")))}</p>
      </form>
    </div>
  );
}
