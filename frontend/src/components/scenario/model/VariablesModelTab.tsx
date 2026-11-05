// The variables and model tab of a predictive scenario: the data and variables, the SEIR
// projection and the predictive model. Loaded only when the tab is opened.
import React from "react";
import { ErrorBoundary } from "../../ErrorBoundary";
import { useI18n } from "../../../i18n/LanguageProvider";
import { Brain, Database, TrendingUp } from "lucide-react";
import type { ScenarioDetail } from "../../../lib/api";
import { SubTabs } from "../shared";
import { ModelMonitorSection } from "./ModelMonitorSection";
import { SeirModelView } from "./SeirModelView";
import { VariablesSection } from "./VariablesSection";

/** VariablesModelTab : Variables & Données + Modèle prédictif (sous-tabs) */
export function VariablesModelTab({ scenarioId, detail, initialSub }: { scenarioId: string; detail: ScenarioDetail; initialSub?: "variables" | "monitor" }) {
  const { t } = useI18n();
  const [sub, setSub] = React.useState<"variables" | "monitor" | "seir">(initialSub ?? "variables");
  // L'ordre suit celui du travail : on établit d'abord les données et les variables, on
  // en tire ensuite une projection SEIR, et le modèle prédictif vient en dernier parce
  // qu'il se nourrit des deux. SEIR ouvrait la section, ce qui plaçait une projection
  // avant les variables dont elle dépend.
  // Il reste TOUJOURS affiché : quand la projection n'est pas applicable (maladie non
  // transmissible, aucune variable dérivable par SEIR), SeirModelView le dit plutôt que
  // l'onglet ne disparaisse.
  const SUB = [
    { key: "variables" as const, label: t("scenarioDetail.variablesModelTab.subData"), icon: <Database size={12} /> },
    { key: "seir" as const, label: t("scenarioDetail.variablesModelTab.subSeir"), icon: <TrendingUp size={12} /> },
    { key: "monitor" as const, label: t("scenarioDetail.variablesModelTab.subModel"), icon: <Brain size={12} /> },
  ];
  return (
    <div className="space-y-4">
      <SubTabs items={SUB} current={sub} onSelect={setSub} label={t("scenarioDetail.page.sections.variables")} />
      <ErrorBoundary resetKey={sub} label="scenarioDetail.page.errorBoundaryLabel">
      {sub === "variables" && <VariablesSection detail={detail} scenarioId={scenarioId} onGoToModel={() => setSub("monitor")} />}
      {sub === "monitor" && <ModelMonitorSection scenarioId={scenarioId} />}
      {sub === "seir" && <SeirModelView scenarioId={scenarioId} />}
      </ErrorBoundary>
    </div>
  );
}
