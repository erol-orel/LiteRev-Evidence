/** The LiteRev ID of an article: `LR` and its id. It is the value every LiteRev export writes
 *  in its `ID` column (api/exports.py `article_ref`): the cluster, corpus and selection files,
 *  the extraction workbook, the screening suggestions. A paper seen on a screen is found in a
 *  downloaded file, and the other way round, by this one value. */
export const ARTICLE_ID_PREFIX = "LR";

export function articleRef(id: number | string | null | undefined): string {
  if (id === null || id === undefined || String(id).trim() === "") return "";
  return `${ARTICLE_ID_PREFIX}${id}`;
}

/** The article id an `LR12345` query names (any case, spaces around it allowed), or null. */
export function parseArticleRef(query: string): number | null {
  const m = /^\s*lr(\d+)\s*$/i.exec(query);
  return m ? Number(m[1]) : null;
}

/** Whether a list filter typed as an ID names this article: `LR123` finds LR123, never LR1234. */
export function matchesArticleRef(query: string, id: number): boolean {
  const wanted = parseArticleRef(query);
  return wanted !== null && wanted === id;
}
