// The evidence tab of the scenario page: the evidence and the epidemiological parameters, the
// PICO table, the extraction and the register of variables.
import React from "react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { ExtractionSection } from "../../ExtractionSection";
import { VariablesOfInterestPanel } from "../../VariablesOfInterestPanel";
import { useI18n } from "../../../i18n/LanguageProvider";
import { Table2, BookOpen, ClipboardList, ListTree } from "lucide-react";
import { hasOneHealth, type ScenarioDetail } from "../../../lib/api";
import { SubTabs } from "../shared";
import { EpidemicParametersPanel } from "./EpidemicParametersPanel";
import { EvidencesSection } from "./EvidencesSection";
import { PicoSection } from "./PicoSection";

/** EvidenceTab : Evidences fusionnées + Tableau PICO (sous-tabs) */
export function EvidenceTab({ scenarioId, detail }: { scenarioId: string; detail: ScenarioDetail }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"evidences" | "pico" | "extraction" | "register">("evidences");
  const SUB = [
    { key: "evidences" as const, label: t("scenarioDetail.evidenceTab.subEvidences"), icon: <BookOpen size={12} /> },
    { key: "pico" as const,      label: t("scenarioDetail.evidenceTab.subPicoTable"), icon: <Table2 size={12} /> },
    { key: "extraction" as const, label: t("scenarioDetail.evidenceTab.subExtraction"), icon: <ClipboardList size={12} /> },
    // Le registre vient APRÈS l'extraction : il liste ce que la revue demande à chaque
    // article, et l'extraction est ce qui en remplit la moitié.
    { key: "register" as const, label: t("scenarioDetail.evidenceTab.subRegister"), icon: <ListTree size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.evidence")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "evidences" && (
        <>
          <EpidemicParametersPanel scenarioId={scenarioId} />
          <EvidencesSection scenarioId={scenarioId} detail={detail} />
        </>
      )}
      {sub === "pico" && <PicoSection scenarioId={scenarioId} />}
      {sub === "extraction" && <ExtractionSection key={scenarioId} scenarioId={scenarioId} oneHealth={hasOneHealth(detail)} />}
      {sub === "register" && <VariablesOfInterestPanel key={scenarioId} scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}
