// The similarity threshold of a scenario: the slider, its save, and the curve that picks it by
// the number of articles kept.
import React from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { useCrossEncoderOn } from "../../../lib/crossEncoder";
import { RefreshCw, Zap, CheckCircle2, Loader2, Target } from "lucide-react";
import {
  errorText, getScenarioSettings, patchScenarioSettings, fetchThresholdCurve, type ThresholdCurve,
  type CurveScore, triggerRerank, getRerankStatus, type RerankJob,
  fetchThresholdEdge, type ThresholdEdge, type ThresholdEdgeRecord,
} from "../../../lib/api";
import { onApiWrite, urlNamesScenario } from "../../../lib/scenarioResource";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { DEFAULT_SIMILARITY_THRESHOLD } from "../sharedValues";

// ─── Composite Tabs ──────────────────────────────────────────────────────────


/** Un seuil, écrit avec la précision qu'il a VRAIMENT.
 *
 * Le curseur affichait `toFixed(2)`. Choisir un seuil par le nombre d'articles en
 * enregistre un à quatre décimales, tiré du score d'un article réel (0.4226), et l'écran
 * le montrait comme « 0.42 ». Un article à 0.421 semblait donc devoir passer alors que la
 * base le coupait, à juste titre : 0.4212 < 0.4226. Le calcul était bon, l'affichage
 * mentait, et c'est pire qu'un bug de calcul parce que personne ne peut le voir.
 *
 * On montre donc jusqu'à quatre décimales, sans zéros inutiles : 0.45 reste « 0.45 ». */
function fmtThreshold(v: number): string {
  if (!Number.isFinite(v)) return "0";
  return String(Math.round(v * 1e4) / 1e4);
}

// ─── Seuil de similarite ajustable ─────────────────────────────────────────

export function SeuilSection({ scenarioId, onSaved, onThresholdChange, incoming }: {
  scenarioId: string;
  /** `threshold` : le seuil enregistré a changé, les compteurs suivent, la liste non (elle
      affiche déjà ce seuil, au curseur). `scores` : des scores ont été recalculés, donc la
      liste elle-même doit être relue. */
  onSaved?: (reason: "threshold" | "scores") => void;
  onThresholdChange?: (v: number) => void;
  /** Un seuil demandé depuis ailleurs (le score d'un article). `nonce` change à chaque
      demande, y compris quand la valeur est la même : sans lui, recliquer le même
      article ne ferait rien. */
  incoming?: { kind: "similarity" | "rerank"; value: number; nonce: number };
}) {
  const { t } = useI18n();
  // L'interrupteur du cross-encoder, celui du serveur, lu dans le détail du scénario
  // (lib/crossEncoder.ts). Éteint, cette section ne parle que du score sémantique et de son
  // seuil : ni curseur de rerank, ni seuil endormi, ni ligne de couverture, ni étiquette
  // « éteint ». Le seuil de rerank stocké reste en base, intact, et la porte le lit 0.
  const ceOn = useCrossEncoderOn();
  const [threshold, setThreshold] = React.useState<number>(DEFAULT_SIMILARITY_THRESHOLD);
  // Le second seuil. 0 = pas de filtrage, donc la porte d'avant, pour tout scénario
  // auquel personne n'a touché.
  const [rerankThreshold, setRerankThreshold] = React.useState<number>(0);
  // Le seuil de similarité a-t-il été CHOISI par quelqu'un ? Tant que non, c'est la
  // valeur de départ de l'outil, et l'écran le dit comme le font les rapports. Une API
  // qui ne le précise pas ne vaut pas « non choisi » : pas d'étiquette.
  const [thresholdChosen, setThresholdChosen] = React.useState<boolean>(true);
  // Les deux seuils tels qu'ils sont enregistrés, pour savoir ce que l'utilisateur a bougé.
  const [savedThresholds, setSavedThresholds] =
    React.useState<{ similarity: number; rerank: number } | null>(null);
  const [saving, setSaving] = React.useState(false);
  const [saved, setSaved] = React.useState(false);
  const [rerankStatus, setRerankStatus] = React.useState<string | null>(null);
  // Pourquoi un scoring s'est arrêté (refus du fournisseur, job sans signe de vie) : dit
  // en rouge, au lieu d'un « Lancement du scoring... » qui restait affiché des heures.
  const [rerankError, setRerankError] = React.useState<string | null>(null);
  const [saveError, setSaveError] = React.useState<string | null>(null);
  // Ce que le bouton va VRAIMENT faire : combien d'articles n'ont pas de score de rerank,
  // et combien n'en auront jamais faute de résumé exploitable. Lu seulement cross-encoder
  // allumé : éteint, aucun passage ne viendra, et ni bouton ni ligne n'en parlent.
  const [coverage, setCoverage] = React.useState<
    { scorable: number; missing: number; unscorable: number } | null>(null);
  const [showCurve, setShowCurve] = React.useState(false);
  const [curveKey, setCurveKey] = React.useState(0);
  const pollRef = React.useRef<PollHandle<unknown> | null>(null);

  // Ce que fait le scoring en cours, en une ligne : la phase, puis les lots notés et
  // refusés. Sans elle, l'écran restait sur « Lancement du scoring... » jusqu'à la fin.
  const describeJob = (s: RerankJob): string => {
    // Cross-encoder éteint, le passage n'est QUE le score sémantique : pas de « 0 sur 0
    // rerankés » à la fin du cosinus.
    if (!ceOn || s.phase === "cosine") return t("scenarioDetail.seuil.progressCosine");
    let line = t("scenarioDetail.seuil.progressRerank")
      .replace("{scored}", (s.reranked ?? 0).toLocaleString())
      .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString());
    if ((s.rerank_batches_failed ?? 0) > 0) {
      line += " · " + t("scenarioDetail.seuil.progressRefused")
        .replace("{n}", String(s.rerank_batches_failed))
        .replace("{reason}", s.rerank_last_error || "?");
    }
    return line;
  };

  const startPolling = () => {
    pollRef.current?.cancel();   // pas d'orphelin
    // Suivi sans plafond tant que le scoring tourne ; UNE erreur réseau affichait
    // « Erreur de scoring » pendant que le job continuait. Plusieurs de suite arrêtent le
    // suivi, et l'écran dit alors que le scoring continue sans doute sur le serveur.
    const h = pollJob({
      intervalMs: 3000,
      read: () => getRerankStatus(scenarioId),
      running: s => s.status === "running",
      onStatus: s => {
        // La couverture suit le scoring : le bouton « Noter les N manquants » descend
        // au fil des lots écrits.
        setCoverage({ scorable: s.scorable ?? 0, missing: s.missing ?? 0, unscorable: s.unscorable ?? 0 });
        if (s.status === "running") setRerankStatus(describeJob(s));
      },
    });
    pollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "cancelled") return;
      if (out.kind === "lost") {
        setRerankStatus(null);
        setRerankError(t("jobs.lostContact"));
        return;
      }
      const s = out.status;
      // Cross-encoder off: "0 of 0 reranked" means nothing; the cosine count is the pass.
      const semanticOnly = !ceOn || !!s.rerank_disabled;
      if (s.status === "done") {
        const cosine = t("scenarioDetail.seuil.scoringDoneCosine").replace("{n}", (s.updated ?? 0).toLocaleString());
        let msg = semanticOnly
          ? cosine
          : t("scenarioDetail.seuil.scoringDone")
              .replace("{reranked}", (s.reranked ?? 0).toLocaleString())
              .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString());
        if (!semanticOnly && (s.updated ?? 0) > 0) {
          msg += " · " + cosine;
        }
        setRerankStatus(msg);
        setTimeout(() => setRerankStatus(null), 8000);
      } else if (s.status === "partial") {
        // Ni un succès ni une panne : des articles restent sans score, donc hors du
        // corpus pertinent, et le serveur a prévu un nouvel essai.
        setRerankStatus(t("scenarioDetail.seuil.scoringPartial")
          .replace("{n}", (s.unscored ?? 0).toLocaleString()));
      } else {
        setRerankStatus(null);
        setRerankError(s.status === "stalled"
          ? t("scenarioDetail.seuil.scoringStalled")
          : semanticOnly
            ? t("scenarioDetail.seuil.scoringStoppedSemantic").replace("{reason}", s.error || "?")
            : t("scenarioDetail.seuil.scoringStopped")
                .replace("{scored}", (s.reranked ?? 0).toLocaleString())
                .replace("{candidates}", (s.rerank_candidates ?? 0).toLocaleString())
                .replace("{reason}", s.rerank_stopped || s.error || "?"));
      }
      onSaved?.("scores");   // final refresh so the computed scores/badges show
    });
  };

  // The saved thresholds, read once: until they are, Apply stays off. A read that failed
  // left the slider on the tool's default with Apply on, and one click wrote that default
  // over the threshold the review had chosen. The failure is said, with a way to read again.
  // The outcome belongs to one read (this scenario, this attempt): anything else is a read
  // still under way, so another scenario, or "try again", is "loading" until it answers.
  const [settingsNonce, setSettingsNonce] = React.useState(0);
  const [settingsOutcome, setSettingsOutcome] = React.useState<
    { sid: string; nonce: number; error: string | null } | null>(null);
  const settingsCurrent = settingsOutcome?.sid === scenarioId && settingsOutcome.nonce === settingsNonce;
  const settingsRead: "loading" | "ok" | "failed" =
    !settingsCurrent ? "loading" : settingsOutcome?.error == null ? "ok" : "failed";
  const settingsError = settingsCurrent ? settingsOutcome?.error ?? null : null;
  React.useEffect(() => {
    let alive = true;
    getScenarioSettings(scenarioId)
      .then(s => {
        if (!alive) return;
        const similarity = s.similarity_threshold ?? DEFAULT_SIMILARITY_THRESHOLD;
        const rerank = s.rerank_threshold ?? 0;
        setThreshold(similarity);
        setRerankThreshold(rerank);
        setThresholdChosen(s.threshold_chosen ?? true);
        setSavedThresholds({ similarity, rerank });
        setSettingsOutcome({ sid: scenarioId, nonce: settingsNonce, error: null });
      })
      .catch(e => {
        if (alive) setSettingsOutcome({ sid: scenarioId, nonce: settingsNonce, error: errorText(e) });
      });
    return () => { alive = false; };
  }, [scenarioId, settingsNonce]);

  React.useEffect(() => {
    let alive = true;
    getRerankStatus(scenarioId)
      .then(s => {
        if (!alive) return;
        setCoverage({ scorable: s.scorable ?? 0, missing: s.missing ?? 0, unscorable: s.unscorable ?? 0 });
        // Un scoring lancé avant d'ouvrir la page (ou avant un rechargement) se suit aussi.
        if (s.status === "running") { setRerankStatus(describeJob(s)); startPolling(); }
      })
      .catch(() => {});
    return () => { alive = false; pollRef.current?.cancel(); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scenarioId]);

  // Porter le seuil au score d'un article. On NE sauvegarde pas d'office : le curseur
  // bouge, la courbe suit, et c'est Enregistrer qui engage, comme pour toute autre
  // façon de le régler.
  React.useEffect(() => {
    if (!incoming) return;
    const v = Math.min(1, Math.max(0, incoming.value));
    if (incoming.kind === "rerank") { if (ceOn) setRerankThreshold(v); }
    else { setThreshold(v); onThresholdChange?.(v); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [incoming?.nonce]);

  const handleSave = async () => {
    if (settingsRead !== "ok") return;     // never over thresholds this screen has not read
    setSaving(true);
    setSaved(false);
    // Le seuil de similarité ne part que s'il est un choix : déjà choisi, déplacé, ou
    // appliqué tel quel (rien d'autre n'a bougé). Régler le seul seuil de rerank ne
    // transforme pas le seuil de départ en décision de la revue.
    const similarityMoved = savedThresholds === null || threshold !== savedThresholds.similarity;
    // Le cross-encoder éteint, le curseur de rerank n'est plus à l'écran et l'API rend le
    // seuil EN VIGUEUR, c'est-à-dire 0 : l'envoyer écraserait la valeur réglée (0,6412 sur
    // le scénario B de l'ISS) au premier enregistrement du seuil de similarité. Il n'est
    // donc pas envoyé du tout, et ce que la base porte est gardé pour le jour où quelqu'un
    // rallume. L'interrupteur est celui du détail du scénario, connu avant que la section
    // s'affiche : lu sur `/rerank/status`, il manquait tant que cette lecture n'était pas
    // revenue, et un enregistrement fait entre-temps envoyait le 0.
    const rerankLive = ceOn;
    const rerankMoved = rerankLive && savedThresholds !== null
      && rerankThreshold !== savedThresholds.rerank;
    const sendSimilarity = thresholdChosen || similarityMoved || !rerankMoved;
    try {
      await patchScenarioSettings(scenarioId, {
        ...(sendSimilarity ? { similarity_threshold: threshold } : {}),
        ...(rerankLive ? { rerank_threshold: rerankThreshold } : {}),
      });
      if (sendSimilarity) setThresholdChosen(true);
      setSavedThresholds({ similarity: threshold, rerank: rerankThreshold });
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
      setCurveKey(k => k + 1);          // sinon la courbe garde l'ancien « seuil actuel »
      setSaveError(null);
      // Appliquer un seuil ne change AUCUN article : la liste affiche déjà ce seuil (le
      // curseur la pilote). Seuls les compteurs enregistrés changent. Remonter toute la
      // section rechargeait la liste, et perdait au passage la recherche en cours, la
      // page atteinte et l'article déplié.
      onSaved?.("threshold");
    } catch (e) {
      // L'erreur était AVALÉE : un 401 sans clé, un 422 sur une valeur hors de [0, 1]
      // ou une coupure réseau laissaient l'interface sur un seuil que le serveur n'a
      // jamais enregistré, et le prochain rechargement le faisait reculer sans
      // explication. L'échec s'affiche à côté du bouton.
      setSaveError(errorText(e, t("scenarioDetail.seuil.saveFailed")));
    }
    setSaving(false);
  };

  const handleRerank = async (missingOnly = false) => {
    // Recomputing every score overwrites the existing ones, and with the cross-encoder on it
    // passes the whole corpus through the billed reranker: it asks once more. Scoring the
    // missing ones only does not.
    if (!missingOnly && !window.confirm(t(ceOn
      ? "scenarioDetail.seuil.rescoreAllConfirm" : "scenarioDetail.seuil.rescoreAllConfirmSemantic"))) return;
    setRerankError(null);
    setRerankStatus(t("scenarioDetail.seuil.launchScoring"));
    try {
      const r = await triggerRerank(scenarioId, undefined, missingOnly);
      // Un scoring tourne déjà : le dire, avec son avancement, plutôt que de laisser
      // croire que ce clic en a lancé un.
      if (r.status === "already_running") {
        setRerankStatus(t("scenarioDetail.seuil.alreadyRunning") + (r.job ? " " + describeJob(r.job) : ""));
      }
      // Refresh the corpus so it picks up rerank_running and auto-refreshes the
      // relevance (Cohere) badges live, instead of only on a manual page reload.
      onSaved?.("scores");
      startPolling();
    } catch (e) {
      setRerankStatus(t("scenarioDetail.seuil.errorPrefix") + errorText(e));
    }
  };

  // Y a-t-il quelque chose à appliquer ? Non quand les deux seuils affichés sont déjà
  // enregistrés ET que le seuil de similarité est un choix assumé. Non plus tant que les
  // seuils enregistrés n'ont pas été lus.
  const canApply = settingsRead === "ok" && (savedThresholds === null
    || threshold !== savedThresholds.similarity
    || rerankThreshold !== savedThresholds.rerank
    || !thresholdChosen);

  return (
    <div className="rounded-2xl border border-white/8 bg-white/2 px-4 py-3 flex flex-wrap items-center gap-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-white/60">
        <Zap size={12} className="text-brand-400 shrink-0" />
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.thresholdLabel")}</span>
        <input
          type="range" min={0} max={1} step={0.0001}
          value={threshold}
          aria-label={t("a11y.sliderOf").replace("{label}", t("scenarioDetail.seuil.thresholdLabel"))}
          onChange={e => { const v = parseFloat(e.target.value); setThreshold(v); onThresholdChange?.(v); }}
          className="w-28 accent-brand-500"
        />
        {/* Le curseur ne peut pas viser 0.4226 ; la saisie, si. Les deux écrivent la
            même valeur, et le nombre affiché est celui qui sera enregistré. */}
        <input
          type="number" min={0} max={1} step={0.0001}
          value={fmtThreshold(threshold)}
          onChange={e => {
            const v = parseFloat(e.target.value);
            if (!Number.isFinite(v)) return;
            const c = Math.min(1, Math.max(0, v));
            setThreshold(c); onThresholdChange?.(c);
          }}
          aria-label={t("scenarioDetail.seuil.thresholdLabel")}
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-brand-300 text-center"
        />
        {/* Le seuil de départ n'est pas un choix : dit tant que personne ne l'a réglé et
            que le curseur n'a pas bougé. */}
        {!thresholdChosen && savedThresholds !== null && threshold === savedThresholds.similarity && (
          <span className="text-[10px] text-gold-400/80" title={t("scenarioDetail.seuil.notChosenHint")}>
            {t("scenarioDetail.seuil.notChosen")}
          </span>
        )}
      </div>
      {/* Le second seuil n'a de sens que si un score de rerank peut encore être calculé.
          Le cross-encoder éteint, la porte le lit 0 partout : le curseur disparaît plutôt
          que de promettre une coupe que rien ne fera. Un seuil réglé avant l'extinction
          reste en base, intact, et revient en vigueur si l'on rallume : la section n'en
          dit rien, elle ne parle que du score sémantique. */}
      {ceOn && (
      <div className="flex flex-wrap items-center gap-2 text-xs text-white/60"
           title={t("scenarioDetail.seuil.rerankHelp")}>
        <Target size={12} className="text-gold-400 shrink-0" />
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.rerankLabel")}</span>
        <input
          type="range" min={0} max={1} step={0.0001}
          value={rerankThreshold}
          aria-label={t("a11y.sliderOf").replace("{label}", t("scenarioDetail.seuil.rerankLabel"))}
          onChange={e => setRerankThreshold(parseFloat(e.target.value))}
          className="w-28 accent-gold-400"
        />
        <input
          type="number" min={0} max={1} step={0.0001}
          value={fmtThreshold(rerankThreshold)}
          onChange={e => {
            const v = parseFloat(e.target.value);
            if (!Number.isFinite(v)) return;
            setRerankThreshold(Math.min(1, Math.max(0, v)));
          }}
          aria-label={t("scenarioDetail.seuil.rerankLabel")}
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-1.5 py-0.5 font-mono text-gold-300 text-center"
        />
        <span className="text-[10px] text-faint w-6">
          {rerankThreshold > 0 ? "" : t("scenarioDetail.seuil.rerankOff")}
        </span>
      </div>
      )}
      <div className="flex items-center gap-2">
        {/* Rien à appliquer quand les deux seuils affichés sont ceux qui sont déjà en
            vigueur : le bouton devient gris et inerte, et dit que c'est le seuil appliqué.
            Il restait vif, invitait un second clic qui renvoyait les mêmes valeurs et
            rechargeait la liste pour rien. Exception : un seuil de départ que personne n'a
            choisi s'applique tel quel, et ce clic-là est une décision (`thresholdChosen`). */}
        <button onClick={handleSave} disabled={saving || !canApply}
          title={canApply ? undefined
            : settingsRead !== "ok" ? t("scenarioDetail.seuil.settingsNotRead")
            : t(ceOn ? "scenarioDetail.seuil.inForceHint" : "scenarioDetail.seuil.inForceHintSemantic")}
          className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
            canApply
              ? "bg-brand-500/15 hover:bg-brand-500/25 border-brand-500/20 text-brand-300"
              : "bg-white/5 border-white/10 text-faint cursor-default"
          } disabled:opacity-100`}>
          {saving || settingsRead === "loading" ? (<Loader2 size={10} className="animate-spin" />) : (<CheckCircle2 size={10} />)}
          {saved ? t("scenarioDetail.seuil.saved")
                 : canApply || settingsRead !== "ok" ? t("scenarioDetail.seuil.save") : t("scenarioDetail.seuil.inForce")}
        </button>
        <button onClick={() => handleRerank(false)}
          title={t(ceOn ? "scenarioDetail.seuil.rescoreAllHint" : "scenarioDetail.seuil.rescoreAllHintSemantic")}
          className="flex items-center gap-1 rounded-lg bg-white/5 hover:bg-white/10 border border-white/10 text-white/50 hover:text-white/70 px-2.5 py-1 text-[11px] font-medium transition">
          <RefreshCw size={10} />
          {t("scenarioDetail.seuil.recalculateScores")}
        </button>
        {/* Le cross-encoder est éteint : plus de bouton pour le lancer, et rien qui en
            parle. Il était payant et, mesuré sur les décisions d'une équipe de relecteurs,
            il classait moins bien que le score sémantique, qui est gratuit. Le bouton
            « recalculer » à côté reste : il refait le score sémantique. */}
        {ceOn && coverage && coverage.missing > 0 && (
          <button onClick={() => handleRerank(true)}
            title={t("scenarioDetail.seuil.scoreMissingHint")}
            className="flex items-center gap-1 rounded-lg bg-gold-400/15 hover:bg-gold-400/25 border border-gold-400/30 text-gold-300 px-2.5 py-1 text-[11px] font-medium transition">
            <Target size={10} />
            {t("scenarioDetail.seuil.scoreMissing").replace("{n}", coverage.missing.toLocaleString())}
          </button>
        )}
        <button onClick={() => setShowCurve(v => !v)} aria-pressed={showCurve}
          className={`flex items-center gap-1 rounded-lg border px-2.5 py-1 text-[11px] font-medium transition ${
            showCurve
              ? "bg-brand-500/15 border-brand-500/20 text-brand-300"
              : "bg-white/5 hover:bg-white/10 border-white/10 text-white/50 hover:text-white/70"
          }`}>
          <Target size={10} />
          {t("scenarioDetail.seuil.curve.toggle")}
        </button>
        {rerankStatus && (
          <span className="text-[10px] text-gold-400">{rerankStatus}</span>
        )}
        {rerankError && (
          <span className="text-[10px] text-rose-400">{rerankError}</span>
        )}
        {/* L'échec d'enregistrement, dit. Il était avalé, et l'interface restait sur un
            seuil que le serveur n'a jamais reçu. */}
        {saveError && (
          <span className="text-[10px] text-rose-400">{saveError}</span>
        )}
      </div>
      {settingsRead === "failed" && (
        <p role="alert" className="w-full text-[11px] text-rose-300">
          {t("scenarioDetail.seuil.settingsReadFailed").replace("{reason}", settingsError ?? "")}{" "}
          <button type="button" onClick={() => setSettingsNonce(n => n + 1)}
            className="underline underline-offset-2 hover:text-rose-200">
            {t("common.retry")}
          </button>
        </p>
      )}
      {savedThresholds !== null && (
        <ThresholdEdgePreview scenarioId={scenarioId} at={threshold} saved={savedThresholds.similarity} />
      )}
      <p className="text-[10px] text-faint w-full">
        {t("scenarioDetail.seuil.footerMain")}
        <span className="ml-1 text-faint">{t("scenarioDetail.seuil.footerLegend")}</span>
      </p>
      {ceOn && (
        <p className="text-[10px] text-faint w-full -mt-2">{t("scenarioDetail.seuil.rerankFooter")}</p>
      )}
      {ceOn && coverage && (
        <p className="text-[10px] w-full -mt-2">
          <span className={coverage.missing > 0 ? "text-gold-400/80" : "text-faint"}>
            {t("scenarioDetail.seuil.coverageLine")
              .replace("{scored}", (coverage.scorable - coverage.missing).toLocaleString())
              .replace("{scorable}", coverage.scorable.toLocaleString())}
          </span>
          {coverage.unscorable > 0 && (
            <span className="ml-1 text-faint">
              {t("scenarioDetail.seuil.coverageUnscorable").replace("{n}", coverage.unscorable.toLocaleString())}
            </span>
          )}
        </p>
      )}
      {showCurve && (
        <ThresholdCurvePanel
          key={curveKey}
          scenarioId={scenarioId}
          onPick={v => { setThreshold(v); onThresholdChange?.(v); }}
          onPickRerank={ceOn ? (v => setRerankThreshold(v)) : undefined}
        />
      )}
    </div>
  );
}

/** The slider said nothing of what it moved (Lot C, 10 December 2026). Under it: the records
 *  left to screen at the threshold tried, how many enter or leave the screening next to the
 *  saved threshold, and the records on each side of the edge, the threshold drawn between
 *  them. Read again a moment after the slider stops, and after a decision on this scenario. */
const EDGE_DEBOUNCE_MS = 250;

function ThresholdEdgePreview({ scenarioId, at, saved }: { scenarioId: string; at: number; saved: number }) {
  const { t } = useI18n();
  const [edge, setEdge] = React.useState<ThresholdEdge | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [written, setWritten] = React.useState(0);
  React.useEffect(() => {
    let tid: ReturnType<typeof setTimeout> | undefined;
    const off = onApiWrite((url) => {
      if (!urlNamesScenario(url, scenarioId)) return;
      clearTimeout(tid);
      tid = setTimeout(() => setWritten((w) => w + 1), 1500);
    });
    return () => { off(); clearTimeout(tid); };
  }, [scenarioId]);
  React.useEffect(() => {
    let alive = true;
    const tid = setTimeout(() => {
      fetchThresholdEdge(scenarioId, at)
        .then((e) => { if (alive) { setEdge(e); setError(null); } })
        .catch((e) => { if (alive) setError(errorText(e)); });
    }, EDGE_DEBOUNCE_MS);
    return () => { alive = false; clearTimeout(tid); };
  }, [scenarioId, at, saved, written]);

  if (error && !edge) {
    return <p className="w-full text-[11px] text-faint" data-testid="threshold-edge">
      {t("scenarioDetail.seuil.edge.failed").replace("{reason}", error)}
    </p>;
  }
  if (!edge || typeof edge.to_screen !== "number") return null;
  const n = (v: number) => v.toLocaleString();
  const above = edge.just_above ?? [];
  const below = edge.just_below ?? [];
  const head = edge.entering > 0
    ? t(edge.entering === 1 ? "scenarioDetail.seuil.edge.enteringOne" : "scenarioDetail.seuil.edge.entering")
    : edge.leaving > 0
      ? t(edge.leaving === 1 ? "scenarioDetail.seuil.edge.leavingOne" : "scenarioDetail.seuil.edge.leaving")
      : t(edge.to_screen === 1 ? "scenarioDetail.seuil.edge.atSavedOne" : "scenarioDetail.seuil.edge.atSaved");
  const moved = edge.entering > 0 || edge.leaving > 0;
  const row = (r: ThresholdEdgeRecord) => (
    <li key={r.id} className="flex items-baseline gap-2 min-w-0">
      <span className="font-mono text-[10px] text-faint shrink-0">{fmtThreshold(r.similarity_score)}</span>
      <span className="truncate text-white/70" title={r.title}>
        {r.title}{r.year ? <span className="text-faint"> · {r.year}</span> : null}
      </span>
      {r.moves && (
        <span className={`shrink-0 rounded-full px-1.5 text-[9px] font-semibold uppercase tracking-wide ${
          edge.entering > 0 ? "bg-brand-500/15 text-brand-300" : "bg-gold-400/15 text-gold-300"}`}>
          {t(edge.entering > 0 ? "scenarioDetail.seuil.edge.enters" : "scenarioDetail.seuil.edge.leaves")}
        </span>
      )}
    </li>
  );
  return (
    <section className="w-full rounded-xl border border-white/8 bg-white/2 px-3 py-2.5 space-y-2"
      aria-label={t("scenarioDetail.seuil.edge.title")} data-testid="threshold-edge">
      <p className={`text-xs ${moved ? (edge.entering > 0 ? "text-brand-300" : "text-gold-300") : "text-white/70"}`}
        role="status" data-testid="threshold-edge-head">
        {head
          .replace("{at}", fmtThreshold(edge.threshold))
          .replace("{n}", n(edge.entering || edge.leaving || edge.to_screen))
          .replace("{total}", n(edge.to_screen))
          .replace("{before}", n(edge.to_screen_saved))}
        {edge.decided_in_band > 0 && (
          <span className="text-faint"> {t(edge.decided_in_band === 1 ? "scenarioDetail.seuil.edge.decidedHoldOne" : "scenarioDetail.seuil.edge.decidedHold")
            .replace("{n}", n(edge.decided_in_band))}</span>
        )}
      </p>
      <div className="text-[11px] space-y-1">
        <p className="text-[10px] uppercase tracking-wide text-faint">{t("scenarioDetail.seuil.edge.above")}</p>
        {above.length > 0
          ? <ul className="space-y-0.5" data-testid="threshold-edge-above">{[...above].reverse().map(row)}</ul>
          : <p className="text-faint">{t("scenarioDetail.seuil.edge.none")}</p>}
        <div className="flex items-center gap-2 py-0.5" aria-hidden>
          <span className="h-px flex-1 border-t border-dashed border-brand-400/60" />
          <span className="font-mono text-[10px] text-brand-300">
            {t("scenarioDetail.seuil.edge.line").replace("{at}", fmtThreshold(edge.threshold))}
          </span>
          <span className="h-px flex-1 border-t border-dashed border-brand-400/60" />
        </div>
        <p className="text-[10px] uppercase tracking-wide text-faint">{t("scenarioDetail.seuil.edge.below")}</p>
        {below.length > 0
          ? <ul className="space-y-0.5" data-testid="threshold-edge-below">{below.map(row)}</ul>
          : <p className="text-faint">{t("scenarioDetail.seuil.edge.none")}</p>}
      </div>
    </section>
  );
}

/** Choisir le seuil par le NOMBRE d'articles gardés, sur les scores déjà en base.
 *
 * Le curseur seul demande de deviner : 0.45 ne dit pas s'il reste 80 articles ou 4 000,
 * ni ce qu'on écarte en descendant. Ce tableau répond dans l'autre sens (« je veux ~100
 * articles, quel seuil ? ») et montre, pour chaque seuil, combien d'articles rapportant
 * un paramètre épidémiologique il garde et combien il coupe : c'est cette colonne qui
 * rend le choix justifiable ailleurs que de mémoire. */
function ThresholdCurvePanel({ scenarioId, onPick, onPickRerank }: { scenarioId: string; onPick: (v: number) => void; onPickRerank?: (v: number) => void }) {
  const { t } = useI18n();
  // La courbe du rerank n'est proposée que cross-encoder allumé : éteint, ni le choix du
  // score ni sa note sur les articles non notés.
  const ceOn = useCrossEncoderOn();
  const [data, setData] = React.useState<ThresholdCurve | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [target, setTarget] = React.useState<string>("");
  const [score, setScore] = React.useState<CurveScore>("similarity");

  // Only the curve asked last is drawn: switching score, or asking for a target, while a
  // curve was on its way let the earlier one land last. Closing the panel ends it.
  const seq = React.useRef(0);
  React.useEffect(() => () => { seq.current += 1; }, []);
  const load = React.useCallback((want?: number) => {
    const mine = ++seq.current;
    setLoading(true);
    setError(null);
    fetchThresholdCurve(scenarioId, want, score)
      .then(d => { if (seq.current === mine) setData(d); })
      .catch(e => { if (seq.current === mine) setError(errorText(e, t("scenarioDetail.seuil.curve.error"))); })
      .finally(() => { if (seq.current === mine) setLoading(false); });
  }, [scenarioId, t, score]);

  React.useEffect(() => { load(); }, [load]);

  const askedFor = Number(target);
  const rows = data?.curve ?? [];
  const pick = (v: number) => (data?.score === "rerank" ? onPickRerank?.(v) : onPick(v));

  return (
    <div className="w-full rounded-xl border border-white/8 bg-white/5 px-3 py-2.5 space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-white/60">
        <span className="font-medium text-white/70">{t("scenarioDetail.seuil.curve.targetLabel")}</span>
        <input
          type="number" min={1} step={25} value={target}
          aria-label={t("scenarioDetail.seuil.curve.targetLabel")}
          onChange={e => setTarget(e.target.value)}
          onKeyDown={e => { if (e.key === "Enter" && askedFor > 0) load(askedFor); }}
          placeholder="100"
          className="w-20 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-white/80 font-mono"
        />
        <span className="text-muted">{t("scenarioDetail.seuil.curve.targetUnit")}</span>
        {ceOn && (
        <div className="flex items-center gap-1 rounded-lg border border-white/10 bg-white/5 p-0.5">
          {(["similarity", "rerank"] as CurveScore[]).map(k => (
            <button key={k}
              // One read per switch: the curve follows `score` (the effect above). Reading it
              // here as well asked for every curve twice (audit A8-22).
              onClick={() => setScore(k)}
              aria-pressed={score === k}
              className={`rounded-md px-2 py-0.5 text-[10px] transition ${
                score === k ? "bg-pill text-onpill font-semibold" : "text-muted hover:text-white"
              }`}>
              {t(k === "rerank" ? "scenarioDetail.seuil.curve.scoreRerank" : "scenarioDetail.seuil.curve.scoreSimilarity")}
            </button>
          ))}
        </div>
        )}
        <button
          onClick={() => load(askedFor > 0 ? askedFor : undefined)}
          className="rounded-lg bg-brand-500/15 hover:bg-brand-500/25 border border-brand-500/20 text-brand-300 px-2.5 py-1 font-medium transition">
          {t("scenarioDetail.seuil.curve.find")}
        </button>
        {loading && <Loader2 size={11} className="animate-spin text-muted" />}
      </div>

      {error && <p className="text-[10px] text-red-300">{error}</p>}

      {data && !error && (
        <>
          {/* Ce que la courbe ne peut pas deviner, dit explicitement plutôt que tu. */}
          <div className="space-y-0.5 text-[10px] text-faint">
            <p>{t("scenarioDetail.seuil.curve.corpusLine")
              .replace("{corpus}", data.corpus.toLocaleString())
              .replace("{param}", data.with_parameter_total.toLocaleString())}</p>
            {data.included > 0 && (
              <p>{t("scenarioDetail.seuil.curve.includedNote").replace("{n}", data.included.toLocaleString())}</p>
            )}
            {data.unscored > 0 && (
              <p className="text-gold-400/70">
                {t(data.unscored_are_kept
                    ? "scenarioDetail.seuil.curve.unscoredKeptNote"
                    : "scenarioDetail.seuil.curve.unscoredNote").replace("{n}", data.unscored.toLocaleString())}
              </p>
            )}
            {data.scoring_in_progress && (
              <p className="text-gold-400/70">{t("scenarioDetail.seuil.curve.scoringNote")}</p>
            )}
            {/* Un découpage par clusters ou concepts n'a jugé que les articles pertinents
                au moment où il a été posé. Sous ce seuil, la courbe propose des articles
                que la sélection n'a jamais vus, et elle le proposait sans le dire. */}
            {data.scope && data.scope.judged_above_threshold !== null && (
              <p className="text-gold-400/70">
                {t("scenarioDetail.seuil.curve.scopeNote")
                  .replace("{n}", data.scope.excluded_by_scope.toLocaleString())
                  .replace("{thr}", fmtThreshold(data.scope.judged_above_threshold))}
              </p>
            )}
          </div>

          {rows.length === 0 ? (
            <p className="text-[10px] text-muted">{t("scenarioDetail.seuil.curve.empty")}</p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[10px] text-white/60">
                <thead className="text-faint">
                  <tr className="text-left">
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colThreshold")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colKept")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colParamKept")}</th>
                    <th className="py-1 pr-3 font-medium">{t("scenarioDetail.seuil.curve.colParamCut")}</th>
                    {/* La seule colonne qui permette de CHOISIR un seuil : combien des
                        articles que les relecteurs ont retenus cette coupe aurait trouvés.
                        Absente tant que personne n'a jugé, plutôt qu'une colonne de zéros. */}
                    {data.decided && data.decided.included > 0 && (
                      <th className="py-1 pr-3 font-medium text-brand-300/70"
                          title={t("scenarioDetail.seuil.curve.colFoundHint")}>
                        {t("scenarioDetail.seuil.curve.colFound")}
                      </th>
                    )}
                    <th className="py-1" />
                  </tr>
                </thead>
                <tbody>
                  {rows.map(p => (
                    <tr key={p.threshold} className="border-t border-white/5">
                      <td className="py-1 pr-3 font-mono text-brand-300">{fmtThreshold(p.threshold)}</td>
                      <td className="py-1 pr-3 font-mono text-white/80">
                        {p.kept.toLocaleString()}
                        {p.is_current && (
                          <span className="ml-1 text-faint">{t("scenarioDetail.seuil.curve.currentTag")}</span>
                        )}
                        {p.exact === false && (
                          <span className="ml-1 text-gold-400/70">
                            {t("scenarioDetail.seuil.curve.tieTag").replace("{n}", String(p.requested))}
                          </span>
                        )}
                      </td>
                      <td className="py-1 pr-3 font-mono">{p.with_parameter_kept.toLocaleString()}</td>
                      <td className={`py-1 pr-3 font-mono ${p.with_parameter_cut > 0 ? "text-gold-400/70" : "text-faint"}`}>
                        {p.with_parameter_cut.toLocaleString()}
                      </td>
                      {data.decided && data.decided.included > 0 && (
                        <td className="py-1 pr-3 font-mono">
                          <span className={(p.found ?? 0) * 2 >= (p.found_of ?? 1)
                            ? "text-brand-300" : "text-rose-300"}>
                            {(p.found ?? 0).toLocaleString()}
                          </span>
                          <span className="text-faint">/{(p.found_of ?? 0).toLocaleString()}</span>
                          {p.found_rejected !== null && (
                            <span className="ml-1 text-faint">
                              {t("scenarioDetail.seuil.curve.foundRejected")
                                .replace("{n}", p.found_rejected.toLocaleString())}
                            </span>
                          )}
                        </td>
                      )}
                      <td className="py-1">
                        <button
                          onClick={() => pick(p.threshold)}
                          className="rounded-md border border-white/10 bg-white/5 hover:bg-white/10 px-2 py-0.5 text-white/50 hover:text-white/80 transition">
                          {t("scenarioDetail.seuil.curve.use")}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {askedFor > 0 && data.suggestion === null && data.reachable && (
            <p className="text-[10px] text-gold-400/70">
              {t("scenarioDetail.seuil.curve.unreachable")
                .replace("{n}", String(askedFor))
                .replace("{min}", data.reachable.min.toLocaleString())
                .replace("{max}", data.reachable.max.toLocaleString())}
            </p>
          )}
          {/* Le taux de base, sans lequel « 11 retenus au-dessus du seuil » ne se lit pas. */}
          {data.decided && data.decided.included > 0 && (
            <p className="text-[10px] text-faint">
              {t("scenarioDetail.seuil.curve.decidedNote")
                .replace("{included}", data.decided.included.toLocaleString())
                .replace("{total}", data.decided.total.toLocaleString())
                .replace("{rate}", (data.decided.included / data.decided.total * 100).toFixed(1))}
            </p>
          )}
          <p className="text-[10px] text-faint">{t("scenarioDetail.seuil.curve.pickNote")}</p>
        </>
      )}
    </div>
  );
}
