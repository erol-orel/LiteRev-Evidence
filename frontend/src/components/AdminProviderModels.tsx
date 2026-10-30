import { useI18n } from "../i18n/LanguageProvider";
import { claudeSettingsLabel, priceCardLabel, type ClaudeSettings, type PriceCard,
  type ProviderContext } from "../lib/adminMonitor";

const ROLES = ["bulk", "write", "chat", "embedding"] as const;

/** A model's price under its name, per million tokens, input / output, and its long-prompt
 *  price where it has one. */
function Price({ card }: { card: PriceCard | null | undefined }) {
  const { t } = useI18n();
  if (!card) return null;
  return <span data-testid="provider-price" className="block font-sans text-[10px] text-white/45">{priceCardLabel(card, t)}</span>;
}

/** Under a Claude model: the effort and the thinking it is sent, which the panel's reasoning
 *  effort (OpenAI's setting) does not change. */
function Settings({ settings }: { settings: ClaudeSettings | null | undefined }) {
  const { t } = useI18n();
  if (!settings) return null;
  return <span data-testid="provider-claude-settings" className="block font-sans text-[10px] text-white/45">{claudeSettingsLabel(settings, t)}</span>;
}

/** Under the provider switch of the limits: the model each role uses under each provider and
 *  its price per million tokens, the provider in force emphasised, and that embeddings stay on
 *  OpenAI whatever it is; under each Claude model, the effort and thinking it is sent, and that
 *  the panel's reasoning effort reaches OpenAI's models only. Says so when the server cannot
 *  switch to Claude (no key, or no SDK). */
export function ProviderModels({ provider }: { provider: ProviderContext | null | undefined }) {
  const { t } = useI18n();
  if (!provider) return null;
  const P = (k: string) => t(`admin.limits.provider.${k}`);
  const roleLabel = (role: string) => {
    const said = t(`admin.pauses.roles.${role}`);
    return said.startsWith("admin.") ? role : said;
  };
  const cell = (active: boolean) => `py-0.5 pr-2 font-mono ${active ? "font-medium text-white" : "text-white/45"}`;
  return (
    <div data-testid="provider-models" className="rounded-xl border border-white/10 bg-white/[0.02] px-3 py-2">
      <p className="text-[11px] font-medium text-white/70">{P("title")}</p>
      <div className="overflow-x-auto">
        <table className="mt-1 w-full text-[11px]">
          <thead>
            <tr className="text-left text-white/45">
              <th className="py-0.5 pr-2 font-normal">{P("role")}</th>
              {(["openai", "anthropic"] as const).map((p) => (
                <th key={p} className="py-0.5 pr-2 font-normal" data-active={provider.current === p}>
                  {P(p)}{provider.current === p && <span className="text-white/70"> · {P("inUse")}</span>}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROLES.map((role) => {
              const m = provider.models[role];
              if (!m) return null;
              // The embedding role is OpenAI's under either provider.
              const onClaude = provider.current === "anthropic" && m.anthropic != null;
              const price = provider.prices?.[role];
              return (
                <tr key={role} data-testid={`provider-role-${role}`} className="border-t border-white/5">
                  <td className="py-0.5 pr-2 text-white/65">{roleLabel(role)}</td>
                  <td className={cell(!onClaude)}><span>{m.openai}</span><Price card={price?.openai} /></td>
                  <td className={cell(onClaude)}>
                    {m.anthropic != null
                      ? <><span>{m.anthropic}</span><Price card={price?.anthropic} />
                          <Settings settings={provider.claude_settings?.[role]} /></>
                      : <span className="font-sans italic text-white/45">{P("embeddingsStay")}</span>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {provider.prices && <p className="mt-1 text-[10px] text-white/45">{P("pricesNote")}</p>}
      {provider.claude_settings && <p data-testid="provider-effort-note" className="mt-1 text-[10px] text-white/45">{P("effortNote")}</p>}
      {!provider.anthropic_key
        ? <p role="status" className="mt-1 text-[11px] text-amber-300">{P("noKey")}</p>
        : !provider.anthropic_sdk && <p role="status" className="mt-1 text-[11px] text-amber-300">{P("noSdk")}</p>}
    </div>
  );
}
