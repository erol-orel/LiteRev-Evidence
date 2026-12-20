// The SEIR projection of a scenario, parameterised by its literature.
import { useState, useEffect } from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { SHORT_DAY, formatDate } from "../../../lib/formatDate";
import { tOr } from "../../../i18n/tOr";
import { ActionError } from "../../ActionError";
import { RefreshCw, AlertTriangle, Upload, Loader2, Table2, TrendingUp, Sliders, Target } from "lucide-react";
import {
  errorText, getScenarioModelSpec, exportModelXlsx, fetchSeirProjection, postSeirProjection,
  postSeirObserved, deleteSeirObserved, calibrateSeir, type SeirProjection, type SeirBand,
  type SeirParamValue, type SeirOverride, type SeirCalibration, type ProvArticle,
} from "../../../lib/api";
import { useResourceCache } from "../../../lib/scenarioResource";
import { _SEIR_SERIES, _SEIR_SERIES_OPT, type SeirSeriesKey } from "../palettes";
import { chartColors, useResolvedTheme } from "../../../theme/ThemeProvider";
import { ArticleSourceLink, LoadingSpinner, MoreList } from "../shared";
import { EpiDrawNote, EpiMethodNote } from "../evidence/EpidemicParametersPanel";
import { specKey, unitLabel, useDataConnectors } from "../sharedValues";

// The parameter table's names, symbols and units are in the locale files
// (`scenarioDetail.seir.params`, `.symbols`): they were English constants here, and the French
// interface showed "Infectious (d)" and "Vaccination rate" (audit A9-18).
/** The name of a SEIR parameter in the interface language, or its key for an unknown one. */
function seirParamLabel(t: (k: string) => string, key: string): string {
  return tOr(t, `scenarioDetail.seir.params.${key}`, key);
}
/** Its symbol in the equations ("σ = 1/incub."), or "" when it has none. */
function seirSymbol(t: (k: string) => string, key: string): string {
  return tOr(t, `scenarioDetail.seir.symbols.${key}`, "");
}

// ─── Onglet SEIR : modèle · formule · paramètres éditables (liés aux articles) ─
const _SEIR_PARAM_ORDER = ["r0", "incubation_period_days", "infectious_period_days", "cfr", "immunity_duration_days", "serial_interval_days"];
// Paramètres d'INTERVENTION (politique, pas extraits de la littérature) : affichés dans
// leur propre bloc « avancé » pour activer les compartiments V (vaccination) / Q (quarantaine).
const _SEIR_INTERVENTION_KEYS = ["vaccination_rate", "vaccine_efficacy", "quarantine_rate"];
// Paramètres proposés à la SAISIE quand le corpus n'en a fourni aucun. R₀ est requis :
// sans lui, le moteur retomberait sur une valeur par défaut et la courbe n'apprendrait
// rien à personne. Les placeholders donnent un ordre de grandeur, pas une valeur imposée.
// Médiane d'une bande de résumé SEIR, ou null si la bande manque / n'est pas un nombre.
// Sans cette garde, un `summary` partiel emportait tout l'onglet dans l'ErrorBoundary.
function _med(band?: { median?: number } | null): number | null {
  return typeof band?.median === "number" && Number.isFinite(band.median) ? band.median : null;
}
const _SEIR_MANUAL_KEYS = ["r0", "incubation_period_days", "infectious_period_days", "cfr"];
/** An order of magnitude for each manual field, shown as "e.g. 1.3" / "ex. 1.3". */
const _SEIR_MANUAL_EXAMPLE: Record<string, string> = {
  r0: "1.3", incubation_period_days: "2", infectious_period_days: "5", cfr: "0.01",
};
// Équations du membre de droite selon les compartiments actifs du modèle sélectionné.
function _seirEquations(model: string): { compartments: string; eqs: string[] } {
  const hasV = model.includes("V");   // vaccination : S→V
  const hasE = model.includes("E");
  const hasQ = model.includes("Q");   // quarantaine/isolement : I→Q (Q ne transmet plus)
  const hasD = model.includes("D");
  const waning = model.endsWith("S");   // R→S (immunité décroissante) : SEIRS / SEIRDS / SIRS
  const compartments = ["S", hasV ? "V" : "", hasE ? "E" : "", "I", hasQ ? "Q" : "", "R", hasD ? "D" : ""].filter(Boolean).join(" · ");
  const inflow = hasQ ? "(I+Q)" : "I";  // le flux sortant infectieux (I et Q) alimente R/D
  const eqs: string[] = [`dS/dt = −β·S·I/N${hasV ? " − ν·S" : ""}${waning ? " + ω·R" : ""}`];
  if (hasV) eqs.push("dV/dt = ν·S");
  if (hasE) { eqs.push("dE/dt = β·S·I/N − σ·E", `dI/dt = σ·E − γ·I${hasQ ? " − κ·I" : ""}`); }
  else { eqs.push(`dI/dt = β·S·I/N − γ·I${hasQ ? " − κ·I" : ""}`); }
  if (hasQ) eqs.push("dQ/dt = κ·I − γ·Q");
  eqs.push(`dR/dt = γ·${hasD ? "(1−f)·" : ""}${inflow}${waning ? " − ω·R" : ""}`);
  if (hasD) eqs.push(`dD/dt = γ·f·${inflow}`);
  return { compartments, eqs };
}

// Format a magnitude compactly for a chart axis (1.2M, 340k, 4.5, 0).
function _fmtCompact(v: number): string {
  const a = Math.abs(v);
  if (a >= 1e9) return `${(v / 1e9).toFixed(a >= 1e10 ? 0 : 1)}B`;
  if (a >= 1e6) return `${(v / 1e6).toFixed(a >= 1e7 ? 0 : 1)}M`;
  if (a >= 1e3) return `${(v / 1e3).toFixed(a >= 1e4 ? 0 : 1)}k`;
  if (a >= 10) return v.toFixed(0);
  if (a >= 1) return v.toFixed(1);
  return v === 0 ? "0" : v.toFixed(2);
}

function SeirBandChart({ band, dates, color, lang, yUnit, observed, observedColor, label }: {
  band: SeirBand; dates: (string | number)[]; color: string; lang: string; yUnit?: string;
  observed?: { day: number; value: number }[]; observedColor?: string; label?: string;
}) {
  const { t } = useI18n();
  // The date of the peak is TEXT: it takes the chart's ink, which reads in both themes; the
  // series colour stays on the line, the band and the marker.
  const chart = chartColors(useResolvedTheme());
  const median = (band?.median ?? []).map(Number);
  const lower = (band?.lower ?? []).map(Number);
  const upper = (band?.upper ?? []).map(Number);
  const N = median.length;
  if (N < 2) return null;
  const W = 680, H = 240, padL = 50, padR = 14, padT = 14, padB = 30;
  const obs = (observed ?? []).filter(p => Number.isFinite(p.value) && p.day >= 0 && p.day <= N - 1);
  const allY = [...median, ...lower, ...upper, ...obs.map(p => p.value)].filter(v => Number.isFinite(v));
  const dataMax = Math.max(...allY), dataMin = Math.min(...allY);
  const y0 = Math.min(0, dataMin);                                     // baseline at 0 (épidémio)
  const y1 = dataMax > y0 ? dataMax + (dataMax - y0) * 0.08 : y0 + 1;
  const xAt = (i: number) => padL + (i / Math.max(1, N - 1)) * (W - padL - padR);
  const yAt = (v: number) => padT + (1 - (v - y0) / Math.max(1e-9, y1 - y0)) * (H - padT - padB);
  // Les points NON FINIS sont sautés et coupent le tracé, au lieu d'être écrits tels
  // quels : une seule coordonnée "NaN" dans l'attribut `d` invalide TOUT le chemin, et
  // la courbe disparaît sans un mot.
  const linePath = (vals: number[]) => {
    let out = "", pen = false;
    vals.forEach((v, k) => {
      if (!Number.isFinite(v)) { pen = false; return; }
      out += `${pen ? "L" : "M"}${xAt(k).toFixed(1)},${yAt(v).toFixed(1)} `;
      pen = true;
    });
    return out.trim();
  };
  // Une bande dont les bornes n'ont pas la même longueur était SUPPRIMÉE en entier. On
  // trace la partie commune : une bande un peu plus courte reste bien plus informative
  // qu'une bande absente et inexpliquée.
  const bandN = Math.min(upper.length, lower.length, N);
  const bandPts = bandN > 1
    ? [...Array.from({ length: bandN }, (_u, k) => k)
         .filter(k => Number.isFinite(upper[k]) && Number.isFinite(lower[k]))
         .map(k => `${xAt(k).toFixed(1)},${yAt(upper[k]).toFixed(1)}`),
       ...Array.from({ length: bandN }, (_u, k) => bandN - 1 - k)
         .filter(j => Number.isFinite(upper[j]) && Number.isFinite(lower[j]))
         .map(j => `${xAt(j).toFixed(1)},${yAt(lower[j]).toFixed(1)}`)].join(" ")
    : "";
  const fmtX = (d: string | number | undefined) => {
    if (d == null) return "";
    if (typeof d === "number") return t("scenarioDetail.seir.dayN").replace("{n}", String(d));   // jour depuis le début
    return formatDate(d, lang, SHORT_DAY, String(d));
  };
  // Une série entièrement plate (souvent nulle : compartiment inactif) donnait des
  // graduations « 0.25 personne ». Sur une plage inférieure à quelques unités on
  // n'affiche que des entiers, et sans variation du tout on se limite à 0.
  const flat = !(dataMax > dataMin);
  const yTicks = flat
    ? [y0]
    : ((y1 - y0) < 4
        ? Array.from({ length: Math.max(2, Math.ceil(y1 - y0) + 1) }, (_v, i) => Math.round(y0) + i)
             .filter(v => v <= y1)
        : [0, 0.25, 0.5, 0.75, 1].map(f => y0 + f * (y1 - y0)));
  const nX = Math.min(6, N);
  const xTicks = Array.from({ length: nX }, (_v, i) => Math.round((i * (N - 1)) / (nX - 1)));
  const peakI = median.reduce((bi, v, i) => (v > median[bi] ? i : bi), 0);   // pic de la médiane
  const xAxisLabel = typeof dates[0] === "number"
    ? t("scenarioDetail.seir.axisDaysFromStart")
    : t("scenarioDetail.seir.axisDate");
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="mt-2 w-full text-white/70" style={{ height: "auto" }} role="img"
      aria-label={t("scenarioDetail.seir.chartAria").replace("{series}", label ?? "")}>
      {/* y gridlines + value labels */}
      {yTicks.map((v, i) => (
        <g key={`y${i}`}>
          <line x1={padL} x2={W - padR} y1={yAt(v)} y2={yAt(v)} stroke="currentColor" strokeOpacity={0.1} strokeWidth={0.5} />
          <text x={padL - 6} y={yAt(v) + 3} textAnchor="end" fontSize={9} fill="currentColor" fillOpacity={0.6} fontFamily="monospace">{_fmtCompact(v)}</text>
        </g>
      ))}
      {yUnit && <text x={12} y={padT + (H - padT - padB) / 2} textAnchor="middle" fontSize={8.5} fill="currentColor" fillOpacity={0.45}
        transform={`rotate(-90 12 ${padT + (H - padT - padB) / 2})`}>{yUnit}</text>}
      {/* x axis line + ticks + labels */}
      <line x1={padL} x2={W - padR} y1={H - padB} y2={H - padB} stroke="currentColor" strokeOpacity={0.3} strokeWidth={0.6} />
      {xTicks.map((i, k) => (
        <g key={`x${k}`}>
          <line x1={xAt(i)} x2={xAt(i)} y1={H - padB} y2={H - padB + 4} stroke="currentColor" strokeOpacity={0.4} strokeWidth={0.6} />
          <text x={xAt(i)} y={H - padB + 16} textAnchor="middle" fontSize={9} fill="currentColor" fillOpacity={0.65} fontFamily="monospace">{fmtX(dates[i])}</text>
        </g>
      ))}
      <text x={padL + (W - padL - padR) / 2} y={H - 2} textAnchor="middle" fontSize={8.5} fill="currentColor" fillOpacity={0.4}>{xAxisLabel}</text>
      {/* uncertainty band + median line */}
      {bandPts && <polygon points={bandPts} fill={color} fillOpacity={0.16} stroke="none" />}
      <path d={linePath(median)} fill="none" stroke={color} strokeWidth={1.8} />
      {/* observed data overlay (real series, re-expressed in model units at the aligned day) */}
      {obs.map((p, k) => (
        <circle key={`obs${k}`} cx={xAt(p.day)} cy={yAt(p.value)} r={2.3}
          fill={observedColor ?? chart.observed} fillOpacity={0.92} stroke="currentColor"
          strokeWidth={0.3} strokeOpacity={0.25} />
      ))}
      {/* peak marker (median), labelled with its day/date */}
      {/* Pas de marqueur de « pic » sur une courbe plate : il désignerait le jour 0 au
          hasard et laisserait croire à un événement là où il ne se passe rien. */}
      {!flat && Number.isFinite(median[peakI]) && (
        <>
          <circle cx={xAt(peakI)} cy={yAt(median[peakI])} r={2.6} fill={color} />
          <text x={Math.min(Math.max(xAt(peakI), padL + 16), W - padR - 16)} y={yAt(median[peakI]) - 6}
            textAnchor="middle" fontSize={8.5} fill={chart.ink} fontFamily="monospace">{fmtX(dates[peakI])}</text>
        </>
      )}
    </svg>
  );
}

export function SeirModelView({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // The series and the observed points take the theme's shades (`chartColors`).
  const chart = chartColors(useResolvedTheme());
  const [proj, setProj] = useState<SeirProjection | null>(null);
  const [provIndex, setProvIndex] = useState<Record<string, ProvArticle>>({});
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [series, setSeries] = useState<SeirSeriesKey>("incidence");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [popEdit, setPopEdit] = useState("");
  const [i0Edit, setI0Edit] = useState("");
  // Série observée (réelle) : upload/connecteur → superposition + calibration.
  const connectors = useDataConnectors();
  const resources = useResourceCache();
  const [obsText, setObsText] = useState("");
  const [obsConnector, setObsConnector] = useState("");
  const [obsVariable, setObsVariable] = useState("");
  const [obsRegion, setObsRegion] = useState("");
  const [obsColumn, setObsColumn] = useState<SeirSeriesKey>("incidence");
  const [obsBusy, setObsBusy] = useState(false);
  const [obsError, setObsError] = useState("");
  const [calib, setCalib] = useState<SeirCalibration | null>(null);

  // Une requête EN ÉCHEC ne doit pas se déguiser en « pas de modèle SEIR » : l'erreur
  // est conservée à part, sinon un 500 ou une coupure réseau est indiscernable d'un
  // scénario légitimement non transmissible et l'utilisateur cesse de chercher.
  const [loadError, setLoadError] = useState("");
  const [reloadKey, setReloadKey] = useState(0);
  const [exportingSeir, setExportingSeir] = useState(false);
  // A failed export is the export's: it was written into `loadError`, and a projection on
  // screen turned into "the SEIR model could not be loaded".
  const [exportError, setExportError] = useState("");
  const doExportSeirXlsx = async () => {
    setExportingSeir(true);
    setExportError("");
    try {
      const { blob } = await exportModelXlsx(scenarioId);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = `model_${scenarioId}.xlsx`; a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      setTimeout(() => { document.body.removeChild(a); URL.revokeObjectURL(url); }, 0);
    } catch (e) {
      setExportError(errorText(e));
    } finally {
      setExportingSeir(false);
    }
  };

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setLoadError("");
    Promise.all([
      fetchSeirProjection(scenarioId).catch((e: unknown) => {
        if (alive) setLoadError(errorText(e));
        return null;
      }),
      // The spec its sibling tabs read too, once for the page (lib/scenarioResource.ts).
      resources.read(specKey(scenarioId), () => getScenarioModelSpec(scenarioId)).catch(() => null),
    ]).then(([p, s]) => {
      if (!alive) return;
      setProj(p);
      setProvIndex((s?.provenance_index as Record<string, ProvArticle>) ?? {});
    }).finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId, reloadKey, resources]);

  // Relance une projection avec les paramètres SAISIS. Défini AVANT le retour anticipé
  // ci-dessous pour que l'écran « pas applicable » puisse s'en servir : le backend accepte
  // parfaitement des overrides sur un scénario sans paramètres extraits, mais l'UI qui les
  // envoie n'était rendue qu'APRÈS une projection déjà applicable - impasse.
  const runWithOverrides = (onDone?: (ok: boolean) => void) => {
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(edits).forEach(([k, v]) => {
      const n = parseFloat(v);
      if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n };
    });
    const body: { overrides: Record<string, SeirOverride>; population?: number; initial_infected?: number } = { overrides };
    const pop = parseFloat(popEdit); if (popEdit.trim() !== "" && isFinite(pop)) body.population = pop;
    const i0 = parseFloat(i0Edit); if (i0Edit.trim() !== "" && isFinite(i0)) body.initial_infected = i0;
    setBusy(true);
    setLoadError("");
    postSeirProjection(scenarioId, body)
      .then(p => { if (p?.applicable) { setProj(p); onDone?.(true); } else { setLoadError(seirReasonText(p, t)); onDone?.(false); } })
      .catch((e: unknown) => { setLoadError(errorText(e)); onDone?.(false); })
      .finally(() => setBusy(false));
  };

  if (loading && !proj) return <LoadingSpinner text={t("scenarioDetail.seirTab.loading")} />;
  if (!proj || !proj.applicable) {
    const failed = !!loadError && !proj;
    return (
      <div className="space-y-3">
        <div className="rounded-2xl border border-white/8 bg-white/2 px-5 py-8 text-center space-y-2">
          {failed
            ? <AlertTriangle size={22} className="mx-auto text-rose-300/70" />
            : <TrendingUp size={22} aria-hidden="true" className="mx-auto text-white/25" />}
          <p className="text-sm font-medium text-white/70">
            {failed ? t("scenarioDetail.seirTab.loadFailed") : t("scenarioDetail.seirTab.notApplicableTitle")}</p>
          <p className="text-[12px] text-muted max-w-md mx-auto leading-relaxed">
            {failed ? loadError : seirReasonText(proj, t)}</p>
          {failed && (
            <button onClick={() => setReloadKey(k => k + 1)}
              className="mt-1 rounded-lg border border-white/15 bg-white/5 px-3 py-1.5 text-[11px] text-white/80 hover:bg-white/10">
              {t("scenarioDetail.seirTab.retry")}
            </button>
          )}
        </div>

        {/* Saisie manuelle : disponible même sans paramètres extraits. */}
        {!failed && (
          <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
            <div>
              <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.manualTitle")}</p>
              <p className="text-[11px] text-muted leading-relaxed mt-1">{t("scenarioDetail.seirTab.manualHint")}</p>
            </div>
            <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-[11px]">
              {_SEIR_MANUAL_KEYS.map(k => (
                <label key={k} className="space-y-1 block">
                  <span className="text-muted">{seirParamLabel(t, k)}</span>
                  <input type="number" step="any" value={edits[k] ?? ""}
                    placeholder={_SEIR_MANUAL_EXAMPLE[k] ? t("scenarioDetail.seir.example").replace("{v}", _SEIR_MANUAL_EXAMPLE[k]) : ""}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" />
                </label>
              ))}
              <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seir.population")}</span>
                <input type="number" step="any" value={popEdit} onChange={e => setPopEdit(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
              <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seirTab.initialInfected")}</span>
                <input type="number" step="any" value={i0Edit} onChange={e => setI0Edit(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
            </div>
            {loadError && <p className="text-[11px] text-rose-300/80">{loadError}</p>}
            <div className="flex items-center gap-2">
              <button onClick={() => runWithOverrides()} disabled={busy || !(edits.r0 ?? "").trim()}
                className="rounded-lg border border-brand-400/30 bg-brand-400/10 px-3 py-1.5 text-[11px] text-brand-100 disabled:opacity-40 hover:bg-brand-400/20">
                {busy ? t("scenarioDetail.seirTab.recomputing") : t("scenarioDetail.seirTab.runManual")}
              </button>
              <span className="text-[10px] text-faint">{t("scenarioDetail.seirTab.manualRequired")}</span>
            </div>
          </div>
        )}
      </div>
    );
  }

  const model = proj.model ?? "SEIR";
  const { compartments, eqs } = _seirEquations(model);
  const params = proj.effective_parameters ?? proj.parameters ?? {};
  const fmtPop = (n?: number) => (typeof n === "number"
    ? (n >= 1e9 ? `${(n / 1e9).toFixed(1)}B` : n >= 1e6 ? `${(n / 1e6).toFixed(n >= 1e7 ? 0 : 1)}M` : n >= 1e3 ? `${(n / 1e3).toFixed(0)}k` : `${Math.round(n)}`) : "-");
  const hasEdits = Object.values(edits).some(v => v.trim() !== "") || popEdit.trim() !== "" || i0Edit.trim() !== "";
  const hasOverrides = !!proj.overrides_applied && Object.keys(proj.overrides_applied).length > 0;

  const recompute = () => runWithOverrides();
  const reset = () => {
    setEdits({}); setPopEdit(""); setI0Edit(""); setBusy(true); setLoadError("");
    fetchSeirProjection(scenarioId)
      .then(p => setProj(p))
      .catch((e: unknown) => setLoadError(errorText(e)))
      .finally(() => setBusy(false));
  };

  // ── Série observée (réelle) : upload/connecteur → superposition + calibration ──
  const parseObsText = (txt: string): { date?: string; day?: number; value: number }[] => {
    const pts: { date?: string; day?: number; value: number }[] = [];
    txt.split(/\r?\n/).forEach(line => {
      const cells = line.split(/[,;\t]/).map(s => s.trim());
      if (cells.length < 2) return;
      const v = parseFloat(cells[1]); if (!isFinite(v)) return;
      if (/^\d{4}-\d{2}-\d{2}$/.test(cells[0])) pts.push({ date: cells[0], value: v });
      else { const d = parseFloat(cells[0]); if (isFinite(d)) pts.push({ day: d, value: v }); }
    });
    return pts;
  };
  const refetchProj = () => fetchSeirProjection(scenarioId).then(p => { if (p?.applicable) setProj(p); });
  const attachObserved = () => {
    setObsBusy(true); setObsError("");
    const body: Parameters<typeof postSeirObserved>[1] = { column: obsColumn };
    if (obsConnector && obsVariable) {
      body.connector_id = obsConnector; body.connector_variable = obsVariable;
      if (obsRegion.trim()) body.region = obsRegion.trim();
    } else {
      body.points = parseObsText(obsText);
    }
    postSeirObserved(scenarioId, body)
      .then(refetchProj)
      .then(() => { setObsText(""); setCalib(null); })
      .catch(e => setObsError(errorText(e)))
      .finally(() => setObsBusy(false));
  };
  const clearObserved = () => {
    setObsBusy(true); setObsError("");
    deleteSeirObserved(scenarioId).then(refetchProj).then(() => setCalib(null))
      .catch(e => setObsError(errorText(e))).finally(() => setObsBusy(false));
  };
  const runCalibrate = () => {
    setObsBusy(true); setObsError("");
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(edits).forEach(([k, v]) => { const n = parseFloat(v); if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n }; });
    calibrateSeir(scenarioId, { column: proj.observed?.column, overrides })
      .then(setCalib).catch(e => setObsError(errorText(e))).finally(() => setObsBusy(false));
  };
  const applyFitted = () => {
    if (calib?.fitted_r0 == null) return;
    const next = { ...edits, r0: String(calib.fitted_r0) };
    setEdits(next);
    const overrides: Record<string, SeirOverride> = {};
    Object.entries(next).forEach(([k, v]) => { const n = parseFloat(v); if (v.trim() !== "" && isFinite(n)) overrides[k] = { value: n }; });
    const body: { overrides: Record<string, SeirOverride>; population?: number; initial_infected?: number } = { overrides };
    const pop = parseFloat(popEdit); if (popEdit.trim() !== "" && isFinite(pop)) body.population = pop;
    const i0 = parseFloat(i0Edit); if (i0Edit.trim() !== "" && isFinite(i0)) body.initial_infected = i0;
    setBusy(true);
    setLoadError("");
    postSeirProjection(scenarioId, body)
      .then(p => { if (p?.applicable) setProj(p); else setLoadError(seirReasonText(p, t)); })
      .catch((e: unknown) => setLoadError(errorText(e)))
      .finally(() => setBusy(false));
  };

  const sm = proj.summary;
  const seriesLabel: Record<SeirSeriesKey, string> = {
    incidence: t("scenarioDetail.seir.seriesIncidence"), prevalence: t("scenarioDetail.seir.seriesPrevalence"),
    cumulative: t("scenarioDetail.seir.seriesCumulative"), deaths: t("scenarioDetail.seir.seriesDeaths"),
    vaccinated: t("scenarioDetail.seir.seriesVaccinated"), quarantined: t("scenarioDetail.seir.seriesQuarantined"),
    r_eff: t("scenarioDetail.seir.seriesReff"),
  };
  const perDay = t("scenarioDetail.seir.unitPeoplePerDay");
  const people = t("scenarioDetail.seir.unitPeople");
  const seriesUnit: Record<SeirSeriesKey, string> = {
    incidence: perDay, prevalence: people, cumulative: people, deaths: people,
    vaccinated: people, quarantined: people,
    r_eff: t("scenarioDetail.seir.unitReff"),
  };
  // Séries de base + celles des compartiments V/Q seulement si le modèle les possède.
  // Le backend renvoie TOUJOURS les séries vaccinated/quarantined ; les proposer sur un
  // modèle qui n'a ni compartiment V ni compartiment Q offrait un onglet traçant une
  // ligne plate à zéro. On les conditionne au nom du modèle (S[V][E]I[Q]R[D][S] : les
  // lettres V et Q y sont non ambiguës).
  const _modelName = proj.model ?? "";
  const _hasCompartment: Record<string, boolean> = {
    vaccinated: _modelName.includes("V"), quarantined: _modelName.includes("Q"),
  };
  const availableSeries: SeirSeriesKey[] = [..._SEIR_SERIES,
    ..._SEIR_SERIES_OPT.filter(k => proj.series?.[k] && (_hasCompartment[k] ?? true))];
  const activeSeries: SeirSeriesKey = availableSeries.includes(series) ? series : "incidence";
  const band = proj.series?.[activeSeries];
  const orderedKeys = [..._SEIR_PARAM_ORDER.filter(k => k in params),
    ...Object.keys(params).filter(k => !_SEIR_PARAM_ORDER.includes(k) && !_SEIR_INTERVENTION_KEYS.includes(k))];

  // Une projection dont le R₀ est SAISI ou SUPPOSÉ doit le dire : sans cette mention,
  // l'UI promet « paramétré par la littérature extraite » au-dessus d'un chiffre inventé.
  const r0Source = proj.r0_source ?? "literature";
  // La période infectieuse compte autant que le R₀ : elle fixe gamma, donc le jour du
  // pic, sa hauteur et la durée. Elle était posée à 7 jours en silence.
  const assumed = proj.assumed_parameters ?? [];
  // Le bandeau s'ouvre sur ce qu'il a à dire, pas sur une source autre que « literature » :
  // le R₀ de la démonstration (« demo ») n'est ni saisi ni supposé, le bandeau de la
  // démonstration le dit déjà, et celui-ci n'affichait qu'une boîte vide.
  const r0Note = r0Source === "assumed"
    ? t("scenarioDetail.seirTab.r0Assumed")
    : r0Source === "user" || proj.forced === true
      ? t("scenarioDetail.seirTab.r0UserSupplied")
      : "";
  const notSourced = r0Note !== "" || assumed.length > 0;

  return (
    <div className="space-y-4">
      {proj.is_demo === true && (
        <div className="rounded-xl border border-gold-400/25 bg-gold-400/5 px-3 py-2 flex items-start gap-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-gold-300" />
          <p className="text-[11px] text-gold-100/80 leading-relaxed">{t("scenarioDetail.seirTab.demoParameters")}</p>
        </div>
      )}
      {notSourced && (
        <div className="rounded-xl border border-gold-400/25 bg-gold-400/5 px-3 py-2 flex items-start gap-2">
          <AlertTriangle size={13} className="mt-0.5 shrink-0 text-gold-300" />
          <p className="text-[11px] text-gold-100/80 leading-relaxed">
            {r0Note}
            {assumed.length > 0 && (
              <>
                {r0Note !== "" ? " " : ""}
                {t("scenarioDetail.seirTab.parametersAssumed")
                  .replace("{params}", assumed
                    .map(k => seirParamLabel(t, k)).join(", "))
                  .replace("{value}", proj.infectious_period_days != null
                    ? String(proj.infectious_period_days) : "?")}
              </>
            )}
          </p>
        </div>
      )}
      <div className="rounded-2xl border border-white/8 bg-white/3 p-4 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="flex items-center gap-2">
            <span className="rounded-lg bg-brand-500/15 border border-brand-500/30 text-brand-300 px-2.5 py-1 text-sm font-bold font-mono">{model}</span>
            {proj.disease && <span className="text-sm text-white/70">{proj.disease}</span>}
          </div>
          <p className="text-[11px] text-muted mt-1">{t("scenarioDetail.seirTab.compartments")}: <span className="font-mono text-white/60">{compartments}</span></p>
        </div>
        <div className="text-right text-[11px] text-white/50">
          {/* L'export Excel - qui contient désormais la feuille « SEIR parameters » -
              n'était atteignable que depuis le tableau de bord du modèle, c'est-à-dire
              pas depuis l'écran où l'on regarde le SEIR. */}
          <button type="button" onClick={doExportSeirXlsx} disabled={exportingSeir}
            className="mb-1 inline-flex items-center gap-1.5 rounded-full border border-emerald-500/25 text-emerald-300/80 px-2.5 py-1 text-[10px] font-semibold hover:bg-emerald-500/10 hover:text-emerald-200 transition disabled:opacity-50">
            {exportingSeir ? <Loader2 size={11} className="animate-spin" /> : <Table2 size={11} />}
            {t("scenarioDetail.model.dashboard.exportExcel")}
          </button>
          <ActionError error={exportError} className="mb-1 block" />
          <p>{t("scenarioDetail.seir.population")}: <span className="font-mono text-white/80">{fmtPop(proj.population)}</span>{proj.geography ? ` · ${proj.geography}` : ""}</p>
          <p className="text-faint">{proj.n_samples} {t("scenarioDetail.seir.draws")}</p>
        </div>
      </div>

      <div className="rounded-2xl border border-white/8 bg-white/2 p-4">
        <p className="text-[10px] uppercase tracking-wider text-muted mb-2">{t("scenarioDetail.seirTab.equations")}</p>
        <div className="font-mono text-[13px] text-white/80 space-y-1 overflow-x-auto">
          {eqs.map((e, i) => <div key={i}>{e}</div>)}
        </div>
        <p className="text-[10px] text-faint mt-2 leading-relaxed">
          β = {t("scenarioDetail.seirTab.beta")}, σ = 1/{t("scenarioDetail.seirTab.incubation")}, γ = 1/{t("scenarioDetail.seirTab.infectious")}
          {model.includes("D") ? `, f = ${t("scenarioDetail.seirTab.cfr")}` : ""}{model.endsWith("S") ? `, ω = 1/${t("scenarioDetail.seirTab.immunity")}` : ""}
          {model.includes("V") ? `, ν = ${t("scenarioDetail.seirTab.vaccination")}` : ""}{model.includes("Q") ? `, κ = ${t("scenarioDetail.seirTab.quarantine")}` : ""}
        </p>
      </div>

      <div className="rounded-2xl border border-white/5 bg-white/2 p-3">
        <div className="flex flex-wrap gap-1.5">
          {availableSeries.map(k => (
            <button key={k} type="button" onClick={() => setSeries(k)} aria-pressed={activeSeries === k}
              className={`rounded-full px-2 py-0.5 text-[10px] border transition ${activeSeries === k ? "border-white/30 bg-white/10 text-white" : "border-white/10 text-white/50 hover:bg-white/5"}`}>{seriesLabel[k]}</button>
          ))}
        </div>
        {band && <SeirBandChart band={band} dates={proj.dates ?? []} color={chart.seir[activeSeries]} lang={lang} yUnit={seriesUnit[activeSeries]}
          label={seriesLabel[activeSeries]}
          observed={proj.observed && proj.observed.column === activeSeries ? proj.observed.points : undefined} observedColor={chart.observed} />}
        {proj.observed && (
          <p className="text-[9px] text-faint mt-1">
            <span className="inline-block w-2 h-2 rounded-full bg-pink-400 mr-1 align-middle" />
            {t("scenarioDetail.seirTab.observedLegend")}{proj.observed.column !== activeSeries ? ` (${seriesLabel[proj.observed.column as SeirSeriesKey] ?? proj.observed.column})` : ""}
            {proj.observed.fit_r2 != null ? ` · R²=${proj.observed.fit_r2}` : ""}
          </p>
        )}
        {sm && (
          <div className="mt-2 grid grid-cols-2 sm:grid-cols-4 gap-2 text-[10px]">
            {/* Chaque bande est optional-chaînée : ces quatre-là étaient lues sans
                garde alors que les deux suivantes en avaient une. Un résumé partiel
                (payload plus ancien, champ retiré côté serveur) faisait donc tomber
                TOUT l'onglet SEIR dans l'ErrorBoundary - un panneau d'erreur à la
                place du modèle, pour une statistique manquante. On affiche « - ». */}
            <div><div className="text-muted">{t("scenarioDetail.seir.peakPrevalence")}</div><div className="font-mono text-white/80">{_med(sm.peak_prevalence) != null ? fmtPop(_med(sm.peak_prevalence)!) : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.peakDay")}</div><div className="font-mono text-white/80">{_med(sm.peak_prevalence_day) != null ? t("scenarioDetail.seir.dayN").replace("{n}", String(_med(sm.peak_prevalence_day))) : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.attackRate")}</div><div className="font-mono text-white/80">{_med(sm.attack_rate) != null ? `${(_med(sm.attack_rate)! * 100).toFixed(1)}%` : "-"}</div></div>
            <div><div className="text-muted">{t("scenarioDetail.seir.deaths")}</div><div className="font-mono text-white/80">{_med(sm.total_deaths) ?? "-"}</div></div>
            {(_med(sm.total_vaccinated) ?? 0) > 0 && (
              <div><div className="text-muted">{t("scenarioDetail.seir.totalVaccinated")}</div><div className="font-mono text-teal-300">{fmtPop(_med(sm.total_vaccinated)!)}</div></div>)}
            {(_med(sm.peak_quarantine) ?? 0) > 0 && (
              <div><div className="text-muted">{t("scenarioDetail.seir.peakQuarantine")}</div><div className="font-mono text-amber-300">{fmtPop(_med(sm.peak_quarantine)!)}</div></div>)}
          </div>
        )}
      </div>

      <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.parameters")}</p>
          <p className="text-[9px] text-faint">{t("scenarioDetail.seirTab.editHint")}</p>
        </div>
        <div className="space-y-2">
          {orderedKeys.map(k => {
            const p = params[k] as SeirParamValue;
            const arts = (p.provenance ?? []).map(id => provIndex[String(id)]).filter(Boolean) as ProvArticle[];
            return (
              <div key={k} className="grid grid-cols-12 items-center gap-2 text-[11px] border-b border-white/5 pb-2">
                <div className="col-span-4 sm:col-span-3">
                  <div className="text-white/80 font-medium">{seirParamLabel(t, k)}</div>
                  <div className="text-[9px] text-faint font-mono">{seirSymbol(t, k)}</div>
                </div>
                <div className="col-span-4 sm:col-span-3">
                  <input type="number" step="any" value={edits[k] ?? ""} placeholder={String(p.value)}
                    aria-label={seirParamLabel(t, k)}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono focus:border-brand-400/50 outline-none" />
                  {p.overridden && <span className="text-[8px] text-gold-300">{t("scenarioDetail.seirTab.overridden")}</span>}
                </div>
                <div className="col-span-4 sm:col-span-3 font-mono text-muted">
                  {p.ci_low != null && p.ci_high != null ? `[${p.ci_low}–${p.ci_high}]` : (p.n_studies ? `${p.n_studies} ${t("scenarioDetail.seir.studies")}` : "-")}
                  {p.unit ? ` ${unitLabel(t, p.unit)}` : ""}
                </div>
                <div className="hidden sm:flex col-span-3 flex-wrap gap-1 justify-end">
                  <MoreList items={arts} initial={3}
                    render={(a, i) => <ArticleSourceLink key={i} a={a} label={t("scenarioDetail.common.ref")} />} />
                </div>
                {/* How the literature value was pooled; a value typed here is no pool. */}
                {!p.overridden && (
                  <div className="col-span-12">
                    <EpiMethodNote p={p} />
                    {/* The interval the projection draws from, which is neither the
                        interval of the mean nor the prediction interval shown above. */}
                    <EpiDrawNote p={p} />
                  </div>
                )}
              </div>
            );
          })}
        </div>
        <div className="grid grid-cols-2 gap-2 text-[11px]">
          <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seir.population")}</span>
            <input type="number" step="any" value={popEdit} placeholder={String(Math.round(proj.population ?? 0))}
              onChange={e => setPopEdit(e.target.value)} className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
          <label className="space-y-1 block"><span className="text-muted">{t("scenarioDetail.seirTab.initialInfected")}</span>
            <input type="number" step="any" value={i0Edit} placeholder={String(Math.round(proj.initial_infected ?? 0))}
              onChange={e => setI0Edit(e.target.value)} className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-brand-400/50" /></label>
        </div>

        {/* Paramètres d'intervention (avancés) : activent les compartiments V / Q d'un modèle plus riche */}
        <div className="rounded-xl border border-dashed border-white/12 bg-white/2 p-3 space-y-2">
          <div className="flex items-center gap-1.5">
            <Sliders size={12} className="text-teal-300/80" />
            <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.interventions")}</p>
          </div>
          <p className="text-[9px] text-faint leading-relaxed">{t("scenarioDetail.seirTab.interventionsHint")}</p>
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2 text-[11px]">
            {_SEIR_INTERVENTION_KEYS.map(k => {
              const cur = params[k] as SeirParamValue | undefined;
              return (
                <label key={k} className="space-y-1 block">
                  <span className="text-white/55">{seirParamLabel(t, k)} <span className="text-faint font-mono">{seirSymbol(t, k)}</span></span>
                  <input type="number" step="any" min="0" value={edits[k] ?? ""}
                    placeholder={cur ? String(cur.value) : (k === "vaccine_efficacy" ? "1.0" : "0")}
                    onChange={e => setEdits(prev => ({ ...prev, [k]: e.target.value }))}
                    className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono outline-none focus:border-teal-400/50" />
                  {cur?.overridden && <span className="text-[8px] text-teal-300">{t("scenarioDetail.seirTab.active")}</span>}
                </label>
              );
            })}
          </div>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button type="button" onClick={recompute} disabled={busy || !hasEdits}
            className="flex items-center gap-1.5 rounded-xl bg-brand-500 text-onsolid font-semibold py-1.5 px-4 text-xs hover:brightness-90 transition disabled:opacity-50">
            {busy ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}{t("scenarioDetail.seirTab.recompute")}</button>
          {(hasEdits || hasOverrides) && (
            <button type="button" onClick={reset} disabled={busy}
              className="rounded-xl border border-white/15 text-white/60 py-1.5 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">{t("scenarioDetail.seirTab.reset")}</button>
          )}
          {hasOverrides && <span className="text-[10px] text-gold-300">{t("scenarioDetail.seirTab.usingOverrides")}</span>}
        </div>
        {/* Recompute / Reset / Apply-fitted échouaient en silence : rien dans cette
            branche n'affichait l'erreur, de sorte qu'un bouton pouvait ne rien faire
            sans un mot d'explication. */}
        {loadError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/5 px-3 py-2">
            <AlertTriangle size={13} className="mt-0.5 shrink-0 text-rose-300" />
            <p className="text-[11px] text-rose-100/85 leading-relaxed">{loadError}</p>
          </div>
        )}
      </div>

      {/* Données observées (réelles) : superposition sur le graphe + calibration du modèle */}
      <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-1.5">
            <Target size={12} className="text-pink-300/80" />
            <p className="text-[10px] uppercase tracking-wider text-muted">{t("scenarioDetail.seirTab.observed")}</p>
          </div>
          {proj.observed && <span className="text-[9px] text-muted">{proj.observed.n} {t("scenarioDetail.seirTab.obsPoints")}</span>}
        </div>

        {proj.observed ? (
          <div className="space-y-3">
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-[10px]">
              <div className="truncate"><div className="text-muted">{t("scenarioDetail.seirTab.obsSource")}</div><div className="font-mono text-white/80 truncate" title={proj.observed.label ?? ""}>{proj.observed.label ?? proj.observed.source ?? "-"}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsSeries")}</div><div className="font-mono text-white/80">{seriesLabel[proj.observed.column as SeirSeriesKey] ?? proj.observed.column}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsFit")}</div><div className="font-mono text-white/80">{proj.observed.fit_r2 != null ? `R²=${proj.observed.fit_r2}` : "-"}</div></div>
              <div><div className="text-muted">{t("scenarioDetail.seirTab.obsShift")}</div><div className="font-mono text-white/80">{proj.observed.shift_days != null ? t("scenarioDetail.seir.shiftDays").replace("{n}", String(proj.observed.shift_days)) : "-"}</div></div>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <button type="button" onClick={runCalibrate} disabled={obsBusy}
                className="flex items-center gap-1.5 rounded-xl border border-teal-400/40 bg-teal-500/20 text-teal-100 font-semibold py-1.5 px-4 text-xs hover:bg-teal-500/30 transition disabled:opacity-50">
                {obsBusy ? <Loader2 size={12} className="animate-spin" /> : <Target size={12} />}{t("scenarioDetail.seirTab.calibrate")}</button>
              <button type="button" onClick={clearObserved} disabled={obsBusy}
                className="rounded-xl border border-white/15 text-white/60 py-1.5 px-3 text-xs hover:bg-white/5 transition disabled:opacity-50">{t("scenarioDetail.seirTab.obsClear")}</button>
            </div>
            {calib?.ok && (
              <div className="rounded-xl border border-teal-500/20 bg-teal-500/5 p-3 text-[11px] space-y-2">
                <div className="flex flex-wrap gap-x-4 gap-y-1">
                  <span className="text-white/60">{t("scenarioDetail.seirTab.fittedR0")}: <span className="font-mono text-teal-300 font-semibold">{calib.fitted_r0}</span></span>
                  {calib.literature_r0 != null && <span className="text-white/60">{t("scenarioDetail.seirTab.literatureR0")}: <span className="font-mono text-white/80">{calib.literature_r0}</span></span>}
                  <span className="text-white/60">R²: <span className="font-mono text-white/80">{calib.r2}</span></span>
                  {calib.shift_days != null && <span className="text-white/60">{t("scenarioDetail.seirTab.obsShift")}: <span className="font-mono text-white/80">{t("scenarioDetail.seir.shiftDays").replace("{n}", String(calib.shift_days))}</span></span>}
                </div>
                <button type="button" onClick={applyFitted} disabled={busy}
                  className="rounded-lg border border-teal-400/40 bg-teal-500/15 text-teal-100 py-1 px-3 text-[11px] hover:bg-teal-500/25 transition disabled:opacity-50">{t("scenarioDetail.seirTab.applyFitted")}</button>
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <p className="text-[9px] text-faint leading-relaxed">{t("scenarioDetail.seirTab.observedHint")}</p>
            <div className="grid grid-cols-1 sm:grid-cols-4 gap-2 text-[11px]">
              <select value={obsConnector} onChange={e => { setObsConnector(e.target.value); setObsVariable(""); }}
                aria-label={t("a11y.dataSource")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                <option value="" className="bg-slate-800">{t("scenarioDetail.seirTab.obsUpload")}</option>
                {/* Le connecteur SEIR est exclu ICI (et seulement ici) : la série
                    « observée » sert à VALIDER le modèle SEIR, donc lui donner la
                    sortie du SEIR lui-même serait circulaire - et la requête échoue
                    de toute façon en 400, le connecteur ayant besoin de paramètres
                    épidémiologiques que cet endpoint ne lui transmet pas. Il reste
                    proposé dans le mapping d'auto-récupération, où il est légitime. */}
                {connectors.filter(c => c.id !== "seir-projection")
                  .map(c => <option key={c.id} value={c.id} className="bg-slate-800">{c.name}</option>)}
              </select>
              {obsConnector && (
                <select value={obsVariable} onChange={e => setObsVariable(e.target.value)}
                  aria-label={t("scenarioDetail.seirTab.obsVariable")}
                  className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                  <option value="" className="bg-slate-800">{t("scenarioDetail.seirTab.obsVariable")}</option>
                  {(connectors.find(c => c.id === obsConnector)?.variables ?? []).map(v => <option key={v.machine_name} value={v.machine_name} className="bg-slate-800">{v.label}</option>)}
                </select>
              )}
              {obsConnector && <input value={obsRegion} onChange={e => setObsRegion(e.target.value)} placeholder={t("scenarioDetail.seirTab.obsRegion")}
                aria-label={t("scenarioDetail.seirTab.obsRegion")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50" />}
              <select value={obsColumn} onChange={e => setObsColumn(e.target.value as SeirSeriesKey)}
                aria-label={t("a11y.observedSeries")}
                className="rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 outline-none focus:border-teal-400/50">
                {(["incidence", "prevalence", "cumulative", "deaths"] as SeirSeriesKey[]).map(k => <option key={k} value={k} className="bg-slate-800">{seriesLabel[k]}</option>)}
              </select>
            </div>
            {!obsConnector && (
              <textarea value={obsText} onChange={e => setObsText(e.target.value)} rows={3}
                aria-label={t("scenarioDetail.seirTab.obsUpload")}
                placeholder={"2023-01-08, 12.4\n2023-01-15, 15.1\n2023-01-22, 18.2"}
                className="w-full rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/90 font-mono text-[11px] outline-none focus:border-teal-400/50" />
            )}
            <button type="button" onClick={attachObserved}
              disabled={obsBusy || (obsConnector ? !obsVariable : parseObsText(obsText).length < 3)}
              className="flex items-center gap-1.5 rounded-xl border border-teal-400/40 bg-teal-500/20 text-teal-100 font-semibold py-1.5 px-4 text-xs hover:bg-teal-500/30 transition disabled:opacity-50">
              {obsBusy ? <Loader2 size={12} className="animate-spin" /> : <Upload size={12} />}{t("scenarioDetail.seirTab.obsAttach")}</button>
          </div>
        )}
        {obsError && <p className="text-[10px] text-rose-300">{obsError}</p>}
      </div>

      <p className="text-[9px] text-faint leading-tight">{t("scenarioDetail.seirTab.note")}</p>
    </div>
  );
}

/** Porte SEIR fermée → phrase dans la langue choisie. Le backend renvoie un `reason_code`
 *  stable (et un texte français pour l'API / les logs) ; sans code connu, on montre ce
 *  texte plutôt que rien. */
function seirReasonText(
  p: {
    reason?: string; reason_code?: string; available_parameters?: string[];
    articles_reporting_parameters?: number;
    articles_with_values?: number | null;
    values_never_extracted?: boolean;
  } | null | undefined,
  t: (path: string) => string,
): string {
  switch (p?.reason_code) {
    case "no_parameters": {
      // « Aucun paramètre extrait de la littérature » est une affirmation sur les
      // articles. Elle s'affichait à côté d'un bloc de zéros sur des corpus où 55 à 73
      // articles pertinents rapportent un R0, parce que les compteurs venaient d'un
      // spec qui ne les portait pas et que « absent » devenait 0.
      const n = p.articles_reporting_parameters ?? 0;
      if (p.values_never_extracted && n > 0) {
        return t("scenarioDetail.seirTab.reasonValuesNeverExtracted").replace("{n}", String(n));
      }
      if (n > 0) {
        return t("scenarioDetail.seirTab.reasonNoUsableValue")
          .replace("{n}", String(n))
          .replace("{k}", String(p.articles_with_values ?? 0));
      }
      return t("scenarioDetail.seirTab.reasonNoParameters");
    }
    case "not_transmissible":
      return t("scenarioDetail.seirTab.reasonNotTransmissible");
    case "no_transmission_parameter": {
      const available = (p?.available_parameters ?? []).join(", ");
      return t("scenarioDetail.seirTab.reasonNoTransmissionParameter")
        .replace("{available}", available || t("scenarioDetail.seirTab.reasonNoneAvailable"));
    }
    default:
      return p?.reason ?? t("scenarioDetail.seirTab.notApplicable");
  }
}
