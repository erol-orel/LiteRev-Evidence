// The visualisation tab of the scenario page: the clustering and the knowledge graph.
import React from "react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { useI18n } from "../../../i18n/LanguageProvider";
import { Layers, Network } from "lucide-react";
import { SubTabs } from "../shared";
import { ClusteringSection } from "./ClusteringSection";
import { KnowledgeGraphSection } from "./KnowledgeGraphSection";

/** VizTab : Clustering + Knowledge Graph (sous-tabs) */
export function VizTab({ scenarioId }: { scenarioId: string }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"clustering" | "kg">("clustering");
  const SUB = [
    { key: "clustering" as const, label: t("scenarioDetail.vizTab.subClustering"), icon: <Layers size={12} /> },
    { key: "kg" as const,         label: t("scenarioDetail.vizTab.subKnowledgeGraph"),     icon: <Network size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.viz")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "clustering" && <ClusteringSection scenarioId={scenarioId} />}
      {sub === "kg" && <KnowledgeGraphSection scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}
