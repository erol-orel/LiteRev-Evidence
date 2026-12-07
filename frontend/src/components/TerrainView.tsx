import { useEffect, useState } from "react";
import { Activity, AlertTriangle, Cloud, MapPin, Pill, Radio, RefreshCw, RotateCcw, Users, Zap } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { TIME, formatDate, localeOf } from "../lib/formatDate";
import {
  fetchTerrainClimate,
  fetchTerrainDemographics,
  fetchTerrainEpidemic,
  fetchTerrainGeo,
  fetchTerrainInformalSignals,
  fetchTerrainMeteo,
  fetchTerrainPharmacies,
  type TerrainClimate,
  type TerrainDemographics,
  type TerrainEpidemic,
  type TerrainGeo,
  type TerrainInformalSignals,
  type TerrainMeteo,
  type TerrainPharmacies,
} from "../lib/api";

/**
 * The Terrain tab: what field sources could bring to a scenario, as a demonstration.
 *
 * It is connected to no operational feed, and it presented illustrative and simulated data as
 * live signals (audit of 28 October 2026, A9-16): two informal signals and two medication
 * shortages written by hand, a customs notification nothing sent, example values standing in
 * for a service that did not answer. The API now says only what it knows (api/terrain.py),
 * and this view opens on a banner that says what the tab is, in the interface's language,
 * before any figure. Whether the tab shows at all is the owner's choice (decision 5), set on
 * the server by TERRAIN_TAB and read by App.
 *
 * The API's sentences are French; the view translates its codes (`alert_codes`, `data_status`,
 * `recommended_action_code`...) and shows no server sentence.
 */

/** "12.4", or "-" for a value the source did not give. */
function num(v: number | null | undefined, unit = ""): string {
  return v == null || !Number.isFinite(v) ? "-" : `${v}${unit}`;
}

export function TerrainBanner() {
  const { t } = useI18n();
  return (
    <div role="note" aria-labelledby="terrain-banner-title" data-testid="terrain-banner"
      className="flex items-start gap-3 rounded-2xl border-2 border-amber-400/60 bg-amber-500/15 p-4 text-amber-100">
      <AlertTriangle size={20} className="mt-0.5 shrink-0 text-amber-300" aria-hidden="true" />
      <div className="space-y-1">
        <p id="terrain-banner-title" className="text-sm font-bold uppercase tracking-wide">{t("terrain.banner.title")}</p>
        <p className="text-xs leading-5">{t("terrain.banner.body")}</p>
      </div>
    </div>
  );
}

/** The status of a source, in words: live, unavailable, not connected, illustrative... */
function StatusChip({ status }: { status?: string | null }) {
  const { t } = useI18n();
  if (!status) return null;
  const live = status.startsWith("live");
  const label = t(`terrain.status.${status}`);
  return (
    <span className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${live
      ? "border-brand-500/30 bg-brand-500/10 text-brand-300"
      : "border-amber-500/30 bg-amber-500/10 text-amber-300"}`}>
      {label === `terrain.status.${status}` ? status : label}
    </span>
  );
}

function Tile({ value, label, tone = "text-brand-300" }: { value: string; label: string; tone?: string }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-3 text-center">
      <p className={`text-2xl font-bold ${tone}`}>{value}</p>
      <p className="mt-1 text-xs text-forest-400">{label}</p>
    </div>
  );
}

export function TerrainView() {
  const { t, lang } = useI18n();
  const [meteo, setMeteo] = useState<TerrainMeteo | null>(null);
  const [geo, setGeo] = useState<TerrainGeo | null>(null);
  const [epidemic, setEpidemic] = useState<TerrainEpidemic | null>(null);
  const [demographics, setDemographics] = useState<TerrainDemographics | null>(null);
  const [pharmacies, setPharmacies] = useState<TerrainPharmacies | null>(null);
  const [informalSignals, setInformalSignals] = useState<TerrainInformalSignals | null>(null);
  const [climate, setClimate] = useState<TerrainClimate | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [lastRefresh, setLastRefresh] = useState<Date>(new Date());

  // Every state change of a read happens once its answers are in. The first read, on mount,
  // has nothing to reset (`loading` starts true, `error` null); a refresh resets first.
  const fetchAll = () => {
    Promise.all([
      fetchTerrainMeteo(),
      fetchTerrainGeo(),
      fetchTerrainEpidemic(),
      fetchTerrainDemographics(),
      fetchTerrainPharmacies(),
      fetchTerrainInformalSignals(),
      fetchTerrainClimate(),
    ])
      .then(([m, g, e, d, p, s, c]) => {
        setMeteo(m);
        setGeo(g);
        setEpidemic(e);
        setDemographics(d);
        setPharmacies(p);
        setInformalSignals(s);
        setClimate(c);
        setLastRefresh(new Date());
      })
      .catch((err) => setError(err.message || t("terrain.loadError")))
      .finally(() => setLoading(false));
  };

  const loadAll = () => {
    setLoading(true);
    setError(null);
    fetchAll();
  };

  useEffect(() => {
    fetchAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, on mount: fetchAll is a new function at every render
  }, []);

  const alertColors: Record<string, string> = {
    none: "border-brand-500/30 bg-brand-500/10 text-brand-300",
    warning: "border-gold-500/30 bg-gold-500/10 text-gold-300",
    danger: "border-rose-500/30 bg-rose-500/10 text-rose-300",
    unknown: "border-white/10 bg-white/5 text-white/70",
  };
  const riskColors: Record<string, string> = {
    low: "text-brand-300",
    moderate: "text-gold-300",
    high: "text-rose-300",
  };
  const statusColors: Record<string, string> = {
    under_threshold: "bg-brand-500/10 text-brand-300 border-brand-500/30",
    warning: "bg-gold-500/10 text-gold-300 border-gold-500/30",
    epidemic: "bg-rose-500/10 text-rose-300 border-rose-500/30",
  };
  const trendIcons: Record<string, string> = { increasing: "↑", stable: "→", decreasing: "↓" };
  const alertLabel = (level: string) =>
    level === "none" ? t("terrain.meteo.alertNone")
      : level === "warning" ? t("terrain.meteo.alertWarning")
        : level === "danger" ? t("terrain.meteo.alertDanger") : t("terrain.meteo.alertUnknown");
  const statusLabel = (s: string) =>
    s === "under_threshold" ? t("terrain.epidemic.statusUnderThreshold")
      : s === "warning" ? t("terrain.epidemic.statusWarning") : t("terrain.epidemic.statusEpidemic");

  const header = (
    <>
      <TerrainBanner />
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Cloud size={20} className="text-brand-400" />
          <div>
            <h2 className="text-xl font-semibold text-white">{t("terrain.title")}</h2>
            <p className="text-xs text-forest-400 mt-0.5">{t("terrain.subtitle")}</p>
          </div>
        </div>
        {!loading && (
          <div className="flex items-center gap-3">
            <span className="text-xs text-forest-500">{t("terrain.refreshedAt")} {formatDate(lastRefresh, lang, TIME)}</span>
            <button
              onClick={loadAll}
              className="flex items-center gap-2 rounded-xl border border-white/10 bg-white/5 px-3 py-2 text-xs text-forest-300 hover:bg-white/10 transition"
            >
              <RefreshCw size={12} />
              {t("common.refresh")}
            </button>
          </div>
        )}
      </div>
    </>
  );

  if (loading) {
    return (
      <div className="space-y-6">
        {header}
        <div className="flex items-center justify-center py-16 text-forest-400">
          <RotateCcw size={18} className="mr-2 animate-spin" />
          {t("terrain.loading")}
        </div>
      </div>
    );
  }
  if (error) {
    return (
      <div className="space-y-6">
        {header}
        <div className="rounded-3xl border border-rose-500/30 bg-rose-500/10 p-6 text-rose-300">
          <AlertTriangle size={18} className="mb-2" />
          {error}
        </div>
      </div>
    );
  }

  const signalsCount = informalSignals?.active_signals.length ?? 0;
  return (
    <div className="space-y-6">
      {header}

      {/* What each source is: live, unavailable, not connected or illustrative. */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 lg:grid-cols-7">
        {[
          { id: "meteo", label: t("terrain.kpi.meteo"), icon: <Cloud size={14} />, color: "text-brand-400", status: meteo?.data_status },
          { id: "routing", label: t("terrain.kpi.routing"), icon: <MapPin size={14} />, color: "text-violet-400", status: geo?.data_status },
          { id: "epidemic", label: t("terrain.kpi.epidemic"), icon: <Activity size={14} />, color: "text-brand-400", status: epidemic?.data_status },
          { id: "demographics", label: t("terrain.kpi.demographics"), icon: <Users size={14} />, color: "text-gold-400", status: demographics?.data_status },
          { id: "pharmacies", label: t("terrain.kpi.pharmacies"), icon: <Pill size={14} />, color: "text-rose-400", status: pharmacies?.data_status },
          { id: "signals", label: t("terrain.kpi.signals"), icon: <Radio size={14} />, color: "text-brand-400", status: informalSignals?.data_status },
          { id: "copernicus", label: t("terrain.kpi.copernicus"), icon: <Zap size={14} />, color: "text-gold-400", status: climate?.data_status },
        ].map((s) => (
          <div key={s.id} className="rounded-2xl border border-white/10 bg-white/5 p-3 text-center">
            <div className={`flex justify-center mb-1 ${s.color}`}>{s.icon}</div>
            <p className="text-xs text-forest-300 font-medium">{s.label}</p>
            <div className="mt-1"><StatusChip status={s.status} /></div>
          </div>
        ))}
      </div>

      {/* Météo */}
      {meteo && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <h3 className="flex items-center gap-2 text-lg font-semibold text-white">
              <Cloud size={16} className="text-brand-400" />
              {t("terrain.meteo.heading")} {meteo.station}
            </h3>
            <span className={`rounded-full border px-3 py-1 text-xs font-medium ${alertColors[meteo.alert_level] ?? alertColors.unknown}`}>
              {alertLabel(meteo.alert_level)}
            </span>
          </div>
          {meteo.data_status === "unavailable" ? (
            <p className="text-sm text-white/70">{t("terrain.meteo.unavailable")}</p>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 mb-4">
                <Tile value={num(meteo.temperature, "°C")} label={t("terrain.meteo.temperature")} />
                <Tile value={num(meteo.apparent_temperature, "°C")} label={t("terrain.meteo.apparent")} />
                <Tile value={num(meteo.humidity, "%")} label={t("terrain.meteo.humidity")} />
                <Tile value={num(meteo.wind_speed, " km/h")} label={t("terrain.meteo.wind")} />
              </div>
              <div className={`rounded-2xl border p-3 text-sm ${alertColors[meteo.alert_level] ?? alertColors.unknown}`}>
                {(meteo.alert_codes?.length ? meteo.alert_codes : ["none"]).map((c) => (
                  <p key={c}>{t(`terrain.meteo.alerts.${c}`)}</p>
                ))}
              </div>
              <p className="mt-2 text-xs text-muted italic">{t("terrain.meteo.rule")}</p>
            </>
          )}
        </div>
      )}

      {/* Géo / Routage */}
      {geo && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h3 className="flex items-center gap-2 text-lg font-semibold text-white mb-4">
            <MapPin size={16} className="text-violet-400" />
            {t("terrain.geo.heading")} {geo.origin.label} → {geo.destination.label}
          </h3>
          {geo.data_status === "unavailable" ? (
            <p className="text-sm text-white/70">{t("terrain.geo.unavailable")}</p>
          ) : (
            <>
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 mb-4">
                <Tile value={num(geo.distance_km, " km")} label={t("terrain.geo.distance")} tone="text-violet-300" />
                <Tile value={num(geo.base_duration_min, " min")} label={t("terrain.geo.baseDuration")} tone="text-violet-300" />
                <Tile value={num(geo.cross_border_delay_min, " min")} label={`${t("terrain.geo.customsDelay")} (${t("terrain.geo.assumed")})`} tone="text-gold-300" />
                <Tile value={num(geo.total_estimated_response_time_min, " min")} label={t("terrain.geo.totalEstimated")} tone="text-rose-300" />
              </div>
              <p className="rounded-2xl border border-violet-500/30 bg-violet-500/10 p-3 text-sm text-violet-300">
                {t("terrain.geo.estimateOnly").replace("{factor}", String(geo.traffic_congestion_factor ?? "-"))}
              </p>
            </>
          )}
        </div>
      )}

      {/* Épidémie */}
      {epidemic && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <h3 className="flex items-center gap-2 text-lg font-semibold text-white">
              <Activity size={16} className="text-brand-400" />
              {t("terrain.epidemic.heading")} {epidemic.region}
            </h3>
            <span className={`text-lg font-bold ${riskColors[epidemic.global_ems_impact_risk] ?? "text-white/70"}`}>
              {t("terrain.epidemic.emsRisk")} {t(`terrain.epidemic.risk.${epidemic.global_ems_impact_risk}`)}
            </span>
          </div>
          {epidemic.diseases.length === 0 ? (
            <p className="text-sm text-white/70 mb-4">{t("terrain.epidemic.unavailable")}</p>
          ) : (
            <div className="space-y-3 mb-4">
              {epidemic.diseases.map((d) => (
                <div key={d.name} className="rounded-2xl border border-white/10 bg-forest-900/60 p-3">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-white text-sm">{d.name}</span>
                    <div className="flex items-center gap-2">
                      <span className={`rounded-full border px-2 py-0.5 text-xs ${statusColors[d.status] ?? ""}`}>{statusLabel(d.status)}</span>
                      {d.trend && (
                        <span className={`text-sm font-bold ${d.trend === "increasing" ? "text-rose-300" : d.trend === "decreasing" ? "text-brand-300" : "text-forest-300"}`}
                          title={t(`terrain.epidemic.trend.${d.trend}`)}>
                          {trendIcons[d.trend]} <span className="sr-only">{t(`terrain.epidemic.trend.${d.trend}`)}</span>
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="mt-2 grid grid-cols-2 gap-2 text-xs text-forest-400">
                    <span>{t("terrain.epidemic.france")} <span className="text-white font-medium">{num(d.incidence_per_100k_france)}{t("terrain.epidemic.perThreshold")}</span></span>
                    <span>{t("terrain.epidemic.threshold")} <span className="text-white font-medium">{num(d.epidemic_threshold)}{t("terrain.epidemic.perThreshold")}</span> ({t("terrain.epidemic.thresholdIllustrative")})</span>
                  </div>
                </div>
              ))}
              <p className="text-xs text-muted">{t("terrain.epidemic.noSwissFeed")}</p>
            </div>
          )}
          <div className="rounded-2xl border border-brand-500/30 bg-brand-500/10 p-3 text-sm text-brand-300">
            <p className="font-medium">{t("terrain.epidemic.recommendation")}</p>
            <p className="mt-1 opacity-80">{t(`terrain.epidemic.recommendations.${epidemic.recommended_action_code ?? "no_data"}`)}</p>
          </div>
        </div>
      )}

      {/* Démographie */}
      {demographics && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h3 className="flex items-center gap-2 text-lg font-semibold text-white mb-4">
            <Users size={16} className="text-gold-400" />
            {t("terrain.demographics.heading")} {demographics.commune} ({demographics.postal_code})
          </h3>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 mb-4">
            <Tile value={demographics.population.toLocaleString(localeOf(lang))} label={t("terrain.demographics.population")} tone="text-gold-300" />
            <Tile value={String(demographics.density_per_km2)} label={t("terrain.demographics.density")} tone="text-gold-300" />
            <Tile value={`${demographics.age_over_65_pct}%`} label={t("terrain.demographics.over65")} tone="text-gold-300" />
            <Tile value={`×${demographics.ems_risk_multiplier}`} label={t("terrain.demographics.emsRiskMultiplier")} tone="text-rose-300" />
          </div>
          <p className="text-xs text-muted italic">{t("terrain.demographics.static")} · {demographics.source}</p>
        </div>
      )}

      {/* Pharmacies */}
      {pharmacies && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h3 className="flex items-center gap-2 text-lg font-semibold text-white mb-4">
            <Pill size={16} className="text-rose-400" />
            {t("terrain.pharmacies.heading")}
          </h3>
          <p className="mb-3 rounded-2xl border border-white/10 bg-white/5 p-3 text-xs text-white/70">{t("terrain.pharmacies.noShortageFeed")}</p>
          <div className="space-y-2">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-forest-400">{t("terrain.pharmacies.nearby")} ({pharmacies.pharmacies_nearby.length})</h4>
            {pharmacies.data_status === "unavailable" && <p className="text-sm text-white/70">{t("terrain.pharmacies.unavailable")}</p>}
            {pharmacies.data_status !== "unavailable" && pharmacies.pharmacies_nearby.length === 0 && (
              <p className="text-sm text-white/70">{t("terrain.pharmacies.none")}</p>
            )}
            {pharmacies.pharmacies_nearby.map((ph, i) => (
              <div key={i} className="rounded-2xl border border-white/10 bg-forest-900/60 p-3 flex items-center justify-between">
                <div>
                  <p className="text-sm font-medium text-white">{ph.name}</p>
                  <p className="text-xs text-forest-400">{[ph.street, ph.city].filter(Boolean).join(", ")}</p>
                </div>
                <div className="text-right">
                  <span className={`text-xs font-medium ${ph.is_dispensary ? "text-brand-300" : "text-forest-400"}`}>
                    {ph.is_dispensary ? t("terrain.pharmacies.dispensary") : t("terrain.pharmacies.pharmacy")}
                  </span>
                  {ph.opening_hours && <p className="text-xs text-forest-500">{ph.opening_hours}</p>}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Signaux informels : aucun flux branché, aucun signal. */}
      {informalSignals && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <h3 className="flex items-center gap-2 text-lg font-semibold text-white mb-4">
            <Radio size={16} className="text-brand-400" />
            {t("terrain.signals.heading")}
          </h3>
          {signalsCount === 0 ? (
            <p className="text-sm text-white/70">{t("terrain.signals.notConnected")}</p>
          ) : (
            <ul className="space-y-2 text-sm text-forest-300">
              {informalSignals.active_signals.map((sig) => (
                <li key={sig.id}>{sig.title} · {sig.source}</li>
              ))}
            </ul>
          )}
        </div>
      )}

      {/* Copernicus Climate Data Store (CDS) */}
      {climate && (
        <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
          <div className="flex flex-wrap items-center justify-between gap-2 mb-4">
            <h3 className="flex items-center gap-2 text-lg font-semibold text-white">
              <Zap size={16} className="text-gold-400" />
              {t("terrain.climate.heading")}
            </h3>
            <StatusChip status={climate.data_status ?? "illustrative"} />
          </div>
          <div className="mb-4 rounded-2xl border border-gold-500/20 bg-gold-500/5 p-3 text-xs text-gold-300">
            {t("terrain.climate.illustrative")}{" "}
            {t(`terrain.climate.apiStatus.${climate.api_status}`) !== `terrain.climate.apiStatus.${climate.api_status}`
              ? t(`terrain.climate.apiStatus.${climate.api_status}`) : ""}
          </div>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 mb-4">
            <Tile value={`${climate.climatology.historical_mean_temp_may_c}°C`} label={t("terrain.climate.historicalMeanMay")} tone="text-gold-300" />
            <Tile value={`+${climate.climatology.current_anomaly_c}°C`} label={t("terrain.climate.thermalAnomaly")} tone="text-gold-300" />
            <Tile value={`${climate.climatology.soil_moisture_deficit_percent}%`} label={t("terrain.climate.soilMoistureDeficit")} tone="text-gold-300" />
            <Tile value={t(`terrain.epidemic.risk.${climate.climatology.heatwave_hazard_index}`)} label={t("terrain.climate.heatwaveRisk")} tone="text-rose-300" />
          </div>
          <div className="rounded-2xl border border-white/10 bg-forest-900/60 p-4">
            <h4 className="text-xs font-semibold uppercase tracking-wider text-forest-400 mb-2">{t("terrain.climate.projectionsTitle")}</h4>
            <ul className="space-y-1.5 text-xs text-forest-300">
              <li>• {t("terrain.climate.heatwaveDaysIncrease")} <span className="text-white font-medium">+{climate.projections_2030.expected_heatwave_days_increase_per_year} {t("terrain.climate.daysPerYear")}</span></li>
              <li>• {t("terrain.climate.heavyPrecipitationIncrease")} <span className="text-white font-medium">+{climate.projections_2030.expected_heavy_precipitation_increase_percent}%</span></li>
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}
