// The steps and tools of the seven-step review (ReviewSteps.tsx), and where each tab of the
// classic page leads among them.
import React from "react";
import {
  Bell, BookOpen, ClipboardList, FileText, Filter, Layers, MessageSquare, Radio, Search, Sigma,
  TrendingUp,
} from "lucide-react";
import type { ScenarioCapability } from "../../../lib/api";

// The order of a review: the evidence brief comes last, written over the extraction and over the
// analysis that pools it (10 December 2026; the parameters were a step after the brief, and the
// meta-analyses sat in the brief's step while their figures never reached it).
export type StepKey = "search" | "records" | "screening" | "extraction" | "analysis" | "synthesis" | "updates";
export type ToolKey = "ask" | "map" | "reports" | "forecast";
export type PlaceKey = StepKey | ToolKey;

export const STEPS: ReadonlyArray<{ key: StepKey; icon: React.ReactNode }> = [
  { key: "search",     icon: <Search size={13} /> },
  { key: "records",    icon: <BookOpen size={13} /> },
  { key: "screening",  icon: <Filter size={13} /> },
  { key: "extraction", icon: <ClipboardList size={13} /> },
  { key: "analysis",   icon: <Sigma size={13} /> },
  { key: "synthesis",  icon: <FileText size={13} /> },
  { key: "updates",    icon: <Bell size={13} /> },
];

export const TOOLS: ReadonlyArray<{ key: ToolKey; icon: React.ReactNode; needs?: ScenarioCapability }> = [
  { key: "ask",      icon: <MessageSquare size={13} /> },
  { key: "map",      icon: <Layers size={13} /> },
  { key: "reports",  icon: <Radio size={13} /> },
  // The predictive half, for a predictive scenario only, as its tab was.
  { key: "forecast", icon: <TrendingUp size={13} />, needs: "model_spec" },
];

/** Where a tab of the classic page leads among the steps and tools: the readiness strip's
 *  links, which name tabs. Null for a name that is neither. */
export function placeOfSection(section: string): PlaceKey | null {
  switch (section) {
    case "queries": return "search";
    case "review": return "records";
    case "evidence": return "synthesis";
    case "enrichment": return "extraction";
    case "alerts": return "updates";
    case "assistant": return "ask";
    case "viz": return "map";
    case "reports": return "reports";
    case "variables": return "forecast";
    default: return null;
  }
}

/** The tools this scenario offers: all of them while its capabilities are unknown (a tool
 *  that appears is better than one that blinks), as the tabs did. */
export function toolsFor(caps: ScenarioCapability[] | null): ReadonlyArray<{ key: ToolKey; icon: React.ReactNode }> {
  return TOOLS.filter((tool) => !tool.needs || !caps || caps.includes(tool.needs));
}
