import type { RerankJob } from "./api";

/** What a scoring pass has written so far, as its status counts it (cosine scores, then
 *  cross-encoder scores, and what is still missing). The corpus list follows a pass by
 *  reading its pages again only when this moves (WP-23, audit A8-10). */
export function scoresWrittenMark(s: RerankJob & { missing?: number }): string {
  return [s.updated, s.reranked, s.unscored, s.missing].map((n) => n ?? "").join("|");
}
