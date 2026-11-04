import React from "react";
import { RefreshCw } from "lucide-react";
import { useI18n } from "../i18n/LanguageProvider";
import { getRecommendedActions, type GesicaScenario } from "../lib/api";
import { pollJob } from "../lib/poll";
import { StaleNote } from "./StaleNote";

// Actions recommandées de la carte du tableau de bord. Composant à part (identité
// stable, pas de remontage à chaque rendu) : c'est le seul endroit de la carte qui porte
// des hooks, ce qui permet à renderScenarioCard d'être une simple fonction inline.
export function RecommendedActions({ scenario, isUser }: { scenario: GesicaScenario; isUser: boolean }) {
  const { t, lang } = useI18n();
  const [fetchedActions, setFetchedActions] = React.useState<string[] | null>(null);
  const [actionsGenerating, setActionsGenerating] = React.useState(false);
  // Les actions ne sont plus effacées quand le corpus bouge (elles coûtent un appel) :
  // la carte dit alors de quel corpus elles sont tirées.
  const [actionsAge, setActionsAge] = React.useState<
    { built?: string | null; moved?: string | null } | null>(null);
  // La génération tournait quand le suivi a perdu le serveur : on le dit, au lieu de
  // faire disparaître le bloc comme le faisait l'ancienne boucle au bout de 20 essais.
  const [lostWhileGenerating, setLostWhileGenerating] = React.useState(false);
  // La carte est-elle à l'écran ? Une lecture déclenche une génération payante quand la
  // langue n'a pas encore ses actions : au changement de langue, chaque carte dépliée en
  // lançait une, y compris celles hors de l'écran (audit A9-09). Seule la carte en vue
  // lit ; les autres liront en entrant dans l'écran. Sans IntersectionObserver (vieux
  // navigateur), tout est tenu pour visible, comme avant.
  const hostRef = React.useRef<HTMLDivElement | null>(null);
  const [inView, setInView] = React.useState<boolean>(() => typeof IntersectionObserver === "undefined");
  React.useEffect(() => {
    if (typeof IntersectionObserver === "undefined") return;
    const el = hostRef.current;
    if (!el) return;
    const obs = new IntersectionObserver((entries) => {
      setInView(entries.some((e) => e.isIntersecting));
    }, { rootMargin: "200px 0px" });
    obs.observe(el);
    return () => obs.disconnect();
  }, []);
  React.useEffect(() => {
    if (!isUser) return;
    if (scenario.recommendedActions && scenario.recommendedActions.length > 0) return;
    if (!inView) return;
    // Réinitialiser avant de (re)charger : au changement de langue on ne veut pas
    // afficher les anciennes actions (autre langue) le temps de la régénération.
    setFetchedActions(null);
    setLostWhileGenerating(false);
    let generating = false;
    // Tant que le serveur dit « generating », sans plafond (plus lentement après 5 min).
    const job = pollJob({
      intervalMs: 4000,
      firstDelayMs: 0,
      read: () => getRecommendedActions(scenario.id),
      running: (r) => r.status === "generating",
      onStatus: (r) => { generating = r.status === "generating"; setActionsGenerating(generating); },
    });
    job.promise.then((out) => {
      if (out.kind === "cancelled") return;
      setActionsGenerating(false);
      if (out.kind === "done") {
        setFetchedActions(out.status.status === "ready" ? (out.status.actions ?? []) : []);
        setActionsAge(out.status.stale
          ? { built: out.status.generated_at, moved: out.status.corpus_moved_at } : null);
      }
      else { setFetchedActions([]); setLostWhileGenerating(generating); }
    });
    // Au démontage / changement de langue : plus de lecture planifiée.
    return () => job.cancel();
    // `lang` dans les deps : changer la langue de l'UI régénère les actions, pour la
    // carte en vue seulement (`inView`).
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the scenario's own list only skips the read, it is not a reason to read again
  }, [isUser, scenario.id, lang, inView]);
  const actions = (scenario.recommendedActions && scenario.recommendedActions.length > 0)
    ? scenario.recommendedActions
    : (fetchedActions ?? []);
  // Le point d'ancrage reste rendu quand il n'y a rien à montrer : c'est lui qui dit
  // quand la carte entre dans l'écran.
  if (!(actions.length > 0 || actionsGenerating || lostWhileGenerating)) {
    return <div ref={hostRef} data-testid="recommended-actions-anchor" />;
  }
  return (
    <div ref={hostRef}>
      <h4 className="mb-2 text-xs font-semibold uppercase tracking-wider text-forest-400">{t("common.recommendedActions")}</h4>
      {actionsAge && (
        <StaleNote builtAt={actionsAge.built} movedAt={actionsAge.moved} className="mb-2" />
      )}
      {actions.length > 0 ? (
        <ul className="space-y-1.5">
          {actions.map((action, i) => (
            <li key={i} className="flex items-start gap-2 text-sm text-white/80">
              <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand-400" />
              {action}
            </li>
          ))}
        </ul>
      ) : lostWhileGenerating ? (
        <p className="text-xs text-white/45">{t("common.recommendedActionsStillRunning")}</p>
      ) : (
        <p className="text-xs text-forest-400 flex items-center gap-1.5">
          <RefreshCw size={11} className="animate-spin" /> {t("common.generatingRecommendedActions")}
        </p>
      )}
    </div>
  );
}
