/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The epidemiological parameters pooled over the relevant corpus.
import React from "react";
import { formatEpiInterval, formatEpiNumber } from "../../../lib/epiFormat";
import { useI18n } from "../../../i18n/LanguageProvider";
import { tOr } from "../../../i18n/tOr";
import {
  errorText, getScenarioVariables, fetchEpidemicParameterCandidates, extractEpidemicParameters,
  type EpidemicParameterCandidates, type EpiPooling, type EpiPoolingMethod,
  type PooledEpidemicParameter,
} from "../../../lib/api";
import { useCanWrite } from "../../../lib/access";
import { unitLabel } from "../sharedValues";
import { CostHint } from "../../CostHint";
import { useSpendConfirm } from "../../../lib/spendConfirm";

/** How a parameter was pooled, said beside its value: a random-effects meta-analysis (its
 *  studies, scale, heterogeneity, prediction interval and the quality sensitivity analysis),
 *  the quality-weighted mean and why (too few studies give an uncertainty), one study, or the
 *  model's narrative estimate. Nothing for a parameter that carries no method (a spec written
 *  before the methods were recorded, a value typed by hand). */
export function EpiMethodNote({ p }: {
  p: { method?: EpiPoolingMethod | null; pooling?: EpiPooling | null; n_studies?: number | null;
       unit?: string | null };
}) {
  const { t } = useI18n();
  const method = p.method ?? p.pooling?.method ?? null;
  if (!method) return null;
  const pl: EpiPooling = p.pooling ?? { method: "single_study" };
  const key = "scenarioDetail.epiParams";
  const parts: string[] = [];
  if (method === "random_effects") {
    parts.push(t(`${key}.method.random_effects`)
      .replace("{k}", String(pl.k ?? p.n_studies ?? "-"))
      .replace("{scale}", t(`${key}.scale.${pl.scale === "logit" ? "logit" : "log"}`)));
    if (pl.heterogeneity) {
      parts.push(t(`${key}.heterogeneity`)
        .replace("{i2}", pl.heterogeneity.I2.toFixed(0))
        .replace("{band}", t(`${key}.bands.${pl.heterogeneity.band}`)));
    }
    if (pl.pi_low != null && pl.pi_high != null) {
      parts.push(t(`${key}.prediction`).replace("{pi}", formatEpiInterval(pl.pi_low, pl.pi_high, p.unit)));
    }
    // The sensitivity analysis is the pool without the studies a reviewer judged at high
    // risk of bias. Where nothing is judged yet, the panel says so rather than show nothing:
    // a reader must know the estimate rests on studies no one has appraised.
    if (pl.risk_of_bias?.available && pl.risk_of_bias.value != null) {
      parts.push(t(`${key}.rob`)
        .replace("{n}", String(pl.risk_of_bias.n_dropped ?? 0))
        .replace("{value}", formatEpiNumber(pl.risk_of_bias.value, p.unit))
        .replace("{ci}", formatEpiInterval(pl.risk_of_bias.ci_low, pl.risk_of_bias.ci_high, p.unit)));
    } else if (pl.risk_of_bias?.reason === "no_validated_judgement") {
      parts.push(t(`${key}.robNone`));
    }
    if (pl.n_interval_assumed) parts.push(t(`${key}.assumed`).replace("{n}", String(pl.n_interval_assumed)));
    if (pl.n_without_uncertainty) {
      parts.push(t(`${key}.withoutUncertainty`).replace("{n}", String(pl.n_without_uncertainty)));
    }
  } else if (method === "weighted_mean") {
    parts.push(t(`${key}.method.weighted_mean`)
      .replace("{k}", String(pl.k_with_uncertainty ?? 0))
      .replace("{n}", String(p.n_studies ?? "-"))
      .replace("{min}", String(pl.min_studies ?? 3)));
    // Its interval is the spread of the studies, not a 95% CI of the mean: said so.
    parts.push(t(`${key}.studySpread`));
    const capped = typeof pl.weights === "object" ? pl.weights?.n_unweighted : 0;
    if (capped) parts.push(t(`${key}.greyCapped`).replace("{n}", String(capped)));
  } else {
    parts.push(t(`${key}.method.${method}`));
  }
  return (
    <p data-testid="epi-method" data-method={method} className="text-[10px] leading-4 text-muted">
      {parts.join(" · ")}
    </p>
  );
}

/** What the SEIR projection draws a pooled parameter from, said beside it in the SEIR tab
 *  so the tab and the projection agree. Nothing for a parameter without that interval (not
 *  a random-effects pool, or a value typed by hand). */
export function EpiDrawNote({ p }: {
  p: { draw_low?: number | null; draw_high?: number | null; overridden?: boolean; unit?: string | null };
}) {
  const { t } = useI18n();
  if (p.overridden || p.draw_low == null || p.draw_high == null) return null;
  return (
    <p data-testid="epi-draw" className="text-[10px] leading-4 text-muted">
      {t("scenarioDetail.epiParams.drawn").replace("{interval}", formatEpiInterval(p.draw_low, p.draw_high, p.unit))}
    </p>
  );
}

/** Les paramètres épidémiologiques mis en commun sur le corpus pertinent.
 *
 *  Posé DANS l'onglet des preuves, et non dans la moitié prédictive, parce qu'un R0
 *  pondéré par la qualité, avec son intervalle et la provenance de chaque étude, est
 *  le produit d'une méta-analyse de paramètres : c'est une revue. Le rangement
 *  précédent le laissait derrière l'onglet Variables & Modèle, donc invisible aux
 *  scénarios qui en font leur objet même. */
export function EpidemicParametersPanel({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  // The extraction writes and pays: a user key on its own scenario, the master key.
  const mayWrite = useCanWrite();
  const confirmSpend = useSpendConfirm();
  const [cands, setCands] = React.useState<EpidemicParameterCandidates | null>(null);
  const [pooled, setPooled] = React.useState<Record<string, PooledEpidemicParameter> | null>(null);
  const [running, setRunning] = React.useState(false);
  const [note, setNote] = React.useState<string | null>(null);
  // A read that failed is said: the panel looked empty, as if no article gave a parameter.
  const [readError, setReadError] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    const failed = (e: unknown) => { if (alive) setReadError(errorText(e)); };
    fetchEpidemicParameterCandidates(scenarioId, 0)
      .then(c => { if (alive) setCands(c); })
      .catch(failed);
    // Ce qui est déjà en commun, s'il y en a : on ne relance rien pour l'afficher.
    getScenarioVariables(scenarioId)
      .then((v: any) => {
        if (!alive) return;
        // The pooled block alone: the values of the model's own specification are not a pool of
        // studies, and read here as one ("R0 1.3, 0 studies").
        const block = v?.epidemic_parameters_pooled;
        if (block?.params) setPooled(block.params);
      })
      .catch(failed);
    return () => { alive = false; };
  }, [scenarioId]);

  const run = async () => {
    // One call per candidate article, asked only from CONFIRM_ABOVE_USD up (Lot D).
    if (!confirmSpend([{ kind: "epi_parameters", calls: cands?.n_candidates ?? 0 }])) return;
    setRunning(true); setNote(null);
    try {
      const out = await extractEpidemicParameters(scenarioId);
      if (out.parameters && Object.keys(out.parameters).length) setPooled(out.parameters);
      else setNote(out.message ?? t("scenarioDetail.epiParams.none"));
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setRunning(false);
    }
  };

  // Rien dans le corpus ne rapporte de paramètre : on ne propose pas une extraction
  // qui ne trouverait rien, et on ne laisse pas un panneau vide sans explication.
  if (cands && cands.n_candidates === 0 && !pooled) return null;

  const name = (k: string) => tOr(t, `scenarioDetail.seir.params.${k}`, k);
  const rows = Object.entries(pooled ?? {}).filter(([, p]) => p.n_studies !== 0);
  return (
    <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <p className="text-sm font-semibold text-white">{t("scenarioDetail.epiParams.title")}</p>
          <p className="text-[11px] text-muted mt-0.5 leading-relaxed">
            {t("scenarioDetail.epiParams.subtitle")}
          </p>
        </div>
        {mayWrite ? (
          <span className="flex shrink-0 items-center gap-2">
          <button
            onClick={run}
            disabled={running}
            className="shrink-0 rounded-xl border border-brand-500/25 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
          >
            {running ? t("common.loadingEllipsis") : t("scenarioDetail.epiParams.recompute")}
          </button>
          <CostHint kind="epi_parameters" calls={cands?.n_candidates ?? 0} />
          </span>
        ) : (
          <span className="shrink-0 max-w-[220px] text-right text-[10px] leading-4 text-faint">
            {t("scenarioDetail.epiParams.needsKey")}
          </span>
        )}
      </div>

      {readError && <p role="alert" className="text-[11px] text-rose-300">{readError}</p>}
      {cands && (
        <p className="text-[11px] text-muted">
          {t("scenarioDetail.epiParams.candidates").replace("{n}", String(cands.n_candidates))}
          {Object.keys(cands.by_parameter).length > 0
            ? " · " + Object.entries(cands.by_parameter)
                .sort((a, b) => b[1] - a[1])
                .map(([k, n]) => `${name(k)} (${n})`).join(", ")
            : ""}
        </p>
      )}

      {rows.length > 0 ? (
        <div className="space-y-1.5">
          {rows.map(([k, p]) => (
            <div key={k} className="grid grid-cols-12 items-baseline gap-2 text-[11px] border-b border-white/5 pb-1.5">
              <span className="col-span-4 sm:col-span-3 text-white/75">{name(k)}</span>
              <span className="col-span-3 sm:col-span-2 font-mono text-white/90">
                {formatEpiNumber(p.value, p.unit)}{p.unit && p.unit !== "proportion" ? ` ${unitLabel(t, p.unit)}` : ""}
              </span>
              <span className="col-span-5 sm:col-span-4 font-mono text-muted">
                {formatEpiInterval(p.ci_low, p.ci_high, p.unit)}
              </span>
              <span className="hidden sm:block col-span-3 text-right text-muted">
                {p.n_studies != null
                  ? t("scenarioDetail.epiParams.studies").replace("{n}", String(p.n_studies))
                  : ""}
              </span>
              <div className="col-span-12">
                <EpiMethodNote p={p} />
              </div>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-[11px] text-faint">{t("scenarioDetail.epiParams.notYet")}</p>
      )}

      {note && <p className="text-[11px] text-gold-300/80">{note}</p>}
    </div>
  );
}
