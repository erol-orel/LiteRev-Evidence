import type { PicoBulkArticle } from "./api";
import { matchesArticleRef } from "./articleId";

export type PicoFilter = "all" | "with_pico" | "without_pico";
export type PicoSort = "year" | "confidence" | "design";

type PicoRow = Pick<PicoBulkArticle, "id" | "has_pico" | "title" | "year" | "pico_confidence" | "study_design">;

/** The rows the PICO table lists: kept by the filter and the search (a title, or an article's
 *  ID as the chips and the exports write it, `LR123`), then sorted
 *  (newest first, most confident first, or by study design). A new array: the rows read
 *  are never reordered. The tab computes it under `useMemo`, once per change of the rows
 *  or of the view, and not at every render of a table that can hold several thousand
 *  rows (opening one row redrew them all, filter and sort included: audit A8-43). */
export function picoRows<A extends PicoRow>(articles: readonly A[], filter: PicoFilter, search: string,
                                            sortBy: PicoSort): A[] {
  const needle = search.toLowerCase();
  return articles
    .filter((a) => filter === "all" || (filter === "with_pico" ? a.has_pico : !a.has_pico))
    .filter((a) => !needle || a.title.toLowerCase().includes(needle) || matchesArticleRef(search, a.id))
    .sort((a, b) => {
      if (sortBy === "year") return (b.year || 0) - (a.year || 0);
      if (sortBy === "confidence") return (b.pico_confidence || 0) - (a.pico_confidence || 0);
      return (a.study_design || "").localeCompare(b.study_design || "");
    });
}
