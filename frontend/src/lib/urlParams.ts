// Where one is in the application, read from and written to the URL.

// ── Où l'on est, écrit dans l'URL ────────────────────────────────────────────
// L'application repartait de l'onglet Recherche à chaque rafraîchissement : un scénario
// ouvert, un F5, et on recommençait à le chercher. Le lien profond `?scenario=<id>` des
// emails était même effacé volontairement au chargement, donc irreproductible, et il
// n'ouvrait rien quand l'onglet actif n'était pas Scénarios (ScenariosView n'est monté
// que là : l'effet qui lisait le paramètre ne tournait jamais).
// L'URL porte donc l'endroit : `?tab=` et `?scenario=`. `replaceState` et non `pushState`,
// pour que le bouton Précédent du navigateur continue de quitter l'application plutôt que
// de rejouer chaque clic d'onglet.
export function readUrlParam(key: string): string | null {
  try {
    return new URLSearchParams(window.location.search).get(key);
  } catch {
    return null;                                     // URL exotique : on n'empêche pas l'app de démarrer
  }
}

export function writeUrlParam(key: string, value: string | null): void {
  try {
    const u = new URL(window.location.href);
    if (value) u.searchParams.set(key, value);
    else u.searchParams.delete(key);
    window.history.replaceState({}, "", `${u.pathname}${u.search}${u.hash}`);
  } catch {
    /* jamais bloquant : l'URL est un confort, pas l'état de l'application */
  }
}
