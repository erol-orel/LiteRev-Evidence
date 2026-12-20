// The double-blind reviewer code and role this browser holds, PER SCENARIO. The server keeps
// the role per scenario (api/double_blind.py): one global pair of keys showed, on a second
// review, the role of the first and a queue the server refused for a code never registered
// there, with nothing on screen to say so.

const CODE_PREFIX = "literev_reviewer_code";
const ROLE_PREFIX = "literev_reviewer_role";

export const reviewerCodeKey = (scenarioId: string) => `${CODE_PREFIX}:${scenarioId}`;
export const reviewerRoleKey = (scenarioId: string) => `${ROLE_PREFIX}:${scenarioId}`;

export interface ReviewerIdentity { code: string; role: 1 | 2 | null }

function read(key: string): string | null {
  try { return localStorage.getItem(key); } catch { return null; }
}

/** The code and role saved for this scenario, or none. */
export function readReviewerIdentity(scenarioId: string): ReviewerIdentity {
  const code = read(reviewerCodeKey(scenarioId)) ?? "";
  const r = read(reviewerRoleKey(scenarioId));
  return { code, role: code && (r === "1" || r === "2") ? (Number(r) as 1 | 2) : null };
}

/** The code saved before the identity was kept per scenario: offered to type again, never
 *  taken as registered here. */
export function legacyReviewerCode(): string {
  return read(CODE_PREFIX) ?? "";
}

export function saveReviewerIdentity(scenarioId: string, code: string, role: 1 | 2): void {
  try {
    localStorage.setItem(reviewerCodeKey(scenarioId), code);
    localStorage.setItem(reviewerRoleKey(scenarioId), String(role));
  } catch { /* a browser that keeps nothing: the panel asks again next time */ }
}

export function clearReviewerIdentity(scenarioId: string): void {
  try {
    localStorage.removeItem(reviewerCodeKey(scenarioId));
    localStorage.removeItem(reviewerRoleKey(scenarioId));
  } catch { /* nothing kept, nothing to clear */ }
}
