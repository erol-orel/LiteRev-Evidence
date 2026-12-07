// The double-blind queue as a vote changes it on screen, before the server has answered
// (WP-26, audit A8-15): the article voted on leaves at once, and comes back where it was when
// the vote is refused. The kappa, the conflicts and the history are read again behind.

import type { DoubleBlindQueue } from "./api";

export type QueuedArticle = DoubleBlindQueue["articles"][number];

/** The queue without the article just voted on, its counts with it. Pure. */
export function withoutQueued(q: DoubleBlindQueue, art: QueuedArticle): DoubleBlindQueue {
  if (!q.articles.some((a) => a.id === art.id)) return q;
  return {
    ...q,
    articles: q.articles.filter((a) => a.id !== art.id),
    remaining: Math.max(0, q.remaining - 1),
    ...(art.audit_sample && q.remaining_audit != null
      ? { remaining_audit: Math.max(0, q.remaining_audit - 1) } : {}),
  };
}

/** The queue with a refused vote's article back at `index`, its counts with it. Pure. */
export function withQueued(q: DoubleBlindQueue, art: QueuedArticle, index: number): DoubleBlindQueue {
  if (q.articles.some((a) => a.id === art.id)) return q;
  const articles = [...q.articles];
  articles.splice(Math.min(Math.max(0, index), articles.length), 0, art);
  return {
    ...q,
    articles,
    remaining: q.remaining + 1,
    ...(art.audit_sample && q.remaining_audit != null ? { remaining_audit: q.remaining_audit + 1 } : {}),
  };
}
