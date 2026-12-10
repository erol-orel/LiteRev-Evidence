import React from "react";
import { ClipboardList, Loader2, Sparkles } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { errorText, fetchStudyCard, startStudyCard } from "../lib/api";
import type { StudyCardData } from "../lib/api";
import { useCanWrite, useIsReadOnly } from "../lib/access";
import { conceptRequestSentence } from "../lib/conceptMap";
import { countryName } from "../lib/countries";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { CostHint } from "./CostHint";
import { useSpendConfirm } from "../lib/spendConfirm";

/** How often the panel reads the card again while a pass runs or a request waits. */
const POLL_MS = 5000;

function Bars({ rows, label }: { rows: { key: string; text: string; n: number }[]; label: string }) {
  const max = Math.max(1, ...rows.map((r) => r.n));
  return (
    <ul aria-label={label} className="space-y-1">
      {rows.map((r) => (
        <li key={r.key} className="flex items-center gap-2 text-[11px] text-white/70">
          <span className="w-40 shrink-0 truncate" title={r.text}>{r.text}</span>
          <span className="h-1.5 rounded bg-brand-500/50" style={{ width: `${Math.max(4, (r.n / max) * 100)}%`, maxWidth: "60%" }} />
          <span className="tabular-nums text-white/50">{r.n}</span>
        </li>
      ))}
    </ul>
  );
}

/** The study card of a review: where, when and on how many units the data of its relevant
 *  papers were collected, counted over ALL of them (api/digest.py), and how many carry their
 *  card. A paper whose PICO came before the card is read for it by a short pass, run here on
 *  request (priced first) or by the pipeline; reading the panel never starts it. */
export function StudyCardPanel({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  const T = (k: string) => t(`scenarioDetail.studyCard.${k}`);
  const mayWrite = useCanWrite();
  const confirmSpend = useSpendConfirm();
  const readOnly = useIsReadOnly();
  const [data, setData] = React.useState<StudyCardData | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [busy, setBusy] = React.useState(false);
  const [msg, setMsg] = React.useState<string | null>(null);
  const [tick, setTick] = React.useState(0);

  React.useEffect(() => {
    let alive = true;
    fetchStudyCard(scenarioId)
      .then((d) => { if (alive) { setData(d); setError(null); } })
      .catch((e) => { if (alive) setError(errorText(e)); });
    return () => { alive = false; };
  }, [scenarioId, tick]);

  const waiting = !!data && (data.running || (!!data.request && !data.request.gave_up));
  React.useEffect(() => {
    if (!waiting) return;
    const id = window.setTimeout(() => setTick((n) => n + 1), POLL_MS);
    return () => window.clearTimeout(id);
  }, [waiting, data]);

  if (error && !data) {
    return <p className="text-xs text-rose-300" data-testid="study-card">{T("error")} {error}</p>;
  }
  if (!data) {
    return (
      <p className="flex items-center gap-2 text-xs text-white/50" data-testid="study-card">
        <Loader2 size={12} className="animate-spin" />{T("loading")}
      </p>
    );
  }

  const pending = data.n_pending;
  const when = (iso: string) => formatDate(iso, lang, DATE_TIME);
  const requestLine = conceptRequestSentence(data.request, data.running, data.request?.remaining ?? pending, T, when);
  const canRun = mayWrite && !data.running && pending > 0;
  const fill = (k: string, v: Record<string, string | number>) =>
    Object.entries(v).reduce((s, [key, val]) => s.replace(`{${key}}`, String(val)), T(k));

  const run = async () => {
    if (!confirmSpend([{ kind: "study_card", calls: pending }], fill("confirm", { n: pending }))) return;
    setBusy(true);
    setMsg(null);
    try {
      const r = await startStudyCard(scenarioId);
      if (r.status === "no_llm") setMsg(T("noLlm"));
      setTick((n) => n + 1);
    } catch (e) {
      setMsg(`${T("failed")} ${errorText(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const countries = (data.by_country ?? []).map((r) => ({ key: r.value, text: countryName(r.value, lang), n: r.n }));
  const regions = (data.by_region ?? []).map((r) => ({
    key: `${r.value}|${r.country ?? ""}`, n: r.n,
    text: r.country ? `${r.value} (${countryName(r.country, lang)})` : r.value,
  }));
  const decades = (data.by_decade ?? []).map((r) => ({ key: String(r.value), text: fill("decade", { from: r.value }), n: r.n }));
  const moreCountries = (data.countries_total ?? 0) - countries.length;
  const moreRegions = (data.regions_total ?? 0) - regions.length;
  const num = (n: number | null) => (n === null ? "?" : n.toLocaleString(lang));
  // Each chart reads its own field of the cards, a closed word: the label is the panel's.
  const appraisal = ([["setting", "settings"], ["funding", "fundings"], ["biasRisk", "biasRisks"]] as const)
    .map(([title, words]) => {
      const rows = title === "setting" ? data.by_setting : title === "funding" ? data.by_funding : data.by_bias_risk;
      return { title, rows: (rows ?? []).map((r) => ({ key: r.value, text: T(`${words}.${r.value}`), n: r.n })) };
    });

  return (
    <section className="space-y-3 rounded-2xl border border-white/10 bg-white/3 p-4" data-testid="study-card">
      <div className="flex items-start gap-3">
        <div className="rounded-xl border border-white/10 bg-white/5 p-2 shrink-0">
          <ClipboardList size={14} className="text-brand-400" />
        </div>
        <div>
          <h4 className="text-sm font-semibold text-white">{T("title")}</h4>
          <p className="text-xs text-white/50 mt-0.5">{T("subtitle")}</p>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-xs text-white/60">
        <span>{fill("coverage", { n: data.n_with_card, total: data.n_relevant })}</span>
        {pending > 0 && <span>{fill("pending", { n: pending })}</span>}
        {data.n_given_up > 0 && <span>{fill("givenUp", { n: data.n_given_up })}</span>}
        {data.n_without_pico > 0 && <span>{fill("withoutPico", { n: data.n_without_pico })}</span>}
        {data.running && (
          <span className="flex items-center gap-1 text-brand-300">
            <Loader2 size={11} className="animate-spin" />
            {fill("running", { done: data.job?.done ?? 0, total: data.job?.total ?? pending })}
          </span>
        )}
        {requestLine && <span className="text-amber-300/80">{requestLine}</span>}
        {canRun && (
          <button type="button" disabled={busy} onClick={() => void run()}
            className="flex items-center gap-1.5 rounded-lg border border-brand-500/40 bg-brand-500/15 px-2.5 py-1 text-[11px] font-medium text-brand-300 hover:bg-brand-500/25 transition disabled:opacity-50">
            {busy ? <Loader2 size={11} className="animate-spin" /> : <Sparkles size={11} />}
            {fill("run", { n: pending })}
          </button>
        )}
        {canRun && <CostHint kind="study_card" calls={pending} />}
        {readOnly && pending > 0 && <span className="text-faint">{T("needsKey")}</span>}
        {msg && <span className="text-rose-300">{msg}</span>}
      </div>

      {!data.complete && <p className="text-xs text-amber-300/80">{T("incomplete")}</p>}

      {data.n_with_card > 0 && (
        <div className="grid gap-4 md:grid-cols-2">
          <div className="space-y-1.5">
            <h5 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{T("countries")}</h5>
            {countries.length ? <Bars rows={countries} label={T("countries")} /> : <p className="text-[11px] text-muted">{T("none")}</p>}
            {moreCountries > 0 && <p className="text-[11px] text-muted">{fill("more", { n: moreCountries })}</p>}
            <p className="text-[11px] text-muted">
              {fill("countryNote", { multi: data.n_multi_country ?? 0, none: data.n_no_country ?? 0 })}
            </p>
          </div>
          <div className="space-y-1.5">
            <h5 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{T("regions")}</h5>
            {regions.length ? <Bars rows={regions} label={T("regions")} /> : <p className="text-[11px] text-muted">{T("none")}</p>}
            {moreRegions > 0 && <p className="text-[11px] text-muted">{fill("more", { n: moreRegions })}</p>}
          </div>
          <div className="space-y-1.5">
            <h5 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{T("period")}</h5>
            {data.n_with_period ? (
              <>
                <p className="text-[11px] text-white/60">
                  {fill("periodRange", { from: data.period_min ?? "?", to: data.period_max ?? "?", n: data.n_with_period })}
                </p>
                <Bars rows={decades} label={T("period")} />
              </>
            ) : <p className="text-[11px] text-muted">{T("none")}</p>}
          </div>
          <div className="space-y-1.5">
            <h5 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{T("sample")}</h5>
            {(data.by_unit ?? []).length ? (
              <table className="w-full text-[11px] text-white/70">
                <thead>
                  <tr className="text-left text-muted">
                    <th className="font-normal">{T("unit")}</th><th className="font-normal">{T("papers")}</th>
                    <th className="font-normal">{T("median")}</th><th className="font-normal">{T("range")}</th>
                  </tr>
                </thead>
                <tbody>
                  {(data.by_unit ?? []).map((u) => (
                    <tr key={u.value}>
                      <td>{T(`units.${u.value}`)}</td>
                      <td className="tabular-nums">{u.n}</td>
                      <td className="tabular-nums">{num(u.median)} [{num(u.p25)}-{num(u.p75)}]</td>
                      <td className="tabular-nums">{num(u.min)}-{num(u.max)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : <p className="text-[11px] text-muted">{T("none")}</p>}
          </div>
          {(data.n_with_appraisal ?? 0) > 0 && appraisal.map(({ title, rows }) => (
            <div key={title} className="space-y-1.5" data-testid={`study-card-${title}`}>
              <h5 className="text-[11px] font-semibold uppercase tracking-wider text-white/60">{T(title)}</h5>
              {rows.length ? <Bars rows={rows} label={T(title)} /> : <p className="text-[11px] text-muted">{T("none")}</p>}
              <p className="text-[11px] text-muted">{fill("appraisalNote", { n: data.n_with_appraisal ?? 0 })}</p>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
