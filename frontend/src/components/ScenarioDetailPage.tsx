// The page of a scenario: its header, the counts of its pipeline, the tab bar and the tabs kept
// alive. Each tab, with its sections, is a module under scenario/ (WP-37); what the tabs
// share is in scenario/shared.tsx, scenario/palettes.ts and scenario/sharedValues.ts.
import React, { Suspense, lazy, useState, useEffect, useLayoutEffect, useCallback, useRef, useMemo } from "react";
import { ErrorBoundary } from "./ErrorBoundary";
import { ReadinessStrip } from "./ReadinessStrip";
import { HoldLanguage, useI18n } from "../i18n/LanguageProvider";
import { CrossEncoderContext, crossEncoderOnIn } from "../lib/crossEncoder";
import { pipelineStepLabel } from "../lib/pipelineStep";
import { useAction } from "../lib/useAction";
import { moveFocusAmongTabs } from "../lib/a11y";
import { ActionError } from "./ActionError";
import { CostHint } from "./CostHint";
import {
  ArrowLeft, Database, FileText, Layers, MessageSquare, RotateCcw, Search, Zap, Radio, BookOpen,
  Bell, Copy, Users,
} from "lucide-react";
import {
  fetchScenarioDetail, errorText, patchUserScenario, type ScenarioCapability, type ScenarioKind,
  type ScenarioDetail,
} from "../lib/api";
import { ScenarioRoleContext, useCanWrite, useIsMaster } from "../lib/access";
import { MembersPanel } from "./scenario/MembersPanel";
import { useReviewSteps } from "../lib/preview";
import { useExpertMode } from "../lib/expertMode";
import { predictiveStepsNote } from "../lib/predictiveSteps";
import { ScenarioNameEditor } from "./ScenarioNameEditor";
import { DuplicateScenarioDialog, type DuplicateChoice } from "./DuplicateScenarioDialog";
import { GLOBAL_KEY, ResourceCache, ScenarioResourceContext } from "../lib/scenarioResource";
import { ScenarioCountsContext, useCountsPoll, useScenarioCounts } from "../lib/scenarioCounts";
import { CorpusNavContext, type CorpusConceptRequest, type CorpusNav } from "../lib/corpusConcepts";
import type { ConceptMode, ConceptRef } from "../lib/api";
import { ErrorBox, LoadingSpinner } from "./scenario/shared";
import { ReviewTab } from "./scenario/review/ReviewTab";
import { EvidenceTab } from "./scenario/evidence/EvidenceTab";
import { VizTab } from "./scenario/viz/VizTab";
import { AlertsSection } from "./scenario/AlertsSection";
import { EnrichmentSection } from "./scenario/EnrichmentSection";
import { QueriesSection } from "./scenario/QueriesSection";
import { RagSection } from "./scenario/RagSection";
import { SituationReportsSection } from "./scenario/SituationReportsSection";
import { ReviewSteps } from "./scenario/steps/ReviewSteps";
import { placeOfSection, type PlaceKey } from "./scenario/steps/places";

// The predictive half (variables, SEIR projection, model) is loaded when its tab is first
// opened: a review scenario never shows it, and never loads it.
const VariablesModelTab = lazy(() =>
  import("./scenario/model/VariablesModelTab").then((m) => ({ default: m.VariablesModelTab })));

type SectionKey = "review" | "evidence" | "reports" | "assistant" | "viz" | "variables" | "queries" | "enrichment" | "alerts";

// Ce qu'un onglet EXIGE du scénario. Sans entrée ici, il est de tous les scénarios :
// la coupe ne retire que la moitié prédictive, elle n'enlève rien à une prévision.
const SECTION_NEEDS: Partial<Record<SectionKey, ScenarioCapability>> = {
  variables: "model_spec",
};

const SECTIONS: Array<{ key: SectionKey; icon: React.ReactNode }> = [
  { key: "review",      icon: <FileText size={13} /> },
  { key: "evidence",    icon: <BookOpen size={13} /> },
  // Flux SÉPARÉ (littérature grise) : placé APRÈS les preuves scientifiques, jamais
  // fondu dedans - le corpus revu par les pairs et les rapports de terrain ne se
  // lisent pas de la même façon et ne doivent pas se compter ensemble.
  { key: "reports",     icon: <Radio size={13} /> },
  { key: "assistant",   icon: <MessageSquare size={13} /> },
  { key: "viz",         icon: <Layers size={13} /> },
  { key: "variables",   icon: <Database size={13} /> },
  { key: "queries",     icon: <Search size={13} /> },
  // L'enrichissement revient DANS le scénario : il avait été déplacé vers la page
  // Corpus au motif qu'il est automatique et à l'échelle du corpus, mais une
  // extraction se paie par article et c'est ici que l'on sait lesquels comptent.
  { key: "enrichment",  icon: <Zap size={13} /> },
  { key: "alerts",      icon: <Bell size={13} /> },
];

interface ScenarioDetailPageProps {
  scenarioId: string;
  onBack: () => void;
  initialTab?: "model";
  /** Renames this scenario (absent: no rename, as for a key that only reads); resolves with
   *  the name the server kept. */
  onRename?: (name: string) => Promise<{ title: string }>;
  /** Makes a copy of this scenario for another reviewer, and opens it. */
  onDuplicate?: (choice: DuplicateChoice) => Promise<void>;
}

// The tabs kept on the page once opened, hidden while another one is shown (WP-26, audit
// A8-13). The corpus list, the evidence and the visualisations cost seconds of server time to
// read, and a visit to another tab threw them away, with the search typed, the page loaded and
// the article opened. Every poll they run follows a job of the server and ends with it. The
// other tabs are rendered only while open, as before.
const KEPT_ALIVE: ReadonlySet<SectionKey> = new Set<SectionKey>(["review", "evidence", "viz"]);
const NO_SECTIONS: ReadonlySet<SectionKey> = new Set<SectionKey>();

/** The corpus size of the header: the count of the poll once read, else the detail's. It
 *  subscribes to the counts itself, so that the page does not render again for them. */
function HeaderCorpusSize({ fallback }: { fallback: number }) {
  const { t } = useI18n();
  const { counts } = useScenarioCounts();
  return (
    <span className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-white/50 font-mono">
      {(counts?.counts?.total ?? fallback).toLocaleString()} {t("scenarioDetail.page.articles")}
    </span>
  );
}

/** The pipeline under the header: running (provisional counts), finished with counts that
 *  disagree (the list of the gaps), finished and consistent. Tant qu'un pipeline ou un
 *  populate tourne, les nombres d'articles peuvent différer d'un panneau à l'autre : la liste
 *  lit une copie stockée (mise à jour par étapes), le PRISMA les chiffres figés à la fin de la
 *  recherche, l'étape sémantique la base en direct. On le dit pendant, on recharge tout à la
 *  fin, et on affiche le verdict du serveur (tout concorde, ou la liste des écarts). */
function CountsBanners({ justFinished, onDismiss, onRefreshAll }: {
  justFinished: boolean; onDismiss: () => void; onRefreshAll: () => void;
}) {
  const { t } = useI18n();
  const { counts, refresh } = useScenarioCounts();
  const countFieldLabel = (field: string) =>
    field === "article_count" ? t("scenarioDetail.page.countsFieldList")
      : field === "prisma_screened" ? t("scenarioDetail.page.countsFieldPrisma")
      : field === "above_plus_below" ? t("scenarioDetail.page.countsFieldSemantic")
      : field;
  if (!counts) return null;
  return (
    <>
      {counts.in_progress && (
        <div className="flex items-start gap-2.5 rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 text-xs text-amber-200/90">
          <RotateCcw size={13} className="mt-0.5 shrink-0 animate-spin text-amber-300" />
          <span>{t("scenarioDetail.page.pipelineRunning").replace("{step}", pipelineStepLabel(t, counts.current_step))}</span>
        </div>
      )}
      {!counts.in_progress && !counts.consistent && (
        <div className="rounded-xl border border-rose-500/20 bg-rose-500/5 px-4 py-3 text-xs text-rose-200/90 space-y-1.5">
          <div className="flex items-center justify-between gap-3">
            <span className="font-medium">{t("scenarioDetail.page.countsMismatch")}</span>
            <button
              onClick={() => { onRefreshAll(); refresh(); }}
              className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/80 hover:bg-white/10"
            >
              {t("scenarioDetail.page.countsRefresh")}
            </button>
          </div>
          <ul className="space-y-0.5 font-mono text-[11px]">
            {counts.mismatches.map((m) => (
              <li key={m.field}>
                {countFieldLabel(m.field)}: {m.value.toLocaleString()} · {t("scenarioDetail.page.countsExpected")} {m.expected.toLocaleString()}
              </li>
            ))}
          </ul>
          {/* Ce que le relecteur doit en faire. La bannière listait deux nombres sans
              dire lequel croire : « 52 759, attendu 52 765 » pour six articles importés
              à la main, un écart que la lecture répare désormais elle-même. */}
          <p className="text-[11px] text-rose-200/70 leading-relaxed">
            {t("scenarioDetail.page.countsMismatchHelp")}
          </p>
        </div>
      )}
      {!counts.in_progress && counts.consistent && justFinished && (
        <div className="flex items-center justify-between gap-3 rounded-xl border border-emerald-500/20 bg-emerald-500/5 px-4 py-3 text-xs text-emerald-200/90">
          <span>{t("scenarioDetail.page.pipelineDoneConsistent").replace("{n}", counts.corpus_links.toLocaleString())}</span>
          <button onClick={onDismiss} className="text-muted hover:text-white/80" aria-label={t("a11y.dismiss")}>×</button>
        </div>
      )}
    </>
  );
}

export function ScenarioDetailPage({ scenarioId, onBack, initialTab, onRename, onDuplicate }: ScenarioDetailPageProps) {
  const { t, lang } = useI18n();
  const [detail, setDetail] = useState<ScenarioDetail | null>(null);
  // The copy dialog, opened from the header.
  const [duplicateOpen, setDuplicateOpen] = useState(false);
  // Who works on the review, and its invitations: opened from the header.
  const [membersOpen, setMembersOpen] = useState(false);
  // `loading` is the first read of a scenario, the only one that shows the spinner. A change
  // of language read the detail again behind a spinner that replaced the whole page: every tab
  // was unmounted and read everything again, and the page went back to the top (audit A8-11).
  // It now reads behind the page on screen (`refreshing`), which stays as it is meanwhile.
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The scenario whose detail is on screen, and the one the page shows now: an answer for
  // another scenario than the one shown when it lands is dropped.
  const shownFor = useRef<string | null>(null);
  const currentScenario = useRef(scenarioId);
  useEffect(() => { currentScenario.current = scenarioId; }, [scenarioId]);
  // initialTab="model" ouvre directement l'onglet Variables & Modèle (sous-tab Modèle prédictif).
  const [activeSection, setActiveSection] = useState<SectionKey>(initialTab === "model" ? "variables" : "review");
  // The seven-step review (lib/preview.ts, `useReviewSteps`): the only way through a review
  // for a key that works in the app; for the master key, a preview it can leave for the tabs
  // in this browser. The place open in its rail is the counterpart of `activeSection`.
  const stepsPreview = useReviewSteps();
  // The expert mode (lib/expertMode.ts): off by default for a user key, whose seven steps then
  // open on the next action instead of the completeness of every output.
  const expert = useExpertMode();
  // The expert mode shows the cost of each paid button to the master key only (LiteRev is free
  // for a user key, never shown a cost).
  const seesCost = useIsMaster();
  const [activePlace, setActivePlace] = useState<PlaceKey>(initialTab === "model" ? "forecast" : "records");
  // Les capacités du scénario. Tant que le détail n'est pas chargé, on ne retire
  // rien : mieux vaut un onglet qui apparaît qu'un onglet qui clignote.
  const caps: ScenarioCapability[] | null = detail?.capabilities ?? null;
  const visibleSections = React.useMemo(
    () => SECTIONS.filter(s => {
      const needed = SECTION_NEEDS[s.key];
      return !needed || !caps || caps.includes(needed);
    }),
    [caps],
  );
  // "Filter the corpus by this concept", from the concept map: the review tab opens on its
  // corpus, which takes the request and says so (`consume`). Every scenario has the concept
  // table the filter reads.
  const [corpusRequest, setCorpusRequest] = useState<CorpusConceptRequest | null>(null);
  const requestNonce = useRef(0);
  useEffect(() => { setCorpusRequest(null); }, [scenarioId]);
  const filterCorpus = useCallback((concepts: ConceptRef[], mode: ConceptMode = "any") => {
    requestNonce.current += 1;
    setCorpusRequest({ concepts, mode, nonce: requestNonce.current });
    setActiveSection("review");
    setActivePlace("records");
  }, []);
  const consumeCorpusRequest = useCallback((nonce: number) => {
    setCorpusRequest((r) => (r && r.nonce === nonce ? null : r));
  }, []);
  const corpusNav = useMemo<CorpusNav>(() => ({
    request: corpusRequest,
    filterCorpus,
    consume: consumeCorpusRequest,
  }), [corpusRequest, filterCorpus, consumeCorpusRequest]);
  // Si la nature change pendant qu'on est sur un onglet qui disparaît, on revient
  // au corpus plutôt que de laisser une page vide.
  React.useEffect(() => {
    if (!visibleSections.some(s => s.key === activeSection)) setActiveSection("review");
  }, [visibleSections, activeSection]);

  // What the tabs read, kept for the page (lib/scenarioResource.ts). A write the API accepts
  // for this scenario forgets it.
  const resources = useMemo(() => new ResourceCache(scenarioId), [scenarioId]);
  useEffect(() => resources.followWrites(), [resources]);

  // `refreshKey`: bumped at the end of a pipeline (and by "Refresh" under counts that
  // disagree), it mounts the tabs again so that they read what the pipeline wrote, instead of
  // the provisional numbers read while it ran.
  const [justFinished, setJustFinished] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  useEffect(() => { setJustFinished(false); }, [scenarioId]);
  const reloadAll = useCallback(() => {
    resources.forget((key) => !key.startsWith(GLOBAL_KEY));
    setRefreshKey((k) => k + 1);
    const sid = scenarioId;
    fetchScenarioDetail(sid)
      .then((d) => { if (currentScenario.current === sid) setDetail(d); })
      .catch(() => {});
  }, [resources, scenarioId]);
  // The counts: read at once, then every 5 s while a search or a pipeline runs. The poll
  // writes into a store that only the header and the review tab read (audit A8-12). Every
  // scenario has its counts (`/user-scenarios/{id}/counts`).
  const countsStore = useCountsPoll(scenarioId, true, () => {
    setJustFinished(true);
    reloadAll();
  });

  // The nature of the question, saved from the header: a refusal was swallowed, and the
  // toggle came back on the old nature without a word. A new search is a review (6 November
  // 2026); made predictive, it generates its variables and model spec and its recommended
  // actions at once: the cost is said before the switch, and what started after it.
  // This key's role in the review (api/core.py, `scenario_role`): the page below reads it
  // (`ScenarioRoleContext`), and what changes the review itself waits for its owner.
  const myRole = detail?.my_role ?? "owner";
  const isOwner = myRole === "owner";
  const mayWrite = useCanWrite() && isOwner;
  const [kindNote, setKindNote] = useState<string | null>(null);
  useEffect(() => { setKindNote(null); }, [scenarioId]);
  const kindAction = useAction(async (k: ScenarioKind) => {
    if (k === "predictive" && detail?.kind === "review"
        && !window.confirm(t("scenarioDetail.page.kindPredictiveConfirm"))) return;
    const saved = await patchUserScenario(scenarioId, { kind: k });
    setKindNote(predictiveStepsNote(saved.predictive_steps, t));
    setDetail(await fetchScenarioDetail(scenarioId));
  });
  const savingKind = kindAction.busy;

  // The heavy tabs opened since the last reload of this scenario: they stay mounted.
  const generation = `${scenarioId}:${refreshKey}`;
  const [kept, setKept] = useState<{ for: string; keys: ReadonlySet<SectionKey> }>(
    () => ({ for: "", keys: NO_SECTIONS }));
  useEffect(() => {
    if (!KEPT_ALIVE.has(activeSection)) return;
    setKept((prev) => {
      const keys = prev.for === generation ? prev.keys : NO_SECTIONS;
      if (keys.has(activeSection) && prev.for === generation) return prev;
      return { for: generation, keys: new Set(keys).add(activeSection) };
    });
  }, [activeSection, generation]);
  const keptNow = kept.for === generation ? kept.keys : NO_SECTIONS;

  // Scroll tout en haut à l'ouverture d'un scénario, en garantissant le tout
  // début (en-tête + logos). Un scrollTo(0,0) seul est repoussé par l'inertie
  // (momentum) reportée depuis la liste/recherche. On va donc en haut PUIS on
  // verrouille brièvement le défilement (overflow:hidden) : tant que la page ne
  // peut pas défiler, l'inertie ne peut pas la faire redescendre. On relâche
  // après 500 ms (inertie épuisée). Dépendance `loading` : on rejoue le verrou
  // une fois le vrai contenu monté. A change of language no longer touches `loading`,
  // so it leaves the page where it was.
  useLayoutEffect(() => {
    const root = document.documentElement;
    const body = document.body;
    const prevRoot = root.style.overflow;
    const prevBody = body.style.overflow;
    window.scrollTo(0, 0);
    root.style.overflow = "hidden";
    body.style.overflow = "hidden";
    const release = () => {
      root.style.overflow = prevRoot;
      body.style.overflow = prevBody;
    };
    const timer = window.setTimeout(release, 500);
    return () => {
      window.clearTimeout(timer);
      release();
    };
  }, [scenarioId, loading]);

  useEffect(() => {
    // The answer for the scenario and the language asked last: a slow answer for the
    // previous one landed after it and replaced the page.
    let alive = true;
    const quiet = shownFor.current === scenarioId;
    if (quiet) {
      setRefreshing(true);
    } else {
      setLoading(true);
      setError(null);
    }
    fetchScenarioDetail(scenarioId)
      .then((d) => {
        if (!alive) return;
        setDetail(d);
        setError(null);
        shownFor.current = scenarioId;
      })
      // A failed read again of the page on screen leaves it on screen, in the language it
      // was read in; only a first read that failed says so instead of the page.
      .catch((e) => { if (alive && !quiet) setError(errorText(e)); })
      .finally(() => {
        if (!alive) return;
        setLoading(false);
        setRefreshing(false);
      });
    return () => { alive = false; };
    // `lang` : le catalogue intégré (titre, description, actions) et les libellés par
    // défaut sont rendus par le serveur dans la langue de l'interface.
  }, [scenarioId, lang]);

  if (loading) {
    return (
      <div className="flex items-center justify-center py-24 text-white/50 gap-2">
        <RotateCcw size={18} className="animate-spin" />
        <span>{t("scenarioDetail.page.loading")}</span>
      </div>
    );
  }

  if (error || !detail) {
    return (
      <div className="space-y-4">
        <button onClick={onBack} className="flex items-center gap-2 text-sm text-white/50 hover:text-white transition">
          <ArrowLeft size={14} /> {t("scenarioDetail.page.backToScenarios")}
        </button>
        <ErrorBox message={error ?? t("scenarioDetail.page.scenarioNotFound")} />
      </div>
    );
  }

  const renderSection = (key: SectionKey): React.ReactNode => {
    switch (key) {
      case "review": return <ReviewTab scenarioId={scenarioId} />;
      case "evidence": return <EvidenceTab scenarioId={scenarioId} detail={detail} />;
      case "reports": return <SituationReportsSection scenarioId={scenarioId} />;
      case "assistant": return <RagSection scenarioId={scenarioId} detail={detail} />;
      case "viz": return <VizTab scenarioId={scenarioId} />;
      case "variables": return (
        <Suspense fallback={<LoadingSpinner />}>
          <VariablesModelTab detail={detail} scenarioId={scenarioId} initialSub={initialTab === "model" ? "monitor" : undefined} />
        </Suspense>
      );
      case "queries": return <QueriesSection detail={detail} scenarioId={scenarioId} />;
      case "enrichment": return <EnrichmentSection scenarioId={scenarioId} />;
      case "alerts": return <AlertsSection scenarioId={scenarioId} />;
    }
  };

  return (
    // L'interrupteur du cross-encoder, lu une fois dans le détail du scénario, pour toute la
    // page : éteint, aucune section ne montre rien du rerank (lib/crossEncoder.ts).
    <ScenarioRoleContext.Provider value={myRole}>
    <CrossEncoderContext.Provider value={crossEncoderOnIn(detail)}>
    <ScenarioResourceContext.Provider value={resources}>
    <ScenarioCountsContext.Provider value={countsStore}>
    <CorpusNavContext.Provider value={corpusNav}>
    <div className="space-y-6" aria-busy={refreshing || undefined}>
      {/* En-tête */}
      <div className="flex items-start gap-4">
        <button
          onClick={onBack}
          className="mt-1 flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/50 hover:text-white hover:bg-white/10 transition shrink-0"
        >
          <ArrowLeft size={12} /> {t("scenarioDetail.page.back")}
        </button>
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-2 flex-wrap">
            <ScenarioNameEditor as="h2" name={detail.title} headingClassName="text-xl font-semibold text-white"
              onRename={onRename && isOwner ? async (name) => {
                const kept = await onRename(name);
                setDetail((d) => (d ? { ...d, title: kept.title } : d));
              } : undefined} />
            <span className="rounded-full border border-brand-500/20 bg-brand-500/10 px-2 py-0.5 text-xs text-brand-300">
              {detail.cluster}
            </span>
            <HeaderCorpusSize fallback={detail.corpus_stats.total} />
            {/* La nature de la question se lit avec le nom et la taille du corpus : c'est
                l'identité du scénario, pas un réglage de la rangée d'onglets. */}
            {detail && (
              <div className="flex items-center gap-1 rounded-xl border border-white/8 bg-white/3 p-0.5"
                   title={t("scenarioDetail.page.kindHint")}>
                {(["review", "predictive"] as ScenarioKind[]).map(k => (
                  <button
                    key={k}
                    onClick={() => {
                      if (detail.kind === k || savingKind) return;
                      void kindAction.run(k);
                    }}
                    disabled={savingKind || !mayWrite}
                    aria-pressed={(detail.kind ?? "predictive") === k}
                    className={`rounded-lg px-2.5 py-1 text-[11px] transition disabled:opacity-50 ${
                      (detail.kind ?? "predictive") === k
                        ? "bg-pill text-onpill font-semibold"
                        : "text-muted hover:text-white hover:bg-white/8"
                    }`}
                  >
                    {t(k === "review"
                      ? "scenarioDetail.page.kindReview"
                      : "scenarioDetail.page.kindPredictive")}
                  </button>
                ))}
              </div>
            )}
            {/* Making a review predictive writes its variables and model spec and its
                recommended actions: two model calls, priced before the switch. */}
            {detail.kind === "review" && mayWrite && (
              <CostHint parts={[{ kind: "variables", calls: 1 }, { kind: "actions", calls: 1 }]} />
            )}
            <ActionError error={kindAction.error} />
            {kindNote && (
              <span role="status" data-testid="predictive-steps-note"
                className="max-w-xl text-[11px] leading-4 text-gold-300/90">{kindNote}</span>
            )}
            {!isOwner && (
              <button type="button" onClick={() => setMembersOpen(true)} data-testid="my-role"
                className="flex items-center gap-1.5 rounded-full border border-brand-500/30 bg-brand-500/10 px-2.5 py-0.5 text-[11px] text-brand-300 hover:bg-brand-500/20"
                title={t(`members.roleHint.${myRole}`)}>
                <Users size={11} /> {t("members.sharedAs").replace("{role}", t(`members.role.${myRole}`))}
              </button>
            )}
            {isOwner && stepsPreview.offered && (
              <button type="button" onClick={() => setMembersOpen(true)} data-testid="share-review"
                className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition"
                title={t("members.shareHint")}>
                <Users size={11} /> {t("members.share")}
              </button>
            )}
            {onDuplicate && isOwner && (
              <button type="button" onClick={() => setDuplicateOpen(true)}
                className="flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:text-white hover:bg-white/10 transition"
                title={t("scenarios.duplicateTooltip")}>
                <Copy size={11} /> {t("scenarios.duplicate")}
              </button>
            )}
          </div>
          {stepsPreview.shown && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button type="button" role="switch" aria-checked={expert.on} data-testid="expert-mode"
                onClick={() => expert.setOn(!expert.on)} title={t(seesCost ? "scenarioDetail.next.expertHint" : "scenarioDetail.next.expertHintFree")}
                className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-2.5 py-1 text-[11px] text-white/70 hover:text-white hover:bg-white/10 transition">
                <span aria-hidden className={`relative inline-block h-3.5 w-6 rounded-full transition ${
                  expert.on ? "bg-brand-500" : "bg-white/30"}`}>
                  <span className={`absolute top-0.5 h-2.5 w-2.5 rounded-full bg-onsolid shadow transition-all ${
                    expert.on ? "left-3" : "left-0.5"}`} />
                </span>
                {t("scenarioDetail.next.expert")}
              </button>
            </div>
          )}
          {stepsPreview.offered && !stepsPreview.forced && (
            <div className="mt-2 flex flex-wrap items-center gap-2" title={t("scenarioDetail.steps.previewHint")}>
              <span className="rounded-full border border-gold-500/40 px-2 py-0.5 text-[10px] uppercase tracking-wide text-gold-300">
                {t("scenarioDetail.steps.previewBadge")}
              </span>
              <div role="group" aria-label={t("scenarioDetail.steps.previewBadge")}
                className="flex items-center gap-1 rounded-xl border border-white/8 bg-white/3 p-0.5">
                {([true, false] as const).map((on) => (
                  <button key={String(on)} type="button" aria-pressed={stepsPreview.shown === on}
                    onClick={() => stepsPreview.setShown(on)}
                    className={`rounded-lg px-2.5 py-1 text-[11px] transition ${
                      stepsPreview.shown === on ? "bg-pill text-onpill font-semibold" : "text-muted hover:text-white hover:bg-white/8"
                    }`}>
                    {t(on ? "scenarioDetail.steps.previewOn" : "scenarioDetail.steps.previewOff")}
                  </button>
                ))}
              </div>
            </div>
          )}
          {membersOpen && (
            <MembersPanel scenarioId={scenarioId} scenarioName={detail.title}
              onClose={() => setMembersOpen(false)}
              onLeft={() => { setMembersOpen(false); onBack(); }} />
          )}
          {duplicateOpen && onDuplicate && (
            <DuplicateScenarioDialog name={detail.title} onClose={() => setDuplicateOpen(false)}
              onDuplicate={async (choice) => { await onDuplicate(choice); setDuplicateOpen(false); }} />
          )}
          {/* La requête n'est plus déversée ici. Une stratégie de revue fait des milliers
              de caractères : en tête de page elle poussait tout le reste sous la ligne de
              flottaison et ne se lisait pas. Sa place est l'onglet Stratégie, qui la montre
              en entier avec ce que chaque base en recevra. Ici, de quoi se repérer. */}
          <p className="mt-1 text-sm text-white/50 leading-5">
            {detail.query
              ? t(stepsPreview.shown ? "scenarioDetail.steps.queryInStep" : "scenarioDetail.page.queryInStrategy")
                  .replace("{chars}", (detail.combined_query || detail.query || "").length.toLocaleString())
              : detail.description}
          </p>
        </div>
      </div>

      {/* Pipeline en cours / terminé : compteurs provisoires, puis vérifiés */}
      <CountsBanners justFinished={justFinished} onDismiss={() => setJustFinished(false)} onRefreshAll={reloadAll} />

      {/* Ce que ce scénario devrait contenir, et ce qu'il contient. Au-dessus des
          onglets, parce que c'est la question qu'on se posait en les ouvrant un par un
          pour voir si quelque chose manquait. */}
      {/* In the seven steps, the expert mode's: the next action says the rest in plain words. */}
      {(!stepsPreview.shown || expert.on) && <ReadinessStrip scenarioId={scenarioId} onGoTo={(tab) => {
        if (visibleSections.some((s) => s.key === tab)) setActiveSection(tab as SectionKey);
        const place = placeOfSection(tab);
        if (place) setActivePlace(place);
      }} />}

      {stepsPreview.shown ? (
        <ReviewSteps scenarioId={scenarioId} detail={detail} place={activePlace} onPlace={setActivePlace}
          generation={generation} openModel={initialTab === "model"} />
      ) : (<>

      {/* Navigation par onglets - filtrée par la nature de la question. Un onglet
          qu'un scénario n'utilise jamais ne s'affiche pas grisé : il n'est pas là. */}
      <div role="tablist" aria-label={t("a11y.scenarioSections")} className="flex flex-wrap gap-1.5 border-b border-white/5 pb-4">
        {visibleSections.map((section) => (
          <button
            key={section.key}
            type="button"
            role="tab"
            aria-selected={activeSection === section.key}
            tabIndex={activeSection === section.key ? 0 : -1}
            onKeyDown={moveFocusAmongTabs}
            onClick={() => setActiveSection(section.key)}
            className={`flex items-center gap-1.5 rounded-xl px-3 py-1.5 text-xs font-medium transition ${
              activeSection === section.key
                ? "bg-pill text-onpill font-semibold"
                : "border border-transparent text-white/60 hover:text-white hover:bg-white/8"
            }`}
          >
            {section.icon}
            {t(`scenarioDetail.page.sections.${section.key}`)}
          </button>
        ))}
      </div>

      {/* Contenu de la section active - isolé par une limite d'erreur : un crash
          de rendu (ex. visualisation clustering) n'emporte plus toute la page, et la
          rangée d'onglets reste là pour en sortir. Les onglets lourds déjà ouverts restent
          montés, cachés (KEPT_ALIVE) ; `generation` les remonte tous à la fin d'un
          pipeline, pour qu'ils relisent ce qu'il a écrit. */}
      <React.Fragment key={generation}>
        {visibleSections.map(({ key }) => {
          const open = key === activeSection;
          if (!open && !keptNow.has(key)) return null;
          return (
            <div key={key} hidden={!open} className={open ? "contents" : undefined} data-section={key}>
              {/* Hidden, a kept tab stays in the language it was shown in: it reads nothing
                  again, and pays for no summary, for a change of language nobody sees. */}
              <HoldLanguage hold={!open}>
                <ErrorBoundary resetKey={`${generation}:${open}`} label="scenarioDetail.page.errorBoundaryLabel">
                  {renderSection(key)}
                </ErrorBoundary>
              </HoldLanguage>
            </div>
          );
        })}
      </React.Fragment>
      </>)}
    </div>
    </CorpusNavContext.Provider>
    </ScenarioCountsContext.Provider>
    </ScenarioResourceContext.Provider>
    </CrossEncoderContext.Provider>
    </ScenarioRoleContext.Provider>
  );
}
