/** Who hands out the access keys: a visitor without one writes to these addresses, from the
 *  link under the key form, in an email already addressed and titled. */
export const ACCESS_REQUEST_EMAILS = ["erol.orel@unige.ch", "Sara.BoteroMesa@unige.ch"] as const;

/** The mailto link of a key request: every address in To (RFC 6068 separates them by a comma),
 *  the subject and body encoded so a mail client reads them whole. */
export function accessRequestHref(subject: string, body: string): string {
  return `mailto:${ACCESS_REQUEST_EMAILS.join(",")}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
