/** `t(path)`, or `fallback` when no locale has the key: `t` answers the path itself then.
 *  For a key built from a code the API sends (a kappa band, a unit, a status), where an
 *  unknown code must read as itself rather than as "scenarioDetail.units.foo". */
export function tOr(t: (path: string) => string, path: string, fallback: string): string {
  const value = t(path);
  return value === path ? fallback : value;
}
