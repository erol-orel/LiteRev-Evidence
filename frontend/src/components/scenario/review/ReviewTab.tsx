// The review tab of the scenario page: its sub-tabs, the corpus with its threshold, the
// PRISMA flow and the double-blind screening.
import React from "react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { useI18n } from "../../../i18n/LanguageProvider";
import { FileText, Shield, Users } from "lucide-react";
import type { CorpusCounts } from "../../../lib/api";
import { useResourceCache } from "../../../lib/scenarioResource";
import { useScenarioCounts } from "../../../lib/scenarioCounts";
import { useCorpusNav } from "../../../lib/corpusConcepts";
import { SubTabs } from "../shared";
import { CORPUS_KEY } from "../sharedValues";
import { CorpusSection } from "./CorpusSection";
import { NoticesPanel } from "./NoticesPanel";
import { DoubleBlindSection } from "./DoubleBlindSection";
import { PrismaSection } from "./PrismaSection";
import { SeuilSection } from "./ThresholdSection";

/** ReviewTab : Corpus + PRISMA + Double-Aveugle (sous-tabs). Exporté pour ses tests.
 *  It reads the page's counts itself (lib/scenarioCounts.ts): `counts` and `onRefreshCounts`
 *  are for a review tab rendered outside a scenario page. `only` shows one of its parts,
 *  without the sub-tabs: a step of the seven-step review (scenario/steps/ReviewSteps.tsx). */
export function ReviewTab({ scenarioId, counts: countsGiven, onRefreshCounts: refreshGiven, only }: {
  scenarioId: string; counts?: CorpusCounts; onRefreshCounts?: () => void;
  only?: "corpus" | "prisma" | "screening";
}) {
  const { t } = useI18n();
  const page = useScenarioCounts();
  const counts = countsGiven ?? page.counts?.counts;
  const refreshCounts = refreshGiven ?? page.refresh;
  // The callbacks handed to the corpus list are the same at every render, so that its rows
  // (React.memo) do not render again when the counts move (audit A8-12).
  const refreshRef = React.useRef(refreshCounts);
  React.useEffect(() => { refreshRef.current = refreshCounts; });
  const onCorpusChanged = React.useCallback(() => refreshRef.current(), []);
  const resources = useResourceCache();
  const [chosen, setSub] = React.useState<"corpus" | "prisma" | "screening">("corpus");
  const sub = only ?? chosen;
  const [corpusRefreshKey, setCorpusRefreshKey] = React.useState(0);
  const [askedThreshold, setAskedThreshold] =
    React.useState<{ kind: "similarity" | "rerank"; value: number; nonce: number } | undefined>();
  const [liveThreshold, setLiveThreshold] = React.useState<number | undefined>(undefined);
  const onUseAsThreshold = React.useCallback((kind: "similarity" | "rerank", value: number) =>
    setAskedThreshold(a => ({ kind, value, nonce: (a?.nonce ?? 0) + 1 })), []);
  // Leaving the corpus drops the threshold being tried: back on it, the slider reopens on
  // the saved threshold, and the list kept the one tried before (and an article's score
  // asked as a threshold came back with it).
  const showSub = (next: "corpus" | "prisma" | "screening") => {
    if (next !== sub) { setLiveThreshold(undefined); setAskedThreshold(undefined); }
    setSub(next);
  };
  // The concept map asked for the corpus filtered by a concept: the corpus sub-tab opens,
  // and its list takes the request (CorpusSection).
  const conceptRequest = useCorpusNav().request;
  React.useEffect(() => {
    if (conceptRequest) setSub("corpus");
  }, [conceptRequest]);
  const SUB = [
    { key: "corpus" as const,    label: t("scenarioDetail.review.subCorpus"),    icon: <FileText size={12} /> },
    { key: "prisma" as const,    label: t("scenarioDetail.review.subPrisma"),    icon: <Shield size={12} /> },
    { key: "screening" as const, label: t("scenarioDetail.review.subScreening"), icon: <Users size={12} /> },
  ];
  return (
    <div className="space-y-4">
      {!only && <SubTabs items={SUB} current={sub} onSelect={showSub} label={t("scenarioDetail.page.sections.review")} />}
      {!only && <NoticesPanel scenarioId={scenarioId} sayNone />}
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "corpus" && (
        <div className="space-y-4">
          <SeuilSection
            scenarioId={scenarioId}
            onSaved={(reason) => {
              refreshRef.current();
              // The list kept for the corpus was read at the threshold saved before.
              resources.forget((key) => key.startsWith(CORPUS_KEY));
              // Des scores ont bougé : la liste se relit. Un seuil appliqué ne bouge aucun
              // score, et la liste l'affiche déjà : la relire coûtait une requête et
              // remettait la section à zéro (recherche, page, article déplié).
              if (reason === "scores") setCorpusRefreshKey(k => k + 1);
            }}
            onThresholdChange={setLiveThreshold}
            incoming={askedThreshold} />
          <CorpusSection
            refreshNonce={corpusRefreshKey} scenarioId={scenarioId}
            threshold={liveThreshold} counts={counts}
            onCorpusChanged={onCorpusChanged}
            onUseAsThreshold={onUseAsThreshold} />
        </div>
      )}
      {sub === "prisma" && <PrismaSection scenarioId={scenarioId} />}
      {sub === "screening" && <DoubleBlindSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}
