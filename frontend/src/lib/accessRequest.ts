/** Who hands out the access keys: a visitor without one writes to this address, from the link
 *  under the key form, in an email already addressed and titled. */
export const ACCESS_REQUEST_EMAIL = "erol.orel@unige.ch";

/** The mailto link of a key request, its subject and body in the visitor's language. */
export function accessRequestHref(subject: string, body: string): string {
  return `mailto:${ACCESS_REQUEST_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
