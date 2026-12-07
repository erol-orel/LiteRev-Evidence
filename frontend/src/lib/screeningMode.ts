import { createContext, useContext } from "react";

// Where the corpus list is shown, for the decisions it offers (delivery 2). In the seven-step
// review the records are only read in step 2 ("nothing is decided here"), and the decisions
// are taken in step 3, Screening: the same list, with the decision of each record, the import
// of decisions made elsewhere and the bulk exclusions. The classic tabs show everything, as
// they always did.
//
//   all        the classic tabs: the list with its decisions
//   records    step 2: the list without its decisions, and a way to step 3
//   screening  step 3: the list with its decisions
export type ScreeningMode = "all" | "records" | "screening";

export interface ScreeningModeValue {
  mode: ScreeningMode;
  /** Opens step 3, from the note step 2 shows instead of the decisions. */
  goToScreening?: () => void;
}

export const ScreeningModeContext = createContext<ScreeningModeValue>({ mode: "all" });

export function useScreeningMode(): ScreeningModeValue {
  return useContext(ScreeningModeContext);
}

/** Whether the list offers its decisions here: everywhere but step 2. */
export function decisionsShownIn(mode: ScreeningMode): boolean {
  return mode !== "records";
}
