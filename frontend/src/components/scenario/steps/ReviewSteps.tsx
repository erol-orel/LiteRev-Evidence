// The review page as the poster's seven steps (delivery 2, 11 November 2026), shown to the keys
// that try the preview `review_steps` (lib/preview.ts) instead of the nine tabs; every other key
// keeps the tabs. The steps are the navigation: a left rail, in the order a review is done,
// with three tools reachable at every step. This first version opens, at each step, the screens
// the tabs already had; the state of each step (done, stale, waiting) comes next.
//
//   1 Question and search  the strategy and what each database receives  (was: Strategy)
//   2 Records              the ranked list and its threshold              (Corpus & Review, Corpus)
//   3 Screening            double-blind screening, the PRISMA flow        (Corpus & Review)
//   4 Extraction           codebook and observations, PICO table, register, automatic extraction
//                                                                         (PICO & Evidence, LLM Enrichment)
//   5 Synthesis            the evidence, the meta-analyses, the brief     (PICO & Evidence)
//   6 Parameters           the epidemiological parameters, pooled         (PICO & Evidence)
//   7 Living updates       what is new, the schedule, the alerts          (Alerts)
//   tools                  Ask the corpus, Map the field, Situation reports, and Forecast for a
//                          predictive scenario (Variables & Model), until it has its own workspace.
import React, { Suspense, lazy, useEffect, useState } from "react";
import { ClipboardList, ListTree, Shield, Table2, Users, Zap } from "lucide-react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { ExtractionSection } from "../../ExtractionSection";
import { VariablesOfInterestPanel } from "../../VariablesOfInterestPanel";
import { HoldLanguage, useI18n } from "../../../i18n/LanguageProvider";
import type { ScenarioDetail } from "../../../lib/api";
import { LoadingSpinner, SubTabs } from "../shared";
import { AlertsSection } from "../AlertsSection";
import { EnrichmentSection } from "../EnrichmentSection";
import { QueriesSection } from "../QueriesSection";
import { RagSection } from "../RagSection";
import { SituationReportsSection } from "../SituationReportsSection";
import { ReviewTab } from "../review/ReviewTab";
import { EpidemicParametersPanel } from "../evidence/EpidemicParametersPanel";
import { EvidencesSection } from "../evidence/EvidencesSection";
import { PicoSection } from "../evidence/PicoSection";
import { VizTab } from "../viz/VizTab";
import { STEPS, toolsFor, type PlaceKey } from "./places";

const VariablesModelTab = lazy(() =>
  import("../model/VariablesModelTab").then((m) => ({ default: m.VariablesModelTab })));

// The places that cost seconds of server time to read stay mounted once opened, hidden while
// another one is shown, as the heavy tabs do (WP-26): the corpus list and the maps.
const KEPT_ALIVE: ReadonlySet<PlaceKey> = new Set<PlaceKey>(["records", "map"]);

function ScreeningStep({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [sub, setSub] = useState<"screening" | "prisma">("screening");
  return (
    <div className="space-y-4">
      <SubTabs label={t("scenarioDetail.steps.screening")} current={sub} onSelect={setSub} items={[
        { key: "screening", label: t("scenarioDetail.steps.screeningDecisions"), icon: <Users size={12} /> },
        { key: "prisma", label: t("scenarioDetail.steps.prismaFlow"), icon: <Shield size={12} /> },
      ]} />
      <ReviewTab scenarioId={scenarioId} only={sub} />
    </div>
  );
}

function ExtractionStep({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [sub, setSub] = useState<"extraction" | "pico" | "register" | "automatic">("extraction");
  return (
    <div className="space-y-4">
      <SubTabs label={t("scenarioDetail.steps.extraction")} current={sub} onSelect={setSub} items={[
        { key: "extraction", label: t("scenarioDetail.evidenceTab.subExtraction"), icon: <ClipboardList size={12} /> },
        { key: "pico", label: t("scenarioDetail.evidenceTab.subPicoTable"), icon: <Table2 size={12} /> },
        { key: "register", label: t("scenarioDetail.evidenceTab.subRegister"), icon: <ListTree size={12} /> },
        // The paid extraction runs inside the step that needs it, not in a tab of its own.
        { key: "automatic", label: t("scenarioDetail.steps.automaticExtraction"), icon: <Zap size={12} /> },
      ]} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
        {sub === "extraction" && <ExtractionSection key={scenarioId} scenarioId={scenarioId} />}
        {sub === "pico" && <PicoSection scenarioId={scenarioId} />}
        {sub === "register" && <VariablesOfInterestPanel key={scenarioId} scenarioId={scenarioId} />}
        {sub === "automatic" && <EnrichmentSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}

function PlaceContent({ place, scenarioId, detail, openModel }: {
  place: PlaceKey; scenarioId: string; detail: ScenarioDetail; openModel: boolean;
}) {
  switch (place) {
    case "search": return <QueriesSection detail={detail} scenarioId={scenarioId} />;
    case "records": return <ReviewTab scenarioId={scenarioId} only="corpus" />;
    case "screening": return <ScreeningStep scenarioId={scenarioId} />;
    case "extraction": return <ExtractionStep scenarioId={scenarioId} />;
    case "synthesis": return <EvidencesSection scenarioId={scenarioId} detail={detail} />;
    case "parameters": return <EpidemicParametersPanel scenarioId={scenarioId} />;
    case "updates": return <AlertsSection scenarioId={scenarioId} />;
    case "ask": return <RagSection scenarioId={scenarioId} detail={detail} />;
    case "map": return <VizTab scenarioId={scenarioId} />;
    case "reports": return <SituationReportsSection scenarioId={scenarioId} />;
    case "forecast": return (
      <Suspense fallback={<LoadingSpinner />}>
        <VariablesModelTab detail={detail} scenarioId={scenarioId} initialSub={openModel ? "monitor" : undefined} />
      </Suspense>
    );
  }
}

/** The rail and the place open in it. The page holds which place is open (`place`), so that a
 *  request from elsewhere (the concept map's "filter the corpus", the readiness strip) opens
 *  the right one; `generation` changes when the page reloads everything, which mounts the
 *  places again. */
export function ReviewSteps({ scenarioId, detail, place, onPlace, generation, openModel = false }: {
  scenarioId: string;
  detail: ScenarioDetail;
  place: PlaceKey;
  onPlace: (place: PlaceKey) => void;
  generation: string;
  openModel?: boolean;
}) {
  const { t } = useI18n();
  const tools = toolsFor(detail.capabilities ?? null);
  const offered = new Set<PlaceKey>([...STEPS.map((s) => s.key), ...tools.map((x) => x.key)]);
  // A place this scenario no longer offers (made a review while on Forecast): back to the records.
  useEffect(() => {
    if (!offered.has(place)) onPlace("records");
  });

  const [kept, setKept] = useState<{ for: string; keys: ReadonlySet<PlaceKey> }>(
    () => ({ for: "", keys: new Set<PlaceKey>() }));
  useEffect(() => {
    if (!KEPT_ALIVE.has(place)) return;
    setKept((prev) => {
      const keys = prev.for === generation ? prev.keys : new Set<PlaceKey>();
      if (prev.for === generation && keys.has(place)) return prev;
      return { for: generation, keys: new Set(keys).add(place) };
    });
  }, [place, generation]);
  const keptNow = kept.for === generation ? kept.keys : new Set<PlaceKey>();

  const railButton = (key: PlaceKey, icon: React.ReactNode, label: string, hint: string | null, n: number | null) => {
    const active = key === place;
    return (
      <button type="button" onClick={() => onPlace(key)} aria-current={active ? "step" : undefined}
        title={hint ?? undefined} data-place={key}
        className={`flex w-full min-w-max items-start gap-2 rounded-xl px-2.5 py-1.5 text-left text-xs transition md:min-w-0 ${
          active ? "bg-pill text-onpill font-semibold" : "text-white/70 hover:bg-white/8 hover:text-white"
        }`}>
        {n !== null ? (
          <span aria-hidden className={`mt-px flex h-4 w-4 shrink-0 items-center justify-center rounded-full border text-[10px] ${
            active ? "border-current" : "border-white/25 text-white/60"}`}>{n}</span>
        ) : (
          <span aria-hidden className="mt-px shrink-0">{icon}</span>
        )}
        <span className="min-w-0">
          <span className="block">{label}</span>
          {hint && <span className={`hidden text-[10px] font-normal leading-4 md:block ${
            active ? "opacity-80" : "text-muted"}`}>{hint}</span>}
        </span>
      </button>
    );
  };

  const places: PlaceKey[] = [...STEPS.map((s) => s.key), ...tools.map((x) => x.key)];
  return (
    <div className="flex flex-col gap-4 md:flex-row md:items-start" data-testid="review-steps">
      <nav aria-label={t("scenarioDetail.steps.railLabel")}
        className="md:sticky md:top-4 md:w-60 md:shrink-0">
        <ol className="flex gap-1 overflow-x-auto pb-1 md:flex-col md:overflow-visible md:pb-0">
          {STEPS.map((s, i) => (
            <li key={s.key}>
              {railButton(s.key, s.icon, t(`scenarioDetail.steps.${s.key}`), t(`scenarioDetail.steps.${s.key}Hint`), i + 1)}
            </li>
          ))}
        </ol>
        <p className="mb-1 mt-3 px-2.5 text-[10px] uppercase tracking-wide text-muted">
          {t("scenarioDetail.steps.toolsLabel")}
        </p>
        <ul className="flex gap-1 overflow-x-auto pb-1 md:flex-col md:overflow-visible md:pb-0">
          {tools.map((x) => (
            <li key={x.key}>
              {railButton(x.key, x.icon, t(`scenarioDetail.steps.${x.key}`),
                x.key === "forecast" ? t("scenarioDetail.steps.forecastHint") : null, null)}
            </li>
          ))}
        </ul>
      </nav>
      <div className="min-w-0 flex-1 space-y-4">
        <React.Fragment key={generation}>
          {places.map((key) => {
            const open = key === place;
            if (!open && !keptNow.has(key)) return null;
            return (
              <div key={key} hidden={!open} className={open ? "contents" : undefined} data-section={key}>
                <HoldLanguage hold={!open}>
                  <ErrorBoundary resetKey={`${generation}:${open}`} label="scenarioDetail.page.errorBoundaryLabel">
                    <PlaceContent place={key} scenarioId={scenarioId} detail={detail} openModel={openModel} />
                  </ErrorBoundary>
                </HoldLanguage>
              </div>
            );
          })}
        </React.Fragment>
      </div>
    </div>
  );
}
