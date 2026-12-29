// The Scenarios page: the scenario cards, their folders and their pipelines, and the page of
// the scenario opened, which is loaded only when one is.
import { Suspense, lazy, useEffect, useState } from "react";
import { RecommendedActions } from "./RecommendedActions";
import { DATE_TIME, formatDate } from "../lib/formatDate";
import { pipelineStepLabel } from "../lib/pipelineStep";
import { ActionError } from "./ActionError";
import { useAction } from "../lib/useAction";
import { useI18n } from "../i18n/LanguageProvider";
import {
  Activity, Copy, FolderOpen, Plus, RotateCcw, Search, ChevronDown, ChevronUp, Zap,
} from "lucide-react";
import {
  isCopyRelated, isKeptApart, errorText, type UserScenario, type ScenarioFolder,
  type SubQuery,
} from "../lib/api";
import { useCanWrite } from "../lib/access";
import { compactQueryText, scenarioQueryText } from "../lib/searchText";
import { readUrlParam, writeUrlParam } from "../lib/urlParams";
import { ScenarioNameEditor } from "./ScenarioNameEditor";
import { DuplicateScenarioDialog, type DuplicateChoice } from "./DuplicateScenarioDialog";

// The page of a scenario, the largest of the application, is loaded when a scenario is first
// opened (audit A0-09, A9-22), not with the search page. While it loads, its place shows what
// the page itself shows while it reads the scenario.
const ScenarioDetailPage = lazy(() =>
  import("./ScenarioDetailPage").then((m) => ({ default: m.ScenarioDetailPage })));

// localStorage supprimé : les recherches sauvegardées sont désormais persistées en backend (table user_scenarios)
export interface SavedSearch {
  id: string;
  query: string;
  mode: string;
  timestamp: number;
  resultCount: number;
  name?: string;
  pinned?: boolean;
  // Multi-facet search: saved facets + combinator, restored on replay (the AND/OR
  // between the facets is part of the search - replaying only `query` lost it).
  subQueries?: SubQuery[] | null;
  combinator?: "union" | "intersection" | null;
  // A search without preprints (`exclude_preprints` in the scenario's filters): restored
  // on replay, so the same search runs again.
  excludePreprints?: boolean;
}

/** A read of the scenario list that failed: which one, its route, and why. */
export interface ScenarioListError {
  what: string;
  path: string;
  message: string;
}

export function ScenariosView({
  loading,
  refreshing = false,
  error,
  savedSearches = [],
  userScenarios = [],
  onReplaySearch,
  onDeleteSearch: onDeleteSearchProp,
  onTogglePin: onTogglePinProp,
  onPopulateUserScenario: onPopulateUserScenarioProp,
  pipelineStatuses = {},
  openScenarioId = null,
  onOpenedScenario,
  folders = [],
  onCreateFolder: onCreateFolderProp,
  onDeleteFolder: onDeleteFolderProp,
  onRenameFolder: onRenameFolderProp,
  onAssignFolder: onAssignFolderProp,
  onRenameScenario,
  onDuplicateScenario,
  onNewReview,
}: {
  /** The first read of the list: nothing to show yet. */
  loading?: boolean;
  /** A read again behind the list on screen. */
  refreshing?: boolean;
  /** Which call of the list failed (`what`, `path`) and why. */
  error?: ScenarioListError | null;
  savedSearches?: SavedSearch[];
  userScenarios?: UserScenario[];
  onReplaySearch?: (s: SavedSearch) => void;
  // The writes of a card answer on that card: each one resolves when it is done, and
  // rejects with its reason, which the card shows (WP-21).
  onDeleteSearch?: (id: string) => Promise<void>;
  onTogglePin?: (id: string) => Promise<void>;
  onPopulateUserScenario?: (id: string) => Promise<void>;
  pipelineStatuses?: Record<string, import('../lib/api').UserScenarioPipelineStatus>;
  /** Demande d'ouverture d'une page scénario venue de l'indicateur global de l'en-tête. */
  openScenarioId?: string | null;
  onOpenedScenario?: () => void;
  folders?: ScenarioFolder[];
  onCreateFolder?: (name: string, color: string) => Promise<ScenarioFolder>;
  onDeleteFolder?: (folderId: string) => Promise<void>;
  onRenameFolder?: (folderId: string, name: string, color: string) => Promise<void>;
  onAssignFolder?: (scenarioId: string, folderId: string | null) => Promise<void>;
  /** Renames a user scenario; resolves with the scenario as the server now has it. */
  onRenameScenario?: (scenarioId: string, name: string) => Promise<UserScenario>;
  /** Makes a copy of a user scenario for another reviewer; resolves with the copy. */
  onDuplicateScenario?: (scenarioId: string, choice: DuplicateChoice) => Promise<UserScenario>;
  /** Opens the creation of a review (components/NewReviewWizard.tsx); absent, no button. */
  onNewReview?: () => void;
}) {
  const { t, lang } = useI18n();
  // A read-only key (the demo tour's) is not shown a write it would be refused: the rename,
  // the copy, the pin, the delete, the relaunch, the folders; nor is anyone, until the server
  // has said what the key may do. Each card hides a button whose handler is absent.
  const mayWrite = useCanWrite();
  const renameScenario = mayWrite ? onRenameScenario : undefined;
  const duplicateScenario = mayWrite ? onDuplicateScenario : undefined;
  const newReview = mayWrite ? onNewReview : undefined;
  const onDeleteSearch = mayWrite ? onDeleteSearchProp : undefined;
  const onTogglePin = mayWrite ? onTogglePinProp : undefined;
  const onPopulateUserScenario = mayWrite ? onPopulateUserScenarioProp : undefined;
  const onCreateFolder = mayWrite ? onCreateFolderProp : undefined;
  const onDeleteFolder = mayWrite ? onDeleteFolderProp : undefined;
  const onRenameFolder = mayWrite ? onRenameFolderProp : undefined;
  const onAssignFolder = mayWrite ? onAssignFolderProp : undefined;
  // The scenario the copy dialog is open for, from its card.
  const [duplicatingId, setDuplicatingId] = useState<string | null>(null);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [detailScenarioId, setDetailScenarioId] = useState<string | null>(null);
  const [detailInitialTab, setDetailInitialTab] = useState<"model" | undefined>(undefined);
  // Lien profond (email d'alerte, partage) : `?scenario=<id>` ouvre la page du scénario.
  // L'URL est désormais CONSERVÉE, et suit ce qui est ouvert : rafraîchir rouvre le même
  // scénario, et l'adresse de la barre est celle qu'on envoie à un collègue. Elle était
  // effacée au chargement, ce qui rendait le lien des emails non reproductible et
  // ramenait tout rafraîchissement à la liste.
  useEffect(() => {
    const sid = readUrlParam("scenario");
    if (sid) setDetailScenarioId(sid);
  }, []);
  useEffect(() => {
    writeUrlParam("scenario", detailScenarioId);
  }, [detailScenarioId]);
  // The list leaves the screen (another tab of the application): the scenario it showed is
  // no longer where one is. The parameter stayed in the URL, and a reload on the Search tab
  // opened the scenario again, on the Scenarios tab (WP-22).
  useEffect(() => () => writeUrlParam("scenario", null), []);
  // Demande d'ouverture venue de l'indicateur global (« Ouvrir le scénario »).
  useEffect(() => {
    if (openScenarioId) {
      setDetailInitialTab(undefined);
      setDetailScenarioId(openScenarioId);
      onOpenedScenario?.();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [openScenarioId]);
  const [showNewFolderDialog, setShowNewFolderDialog] = useState(false);
  const [newFolderName, setNewFolderName] = useState('');
  const [newFolderColor, setNewFolderColor] = useState('#6366f1');
  const [assigningScenarioId, setAssigningScenarioId] = useState<string | null>(null);
  const [folderError, setFolderError] = useState<string | null>(null);
  const [editingFolderId, setEditingFolderId] = useState<string | null>(null);
  const [editFolderName, setEditFolderName] = useState('');
  const [editFolderColor, setEditFolderColor] = useState('#6366f1');
  // Chercher parmi les scénarios : nom, requête, description, cluster. Les termes sont
  // cumulatifs, insensibles à la casse.
  const [scenarioQuery, setScenarioQuery] = useState('');
  // « all » par défaut : la page ne cache rien tant qu'on ne le demande pas.
  const [kindFilter, setKindFilter] = useState<'all' | 'review' | 'predictive'>('all');
  const scenarioTerms = scenarioQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);
  // A write launched from a card (rebuild, pin, folder, delete) is busy and fails on that
  // card, where it was clicked: it went to the console, and the card came back as if done.
  const cardAction = useAction((op: () => Promise<void>) => op());
  // The same for a folder's header (delete, rename).
  const folderAction = useAction((op: () => Promise<void>) => op());
  // Deleting cannot be undone: it asks first, naming what goes and how much of it.
  const confirmScenarioDelete = (s: UserScenario) => window.confirm(
    t("scenarios.deleteScenarioConfirm")
      .replace("{name}", s.title)
      .replace("{n}", (s.articleCount ?? 0).toLocaleString()));
  const confirmFolderDelete = (f: ScenarioFolder) => window.confirm(
    t("scenarios.deleteFolderConfirm")
      .replace("{name}", f.name)
      .replace("{n}", userScenarios.filter((s) => s.folder_id === f.id).length.toLocaleString()));
  const deleteFromCard = (s: UserScenario) => {
    if (!onDeleteSearch || !confirmScenarioDelete(s)) return;
    void cardAction.runOn(s.id, () => onDeleteSearch(s.id));
  };

  // Page détail d'un scénario
  if (detailScenarioId) {
    return (
      <Suspense fallback={
        <div className="flex items-center justify-center py-24 text-white/50 gap-2">
          <RotateCcw size={18} className="animate-spin" />
          <span>{t("scenarioDetail.page.loading")}</span>
        </div>
      }>
        <ScenarioDetailPage scenarioId={detailScenarioId} initialTab={detailInitialTab} onBack={() => { setDetailScenarioId(null); setDetailInitialTab(undefined); }}
          onRename={renameScenario && ((name) => renameScenario(detailScenarioId, name))}
          // The copy opens in place of its original, which stays on its card.
          onDuplicate={duplicateScenario && (async (choice) => {
            const copy = await duplicateScenario(detailScenarioId, choice);
            setDetailInitialTab(undefined);
            setDetailScenarioId(copy.id);
          })} />
      </Suspense>
    );
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center py-16 text-forest-400">
        <RotateCcw size={18} className="mr-2 animate-spin" />
        {t("scenarios.loading")}
      </div>
    );
  }

  const listShown = (userScenarios?.length ?? 0) > 0 || (savedSearches?.length ?? 0) > 0;
  const errorPanel = error && (
    <div className="rounded-2xl border border-red-500/30 bg-red-500/10 px-6 py-4 text-red-300 max-w-xl text-center">
      <p className="font-semibold mb-1">{t("scenarios.loadErrorTitle")}</p>
      {/* The call that failed, by name: the hint named one route whichever of the reads had
          failed. */}
      <p className="text-sm text-red-400 break-words">
        {t("scenarios.loadFailedLine").replace("{what}", error.what).replace("{reason}", error.message)}
      </p>
      <p className="text-xs text-forest-400 mt-2">{t("scenarios.loadErrorHint1")} <code>{error.path}</code> {t("scenarios.loadErrorHint2")}</p>
    </div>
  );

  // A read that failed with nothing on screen says so instead of the list; with the list on
  // screen, it says so above it, and the list stays.
  if (error && !listShown) {
    return (
      <div className="flex flex-col items-center justify-center py-16 gap-3">
        {errorPanel}
      </div>
    );
  }

  // Une liste vide n'est PAS un chargement : l'état vide s'affiche quand rien n'existe (ni
  // scénario, ni recherche) ; sinon on rend la vue normale.
  if ((userScenarios?.length ?? 0) === 0 && (savedSearches?.length ?? 0) === 0) {
    // A key that may create a review is invited to: the first thing it sees is the button.
    if (newReview) {
      return (
        <div className="flex flex-col items-center justify-center gap-3 py-16 text-center">
          <FolderOpen size={22} className="text-forest-400 opacity-50" />
          <p className="text-sm text-white">{t("newReview.homeEmpty")}</p>
          <p className="max-w-md text-xs text-white/60">{t("newReview.homeEmptyHint")}</p>
          <button type="button" onClick={newReview}
            className="mt-2 inline-flex items-center gap-2 rounded-xl bg-brand-500 px-5 py-2.5 text-sm font-semibold text-onsolid shadow-lg hover:brightness-90">
            <Plus size={16} /> {t("newReview.button")}
          </button>
        </div>
      );
    }
    return (
      <div className="flex flex-col items-center justify-center py-16 text-forest-400 gap-3">
        <FolderOpen size={22} className="opacity-50" />
        <p className="text-sm">{t("scenarios.empty")}</p>
      </div>
    );
  }

  // Rendue comme FONCTION inline (et non composant imbriqué) : ainsi elle n'est pas
  // remontée à chaque rendu de ScenariosView - ce remont permanent faisait « perdre »
  // le 1er clic du bouton dossier (il fallait cliquer deux fois). Les hooks vivent
  // désormais dans le composant hoisté RecommendedActions.
  const renderScenarioCard = (scenario: UserScenario) => {
    const isExpanded = expandedId === scenario.id;
    const hasArticles = scenario.articleCount > 0;
    // A review shared with this key (api/members.py): it opens and works in it, and leaves
    // its search, name, folder, pin and deletion to its owner.
    const owned = (scenario.my_role ?? "owner") === "owner";

    return (
      <div key={scenario.id} data-testid="scenario-card" data-scenario-id={scenario.id} className={`rounded-3xl border p-5 shadow-xl transition ${
        hasArticles ? "border-white/10 bg-white/5" : "border-white/5 bg-white/2 opacity-60"
      }`}>
        {/* The whole header opens the review for a mouse, as a card in a list is expected to:
            it only unfolded the card, and the review sat behind a small "Detail page" button.
            The keyboard and a screen reader use that button, now "Open"; the chevron at the
            end still unfolds the card. */}
        {/* On a phone the actions go under the title: eight buttons beside it scrolled the
            page sideways at 390 px once Rename and Duplicate joined them. */}
        {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions -- a mouse shortcut for the Open button below */}
        <div
          className="flex flex-wrap sm:flex-nowrap items-start gap-3 cursor-pointer"
          onClick={() => { setDetailInitialTab(undefined); setDetailScenarioId(scenario.id); }}
        >
          <div className="mt-1 rounded-xl border border-brand-500/20 bg-brand-500/10 p-2 shrink-0">
            <Activity size={14} className="text-brand-400" />
          </div>
          <div className="flex-1 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <ScenarioNameEditor name={scenario.title} headingClassName="text-base font-semibold text-white"
                onRename={renameScenario && owned ? (name) => renameScenario(scenario.id, name) : undefined} />
              {/* One style for every cluster: the colours were keyed on French names that no
                  cluster the server sends has ever carried. */}
              <span className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs font-medium text-forest-400">
                {scenario.cluster}
              </span>
              {hasArticles ? (
                <span className="rounded-full bg-brand-500/10 border border-brand-500/20 px-2 py-0.5 text-xs text-brand-300 font-mono">
                  {scenario.articleCount} {t("scenarios.articles")}
                </span>
              ) : (
                <span className="rounded-full bg-forest-700/40 border border-white/5 px-2 py-0.5 text-xs text-forest-500">
                  0 {t("scenarios.articles")}
                </span>
              )}
              {/* La nature de la question. Seule la revue porte une pastille : le
                  scénario prédictif est le cas par défaut, et marquer les deux
                  ferait du bruit sur chaque carte. */}
              {scenario.kind === "review" && (
                <span className="rounded-full border border-gold-500/25 bg-gold-500/10 px-2 py-0.5 text-xs text-gold-300">
                  {t("scenarioDetail.page.kindReview")}
                </span>
              )}
              {!owned && (
                <span data-testid="shared-with-me" className="rounded-full border border-brand-500/25 bg-brand-500/10 px-2 py-0.5 text-xs text-brand-300">
                  {t("members.sharedBy")
                    .replace("{owner}", scenario.owner_name || t("members.ownerUnnamed"))
                    .replace("{role}", t(`members.role.${scenario.my_role}`))}
                </span>
              )}
              {owned && (scenario.members ?? 0) > 0 && (
                <span data-testid="shared-count" className="rounded-full border border-white/10 bg-white/5 px-2 py-0.5 text-xs text-muted">
                  {t("members.sharedWith").replace("{n}", String(scenario.members))}
                </span>
              )}
            </div>
            <p className="mt-1 text-sm leading-5 text-forest-400 line-clamp-2">
              {/* Every facet and every AND/OR in view: a pasted first facet of thousands of
                  characters filled the two clamped lines, and the others never showed. */}
              {scenario.query
                ? `${t("scenarios.savedSearchPrefix")}${compactQueryText(scenario, 240)}`
                : scenario.description}
            </p>
          </div>
          <div className="flex w-full flex-wrap items-center justify-end gap-1.5 sm:w-auto sm:shrink-0">
            <button
              onClick={(e) => { e.stopPropagation(); setDetailInitialTab(undefined); setDetailScenarioId(scenario.id); }}
              className="rounded-xl border border-brand-500/20 bg-brand-500/10 px-2.5 py-1 text-[10px] text-brand-300 hover:bg-brand-500/20 transition font-medium"
              title={t("scenarios.detailPageTooltip")}
            >
              {t("scenarios.detailPage")}
            </button>
            {owned && onPopulateUserScenario && (
              // Busy until the server has answered the launch: the spinner came back
              // at once, before the request had even left, and a refused launch said
              // nothing.
              <button type="button" onClick={(e) => {
                e.stopPropagation();
                if (window.confirm(t("scenarios.ingestArticlesConfirm"))) void cardAction.runOn(scenario.id, () => onPopulateUserScenario(scenario.id));
              }}
                disabled={cardAction.busyOn(scenario.id)}
                className="rounded-xl border border-forest-500/30 px-2 py-1 text-[10px] text-forest-300 hover:bg-forest-500/10 transition disabled:opacity-50"
                title={t("scenarios.ingestArticlesTooltip")} aria-label={t("scenarios.ingestArticlesTooltip")}>
                {cardAction.busyOn(scenario.id) ? <RotateCcw size={11} className="animate-spin" /> : <Zap size={11} />}
              </button>
            )}
            {owned && onReplaySearch && (
              <button type="button" onClick={(e) => { e.stopPropagation(); const saved = savedSearches.find(ss => ss.id === scenario.id); if (saved) onReplaySearch(saved); }}
                className="rounded-xl border border-white/10 px-2 py-1 text-[10px] text-muted hover:text-white hover:bg-white/10 transition" title={t("scenarios.replaySearchTooltip")} aria-label={t("scenarios.replaySearchTooltip")}>↻</button>
            )}
            {owned && duplicateScenario && (
              <button type="button" onClick={(e) => { e.stopPropagation(); setDuplicatingId(scenario.id); }}
                className="rounded-xl border border-white/10 px-2 py-1 text-[10px] text-faint hover:text-white hover:bg-white/10 transition"
                title={t("scenarios.duplicateTooltip")} aria-label={t("scenarios.duplicateTooltip")}><Copy size={11} /></button>
            )}
            {owned && onAssignFolder && (
              <button type="button" onClick={(e) => { e.stopPropagation(); setAssigningScenarioId(scenario.id); }}
                className="rounded-xl border border-white/10 px-2 py-1 text-[10px] text-faint hover:text-white hover:bg-white/10 transition" title={t("scenarios.assignFolderTooltip")} aria-label={t("scenarios.assignFolderTooltip")}><FolderOpen size={11} /></button>
            )}
            {owned && onTogglePin && (
              <button type="button" onClick={(e) => { e.stopPropagation(); void cardAction.runOn(scenario.id, () => onTogglePin(scenario.id)); }}
                disabled={cardAction.busyOn(scenario.id)}
                className={`rounded-xl border px-2 py-1 text-[10px] transition disabled:opacity-50 ${scenario.pinned ? "border-gold-400/30 text-gold-400 hover:bg-gold-500/10" : "border-white/10 text-faint hover:text-gold-300 hover:bg-white/10"}`}
                aria-pressed={!!scenario.pinned}
                title={scenario.pinned ? t("scenarios.unpinTooltip") : t("scenarios.pinTooltip")}
                aria-label={scenario.pinned ? t("scenarios.unpinTooltip") : t("scenarios.pinTooltip")}>★</button>
            )}
            {owned && onDeleteSearch && (
              <button type="button" onClick={(e) => { e.stopPropagation(); deleteFromCard(scenario); }}
                disabled={cardAction.busyOn(scenario.id)}
                className="rounded-xl border border-white/10 px-2 py-1 text-[10px] text-faint hover:text-red-400 hover:border-red-500/20 transition disabled:opacity-50" title={t("scenarios.deleteTooltip")} aria-label={t("scenarios.deleteTooltip")}>✕</button>
            )}
            <button type="button" aria-expanded={isExpanded}
              aria-label={t(isExpanded ? "a11y.collapseScenario" : "a11y.expandScenario").replace("{title}", scenario.title)}
              onClick={(e) => { e.stopPropagation(); setExpandedId(isExpanded ? null : scenario.id); }}
              className="rounded-lg text-forest-500 hover:text-white">
              {isExpanded ? <ChevronUp size={16} /> : <ChevronDown size={16} />}
            </button>
          </div>
        </div>
        <ActionError error={cardAction.errorOn(scenario.id)} className="mt-2 block pl-12" />
        {/* Assignation à un dossier - INLINE, directement sous CETTE carte (plus de
            carte unique en haut de liste qui obligeait à scroller bien au-dessus). */}
        {assigningScenarioId === scenario.id && (
          <div className="mt-3 rounded-2xl border border-brand-400/30 bg-brand-500/5 p-3 space-y-2">
            <h4 className="text-xs font-semibold text-white">{t("scenarios.placeInFolder")}</h4>
            <div className="flex flex-wrap gap-2">
              <button type="button" onClick={(e) => { e.stopPropagation(); if (!onAssignFolder) return; void cardAction.runOn(scenario.id, async () => { await onAssignFolder(scenario.id, null); setAssigningScenarioId(null); }); }}
                className="rounded-xl border border-white/10 px-3 py-1.5 text-xs text-white/50 hover:text-white hover:bg-white/10 transition">{t("scenarios.noFolder")}</button>
              {folders.map(f => (
                <button key={f.id} type="button" onClick={(e) => { e.stopPropagation(); if (!onAssignFolder) return; void cardAction.runOn(scenario.id, async () => { await onAssignFolder(scenario.id, f.id); setAssigningScenarioId(null); }); }}
                  className="rounded-xl border px-3 py-1.5 text-xs hover:opacity-80 transition"
                  style={{ borderColor: f.color + '60', backgroundColor: f.color + '20', color: f.color }}>{f.name}</button>
              ))}
              <button type="button" onClick={(e) => { e.stopPropagation(); setAssigningScenarioId(null); setFolderError(null); }}
                className="rounded-xl border border-white/10 px-3 py-1.5 text-xs text-faint hover:text-white transition">{t("common.cancel")}</button>
            </div>
            {/* Créer un dossier ET y placer ce scénario en un clic */}
            <div className="flex items-center gap-2 pt-2 border-t border-white/10">
              <input type="text" value={newFolderName} onChange={e => setNewFolderName(e.target.value)} onClick={e => e.stopPropagation()}
                placeholder={t("scenarios.newFolderPlaceholder")} aria-label={t("scenarios.newFolderName")}
                className="flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white placeholder-faint focus:outline-none focus:border-brand-400" />
              <button type="button" disabled={!newFolderName.trim()}
                onClick={async (e) => {
                  e.stopPropagation();
                  if (!newFolderName.trim() || !onCreateFolder) return;
                  try {
                    const nf = await onCreateFolder(newFolderName.trim(), newFolderColor);
                    if (nf && onAssignFolder) await onAssignFolder(scenario.id, nf.id);
                    setNewFolderName(''); setFolderError(null); setAssigningScenarioId(null);
                  } catch (err) {
                    setFolderError(errorText(err, t("scenarios.folderCreateError")));
                  }
                }}
                className="rounded-xl bg-brand-500/20 border border-brand-500/30 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/30 transition disabled:opacity-40 shrink-0">{t("scenarios.createAndAssign")}</button>
            </div>
            {folderError && <p className="text-[11px] text-rose-300">{folderError}</p>}
          </div>
        )}
        {/* Un pipeline interrompu par un redémarrage et non relancé n'est ni en cours ni en
            erreur : il a sa propre note, plus bas, sans roue qui tourne. */}
        {pipelineStatuses[scenario.id] && pipelineStatuses[scenario.id].overall_status !== 'done'
          && !pipelineStatuses[scenario.id].interrupted && (
          <div className="mt-2 flex items-center gap-2 pl-12">
            {pipelineStatuses[scenario.id].overall_status === 'error' ? (
              <span role="alert" className="text-xs text-rose-300">
                {t("scenarios.pipelineError")}
                {(pipelineStatuses[scenario.id].error || pipelineStatuses[scenario.id].message)
                  && ` : ${pipelineStatuses[scenario.id].error || pipelineStatuses[scenario.id].message}`}
              </span>
            ) : (
              <>
                <RotateCcw size={10} className="text-brand-400 animate-spin shrink-0" />
                <span className="text-xs text-brand-300">
                  {t("scenarios.pipelinePrefix")} {pipelineStepLabel(t, pipelineStatuses[scenario.id].current_step)}
                </span>
              </>
            )}
            {pipelineStatuses[scenario.id].overall_status !== 'error' && (
              // Le nombre d'articles de la carte est une copie mise à jour par étapes
              // pendant la recherche : le dire, plutôt que laisser lire un total.
              <span className="text-[11px] text-muted">· {t("scenarios.pipelineCountsProvisional")}</span>
            )}
          </div>
        )}

        {/* Le pipeline est allé au bout de ce qui ne dépend pas du seuil : le texte intégral,
            le PICO et les métadonnées attendent qu'on le choisisse, et la carte le dit, avec
            le nombre d'articles que le seuil par défaut garderait. Aucun article scoré (les
            embeddings refusés) : aucun seuil n'y peut rien, et la carte dit la vraie raison. */}
        {pipelineStatuses[scenario.id]?.overall_status === 'done' && pipelineStatuses[scenario.id]?.unranked && (
          <div className="mt-2 pl-12 text-[11px] text-amber-300/90">{t("scenarios.pipelineUnranked")}</div>
        )}
        {pipelineStatuses[scenario.id]?.overall_status === 'done' && !pipelineStatuses[scenario.id]?.unranked
          && pipelineStatuses[scenario.id]?.waiting_threshold && (
          <div className="mt-2 pl-12 text-[11px] text-amber-300/90">
            {pipelineStatuses[scenario.id]?.waiting_threshold_articles != null && pipelineStatuses[scenario.id]?.auto_enrich_max
              ? t("scenarios.pipelineWaitingThresholdLarge")
                  .replace("{n}", String(pipelineStatuses[scenario.id]?.waiting_threshold_articles))
                  .replace("{max}", String(pipelineStatuses[scenario.id]?.auto_enrich_max))
              : t("scenarios.pipelineWaitingThreshold")}
          </div>
        )}

        {/* Le plafond quotidien de dépense OpenAI a refusé des étapes payantes : le pipeline
            d'un scénario neuf reprend seul le lendemain, celui d'un scénario existant attend
            qu'on le relance. Le frein d'urgence du panneau d'administration de même, mais la
            reprise vient quand il est desserré, pas à minuit. Lu dans le statut suivi pendant
            cette session, sinon dans la liste. */}
        {(() => {
          const live = pipelineStatuses[scenario.id];
          const resume = live
            ? (live.overall_status === 'done' ? live.waiting_budget : null)
            : (scenario.pipeline_budget_paused_at ? (scenario.pipeline_budget_resume ?? 'manual') : null);
          const brake = (live ? live.waiting_for : scenario.pipeline_budget_paused_by) === 'brake';
          const key = brake
            ? (resume === 'auto' ? "scenarios.pipelineWaitingBrakeAuto" : "scenarios.pipelineWaitingBrakeManual")
            : (resume === 'auto' ? "scenarios.pipelineWaitingBudgetAuto" : "scenarios.pipelineWaitingBudgetManual");
          return resume ? (
            <div className="mt-2 pl-12 text-[11px] text-amber-300/90">{t(key)}</div>
          ) : null;
        })()}

        {/* Le fournisseur d'IA a refusé des étapes payantes (crédit, quota, panne) : le pipeline
            reprend de lui-même à l'étape coupée dès qu'il répond, sans repayer ce qui est fait.
            Coupé par un redémarrage : il reprend une minute plus tard, de même. Lu dans le
            statut suivi pendant cette session, sinon dans la liste. */}
        {(() => {
          const live = pipelineStatuses[scenario.id];
          const waiting = live
            ? (live.overall_status === 'done' && live.waiting_provider === true)
            : scenario.pipeline_waiting_provider === true;
          const step = (live ? live.resume_from : scenario.pipeline_resume_from) ?? "";
          if (waiting) {
            return <div className="mt-2 pl-12 text-[11px] text-amber-300/90">{t("scenarios.pipelineWaitingProvider").replace("{step}", step)}</div>;
          }
          if (live && live.overall_status === 'starting' && (live.resume_why === 'restart' || live.resume_why === 'crash')) {
            const from = live.resumed_from && live.resumed_from !== 'end' ? live.resumed_from : "";
            return <div className="mt-2 pl-12 text-[11px] text-muted">{t(from ? "scenarios.pipelineResuming" : "scenarios.pipelineResumingEnd").replace("{step}", from)}</div>;
          }
          return null;
        })()}

        {/* Coupé par un redémarrage du serveur et non relancé (scénario existant : seuls les
            scénarios neufs le sont) : la carte le dit, et « Tout recalculer » le relance. Lu
            dans le statut suivi pendant cette session (une page restée ouverte pendant le
            déploiement suivait ce pipeline, et le serveur lui répond `interrupted`), sinon
            dans la liste. */}
        {(pipelineStatuses[scenario.id]
          ? pipelineStatuses[scenario.id].interrupted === true
          : scenario.pipeline_interrupted) && (
          <div className="mt-2 pl-12 text-[11px] text-amber-300/90">{t("scenarios.pipelineInterrupted")}</div>
        )}

        {/* Recherche en cours (populate lancé depuis la page Recherche, pas un pipeline) :
            l'état est persisté par le serveur, la carte le montre même après un
            changement de page ou un rechargement. */}
        {!pipelineStatuses[scenario.id] && scenario.populate_status === 'running' && (
          <div className="mt-2 flex items-center gap-2 pl-12">
            <RotateCcw size={10} className="text-brand-400 animate-spin shrink-0" />
            <span className="text-xs text-brand-300">{t("scenarios.searchRunning")}</span>
            <span className="text-[11px] text-muted">· {t("scenarios.pipelineCountsProvisional")}</span>
          </div>
        )}

        {isExpanded && (
          <div className="mt-4 space-y-4 border-t border-white/10 pt-4">
            {/* Provenance : quand la recherche a été créée. Posée en tête du dépliant
                plutôt que sur la carte fermée. L'adresse du poste qui l'a créée ne s'affiche
                plus ici : elle ne se lit que par la clé d'administration, dans le moniteur. */}
            {scenario.created_at && (
              <p className="text-[11px] text-faint font-mono">
                {t("scenarios.createdOn")
                  .replace("{date}", formatDate(scenario.created_at, lang, DATE_TIME))}
              </p>
            )}

            {/* Actions recommandées (hooks isolés dans le composant hoisté). Not on a literature
                review: they serve the forecast, its pipeline skips them, and a read would start
                nothing (the server answers `not_applicable`). */}
            {scenario.kind !== "review" && (
              <RecommendedActions scenarioId={scenario.id} />
            )}

            {/* Modèle Prédictif. Pas sur une revue de littérature : son bouton « Entraîner &
                prédire » ouvrait un onglet que la revue n'a pas, et la page retombait sur le
                corpus. */}
            {scenario.kind !== "review" && (
              <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 p-4">
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2">
                    <Activity size={14} className="text-brand-400" />
                    <span className="text-xs font-semibold text-brand-300 uppercase tracking-wider">{t("scenarios.predictiveModel")}</span>
                  </div>
                  {scenario.model?.has_model && scenario.model.family && (
                    <span className="text-[10px] text-brand-400 bg-brand-500/10 border border-brand-500/20 px-2 py-0.5 rounded-full">
                      {scenario.model.family}{scenario.model.metric && scenario.model.metric_value != null ? ` · ${scenario.model.metric} ${scenario.model.metric_value.toFixed(3)}` : ""}
                    </span>
                  )}
                </div>
                <button
                  onClick={(e) => { e.stopPropagation(); setDetailInitialTab("model"); setDetailScenarioId(scenario.id); }}
                  className="w-full flex items-center justify-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/10 text-brand-300 font-semibold py-2 text-xs hover:bg-brand-500/20 transition"
                >
                  <Activity size={12} />
                  {scenario.model?.has_model ? t("scenarios.openModel") : t("scenarios.trainAndPredict")}
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    );
  };

  const totalArticles = userScenarios.reduce((a, s) => a + (s.articleCount ?? 0), 0);
  const totalScenarios = userScenarios.length;

  // ── Chercher parmi les scénarios ────────────────────────────────────────────
  // Nom, requête (expression complète), description et cluster. La liste est déjà
  // entièrement chargée, donc le filtre est posé ici, sans aller-retour serveur. Il
  // s'applique AVANT le groupement, si bien que dossiers, épinglés et recherches
  // récentes ne montrent que ce qui correspond.
  const scenarioMatches = (s: UserScenario) => {
    // La nature de la question d'abord : c'est la coupe la plus large, et c'est
    // celle que l'on vient chercher quand on veut « mes revues ».
    if (kindFilter !== "all") {
      const kind = s.kind === "review" ? "review" : "predictive";
      if (kind !== kindFilter) return false;
    }
    if (!scenarioTerms.length) return true;
    // A scenario's title is its name (`_mapUserScenario`).
    const hay = [
      s.title, s.query, scenarioQueryText(s), s.description, s.cluster,
    ].filter(Boolean).join(" ").toLowerCase();
    return scenarioTerms.every(term => hay.includes(term));
  };
  const allRecent = userScenarios.filter(scenarioMatches);
  const matchingScenarios = allRecent.length;

  // Un scénario SAUVEGARDÉ (épinglé) est UNIQUE : on masque toute recherche récente
  // (non épinglée) qui doublonne un scénario épinglé de même query (+ mode) - la 2e carte
  // identique disparaît immédiatement, sans attendre la purge backend à la prochaine liste.
  // Clé = expression COMPLÈTE (« (A) AND (B) ») + mode : « A » et « (A) AND (B) »
  // partagent la même `query` (facette principale) mais sont deux recherches.
  // A pinned copy hides nothing, and a recent copy, its original or a search with decisions
  // (someone's work) is never hidden: the server never purges them either.
  const _scenKey = (s: UserScenario) => `${scenarioQueryText(s)}\u0000${s.mode ?? ''}`;
  const _pinnedKeys = new Set(userScenarios.filter(s => s.pinned && !isCopyRelated(s, userScenarios)).map(_scenKey));
  const recentScenarios = allRecent.filter(
    s => !s.pinned && !s.folder_id && (isKeptApart(s, userScenarios) || !_pinnedKeys.has(_scenKey(s))),
  );
  const duplicating = duplicatingId ? userScenarios.find(s => s.id === duplicatingId) ?? null : null;

  return (
    <div className="space-y-6" aria-busy={refreshing || undefined}>
      {duplicating && duplicateScenario && (
        <DuplicateScenarioDialog name={duplicating.title} onClose={() => setDuplicatingId(null)}
          // Opened once made: the reviewer it is for starts there.
          onDuplicate={async (choice) => {
            const copy = await duplicateScenario(duplicating.id, choice);
            setDuplicatingId(null);
            setDetailInitialTab(undefined);
            setDetailScenarioId(copy.id);
          }} />
      )}
      {errorPanel && <div className="flex justify-center">{errorPanel}</div>}
      {/* En-tête unifié. The buttons go under the title on a phone instead of pushing the page
          sideways (e2e/smoke.spec.ts, 390 px). */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <Activity size={20} className="text-brand-400" />
          <div>
            <h2 className="text-xl font-semibold text-white">{t("scenarios.allScenarios")}</h2>
            <p className="text-xs text-forest-400 mt-0.5 flex items-center gap-1.5">
              {totalScenarios} {t("scenarios.scenariosCount")} · {totalArticles.toLocaleString()} {t("scenarios.articles")}
              {/* The list read again behind what is shown: a mark beside the count, not a
                  spinner in place of the list. */}
              {refreshing && (
                <RotateCcw size={11} role="img" aria-label={t("scenarios.loading")} className="animate-spin text-forest-500" />
              )}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
        {onCreateFolder && (
          <button
            type="button"
            onClick={() => setShowNewFolderDialog(true)}
            className="shrink-0 flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-xs text-white/60 hover:text-white hover:bg-white/10 transition"
          >
            <FolderOpen size={13} />
            {t("scenarios.newFolder")}
          </button>
        )}
        {newReview && (
          <button type="button" onClick={newReview}
            className="inline-flex items-center gap-1.5 rounded-xl bg-brand-500 px-4 py-2 text-sm font-semibold text-onsolid shadow hover:brightness-90">
            <Plus size={15} /> {t("newReview.button")}
          </button>
        )}
        </div>
      </div>

      {/* Chercher parmi les scénarios */}
      <div className="flex items-center gap-2 flex-wrap">
        <div className="relative flex-1 min-w-[240px]">
          <Search size={13} aria-hidden="true" className="absolute left-3 top-1/2 -translate-y-1/2 text-white/30" />
          <input
            type="search"
            value={scenarioQuery}
            onChange={e => setScenarioQuery(e.target.value)}
            placeholder={t("scenarios.searchPlaceholder")}
            aria-label={t("scenarios.searchPlaceholder")}
            className="w-full rounded-xl border border-white/10 bg-white/5 pl-9 pr-3 py-2 text-xs text-white placeholder:text-faint focus:border-brand-500/40 focus:outline-none"
          />
        </div>
        {(["all", "review", "predictive"] as const).map(k => (
          <button
            key={k}
            type="button"
            onClick={() => setKindFilter(k)}
            aria-pressed={kindFilter === k}
            className={`rounded-xl border px-3 py-1.5 text-xs transition ${
              kindFilter === k
                ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
                : "border-white/10 text-white/50 hover:text-white hover:bg-white/8"
            }`}
          >
            {t(k === "all" ? "scenarios.kindAll"
              : k === "review" ? "scenarioDetail.page.kindReview"
              : "scenarioDetail.page.kindPredictive")}
          </button>
        ))}
        {scenarioTerms.length > 0 && (
          <>
            <span className="text-[11px] text-muted font-mono">
              {t("scenarios.searchMatches")
                .replace("{n}", String(matchingScenarios))
                .replace("{total}", String(totalScenarios))}
            </span>
            <button
              type="button"
              onClick={() => setScenarioQuery('')}
              className="text-[11px] text-muted hover:text-white/70 underline underline-offset-2"
            >
              {t("scenarios.searchClear")}
            </button>
          </>
        )}
      </div>
      {scenarioTerms.length > 0 && matchingScenarios === 0 && (
        <p className="rounded-2xl border border-white/10 bg-white/3 px-4 py-6 text-center text-xs text-muted">
          {t("scenarios.searchNoMatch").replace("{q}", scenarioQuery.trim())}
        </p>
      )}

      {/* ── Dossiers personnels + scénarios utilisateur ── */}
      <div className="space-y-4">

          {/* Dialog création dossier */}
          {showNewFolderDialog && (
            <div className="rounded-2xl border border-white/10 bg-white/5 p-4 space-y-3">
              <h4 className="text-sm font-semibold text-white">{t("scenarios.newFolder")}</h4>
              <div className="flex gap-2">
                <input
                  type="text"
                  value={newFolderName}
                  onChange={e => setNewFolderName(e.target.value)}
                  placeholder={t("scenarios.newFolderName")}
                  aria-label={t("scenarios.newFolderName")}
                  className="flex-1 rounded-xl border border-white/10 bg-white/5 px-3 py-1.5 text-sm text-white placeholder-faint focus:outline-none focus:border-brand-400"
                />
                <input
                  type="color"
                  value={newFolderColor}
                  onChange={e => setNewFolderColor(e.target.value)}
                  className="w-10 h-9 rounded-xl border border-white/10 bg-white/5 cursor-pointer"
                  title={t("scenarios.folderColorTitle")}
                  aria-label={t("scenarios.folderColorTitle")}
                />
              </div>
              {folderError && <p className="text-[11px] text-rose-300">{folderError}</p>}
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={async () => {
                    if (!newFolderName.trim() || !onCreateFolder) return;
                    try {
                      await onCreateFolder(newFolderName.trim(), newFolderColor);
                      setNewFolderName('');
                      setNewFolderColor('#6366f1');
                      setFolderError(null);
                      setShowNewFolderDialog(false);
                    } catch (e) {
                      setFolderError(errorText(e, t("scenarios.folderCreateError")));
                    }
                  }}
                  className="rounded-xl bg-brand-500/20 border border-brand-500/30 px-3 py-1.5 text-xs text-brand-300 hover:bg-brand-500/30 transition"
                >
                  {t("common.create")}
                </button>
                <button type="button" onClick={() => { setShowNewFolderDialog(false); setFolderError(null); }} className="rounded-xl border border-white/10 px-3 py-1.5 text-xs text-muted hover:text-white transition">
                  {t("common.cancel")}
                </button>
              </div>
            </div>
          )}

          {/* Dossiers */}
          {folders.map(folder => {
            const folderScenarios = userScenarios.filter(s => s.folder_id === folder.id && scenarioMatches(s));
            if (scenarioTerms.length && folderScenarios.length === 0) return null;
            return (
              <div key={folder.id} className="rounded-2xl border p-4 space-y-2" style={{ borderColor: folder.color + '40', backgroundColor: folder.color + '08' }}>
                <div className="flex items-center justify-between">
                  {editingFolderId === folder.id ? (
                    <div className="flex gap-2 flex-1">
                      <input type="text" value={editFolderName} onChange={e => setEditFolderName(e.target.value)} aria-label={t("scenarios.newFolderName")} className="flex-1 rounded-xl border border-white/10 bg-white/5 px-2 py-1 text-sm text-white focus:outline-none focus:border-brand-400" />
                      <input type="color" value={editFolderColor} onChange={e => setEditFolderColor(e.target.value)} aria-label={t("scenarios.folderColorTitle")} title={t("scenarios.folderColorTitle")} className="w-8 h-8 rounded border border-white/10 bg-white/5 cursor-pointer" />
                      <button type="button" disabled={folderAction.busyOn(folder.id)} onClick={() => { if (!onRenameFolder) return; void folderAction.runOn(folder.id, async () => { await onRenameFolder(folder.id, editFolderName, editFolderColor); setEditingFolderId(null); }); }} className="rounded-xl bg-brand-500/20 border border-brand-500/30 px-2 py-1 text-xs text-brand-300 disabled:opacity-50">OK</button>
                      <button type="button" onClick={() => setEditingFolderId(null)} aria-label={t("common.cancel")} className="rounded-xl border border-white/10 px-2 py-1 text-xs text-faint">✕</button>
                    </div>
                  ) : (
                    <h3 className="text-sm font-semibold flex items-center gap-1.5" style={{ color: folder.color }}>
                      <FolderOpen size={14} />
                      {folder.name} <span className="text-xs font-normal opacity-60">({folderScenarios.length})</span>
                    </h3>
                  )}
                  {editingFolderId !== folder.id && (onRenameFolder || onDeleteFolder) && (
                    <div className="flex gap-1">
                      {onRenameFolder && (
                        <button type="button" onClick={() => { setEditingFolderId(folder.id); setEditFolderName(folder.name); setEditFolderColor(folder.color); }} className="rounded-lg border border-white/10 px-2 py-1 text-xs text-faint hover:text-white transition" title={t("scenarios.renameTooltip")} aria-label={t("scenarios.renameTooltip")}>✏</button>
                      )}
                      {onDeleteFolder && (
                        <button type="button" disabled={folderAction.busyOn(folder.id)}
                          onClick={() => {
                            if (!confirmFolderDelete(folder)) return;
                            void folderAction.runOn(folder.id, () => onDeleteFolder(folder.id));
                          }}
                          className="rounded-lg border border-white/10 px-2 py-1 text-xs text-faint hover:text-red-400 transition disabled:opacity-50" title={t("scenarios.deleteTooltip")} aria-label={t("scenarios.deleteTooltip")}>✕</button>
                      )}
                    </div>
                  )}
                </div>
                <ActionError error={folderAction.errorOn(folder.id)} className="block" />
                {folderScenarios.length === 0 && (
                  <p className="text-xs text-faint italic">{t("scenarios.noScenarioInFolder")}</p>
                )}
                {folderScenarios.map(s => (
                  renderScenarioCard(s)
                ))}
              </div>
            );
          })}

          {/* Épinglés (hors dossier) */}
          {userScenarios.filter(s => s.pinned && !s.folder_id && scenarioMatches(s)).length > 0 && (
            <div className="space-y-2">
              <h3 className="text-xs font-semibold text-gold-400 uppercase tracking-widest">{t("scenarios.pinned")}</h3>
              {userScenarios.filter(s => s.pinned && !s.folder_id && scenarioMatches(s)).map(s => (
                renderScenarioCard(s)
              ))}
            </div>
          )}

          {/* Recherches récentes (non épinglées, hors dossier) - historique de recherche,
              dédupliqué des scénarios sauvegardés (cf. recentScenarios). */}
          {recentScenarios.length > 0 && (
            <div className="space-y-2">
              <h3 className="text-xs font-semibold text-muted uppercase tracking-widest">{t("scenarios.recentSearches")}</h3>
              {recentScenarios.map(s => (
                renderScenarioCard(s)
              ))}
            </div>
          )}
        </div>
    </div>
  );
}
