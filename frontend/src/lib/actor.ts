/** Who made a reviewer's write, as the server records it (WP-39): the name of the user whose
 *  key wrote it, or "master" for the master key. Shown next to the reviewer labels the
 *  screens already show, never in their place: the label is what a reviewer typed, this is
 *  the key behind it. */
export const MASTER_ACTOR = "master";

export function actorLabel(t: (path: string) => string, name: string | null | undefined): string | null {
  if (!name) return null;
  const who = name === MASTER_ACTOR ? t("accessKey.masterKey") : name;
  return t("accessKey.byUser").replace("{name}", who);
}
