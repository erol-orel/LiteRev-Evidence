import React from "react";
import { AlertTriangle, Check, Clock, HelpCircle, Loader2, Minus, RefreshCw } from "lucide-react";
import { useI18n, currentLang } from "../i18n/LanguageProvider";
import { formatDate } from "../lib/formatDate";
import {
  errorText, fetchRebuildStatus, fetchScenarioOutputs, rebuildScenarioOutputs,
} from "../lib/api";
import { useCanWrite } from "../lib/access";
import type { ScenarioOutput, ScenarioOutputs } from "../lib/api";
import { outputsShown, useCrossEncoderOn } from "../lib/crossEncoder";
import { pollJob, type PollHandle } from "../lib/poll";
import { CostHint, type CostPart } from "./CostHint";

const REBUILD_POLL_MS = 4000;

/** Ce que ce scénario devrait contenir, et ce qu'il contient.
 *
 *  Chaque résultat avait son rangement, sa règle de fraîcheur et sa panne silencieuse, et
 *  aucun écran ne disait ce qu'un scénario fini porte. C'est ainsi que le rapport de
 *  preuves a pu être détruit par l'onglet qui l'affiche pendant des semaines : personne
 *  ne demandait jamais s'il était là. Le détecteur était un relecteur devant des
 *  partenaires, ce qui est le détecteur le plus cher qui soit.
 *
 *  Une pastille par résultat, son état, et pour une couverture le nombre d'articles sur
 *  le nombre attendu. L'ouvrir ne lance rien (seuls ses boutons « Refaire » le font), et ce qui manque est chiffré
 *  par classe (gratuit, un appel, un appel PAR ARTICLE) pour que la décision de dépenser
 *  soit prise en connaissance de cause. */
export function ReadinessStrip({ scenarioId, onGoTo }: {
  scenarioId: string;
  /** Aller à l'onglet où le résultat se lit. */
  onGoTo?: (tab: string) => void;
}) {
  const { t, lang } = useI18n();
  const T = (k: string) => t(`scenarioDetail.readiness.${k}`);
  const crossEncoderOn = useCrossEncoderOn();
  // A rebuild writes: a user key on its own scenario, the master key; never a read-only key.
  const keyed = useCanWrite();
  const [data, setData] = React.useState<ScenarioOutputs | null>(null);
  const [open, setOpen] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [note, setNote] = React.useState<string | null>(null);
  // The rebuild being followed: it stops with the strip.
  const follow = React.useRef<PollHandle<unknown> | null>(null);
  React.useEffect(() => () => follow.current?.cancel(), []);

  const load = React.useCallback(() => (
    fetchScenarioOutputs(scenarioId, currentLang()).then(setData).catch(() => {})
  ), [scenarioId]);

  // The scenario whose strip is on screen. Another scenario's strip goes at once; a change of
  // language reads the strip again behind the one on screen, which no longer disappears and
  // comes back (WP-26, audit A8-11).
  const shownFor = React.useRef<string | null>(null);
  React.useEffect(() => {
    let alive = true;
    if (shownFor.current !== scenarioId) setData(null);
    fetchScenarioOutputs(scenarioId, currentLang())
      .then((d) => { if (alive) { setData(d); shownFor.current = scenarioId; } })
      .catch(() => {});
    return () => { alive = false; };
  }, [scenarioId, lang]);

  /** Refaire ce qui manque, en ne dépensant que ce que le bouton pressé autorise. Le
   *  libellé porte le prix : presser EST l'autorisation, et rien d'autre ne la donne. */
  const update = async (spend: "free" | "one_call") => {
    setBusy(true);
    setNote(null);
    try {
      const out = await rebuildScenarioOutputs(scenarioId, spend, currentLang());
      if (out.status !== "started") {
        setNote(out.message || T(`rebuild.${out.status}`));
        setBusy(false);
        return;
      }
      setNote(T("rebuild.started").replace("{n}", String((out.started || []).length)));
      // On suit le travail, puis on relit l'état DEPUIS LA BASE : c'est elle qui dit ce
      // qui existe, et non le message de celui qui vient de le lancer. The rules of every
      // poll (`pollJob`): no cap of eight minutes, and a status that could not be read is
      // no longer taken for "done".
      follow.current?.cancel();
      const job = pollJob({
        intervalMs: REBUILD_POLL_MS,
        read: () => fetchRebuildStatus(scenarioId),
        running: (st) => st.status === "running",
        onStatus: (st) => {
          if (st.status === "running" && st.current) setNote(T("rebuild.running").replace("{what}", st.current));
        },
      });
      follow.current = job;
      const end = await job.promise;
      if (end.kind === "cancelled") return;
      if (end.kind === "lost") {
        setNote(t("jobs.lostContact"));
      } else {
        const failed = Object.entries(end.status.steps || {})
          .filter(([, v]) => v.status === "error").map(([k]) => k);
        setNote(failed.length ? T("rebuild.partly").replace("{what}", failed.join(", "))
          : T("rebuild.done"));
      }
      await load();
    } catch (e) {
      setNote(errorText(e));
    } finally {
      setBusy(false);
    }
  };

  if (!data) return null;

  // Le cross-encoder éteint n'a pas même sa ligne « sans objet » : la page ne dit rien de
  // lui tant qu'il est éteint (`outputsShown`).
  const outputs = outputsShown(data.outputs, crossEncoderOn);
  // Les états « sans objet » et « hors nature » ne sont pas des manques : les montrer
  // comme tels apprendrait à ignorer le panneau. Ils restent lisibles dans le détail.
  const shown = outputs.filter((o) => o.state !== "not_applicable");
  const priced = data.cost_of_todo.one_pass || 0;
  // Ce que chaque bouton refera, et ce qu'il coûtera. Seuls les ARTEFACTS se refont d'ici
  // (une couverture a son onglet), donc on compte sur eux : annoncer « refaire 11 » puis
  // n'en refaire que 5 serait pire que de ne rien annoncer.
  const todoArtefacts = outputs.filter(
    (o) => data.todo.includes(o.key) && o.shape === "artefact");
  const free = todoArtefacts.filter((o) => o.cost === "free").length;
  const calls = todoArtefacts.filter((o) => o.cost === "one_call").length;
  // What those calls are, for their price (api/costs.py): the clustering's are one summary per
  // theme, about a dozen.
  const callParts: CostPart[] = todoArtefacts.filter((o) => o.cost === "one_call").flatMap((o): CostPart[] =>
    o.key === "brief_report" ? [{ kind: "brief", calls: 1 }]
    : o.key === "clustering" ? [{ kind: "cluster_summary", calls: 12 }]
    : o.key === "actions" ? [{ kind: "actions", calls: 1 }]
    : o.key === "variables" ? [{ kind: "variables", calls: 1 }]
    : []);
  // Le PRIX d'une passe par article est son MANQUE, pas la taille du corpus : un article
  // déjà lu ne l'est pas deux fois. Dire « lit chaque article » d'une carte des concepts
  // à laquelle il manque neuf articles sur 881 dissuade de presser un bouton qui coûte
  // neuf appels, ce qui laisse la carte absente pour rien.
  // Et le manque, c'est celui du TRAVAIL (`n_done`), pas celui du fait : un article qui ne
  // mesure aucun paramètre et une étude qui ne nomme aucun lieu ont été lus, et aucune
  // dépense n'y changera rien. Les compter ici annonçait 598 appels sur une revue dont les
  // 221 articles candidats sont tous extraits.
  const perPaperCalls = outputs
    .filter((o) => data.todo.includes(o.key) && o.cost === "one_pass" && o.shape === "coverage")
    .reduce((n, o) => n + Math.max((o.of ?? 0) - (o.n_done ?? o.n ?? 0), 0), 0);
  // Une lecture qui échoue se dit : le panneau existe pour supprimer un silence, il ne
  // peut pas en créer un. Le message brut du serveur reste dans l'infobulle, où il sert
  // à qui diagnostique sans encombrer qui relit.
  const failed = Object.entries(data.errors ?? {});

  return (
    <div className="rounded-2xl border border-white/5 bg-white/[0.02] px-3 py-2">
      <button onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-2 text-left">
        <span className="text-[10.5px] font-semibold uppercase tracking-wider text-white/55">
          {T("title")}
        </span>
        {data.complete ? (
          <span className="flex items-center gap-1 text-[11px] text-brand-300">
            <Check size={11} />{T("complete")}
          </span>
        ) : data.todo.length > 0 ? (
          <span className="text-[11px] text-gold-300/90">
            {T("todo").replace("{n}", String(data.todo.length))}
            {priced > 0 && " " + T("priced").replace("{n}", String(priced))}
          </span>
        ) : (
          // Rien à faire mais pas « complet » : c'est qu'une lecture a échoué. Afficher
          // « 0 résultats manquent » ici se lirait comme un feu vert.
          <span className="flex items-center gap-1 text-[11px] text-violet-300/90">
            <HelpCircle size={11} />
            {T("failed").replace("{what}", failed.map(([k]) => k).join(", "))}
          </span>
        )}
        <span className="ml-auto flex flex-wrap items-center gap-1">
          {shown.map((o) => <Dot key={o.key} o={o} />)}
        </span>
      </button>

      {open && (
        <div className="mt-2 space-y-1 border-t border-white/5 pt-2">
          <p className="text-[10px] leading-4 text-muted">
            {T("note").replace("{relevant}", data.n_relevant.toLocaleString())
              .replace("{corpus}", data.n_corpus.toLocaleString())}
          </p>
          {failed.length > 0 && (
            <p className="text-[10px] leading-4 text-violet-300/80"
              title={failed.map(([k, v]) => `${k}: ${v}`).join("\n")}>
              {T("failed").replace("{what}", failed.map(([k]) => k).join(", "))}
            </p>
          )}
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-[10px]">
              <tbody>
                {outputs.map((o) => (
                  <tr key={o.key} className="border-b border-white/5">
                    <td className="px-1.5 py-1 whitespace-nowrap">
                      <Dot o={o} />
                    </td>
                    <td className="px-1.5 py-1 text-white/75">
                      {onGoTo && o.state !== "not_applicable" ? (
                        <button onClick={() => onGoTo(o.tab)} className="underline-offset-2 hover:underline">
                          {o.name}
                        </button>
                      ) : o.name}
                    </td>
                    {/* Le chiffre affiché reste le FAIT : « 630 sur 819 » est ce que la
                        carte place. Ce qui a été lu se dit dans l'infobulle, là où on le
                        cherche quand l'état et le chiffre ne disent pas la même chose. */}
                    <td className="px-1.5 py-1 font-mono text-white/55"
                      title={o.shape === "coverage" && o.n_done != null && o.n_done !== o.n
                        ? T("read").replace("{n}", o.n_done.toLocaleString())
                            .replace("{of}", (o.of ?? 0).toLocaleString())
                        : undefined}>
                      {o.shape === "coverage" && o.of != null
                        ? `${(o.n ?? 0).toLocaleString()} / ${o.of.toLocaleString()}`
                        : o.generated_at
                        ? formatDate(o.generated_at, lang)
                        : ""}
                    </td>
                    <td className="px-1.5 py-1 text-muted">
                      {T(`state.${o.state}`)}
                      {o.why && ` (${T(`why.${o.why}`)})`}
                    </td>
                    <td className="px-1.5 py-1 text-faint">{T(`cost.${o.cost}`)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {/* Refaire ce qui manque, d'ici. Le seul bouton d'avant était « tout
              recalculer », qui refait AUSSI la recherche sur dix bases pour un corpus de
              quatre-vingt mille articles : personne ne le presse, et les visualisations
              restaient donc absentes. Ici rien n'est recherché, et chaque bouton dit ce
              qu'il dépense avant qu'on le presse. */}
          {!data.complete && (free > 0 || calls > 0) && (
            <div className="flex flex-wrap items-center gap-2 border-t border-white/5 pt-2">
              {free > 0 && (
                <button onClick={() => update("free")} disabled={busy || !keyed}
                  title={keyed ? undefined : T("rebuild.needsKey")}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-brand-400/30 bg-brand-400/[0.07] px-2.5 py-1 text-[11px] text-brand-200 hover:border-brand-400/60 disabled:opacity-40">
                  {busy ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
                  {T("rebuild.free").replace("{n}", String(free))}
                </button>
              )}
              {calls > 0 && (
                <button onClick={() => update("one_call")} disabled={busy || !keyed}
                  title={keyed ? undefined : T("rebuild.needsKey")}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-gold-400/30 bg-gold-400/[0.07] px-2.5 py-1 text-[11px] text-gold-200 hover:border-gold-400/60 disabled:opacity-40">
                  {busy ? <Loader2 size={11} className="animate-spin" /> : <RefreshCw size={11} />}
                  {T("rebuild.calls").replace("{n}", String(free + calls))
                    .replace("{calls}", String(calls))}
                </button>
              )}
              {calls > 0 && <CostHint parts={callParts} />}
              {priced > 0 && (
                <span className="text-[10px] text-muted">
                  {T("rebuild.perPaper").replace("{n}", String(priced))
                    .replace("{calls}", perPaperCalls.toLocaleString())}
                </span>
              )}
            </div>
          )}
          {note && <p className="text-[10.5px] leading-4 text-gold-300/90">{note}</p>}
          <p className="text-[10px] leading-4 text-faint">{T("footer")}</p>
        </div>
      )}
    </div>
  );
}

/** La pastille d'un résultat : couleur ET forme, jamais la couleur seule. */
function Dot({ o }: { o: ScenarioOutput }) {
  const { t } = useI18n();
  const T = (k: string) => t(`scenarioDetail.readiness.${k}`);
  const label = `${o.name}: ${T(`state.${o.state}`)}`
    + (o.shape === "coverage" && o.of != null ? ` (${o.n ?? 0}/${o.of})` : "")
    + (o.shape === "coverage" && o.n_done != null && o.n_done !== o.n
      ? ` ${T("read").replace("{n}", String(o.n_done)).replace("{of}", String(o.of ?? 0))}` : "");
  if (o.state === "ready") {
    return <span title={label} className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-brand-500/15 text-brand-300"><Check size={9} /></span>;
  }
  if (o.state === "stale") {
    return <span title={label} className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-gold-500/15 text-gold-300"><Clock size={9} /></span>;
  }
  if (o.state === "partial") {
    // La pastille dit l'AVANCEMENT, donc le travail fait : une ligne dont l'extraction est
    // faite à 100 % et qui nomme un lieu dans 77 % des cas affichait 77.
    return <span title={label} className="inline-flex h-4 min-w-4 items-center justify-center rounded-full bg-gold-500/10 px-1 font-mono text-[8px] text-gold-200/90">{Math.round(((o.n_done ?? o.n ?? 0) / Math.max(o.of ?? 1, 1)) * 100)}</span>;
  }
  if (o.state === "missing") {
    return <span title={label} className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-rose-500/15 text-rose-300"><AlertTriangle size={9} /></span>;
  }
  // Non mesuré : sa propre forme, et surtout pas le gris de « sans objet ». Les confondre
  // ferait lire « rien à voir » là où il faut lire « personne ne sait ».
  if (o.state === "unknown") {
    return <span title={label} className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-violet-500/15 text-violet-300"><HelpCircle size={9} /></span>;
  }
  // « sans objet » et « hors nature » : gris, discrets, et nommés dans l'infobulle.
  return <span title={label} className="inline-flex h-4 w-4 items-center justify-center rounded-full bg-white/5 text-faint"><Minus size={9} /></span>;
}
