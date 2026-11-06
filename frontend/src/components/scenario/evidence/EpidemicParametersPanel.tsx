/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The epidemiological parameters pooled over the relevant corpus.
import React from "react";
import { formatEpiInterval, formatEpiNumber } from "../../../lib/epiFormat";
import { useI18n } from "../../../i18n/LanguageProvider";
import {
  errorText, getScenarioVariables, fetchEpidemicParameterCandidates, extractEpidemicParameters,
  type EpidemicParameterCandidates, type PooledEpidemicParameter,
} from "../../../lib/api";
import { useCanWrite } from "../../../lib/access";
import { unitLabel } from "../sharedValues";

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
  const [cands, setCands] = React.useState<EpidemicParameterCandidates | null>(null);
  const [pooled, setPooled] = React.useState<Record<string, PooledEpidemicParameter> | null>(null);
  const [running, setRunning] = React.useState(false);
  const [note, setNote] = React.useState<string | null>(null);

  React.useEffect(() => {
    let alive = true;
    fetchEpidemicParameterCandidates(scenarioId, 0)
      .then(c => { if (alive) setCands(c); })
      .catch(() => {});
    // Ce qui est déjà en commun, s'il y en a : on ne relance rien pour l'afficher.
    getScenarioVariables(scenarioId)
      .then((v: any) => {
        if (!alive) return;
        const block = v?.epidemic_parameters_pooled ?? v?.model_spec?.epidemic_parameters;
        if (block?.params) setPooled(block.params);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [scenarioId]);

  const run = async () => {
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

  const rows = Object.entries(pooled ?? {});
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
          <button
            onClick={run}
            disabled={running}
            className="shrink-0 rounded-xl border border-brand-500/25 bg-brand-500/10 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/20 transition disabled:opacity-50"
          >
            {running ? t("common.loadingEllipsis") : t("scenarioDetail.epiParams.recompute")}
          </button>
        ) : (
          <span className="shrink-0 max-w-[220px] text-right text-[10px] leading-4 text-faint">
            {t("scenarioDetail.epiParams.needsKey")}
          </span>
        )}
      </div>

      {cands && (
        <p className="text-[11px] text-muted">
          {t("scenarioDetail.epiParams.candidates").replace("{n}", String(cands.n_candidates))}
          {Object.keys(cands.by_parameter).length > 0
            ? " · " + Object.entries(cands.by_parameter)
                .sort((a, b) => b[1] - a[1])
                .map(([k, n]) => `${k} (${n})`).join(", ")
            : ""}
        </p>
      )}

      {rows.length > 0 ? (
        <div className="space-y-1.5">
          {rows.map(([k, p]) => (
            <div key={k} className="grid grid-cols-12 items-baseline gap-2 text-[11px] border-b border-white/5 pb-1.5">
              <code className="col-span-4 sm:col-span-3 font-mono text-white/75">{k}</code>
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
