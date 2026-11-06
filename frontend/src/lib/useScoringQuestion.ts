import { useCallback, useEffect, useRef, useState } from "react";
import { fetchScoringQuestionFor, hasApiKey } from "./api";
import { keyRole } from "./access";

/** Below this many characters the search page proposes nothing for its query: neither the
 *  plan per source nor the scoring question. */
export const QUESTION_MIN_CHARS = 60;

/** The question a new search carries, and whose it is. */
export interface LaunchQuestion {
  question: string;
  by: "model" | "reviewer";
}

export interface ScoringQuestion {
  /** The sentence on screen, and whether the model is writing one. */
  question: string | null;
  loading: boolean;
  /** The reviewer rewrote it: the model proposes nothing over it. */
  byReviewer: boolean;
  /** Ask the model for the question of this query, once per text: on leaving the query
   *  field. A request still running for an older text is aborted. `again` asks once more
   *  for the same text (the "another" button), and hands the sentence back to the model. */
  ask: (query: string, again?: boolean) => Promise<string | null>;
  /** The question a search launched on `query` carries: the reviewer's own, else the
   *  model's for this very text, asked now when it was not asked yet. */
  forLaunch: (query: string) => Promise<LaunchQuestion | null>;
  /** The reviewer keeps a sentence of their own. */
  keep: (text: string) => void;
  /** The query field changed: an answer for an older text will not be shown. */
  queryChanged: (query: string) => void;
}

/** The sentence the two relevance scores will judge a new search on, proposed by the
 *  model on the search page while the strategy is still editable (WP-23).
 *
 *  It was asked 700 ms after every pause in the typing: a 300-character strategy typed
 *  with pauses cost a paid generation per pause, and one asked without a key ended on
 *  the access key screen. It is now asked when the reviewer leaves the field, or when the
 *  search is launched, once per text, never without a key, and a request for a text that
 *  has since changed is aborted. A search launched without one still gets one: the server
 *  writes it on the first pass (`ensure_scoring_question`). */
export function useScoringQuestion(): ScoringQuestion {
  const [question, setQuestion] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [byReviewer, setByReviewer] = useState(false);
  // What a launch reads at once, without waiting for a render.
  const questionRef = useRef<string | null>(null);
  const reviewerRef = useRef(false);
  const asked = useRef<{ text: string; promise: Promise<string | null>; controller: AbortController } | null>(null);

  const show = useCallback((q: string | null) => {
    questionRef.current = q;
    setQuestion(q);
  }, []);

  const drop = useCallback(() => {
    if (!asked.current) return;
    asked.current.controller.abort();
    asked.current = null;
    setLoading(false);
  }, []);

  useEffect(() => drop, [drop]);

  const ask = useCallback((query: string, again = false): Promise<string | null> => {
    const text = query.trim();
    if (!again && reviewerRef.current) return Promise.resolve(questionRef.current);
    // A proposal is a POST: never without a key (its 401 would bring the access key screen), and
    // never for a read-only key, which the server refuses (it cannot start a search either).
    if (text.length < QUESTION_MIN_CHARS || !hasApiKey() || keyRole() === "read_only") return Promise.resolve(null);
    const current = asked.current;
    if (!again && current?.text === text) return current.promise;
    current?.controller.abort();
    const controller = new AbortController();
    if (again) {
      reviewerRef.current = false;
      setByReviewer(false);
    }
    setLoading(true);
    const promise = fetchScoringQuestionFor(text, controller.signal)
      // A failed proposal leaves no question (the server writes one at the first pass);
      // a failed "another" keeps the one on screen.
      .then((r) => r.question ?? null, () => (again ? questionRef.current : null))
      .then((q) => {
        if (asked.current?.controller === controller) {
          show(q);
          setLoading(false);
        }
        return q;
      });
    asked.current = { text, promise, controller };
    return promise;
  }, [show]);

  const forLaunch = useCallback(async (query: string): Promise<LaunchQuestion | null> => {
    if (reviewerRef.current) {
      return questionRef.current ? { question: questionRef.current, by: "reviewer" } : null;
    }
    const q = await ask(query);
    return q ? { question: q, by: "model" } : null;
  }, [ask]);

  const keep = useCallback((text: string) => {
    drop();
    reviewerRef.current = true;
    setByReviewer(true);
    show(text);
  }, [drop, show]);

  const queryChanged = useCallback((query: string) => {
    const text = query.trim();
    if (asked.current && asked.current.text !== text) drop();
    if (text.length < QUESTION_MIN_CHARS) show(null);
  }, [drop, show]);

  return { question, loading, byReviewer, ask, forLaunch, keep, queryChanged };
}
