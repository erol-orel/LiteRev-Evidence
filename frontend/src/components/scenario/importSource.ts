import type { ImportSourceInput } from "../../lib/api";

/** Where an imported file comes from: a database searched outside LiteRev, another method, or
 *  not said (`origin` null). */
export type ImportSource = ImportSourceInput;

export const EMPTY_IMPORT_SOURCE: ImportSource = { origin: null, name: "", platform: "", searched_on: "", strategy: "" };
