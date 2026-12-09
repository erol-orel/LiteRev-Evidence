/** A country's name in the interface's language, from its ISO 3166-1 alpha-2 code; the code
 *  when the browser cannot name it. */
export function countryName(code: string, lang: string): string {
  try {
    return new Intl.DisplayNames([lang], { type: "region" }).of(code) ?? code;
  } catch {
    return code;
  }
}
