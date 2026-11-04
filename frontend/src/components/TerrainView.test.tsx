import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { TerrainView } from "./TerrainView";
import { LanguageProvider } from "../i18n/LanguageProvider";
import { en } from "../i18n/locales/en";
import { fr } from "../i18n/locales/fr";

// The Terrain tab is a demonstration connected to no operational feed (audit A9-16, WP-25):
// it opens on a banner that says so, in the interface's language, before any figure, and it
// shows a missing source as missing, never as an example value.

function answer(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300, status, json: async () => body,
    text: async () => JSON.stringify(body), headers: new Headers(),
  } as unknown as Response;
}

const CLIMATE = {
  source: "x", data_status: "illustrative", region: "Genève", coordinates: { latitude: 46.2, longitude: 6.1 },
  climatology: { historical_mean_temp_may_c: 14.5, current_anomaly_c: 2.4, heatwave_hazard_index: "moderate",
    soil_moisture_deficit_percent: 12.5, extreme_precipitation_risk: "low" },
  projections_2030: { expected_heatwave_days_increase_per_year: 4.2, expected_heavy_precipitation_increase_percent: 8,
    ems_vulnerability_factor: "high_elderly_density" },
  api_status: "not_configured",
};

/** Every source down or not connected: what the API now answers when nothing is reachable. */
function stubTerrain(): ReturnType<typeof vi.fn> {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/terrain/meteo")) return answer({
      source: "Open-Meteo", data_status: "unavailable", coordinates: { latitude: 46.2, longitude: 6.1 },
      station: "Genève / Cointrin", temperature: null, apparent_temperature: null, humidity: null,
      wind_speed: null, precipitation: null, alert_level: "unknown", alert_codes: [],
      alert_description: "Mesure indisponible", impact_on_ems: "", architecture_note: "",
    });
    if (url.includes("/terrain/geo")) return answer({
      source: "OSRM", data_status: "unavailable", origin: { latitude: 46.2, longitude: 6.1, label: "Genève (HUG)" },
      destination: { latitude: 46.1, longitude: 6.2, label: "Annemasse" }, distance_km: null, base_duration_min: null,
      traffic_congestion_factor: 1.15, cross_border_delay_min: 3.5, total_estimated_response_time_min: null,
      routing_status: "unavailable", coordination_action_code: "unavailable", coordination_action: "", architecture_note: "",
    });
    if (url.includes("/terrain/epidemic")) return answer({
      source: "Sentiweb", data_status: "unavailable", region: "Grand Genève", diseases: [],
      global_ems_impact_risk: "unknown", recommended_action_code: "no_data", recommended_action: "", architecture_note: "",
    });
    if (url.includes("/terrain/demographics")) return answer({
      postal_code: "74100", commune: "Annemasse", country: "France", population: 36582, density_per_km2: 4572,
      age_over_65_pct: 14.8, ems_risk_multiplier: 1, source: "INSEE Recensement 2021", data_status: "static_reference",
      architecture_note: "",
    });
    if (url.includes("/terrain/pharmacies")) return answer({
      source: "OSM", data_status: "unavailable", pharmacies_nearby: [], critical_medication_alerts: [],
      medication_alerts_status: "not_connected", architecture_note: "",
    });
    if (url.includes("/terrain/informal-signals")) return answer({
      source: "ProMED / GDELT", data_status: "not_connected", active_signals: [], architecture_note: "",
    });
    if (url.includes("/terrain/climate")) return answer(CLIMATE);
    return answer({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function show() {
  return render(<LanguageProvider><TerrainView /></LanguageProvider>);
}

beforeEach(() => {
  localStorage.setItem("api_key", "a-key-for-the-tests");
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

describe("the Terrain tab says what it is", () => {
  it("opens on the illustrative-data banner, before any figure has loaded", () => {
    localStorage.setItem("literev-lang", "en");
    vi.stubGlobal("fetch", vi.fn(() => new Promise<Response>(() => {})));   // never answers
    show();
    const banner = screen.getByTestId("terrain-banner");
    expect(banner).toHaveTextContent(en.terrain.banner.title);
    expect(banner).toHaveTextContent(en.terrain.banner.body);
    expect(screen.getByRole("note", { name: en.terrain.banner.title })).toBe(banner);
  });

  it("says it in French on the French interface", async () => {
    localStorage.setItem("literev-lang", "fr");
    stubTerrain();
    show();
    expect(screen.getByTestId("terrain-banner")).toHaveTextContent(fr.terrain.banner.title);
    await screen.findByText(fr.terrain.signals.notConnected);
    expect(screen.getByTestId("terrain-banner")).toHaveTextContent(fr.terrain.banner.body);
  });

  it("shows a source that did not answer as missing, and no invented signal", async () => {
    localStorage.setItem("literev-lang", "en");
    stubTerrain();
    show();
    await screen.findByText(en.terrain.meteo.unavailable);
    expect(screen.getByText(en.terrain.geo.unavailable)).toBeInTheDocument();
    expect(screen.getByText(en.terrain.epidemic.unavailable)).toBeInTheDocument();
    expect(screen.getByText(en.terrain.pharmacies.unavailable)).toBeInTheDocument();
    expect(screen.getByText(en.terrain.pharmacies.noShortageFeed)).toBeInTheDocument();
    expect(screen.getByText(en.terrain.signals.notConnected)).toBeInTheDocument();
    // The values the API used to put in place of a missing source are nowhere.
    for (const invented of ["28.5", "Cornavin", "Moillesulaz", "Amoxicilline", "Notification"]) {
      expect(document.body.textContent).not.toContain(invented);
    }
  });

  it("names each source's status in the interface's words", async () => {
    localStorage.setItem("literev-lang", "en");
    stubTerrain();
    show();
    await screen.findByText(en.terrain.signals.notConnected);
    expect(screen.getAllByText(en.terrain.status.unavailable).length).toBeGreaterThanOrEqual(4);
    expect(screen.getByText(en.terrain.status.not_connected)).toBeInTheDocument();
    expect(screen.getByText(en.terrain.status.static_reference)).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByText(en.terrain.status.illustrative).length).toBeGreaterThan(0));
  });
});
