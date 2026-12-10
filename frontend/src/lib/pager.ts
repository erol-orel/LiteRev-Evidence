// The numbers a pager shows: the first and the last page, the one shown and its two
// neighbours, and a gap wherever pages are skipped. Pages count from 0.

export type PagerItem = number | "gap";

export function pagerItems(page: number, pages: number): PagerItem[] {
  const keep = new Set([0, pages - 1, page - 1, page, page + 1].filter((p) => p >= 0 && p < pages));
  const out: PagerItem[] = [];
  [...keep].sort((a, b) => a - b).forEach((p, i, all) => {
    if (i > 0 && p - all[i - 1] > 1) out.push("gap");
    out.push(p);
  });
  return out;
}
