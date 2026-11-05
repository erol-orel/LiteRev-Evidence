/**
 * One way to write a date on the screen, in the interface's language.
 *
 * The date sites each wrote their own: eight copies of `lang === "fr" ? "fr-FR" : "en-US"`,
 * four calls with no locale at all (so the browser's language, English dates on a French
 * page or the reverse), and two raw ISO slices ("2026-10-28T14:03"). Every site now goes
 * through `formatDate`, which takes the interface language and the `Intl` options of the
 * place: a short day for a chart axis, a long date for a brief, a date and a time for a log.
 *
 * An empty or unreadable value gives `fallback` ("" unless the site says otherwise): a date
 * the server did not send is not "Invalid Date" on the screen.
 */

/** The `Intl` locale of each interface language. */
export function localeOf(lang: string): string {
  return lang === "fr" ? "fr-FR" : "en-US";
}

/** Day, month and year, the default. */
export const DATE: Intl.DateTimeFormatOptions = { year: "numeric", month: "short", day: "numeric" };
/** A day on a chart axis: "Oct 28", "28 oct.". */
export const SHORT_DAY: Intl.DateTimeFormatOptions = { month: "short", day: "numeric" };
/** A date written out in full, for a brief: "October 28, 2026", "28 octobre 2026". */
export const LONG_DATE: Intl.DateTimeFormatOptions = { year: "numeric", month: "long", day: "numeric" };
/** A date and the time of day, for a log line or a "computed on". */
export const DATE_TIME: Intl.DateTimeFormatOptions = { dateStyle: "medium", timeStyle: "short" };
/** The time of day alone. */
export const TIME: Intl.DateTimeFormatOptions = { hour: "2-digit", minute: "2-digit" };

export function formatDate(
  value: string | number | Date | null | undefined,
  lang: string,
  opts: Intl.DateTimeFormatOptions = DATE,
  fallback = "",
): string {
  if (value === null || value === undefined || value === "") return fallback;
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return fallback;
  try {
    return new Intl.DateTimeFormat(localeOf(lang), opts).format(d);
  } catch {
    return d.toISOString().slice(0, 10);
  }
}
