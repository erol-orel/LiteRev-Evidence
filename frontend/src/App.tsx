import React, { Suspense, lazy, useEffect, useMemo, useRef, useState } from "react";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { useAction } from "./lib/useAction";
import { pipelineStepLabel } from "./lib/pipelineStep";
import { fetchActivity } from "./lib/api";
import type { ActivityItem, UnrankedScoring } from "./lib/api";
import { useI18n } from "./i18n/LanguageProvider";
import { stillKept, type Kept } from "./lib/keptFor";
import {
  Activity, BarChart2, BookOpen, Cloud, AlertTriangle, RotateCcw, PlayCircle, TrendingUp, X,
} from "lucide-react";
import {
  fetchDocumentDetail, fetchCorpusStats, getYearBounds, getReadableExcerpt,
  fetchFulltextStats, type CorpusStats,
  type DocumentDetailResponse, type FilterOptions, type FulltextStats,
  fetchSearchStrategy, type SearchStrategy, fetchSourceQueryPlanFor, type SourceQueryPlan,
  populateUserScenario, fetchSearchLimits, type SearchLimits, fetchUserScenarioPopulateStatus,
  fetchScenarioCorpus, type CorpusArticle, fetchUserScenarios, createUserScenario,
  deleteUserScenario, patchUserScenario, duplicateUserScenario, isKeptApart, startUserScenarioPipeline,
  fetchUserScenarioPipelineStatus, fetchFolders, createFolder, updateFolder, deleteFolder,
  assignScenarioToFolder, hasApiKey, invitationTokenFromHash, setApiKey, clearApiKey, ACCESS_KEY_REFUSED_EVENT, errorText,
  type UserScenario, type UserScenarioPipelineStatus, type ScenarioFolder, type SubQuery,
  previewSearchFacets, type FacetPreviewResponse, type ScenarioCorpus, ApiError,
} from "./lib/api";
import { pollDelay, pollJob, POLL_MAX_ERRORS, type PollHandle } from "./lib/poll";
import { latestOnly } from "./lib/latestOnly";
import { acceptProposal, keepEnteredQuery } from "./lib/queryProposal";
import { QUESTION_MIN_CHARS, useScoringQuestion } from "./lib/useScoringQuestion";
import { QueryProposal } from "./components/QueryProposal";
import { SourcePlanPanel } from "./components/SourcePlanPanel";
import { crossEncoderOnIn, waitsForRefinedRanking } from "./lib/crossEncoder";
import { unrankedWarning } from "./lib/unranked";
import { ThemeSwitch } from "./components/ThemeSwitch";
import { AdminMonitor } from "./components/AdminMonitor";
import {
  combinedQueryText, compactQueryText, looksBoolean, scenarioQueryText, searchQuestionText,
  yearBoundsFilter, yearRangeOf, yearSliderBounds,
} from "./lib/searchText";
import type { DetailView, SearchResult, SearchSort } from "./types/search";
import { AccessKeyScreen } from "./components/AccessKeyScreen";
import { InvitePage } from "./components/InvitePage";
import { AccessKeyButton } from "./components/AccessKeyButton";
import { forgetKeyAccess, loadKeyAccess, useHasPreview, useIsGuest, useIsReadOnly, useKeyAccess } from "./lib/access";
import { PREVIEW_FORECAST } from "./lib/preview";
import { Backdrop } from "./components/Backdrop";
import { moveFocusAmongTabs } from "./lib/a11y";
import { useEscape } from "./lib/useEscape";
import { type SavedSearch, type ScenarioListError, ScenariosView } from "./components/ScenariosView";
import { searchOptionFilters } from "./lib/searchOptions";
import { NewReviewWizard, type NewReviewDraft } from "./components/NewReviewWizard";
import { eligibilityPayload } from "./lib/eligibility";
import { readUrlParam, writeUrlParam } from "./lib/urlParams";
import { SearchProgress } from "./components/search/SearchProgress";
import { SearchResults } from "./components/search/SearchResults";
import { SubQueriesPanel } from "./components/search/SubQueriesPanel";

// Les cinq listes de filtres GESICA (type de source, maladie, type de scénario, zone,
// catégorie de preuve) ont été retirées de la page de recherche : elles filtraient des
// colonnes que le corpus construit en direct ne porte pas, n'étaient envoyées nulle part,
// et l'union des sources natives ne les aurait pas appliquées. Seules les années restent,
// et partent désormais avec la recherche (yearBoundsFilter).

// The pages a visitor of the search page may never open are loaded when first opened (audit
// A0-09, A9-22): the Library page, the field data, and, from the Scenarios page, the page of a
// scenario. The search page and the scenario list stay in the entry chunk. While a page loads,
// its place shows what the page itself shows while it reads its data.
const StatsView = lazy(() => import("./components/StatsView").then((m) => ({ default: m.StatsView })));
const TerrainView = lazy(() => import("./components/TerrainView").then((m) => ({ default: m.TerrainView })));
// The forecast workspace, behind the preview `forecast` (lib/preview.ts), and its light front
// door for the services (#ops): loaded only by the keys that open them.
const ForecastWorkspace = lazy(() => import("./components/forecast/ForecastWorkspace").then((m) => ({ default: m.ForecastWorkspace })));
const OperationsPage = lazy(() => import("./components/forecast/ForecastWorkspace").then((m) => ({ default: m.OperationsPage })));

const PAGE_SIZE = 20;
// Every search has sent `projectContext: "literev"` in its filters, the only value the screen
// could hold. The server reads no such key, but it builds the key of its source cache over the
// filters (`_source_query_hash`, api/pipeline.py): the field stays, so that a search finds
// the answers cached for the same search before.
const SEARCH_FILTERS = { projectContext: "literev" } as const;
// The header's activity is read every 5 s while something runs, every 30 s otherwise.
const ACTIVITY_BUSY_MS = 5000;
const ACTIVITY_IDLE_MS = 30_000;
// A scenario card follows its pipeline every 5 s (every 15 s after five minutes, `pollJob`).
const PIPELINE_POLL_MS = 5000;
// After the search, the list waits this long for the cross-encoder's order before it shows
// itself, and says the refined order is still coming (`followRerank`).
const RERANK_WAIT_MS = 80_000;
// Nombre d'articles téléchargés pour la page de résultats : les plus pertinents du
// corpus (ordre serveur). Le corpus complet reste consultable dans le scénario.
const SEARCH_TOP_N = 200;

// Le tri de la liste. Ceux par année sont faits par le SERVEUR, sur le corpus entier :
// trier dans le navigateur ne rangeait que les 200 articles téléchargés, les plus
// pertinents, si bien que « Année ↓ » montrait les plus récents de ces 200-là.
const serverSortOf = (s: SearchSort): "relevance" | "year_desc" | "year_asc" =>
  s === "year_desc" || s === "year_asc" ? s : "relevance";

// Une page du corpus d'un scénario, sous la forme de la liste de résultats : une seule
// conversion, pour les lectures pendant la construction comme pour un changement de tri.
function corpusToResults(corpus: ScenarioCorpus): SearchResult[] {
  return (corpus.articles || []).map((a: CorpusArticle) => ({
    id: `${a.id}-0`,
    documentId: a.id,
    chunkIndex: 0,
    content: a.abstract ?? '',
    title: a.title,
    abstract: a.abstract,
    source: a.source,
    year: a.year,
    url: a.url,
    highlight: (a.abstract ?? '').slice(0, 600),
    hasFulltext: a.has_fulltext,
    isNew: a.is_new ?? false,
    semanticScore: a.similarity_score ?? null,
    rerankScore: a.rerank_score ?? null,
    score: a.similarity_score ?? 0,
  }));
}

type AppTab = "search" | "scenarios" | "stats" | "terrain" | "forecast";
const APP_TABS: readonly AppTab[] = ["search", "scenarios", "stats", "terrain", "forecast"];

/** The forecast an #ops link names (`#ops` or `#ops=<id>`), or null when the hash is not one. */
function operationsHash(hash: string = globalThis.location?.hash ?? ""): { id: string | null } | null {
  const m = /^#ops(?:=([A-Za-z0-9_-]+))?$/.exec(hash || "");
  return m ? { id: m[1] ?? null } : null;
}

export default function App() {
  const { t, lang, setLang } = useI18n();
  // A key the server has said only reads may not start a search: the button says so rather
  // than answer with the refusal. Not before the server has answered.
  const searchReadOnly = useIsReadOnly();
  // A key made by an invitation works inside the reviews it was invited to: no search of its own.
  const searchGuest = useIsGuest();
  const [activeTab, setActiveTab] = useState<AppTab>(() => {
    // Un `?scenario=` entrant (email, lien partagé) implique l'onglet Scénarios : c'est
    // le seul où la page de détail est montée.
    if (readUrlParam("scenario")) return "scenarios";
    const t = readUrlParam("tab") as AppTab | null;
    return t && APP_TABS.includes(t) ? t : "search";
  });
  // L'onglet courant part dans l'URL : un rafraîchissement revient là où on était.
  // "search" est l'onglet par défaut, donc on RETIRE le paramètre plutôt que de l'écrire :
  // l'URL d'accueil reste propre et partageable.
  useEffect(() => {
    writeUrlParam("tab", activeTab === "search" ? null : activeTab);
  }, [activeTab]);

  // Clé d'écriture admin (X-API-Key). Saisie une fois, stockée en localStorage côté
  // navigateur - jamais dans le bundle public (cf. authHeaders dans lib/api).
  const [apiKeySet, setApiKeySet] = useState<boolean>(() => hasApiKey());
  // An invitation link opened in this tab (`#invite=...`): its page stands in front of the app,
  // with or without a key (api/members.py).
  const [inviteToken] = useState<string | null>(() => invitationTokenFromHash());
  // The services' front door (#ops), for any key a forecast is shared with; the workspace's tab,
  // for the keys trying the forecast.
  const [opsTarget] = useState(() => operationsHash());
  const forecastPreview = useHasPreview(PREVIEW_FORECAST);
  // Every API route needs a key since 31 October 2026, one per user (api/core.py,
  // `access_refusal`): a 401 from the API means the key is missing, wrong or revoked, and the
  // application shows the access key screen instead of pages it may not fill.
  const [accessRefused, setAccessRefused] = useState(false);
  useEffect(() => {
    const onRefused = () => setAccessRefused(true);
    globalThis.addEventListener(ACCESS_KEY_REFUSED_EVENT, onRefused);
    return () => globalThis.removeEventListener(ACCESS_KEY_REFUSED_EVENT, onRefused);
  }, []);
  // What the key may do (master, user, read-only), read once at start-up: every button that
  // writes reads the answer (lib/access.ts), and the header names the kind of key.
  useEffect(() => {
    if (apiKeySet) void loadKeyAccess();
  }, [apiKeySet]);
  // La vidéo de démonstration, ouverte depuis l'en-tête.
  const [showDemo, setShowDemo] = useState(false);
  // The length of the video being played, read from the file itself once it has loaded:
  // the title never announces a length the file does not have.
  const [demoMinutes, setDemoMinutes] = useState<number | null>(null);
  // Inside the app a key is always set (the access key screen stands in front otherwise): the
  // header's key button only removes it, and the screen then asks for one again.
  const handleRemoveApiKey = () => {
    if (!window.confirm(t("header.removeKeyConfirm"))) return;
    clearApiKey();
    forgetKeyAccess();
    setApiKeySet(false);
  };
  // Ticked by default (5 November 2026): unticked, a new search read only LiteRev's own
  // library and no database, without a word, and a systematic review needs the databases.
  // Unticking it stays possible, for a quick look in the library.
  const [includeLive, setIncludeLive] = useState(true);
  // Recherche sans préprints : enregistrée dans les filtres du scénario par le serveur.
  const [excludePreprints, setExcludePreprints] = useState(false);
  const [includeLibrary, setIncludeLibrary] = useState(false);
  const [epmcFullText, setEpmcFullText] = useState(false);
  // Une seule recherche, exhaustive : toutes les notices que chaque base apparie. Son
  // plafond par base et son budget de temps viennent de l'environnement du serveur (la
  // production met le plafond à 100 000) : l'écran les lit au lieu de les écrire. Les
  // défauts du serveur tant qu'il n'a pas répondu.
  const [searchLimits, setSearchLimits] = useState<SearchLimits>({
    per_source: 20000, ranked_per_source: 2000, budget_s: 2700,
  });
  // L'onglet Terrain, au choix du propriétaire (TERRAIN_TAB sur le serveur, décision 5 de
  // l'audit), lu dans la même réponse : montré sous son bandeau « données illustratives »,
  // ou retiré. Tant que le serveur n'a pas répondu, l'onglet n'est pas montré : un onglet
  // caché ne doit pas apparaître puis disparaître. Un serveur qui ne dit rien (plus ancien,
  // injoignable) le montre, avec son bandeau.
  const [terrainTab, setTerrainTab] = useState<"banner" | "hidden" | null>(null);
  // No call before a key is stored: the access key screen stands in front, and a keyless call
  // only answers 401 (the same holds for the activity and the year bounds below).
  useEffect(() => {
    if (!apiKeySet) return;
    let alive = true;
    fetchSearchLimits().then((l) => {
      if (!alive) return;
      if (l) setSearchLimits(l);
      const hidden = l?.terrain_tab === "hidden";
      setTerrainTab(hidden ? "hidden" : "banner");
      // A link to `?tab=terrain` on a server that hides the tab opens the search page.
      if (hidden) setActiveTab((tab) => (tab === "terrain" ? "search" : tab));
    });
    return () => { alive = false; };
  }, [apiKeySet]);
  // Its data are illustrative, and the master's demonstration: a user key, which comes for its
  // own reviews, is not shown the tab (decided on 9 December 2026, lot A of the walk-through).
  const keyAccess = useKeyAccess();
  const userKey = keyAccess.status === "known" && keyAccess.role === "user";
  const terrainShown = terrainTab === "banner" && !userKey;
  useEffect(() => {
    if (userKey) setActiveTab((tab) => (tab === "terrain" ? "search" : tab));
  }, [userKey]);
  // The library is the owner's (10 December 2026): its figures, its enrichment and its
  // maintenance are the whole server's, and a reviewer comes for its own reviews. Shown to the
  // master key only; a link to `?tab=stats` opens another key's home instead.
  const libraryShown = keyAccess.status === "known" && keyAccess.role === "master";
  const accessKnown = keyAccess.status === "known";
  useEffect(() => {
    if (accessKnown && !libraryShown) {
      setActiveTab((tab) => (tab === "stats" ? (userKey ? "scenarios" : "search") : tab));
    }
  }, [accessKnown, libraryShown, userKey]);
  // A user key comes for its reviews: it lands on « Mes revues », where « Nouvelle revue »
  // starts one (lot B of the walk-through), unless a link names a tab or a review. Once: a
  // user who then opens the search stays there.
  const landedRef = useRef(false);
  useEffect(() => {
    if (!userKey || landedRef.current) return;
    landedRef.current = true;
    if (!readUrlParam("tab") && !readUrlParam("scenario")) {
      setActiveTab((tab) => (tab === "search" ? "scenarios" : tab));
    }
  }, [userKey]);
  // L'interrupteur du cross-encoder, lu dans la même réponse (lib/crossEncoder.ts). Éteint,
  // la page ne dit rien d'un rerank : ni l'étape d'affinage, ni l'avis d'un classement
  // encore affiné, ni le score de rerank d'un article, même stocké avant l'extinction.
  const crossEncoderOn = crossEncoderOnIn(searchLimits);
  // Le même, lu à la fin d'une recherche : la fonction de recherche est une fermeture créée
  // au clic, peut-être avant que /search/limits ait répondu ; la référence porte la valeur
  // du dernier rendu, celle du serveur.
  const crossEncoderOnRef = useRef(crossEncoderOn);
  crossEncoderOnRef.current = crossEncoderOn;
  const [query, setQuery] = useState("");
  // Type de la requête principale : "auto" (détecté) par défaut, comme les sous-requêtes ;
  // cliquable pour forcer. Remplace l'ancien toggle mode (défaut "boolean") qui traitait
  // une requête principale naturelle comme un booléen brut.
  const [mainKindOverride, setMainKindOverride] = useState<SubQuery["kind"]>("auto");
  // Recherche multi-sous-requêtes (avancé) : requêtes ADDITIONNELLES combinées à
  // la requête principale ci-dessus. Vide = recherche mono-requête classique.
  const [extraQueries, setExtraQueries] = useState<SubQuery[]>([]);
  const [combinator, setCombinator] = useState<"union" | "intersection">("union");
  // Prévisualisation lexicale débouncée : compte d'articles par facette + total
  // union/intersection, calculé sur la bibliothèque locale AVANT la recherche.
  const [facetPreview, setFacetPreview] = useState<FacetPreviewResponse | null>(null);
  const [facetPreviewLoading, setFacetPreviewLoading] = useState(false);
  const [yearRange, setYearRange] = useState<[number, number]>([
    1990,
    new Date().getFullYear(),
  ]);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [loading, setLoading] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedResult, setSelectedResult] = useState<SearchResult | null>(null);
  const [selectedDocument, setSelectedDocument] = useState<DocumentDetailResponse | null>(null);
  const [filterOptions, setFilterOptions] = useState<FilterOptions | null>(null);
  const [page, setPage] = useState(1);
  const [corpusStats, setCorpusStats] = useState<CorpusStats | null>(null);
  const [fulltextStats, setFulltextStats] = useState<FulltextStats | null>(null);
  // When the Stats tab last asked for its payloads, and in which language: shown
  // again within the minute, they are not asked again (lib/keptFor.ts).
  const statsKeptRef = useRef<Kept | null>(null);
  const [loadingScenarios, setLoadingScenarios] = useState(false);
  // Whether the list has been read once: after that, it stays on screen while it is read again.
  const [scenariosLoaded, setScenariosLoaded] = useState(false);
  // The latest read of the list: an earlier one answering last does not write over it.
  const scenariosSeq = useRef(0);
  const [scenariosError, setScenariosError] = useState<ScenarioListError | null>(null);
  const [savedSearches, setSavedSearches] = useState<SavedSearch[]>([]);
  const [userScenarios, setUserScenarios] = useState<UserScenario[]>([]);
  const [saveSearchName, setSaveSearchName] = useState("");
  const [showSaveDialog, setShowSaveDialog] = useState(false);
  // The creation of a review in three screens (components/NewReviewWizard.tsx).
  const [showNewReview, setShowNewReview] = useState(false);
  const [pipelineStatuses, setPipelineStatuses] = useState<Record<string, UserScenarioPipelineStatus>>({});
  const pipelinePollRef = useRef<Record<string, PollHandle<UserScenarioPipelineStatus>>>({});
  // The detail request the panel waits for: the answer to any other (an article clicked
  // before, the automatic load of the first result) is dropped when it lands last.
  const [detailRequest] = useState(latestOnly);

  // ── Activité globale : recherches / pipelines en cours, visibles sur TOUTES les pages ──
  // Une recherche continue côté serveur quand on change d'onglet ; sans cet indicateur
  // elle « disparaissait », et, non épinglée, on ne savait plus où la retrouver. Le
  // serveur (/activity) liste ce qui tourne ; on le sonde toutes les 5 s tant qu'il y a
  // de l'activité, toutes les 30 s sinon, et immédiatement quand une recherche démarre
  // ici (currentSearchSid). Quand un élément disparaît de la liste, il vient de se
  // terminer : on le signale avec son compte final et on recharge la liste.
  // Not while the tab is hidden: a tab left open in the background read /activity every
  // 30 s for nobody (audit A9-25). It reads again as soon as it is shown.
  const [activity, setActivity] = useState<ActivityItem[]>([]);
  const [finishedActivity, setFinishedActivity] = useState<ActivityItem[]>([]);
  const [currentSearchSid, setCurrentSearchSid] = useState<string | null>(null);
  const [requestedScenarioId, setRequestedScenarioId] = useState<string | null>(
    () => readUrlParam("scenario"));
  const activityRef = useRef<ActivityItem[]>([]);
  useEffect(() => {
    if (!apiKeySet) return;
    let alive = true;
    const job = pollJob({
      intervalMs: ACTIVITY_IDLE_MS, firstDelayMs: 0, pauseWhileHidden: true,
      // It follows the server for as long as the page is open: an API restarting during a
      // deploy does not end it.
      maxErrors: Infinity,
      running: () => true,
      delayAfter: (a) => ((a?.running ?? []).length > 0 ? ACTIVITY_BUSY_MS : ACTIVITY_IDLE_MS),
      read: fetchActivity,
      onStatus: (a) => {
        const now = a.running ?? [];
        const nowIds = new Set(now.map((x) => x.scenario_id));
        const ended = activityRef.current.filter((x) => !nowIds.has(x.scenario_id));
        if (ended.length > 0) {
          fetchUserScenarios()
            .then((data) => {
              if (!alive) return;
              setUserScenarios(data);
              const counts = new Map(data.map((u) => [u.id, u.articleCount]));
              setFinishedActivity((prev) => [
                ...ended.map((e) => ({ ...e, article_count: counts.get(e.scenario_id) ?? e.article_count })),
                ...prev.filter((p) => !ended.some((e) => e.scenario_id === p.scenario_id)),
              ].slice(0, 5));
            })
            .catch(() => { if (alive) setFinishedActivity((prev) => [...ended, ...prev].slice(0, 5)); });
        }
        activityRef.current = now;
        setActivity(now);
      },
    });
    return () => { alive = false; job.cancel(); };
  }, [currentSearchSid, apiKeySet]);
  const openActivity = (a: ActivityItem) => {
    // La recherche lancée depuis cette session a ses résultats sur l'onglet Recherche ;
    // toute autre activité s'ouvre sur la page de son scénario (bannière de progression).
    if (a.scenario_id === currentSearchSid) { setActiveTab("search"); return; }
    setRequestedScenarioId(a.scenario_id);
    setActiveTab("scenarios");
  };
  // Jeton de recherche ACTIVE : incrémenté à chaque handleSearch. La boucle de sondage
  // (jusqu'à 15 min) continuait en arrière-plan après setLoading(false) ; si l'utilisateur
  // relançait une recherche, l'ancienne boucle écrasait les résultats de la nouvelle.
  // On compare ce jeton pour abandonner toute écriture d'état d'une recherche périmée.
  const activeSearchRef = useRef(0);
  // The search whose start (translation, then the scenario it creates) is still pending.
  // A second Enter in that time created a second scenario for the same query: the button
  // was disabled, the input was not. Cleared once the scenario exists.
  const startingSearchRef = useRef<number | null>(null);
  // A replayed search: bumped once its query is in the state, and run on the next render.
  const [replayNonce, setReplayNonce] = useState(0);
  const [searchSourceBreakdown, setSearchSourceBreakdown] = useState<Record<string, number> | null>(null);
  const [searchTotalMatching, setSearchTotalMatching] = useState<number | null>(null);
  // Les pertinents du corpus (au-dessus du seuil ou inclus à la main) : ce que lisent
  // les analyses. Le titre disait « N documents pertinents » du corpus ENTIER.
  const [searchRelevantCount, setSearchRelevantCount] = useState<number | null>(null);
  // La page a cessé de suivre la construction sans qu'elle soit finie (contact perdu,
  // ou le serveur ne la connaît plus) : on le dit, au lieu de figer un compte partiel.
  const [searchStillRunning, setSearchStillRunning] = useState<string | null>(null);
  // Le rerank, attendu un temps avant l'affichage, tournait encore : l'ordre affiché est
  // provisoire, puis le classement affiné est prêt à être relu.
  const [searchRerank, setSearchRerank] = useState<"running" | "ready" | "lost" | null>(null);
  const rerankFollowRef = useRef<{ cancel: () => void } | null>(null);
  const [searchFulltextDocs, setSearchFulltextDocs] = useState<number | null>(null);
  const [searchAbstractDocs, setSearchAbstractDocs] = useState<number | null>(null);
  const [searchLiveNewCount, setSearchLiveNewCount] = useState<number | null>(null);
  const [searchScoreType, setSearchScoreType] = useState<string | null>(null);
  // Requête booléenne (mode booléen) : affichée à l'utilisateur et utilisée comme
  // base du corpus (même requête → compteur == taille du corpus).
  const [booleanStrategy, setBooleanStrategy] = useState<SearchStrategy | null>(null);
  const [translatingQuery, setTranslatingQuery] = useState(false);
  // Ce que chaque base recevra de cette requête, dit AVANT de lancer la recherche et non
  // après coup dans les notes PRISMA : une base qui refusait la requête n'apparaissait
  // jusqu'ici qu'« en échec ». Fonction pure côté serveur, aucun appel réseau.
  const [sourcePlan, setSourcePlan] = useState<SourceQueryPlan | null>(null);
  // La question sur laquelle les deux scores de pertinence jugeront le corpus. Ni le
  // plongement ni le cross-encoder ne lisent une stratégie booléenne : ils comparent un
  // article à une QUESTION. Elle est donc PROPOSÉE ici, pendant que la stratégie est
  // encore modifiable, elle part avec le scénario, et l'onglet Stratégie la rouvre ensuite.
  // Asked when the reviewer leaves the query field, or at launch: once per text, never
  // without a key (lib/useScoringQuestion.ts).
  const {
    question: scoringQuestion, loading: scoringQuestionLoading, byReviewer: questionByReviewer,
    ask: askScoringQuestion, forLaunch: questionForLaunch, keep: keepScoringQuestion,
    queryChanged: scoringQueryChanged,
  } = useScoringQuestion();
  const [questionEditing, setQuestionEditing] = useState(false);
  const [questionDraft, setQuestionDraft] = useState("");
  // Une correction PROPOSÉE pour la requête saisie (parenthèses ou guillemets déséquilibrés,
  // opérateurs sans sens...) : affichée, et la recherche attend le choix de l'utilisateur.
  // Rien ne change sans son accord ; « garder ma requête » la lance telle que saisie.
  const [pendingProposal, setPendingProposal] = useState<SearchStrategy | null>(null);
  const proposalChoiceRef = useRef<((choice: "accept" | "keep" | "superseded") => void) | null>(null);
  const askAboutProposal = (strategy: SearchStrategy) =>
    new Promise<"accept" | "keep" | "superseded">((resolve) => {
      proposalChoiceRef.current?.("superseded");
      proposalChoiceRef.current = (choice) => {
        proposalChoiceRef.current = null;
        setPendingProposal(null);
        resolve(choice);
      };
      setPendingProposal(strategy);
    });
  // Le plan par source de la requête SAISIE, pendant qu'elle est encore modifiable : en
  // mode booléen la requête saisie EST celle qui partira, donc le plan est exact. Court
  // délai pour ne pas appeler à chaque frappe ; en langage naturel il n'y a pas encore de
  // requête booléenne à planifier, et le plan du scénario le dira après.
  // The text the scoring question is asked of: every facet on screen with its operator, not
  // the first one alone (lib/searchText.ts, searchQuestionText).
  const questionText = useMemo(() => searchQuestionText(query, extraQueries, combinator),
    [query, extraQueries, combinator]);
  useEffect(() => {
    // The scoring question of an older text is no longer asked; it is asked again when the
    // field is left, or at launch.
    scoringQueryChanged(questionText);
  }, [questionText, scoringQueryChanged]);
  useEffect(() => {
    const q = query.trim();
    if (q.length < QUESTION_MIN_CHARS) { setSourcePlan(null); return; }
    let alive = true;
    const timer = window.setTimeout(() => {
      fetchSourceQueryPlanFor(q)
        .then(p => { if (alive) setSourcePlan(p); })
        .catch(() => { if (alive) setSourcePlan(null); });
    }, 700);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [query]);
  // Panneau de progression pendant la recherche (~30 s avec les APIs en direct) :
  // informe l'utilisateur de l'étape en cours pour qu'il patiente sereinement.
  const [searchPhase, setSearchPhase] = useState<'idle' | 'translating' | 'searching'>('idle');
  const [searchElapsed, setSearchElapsed] = useState(0);
  // Affichage local-first : les résultats de la base locale apparaissent
  // immédiatement ; `liveRefreshing` indique qu'un travail de fond (sources en
  // direct OU reranking) se poursuit et que la liste se rafraîchit toute seule.
  const [liveRefreshing, setLiveRefreshing] = useState(false);
  const [refreshLabel, setRefreshLabel] = useState<string | null>(null);
  // Phase RÉELLE du backend (renvoyée par /populate/status), pour piloter le
  // panneau de progression au lieu d'un minuteur approximatif côté client.
  const [searchBackendPhase, setSearchBackendPhase] =
    useState<'local' | 'federation' | 'scoring' | 'done' | null>(null);
  // Compteurs live par source pendant la fédération (depuis /populate/status),
  // affichés sur la page d'attente, + étape finale "Affinage (rerank)".
  const [searchSourceProgress, setSearchSourceProgress] = useState<Record<string, number> | null>(null);
  // Sources rejouées depuis le cache de la dernière recherche identique : explique
  // pourquoi une relance prend quelques secondes au lieu de la fédération complète.
  const [searchCachedSources, setSearchCachedSources] = useState<string[] | null>(null);
  // Corpus construit mais NON CLASSÉ (le scoring sémantique n'a produit aucun score : le
  // plafond quotidien de dépense, une pause, une clé absente...). Ce n'est pas un échec de
  // la recherche : les articles sont là et s'affichent, mais leur ORDRE et le seuil de
  // similarité ne veulent rien dire, et l'interface doit le dire, avec la cause que le
  // serveur nomme (lib/unranked.ts), au lieu de les présenter comme classés par pertinence.
  const [searchUnranked, setSearchUnranked] = useState<string | null>(null);
  const [searchFinalizing, setSearchFinalizing] = useState(false);
  const [folders, setFolders] = useState<ScenarioFolder[]>([]);
  // Tri par défaut = pertinence (le score est désormais calculé pour TOUS les
  // documents affichés, la recherche attendant la fin du scoring). "relevance" =
  // rerank Cohere quand présent, sinon score sémantique (cosinus).
  const [sortBy, setSortBy] = useState<SearchSort>("relevance");
  // Le tri en cours, lu par les lectures du corpus pendant la construction ; et celui des
  // articles téléchargés, pour ne relire que quand le tri du serveur change.
  const sortByRef = useRef<SearchSort>(sortBy);
  sortByRef.current = sortBy;
  const loadedSortRef = useRef<"relevance" | "year_desc" | "year_asc">("relevance");


  // Les bornes du curseur Années : deux entiers, lus une fois (/corpus/year-bounds). Ils
  // venaient de /filters-options, sept balayages de la bibliothèque à chaque ouverture de
  // page pour sept listes dont six ne servaient à rien (audit A0-03).
  useEffect(() => {
    if (!apiKeySet) return;
    getYearBounds()
      .then((opts) => {
        setFilterOptions(opts);
        const b = yearSliderBounds(opts.year);
        setYearRange([b.min, b.max]);
      })
      .catch((err) => console.error(err));
  }, [apiKeySet]);

  // Nettoyage au démontage : stopper tous les pollings de pipeline encore actifs.
  // Sans cela, ils continuent d'émettre des requêtes et de tenter des setState sur
  // un arbre démonté (fuite mémoire + avertissements React). On lit .current dans
  // le cleanup à dessein, pour stopper les intervalles RÉELLEMENT en cours.
  useEffect(() => {
    return () => {
      Object.values(pipelinePollRef.current).forEach((job) => job.cancel());
      pipelinePollRef.current = {};
    };
  }, []);

  // Le suivi du rerank s'arrête avec la page.
  useEffect(() => () => rerankFollowRef.current?.cancel(), []);

  // Relire les SEARCH_TOP_N premiers articles du corpus affiché, dans l'ordre choisi.
  // Écrit seulement si aucune recherche n'a démarré entre-temps.
  async function reloadSearchTop(sid: string): Promise<void> {
    const token = activeSearchRef.current;
    const sort = serverSortOf(sortByRef.current);
    const corpus = await fetchScenarioCorpus(sid, { limit: SEARCH_TOP_N, abstractChars: 600, sort });
    if (activeSearchRef.current !== token) return;
    setResults(corpusToResults(corpus));
    setSearchTotalMatching(corpus.total);
    setSearchRelevantCount(corpus.relevant ?? null);
    loadedSortRef.current = sort;
  }

  // Le rerank qui tournait encore à l'affichage : suivi sans plafond, puis l'ordre affiné
  // est PROPOSÉ (bouton), pas imposé : la liste ne se réordonne pas sous les yeux.
  function followRerank(sid: string, mySearch: number) {
    rerankFollowRef.current?.cancel();
    setSearchRerank("running");
    const job = pollJob({
      intervalMs: 5000,
      read: () => fetchUserScenarioPopulateStatus(sid),
      running: (st) => st.rerank_status === "running",
    });
    rerankFollowRef.current = job;
    job.promise.then((out) => {
      if (out.kind === "cancelled" || activeSearchRef.current !== mySearch) return;
      setSearchRerank(out.kind === "done" ? "ready" : "lost");
    });
  }

  // Un tri par année demandé sur un corpus plus grand que la liste : le serveur relit les
  // 200 premiers dans cet ordre (le navigateur ne trierait que ceux qu'il a déjà).
  useEffect(() => {
    if (!currentSearchSid || loading) return;
    const sort = serverSortOf(sortBy);
    if (loadedSortRef.current === sort) return;
    if ((searchTotalMatching ?? 0) <= results.length) { loadedSortRef.current = sort; return; }
    reloadSearchTop(currentSearchSid).catch(() => { /* la liste reste triée dans le navigateur */ });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sortBy, currentSearchSid, loading]);

  // Compteur de secondes écoulées pendant une recherche (panneau de progression).
  useEffect(() => {
    if (searchPhase === 'idle') return;
    setSearchElapsed(0);
    const t = setInterval(() => setSearchElapsed((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [searchPhase]);

  useEffect(() => {
    if (activeTab === "stats" && libraryShown && !stillKept(statsKeptRef.current, lang, Date.now())) {
      const kept: Kept = { at: Date.now(), key: lang };
      statsKeptRef.current = kept;
      // A read that failed is not kept: the next activation asks everything again.
      const failed = (e: unknown) => {
        console.error(e);
        if (statsKeptRef.current === kept) statsKeptRef.current = null;
      };
      fetchCorpusStats().then(setCorpusStats).catch(failed);
      fetchFulltextStats().then(setFulltextStats).catch(failed);
      // Scénarios nécessaires au compteur "Scénarios" + "Par scénario" du tableau
      // de bord (sinon ils ne sont chargés que sur l'onglet Scénarios → 0).
      fetchUserScenarios().then(setUserScenarios).catch(failed);
    }
    if (activeTab === "scenarios") {
      const mine = ++scenariosSeq.current;
      setLoadingScenarios(true);
      // Two reads; the one that failed is named, with its route. The error said
      // "Error: ..." and pointed at one route whichever one it was.
      const named = <T,>(read: Promise<T>, what: string, path: string): Promise<T> =>
        read.catch((e: unknown) => {
          throw { what, path, message: errorText(e) } satisfies ScenarioListError;
        });
      Promise.all([
        named(fetchUserScenarios(), t("scenarios.loadWhatUser"), "/api/user-scenarios"),
        named(fetchFolders(), t("scenarios.loadWhatFolders"), "/api/user-scenario-folders"),
      ])
        .then(([user, foldersData]) => {
          if (scenariosSeq.current !== mine) return;
          setScenariosError(null);
          setScenariosLoaded(true);
          setUserScenarios(user);
          setFolders(foldersData);
          // Pipelines déjà en cours (lancés avant un rechargement de page, ou depuis
          // l'API) : suivre leur avancement pour que la carte le dise, et rafraîchir
          // la liste à la fin - sinon article_count restait à sa valeur provisoire.
          user
            .filter(u => u.pipeline_status === 'running' || u.pipeline_status === 'starting')
            .forEach(u => { if (!pipelinePollRef.current[u.id]) _pollPipelineStatus(u.id); });
          // Synchroniser savedSearches avec les user_scenarios backend
          setSavedSearches(user.map(u => ({
            id: u.id,
            query: u.query,
            mode: u.mode,
            timestamp: u.created_at ? new Date(u.created_at).getTime() : Date.now(),
            resultCount: u.result_count ?? 0,
            name: u.title !== u.query ? u.title : undefined,
            pinned: u.pinned,
            subQueries: u.sub_queries ?? null,
            combinator: u.combinator ?? null,
            excludePreprints: u.filters?.exclude_preprints === true,
          })));
          setLoadingScenarios(false);
        })
        .catch((err: ScenarioListError) => {
          if (scenariosSeq.current !== mine) return;
          setScenariosError(err);
          setLoadingScenarios(false);
        });
    }
    // `lang` : les chiffres de l'onglet Stats sont gardés par langue (lib/keptFor.ts).
  }, [activeTab, lang, t, libraryShown]);

  // Deduplicate to ONE entry per document (keep the highest-scoring chunk per doc).
  // The backend returns one row per chunk; multiple chunks from the same document
  // must not produce multiple paginated entries - that causes the same paper to
  // appear on multiple pages and makes the page count meaningless.
  const dedupedResults = useMemo(() => {
    const byDoc = new Map<number, SearchResult>();
    for (const r of results) {
      const prev = byDoc.get(r.documentId);
      if (!prev || (r.score ?? 0) > (prev.score ?? 0)) {
        byDoc.set(r.documentId, r);
      }
    }
    const deduped = Array.from(byDoc.values());
    return deduped.sort((a, b) => {
      if (sortBy === "year_desc" || sortBy === "year_asc") {
        // Comme le serveur : sans année en dernier dans les deux sens (NULLS LAST), et à
        // année égale l'ordre reçu, celui de la pertinence (le tri est stable).
        if (a.year == null || b.year == null) return a.year == null ? (b.year == null ? 0 : 1) : -1;
        return sortBy === "year_desc" ? b.year - a.year : a.year - b.year;
      }
      if (sortBy === "semantic") return (b.semanticScore ?? 0) - (a.semanticScore ?? 0);
      if (sortBy === "lexical") return (b.lexicalScore ?? 0) - (a.lexicalScore ?? 0);
      // "relevance" (défaut) = MÊME ordre de pertinence que le backend : rerank
      // Cohere quand présent (sous-ensemble pertinent), sinon cosinus. On TIERE
      // (rerankés d'abord) pour ne pas mélanger deux échelles de score distinctes.
      // Le cross-encoder éteint, le serveur n'ordonne plus sur le rerank
      // (scenario_store.relevance_order_sql) : la liste non plus.
      const aHas = crossEncoderOn && a.rerankScore != null, bHas = crossEncoderOn && b.rerankScore != null;
      if (aHas !== bHas) return aHas ? -1 : 1;
      if (aHas && bHas && a.rerankScore !== b.rerankScore) return (b.rerankScore as number) - (a.rerankScore as number);
      return (b.semanticScore ?? 0) - (a.semanticScore ?? 0);
    });
  }, [results, sortBy, crossEncoderOn]);

  const uniqueDocCount = dedupedResults.length;

  const totalPages = Math.max(1, Math.ceil(dedupedResults.length / PAGE_SIZE));

  const pagedResults = useMemo(() => {
    const start = (page - 1) * PAGE_SIZE;
    return dedupedResults.slice(start, start + PAGE_SIZE);
  }, [dedupedResults, page]);

  async function loadDocumentDetail(result: SearchResult) {
    setSelectedResult(result);
    setSelectedDocument(null);
    setDetailLoading(true);
    const mine = detailRequest.begin();
    try {
      const detail = await fetchDocumentDetail(result.documentId);
      // Another article was selected meanwhile: its metadata must not show under this one.
      if (mine()) setSelectedDocument(detail);
    } catch (err) {
      console.error(err);
    } finally {
      if (mine()) setDetailLoading(false);
    }
  }

  // Construit la liste de sous-requêtes effective : la requête principale (langage
  // naturel) suivie des sous-requêtes additionnelles non vides. Renvoie null s'il
  // n'y a pas au moins une sous-requête additionnelle → recherche mono-requête.
  // `mainText` : la requête principale réellement utilisée, quand elle n'est plus celle de
  // l'état (une correction proposée vient d'être acceptée).
  function buildSubQueries(mainText?: string): SubQuery[] | null {
    const main = (mainText ?? query).trim();
    const extra = extraQueries
      .map((q) => ({ kind: q.kind, text: q.text.trim(), ...(q.op ? { op: q.op } : {}) }))
      .filter((q) => q.text);
    if (!extra.length || !main) return null;
    // La requête principale est une FACETTE à part entière : son type est AUTO-DÉTECTÉ
    // (comme les sous-requêtes), et NON imposé par le toggle `mode` (défaut "boolean").
    // Sinon une requête principale en langage naturel était traitée comme un BOOLÉEN
    // BRUT (0 résultat), alors que la même sous-requête, elle, était détectée "natural"
    // puis TRADUITE → même texte, comptes divergents (0 vs 53).
    const mainKind: SubQuery["kind"] =
      mainKindOverride === "boolean" || mainKindOverride === "natural"
        ? mainKindOverride
        : (looksBoolean(main) ? "boolean" : "natural");
    return [{ kind: mainKind, text: main }, ...extra];
  }

  // Prévisualisation débouncée : dès qu'il y a des sous-requêtes, on affiche le compte
  // lexical par facette + le total union/intersection (bibliothèque locale). Purement
  // lexical (aucun score sémantique/Cohere) - la recherche en direct enrichit ensuite.
  useEffect(() => {
    const sub = buildSubQueries();
    if (!sub) { setFacetPreview(null); setFacetPreviewLoading(false); return; }
    let cancelled = false;
    setFacetPreviewLoading(true);
    const handle = setTimeout(() => {
      // Les bornes d'années aussi : la recherche les applique à la même correspondance.
      previewSearchFacets(sub, combinator, { ...SEARCH_FILTERS, ...yearBoundsFilter(yearRange, filterOptions?.year) })
        .then((res) => { if (!cancelled) setFacetPreview(res); })
        .catch(() => { if (!cancelled) setFacetPreview(null); })
        .finally(() => { if (!cancelled) setFacetPreviewLoading(false); });
    }, 700);
    return () => { cancelled = true; clearTimeout(handle); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, extraQueries, combinator, yearRange, filterOptions]);

  // A replayed search runs on the render that holds its query (handleReplaySearch).
  useEffect(() => {
    if (replayNonce > 0) void handleSearch();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [replayNonce]);

  async function handleSearch() {
    if (!query.trim()) return;
    // Re-entry: the start of the previous search is still pending, one scenario for one
    // query. A correction proposed to it, still unanswered, is the exception: a new search
    // is how one leaves it, as before.
    if (startingSearchRef.current !== null && !proposalChoiceRef.current) return;
    // Une correction proposée à la recherche précédente n'attend plus de réponse.
    proposalChoiceRef.current?.("superseded");
    const mySearch = ++activeSearchRef.current;   // supersède toute recherche précédente
    startingSearchRef.current = mySearch;
    setLoading(true);
    setError(null);
    setSearchUnranked(null);      // l'avertissement décrit le corpus précédent
    setSearchStillRunning(null);  // idem
    setSearchRelevantCount(null);
    rerankFollowRef.current?.cancel();
    setSearchRerank(null);
    setPage(1);
    setSelectedResult(null);
    setSelectedDocument(null);
    detailRequest.reset();
    setDetailLoading(false);
    try {
      // Mode booléen : on traduit d'abord la requête en langage naturel en une
      // requête booléenne. C'est CETTE requête qui définit le corpus, donc on la
      // recherche ET on la persiste sur le scénario → le compteur affiché ==
      // la taille du corpus (même requête booléenne des deux côtés).
      // Une stratégie booléenne saisie est gardée TELLE QUELLE, et vérifiée : la requête
      // utilisée est celle saisie, ou la correction proposée si l'utilisateur l'accepte.
      let usedQuery = query.trim();
      let strategy: SearchStrategy | null = null;
      // The scoring question of this very text, asked now when it was not asked on leaving
      // the field, while the strategy is translated: it travels with the scenario.
      const launchQuestion = questionForLaunch(searchQuestionText(usedQuery, extraQueries, combinator));
      setSearchPhase('translating');
      setTranslatingQuery(true);
      try {
        strategy = await fetchSearchStrategy(usedQuery);
        setBooleanStrategy(strategy);
      } catch (e) {
        console.warn("Boolean translation failed, using raw query:", e);
        setBooleanStrategy(null);
      } finally {
        setTranslatingQuery(false);
      }
      // Une erreur réelle dans la requête : une correction PROPOSÉE, et la recherche
      // attend le choix. Jamais de réécriture silencieuse.
      if (strategy?.proposed_query) {
        const choice = await askAboutProposal(strategy);
        if (choice === "superseded" || activeSearchRef.current !== mySearch) return;
        if (choice === "accept") {
          strategy = acceptProposal(strategy);
          usedQuery = strategy.general;
          setQuery(usedQuery);
        } else {
          strategy = keepEnteredQuery(strategy);
        }
        setBooleanStrategy(strategy);
      }
      setSearchPhase('searching');
      // ── LA recherche CONSTRUIT le corpus, puis l'affiche ─────────────────────
      // Le nombre affiché == la taille du corpus du scénario (même opération, même
      // helper booléen). On crée le scénario, on construit le corpus (requête
      // booléenne sur base locale ∪ sources live, toujours exhaustive), puis on lit le
      // corpus et on l'affiche. Plus de "preview" divergente.
      const launched = await launchQuestion;
      if (activeSearchRef.current !== mySearch) return;
      const _sub = buildSubQueries(usedQuery);
      const newScenario = await createUserScenario({
        // Nom par défaut = l'expression COMPLÈTE (facettes + ET/OU), pas seulement
        // la requête principale, chaque facette raccourcie pour qu'elles se lisent toutes.
        name: compactQueryText({ query: usedQuery, sub_queries: _sub, combinator }),
        query: usedQuery,
        mode: "boolean",
        filters: { ...SEARCH_FILTERS, ...searchOptionFilters({ excludePreprints, includeLibrary, epmcFullText }), ...yearBoundsFilter(yearRange, filterOptions?.year) },
        result_count: 0,
        pinned: false,
        search_strategy: strategy ?? undefined,
        // La question LUE à l'écran part avec le scénario : ce sur quoi les scores
        // jugeront est ce que l'utilisateur a vu, et a pu réécrire, avant de chercher.
        ...(launched ? { scoring_question: launched.question, scoring_question_by: launched.by } : {}),
        ...(_sub ? { sub_queries: _sub, combinator } : {}),
      });
      const sid = newScenario.id;
      setCurrentSearchSid(sid);   // → indicateur global (« Voir les résultats » revient ici)
      // Le choix part AUSSI avec la recherche : un scénario épinglé de même requête est
      // renvoyé tel quel à la création, filtres compris, et serait sinon relancé sans lui.
      // Pas de plafond envoyé : le serveur applique le sien.
      await populateUserScenario(sid, { includeLive, excludePreprints, includeLibrary, epmcFullText });
      // The scenario exists and its build has started: a new search may now supersede it.
      if (startingSearchRef.current === mySearch) startingSearchRef.current = null;
      // ── CONSTRUCTION COMPLÈTE PUIS AFFICHAGE ─────────────────────────────────
      // On construit tout le corpus (base locale ∪ sources en direct), on le score,
      // puis on l'affiche EN UNE FOIS. `renderCorpus` lit le corpus FINAL ; il
      // n'est appelé qu'à la toute fin (plus de lecture à chaque tour de boucle,
      // plus d'affichage "local-first" qui montrait des compteurs intermédiaires).
      let lastTotal = 0;
      let firstDetailLoaded = false;
      const renderCorpus = async () => {
        if (activeSearchRef.current !== mySearch) return 0;   // recherche périmée → ne rien écrire
        // Seuls les SEARCH_TOP_N articles les plus pertinents sont téléchargés (le
        // serveur trie par pertinence : seuil, rerank, cosinus) ; le compteur affiché
        // reste la taille TOTALE du corpus (corpus.total). Résumés tronqués à 600
        // caractères : la liste n'affiche qu'un extrait et le panneau de détail relit
        // le résumé complet via /documents/{id}. Avant : 10 000 articles entiers (27 Mo).
        // Dans l'ordre choisi : un tri par année est fait par le serveur, sur tout le corpus.
        const sort = serverSortOf(sortByRef.current);
        const corpus = await fetchScenarioCorpus(sid, { limit: SEARCH_TOP_N, abstractChars: 600, sort });
        if (activeSearchRef.current !== mySearch) return 0;   // supersédée pendant le fetch
        const corpusResults = corpusToResults(corpus);
        setResults(corpusResults);
        loadedSortRef.current = sort;
        setSearchTotalMatching(corpus.total);   // == taille du corpus
        setSearchRelevantCount(corpus.relevant ?? null);
        // Répartition par source (base locale vs API en direct), nouvelles
        // références live, et texte intégral vs résumé seul - lus depuis le corpus.
        setSearchSourceBreakdown(corpus.source_breakdown ?? null);
        setSearchLiveNewCount(corpus.newly_fetched ?? 0);
        setSearchFulltextDocs(corpus.docs_with_fulltext ?? null);
        setSearchAbstractDocs(corpus.docs_abstract_only ?? null);
        // Le score sémantique (cosinus) est calculé pour tous les documents → on
        // l'affiche. Son infobulle ne parle du rerank que s'il est allumé
        // (searchScoreTooltip).
        setSearchScoreType('semantic');
        lastTotal = corpus.total;
        const first = corpusResults[0] ?? null;
        if (first && !firstDetailLoaded) {
          firstDetailLoaded = true;
          loadDocumentDetail(first).catch(() => { /* non bloquant */ });
        }
        return corpusResults.length;
      };
      // ── ATTENDRE LA FIN COMPLÈTE AVANT D'AFFICHER ────────────────────────────
      // Plus d'affichage local-first : on garde la page d'attente informative tant
      // que la récupération (base locale + sources en direct) ET le scoring ne sont
      // pas terminés. On sonde la phase RÉELLE du backend (local → federation →
      // scoring → done) et les compteurs par source, sans rien afficher encore.
      let reachedDone = false;
      let shownResults = false;
      // Affichage PROGRESSIF : le corpus se remplit EN DIRECT pendant la fédération
      // (liens incrémentaux des sources booléennes-natives). On montre les résultats dès
      // qu'ils arrivent et on rafraîchit le compteur, au lieu d'un écran d'attente figé
      // jusqu'à la fin (~10 min avec CORE/Crossref), et on va jusqu'au statut 'done' RÉEL
      // pour se figer sur le compteur FINAL.
      // SANS PLAFOND : tant que le serveur dit que la construction tourne, on la suit.
      // L'ancien plafond (450 × 2 s = 15 min) figeait un compte partiel, présenté comme
      // final, pendant que le serveur continuait. Toutes les 2 s, toutes les 15 s après
      // 5 minutes. Une erreur de lecture passagère ne l'arrête pas (un redémarrage de
      // l'API pendant un déploiement en produit une minute) : seules des erreurs de suite
      // pendant plus de deux minutes le font, et la page dit alors que la construction
      // continue sur le serveur.
      const t0 = Date.now();
      let lastRender = t0;
      let readErrors = 0;
      let failingSince: number | null = null;
      let unknownSince: number | null = null;
      let stopped: "lost" | "unknown" | null = null;
      for (;;) {
        if (activeSearchRef.current !== mySearch) return;   // une recherche plus récente a démarré → on abandonne
        let status = 'pending';
        let phase: 'local' | 'federation' | 'scoring' | 'done' | null = null;
        let scoring: UnrankedScoring | null = null;
        try {
          const st = await fetchUserScenarioPopulateStatus(sid);
          status = st.status;
          phase = st.phase ?? null;
          scoring = st.scoring ?? null;
          if (st.sources) setSearchSourceProgress(st.sources);
          if (st.cached_sources?.length) setSearchCachedSources(st.cached_sources);
          readErrors = 0;
          failingSince = null;
        } catch {
          readErrors += 1;
          if (failingSince == null) failingSince = Date.now();
          if (readErrors >= POLL_MAX_ERRORS && Date.now() - failingSince >= 120_000) { stopped = "lost"; break; }
        }
        if (activeSearchRef.current !== mySearch) return;
        if (phase) setSearchBackendPhase(phase);
        // Rafraîchir le corpus affiché ~toutes les 8 s ; dès qu'il contient des documents,
        // on quitte l'écran d'attente et on affiche la liste qui grandit (compteur en direct).
        if (Date.now() - lastRender >= 8000) {
          lastRender = Date.now();
          try {
            const n = await renderCorpus();
            if (n > 0 && !shownResults) { shownResults = true; setLoading(false); setLiveRefreshing(true); }
          } catch { /* transient - keep polling */ }
        }
        if (status === 'done') { reachedDone = true; break; }
        // Corpus construit mais non classé : on SORT de la boucle comme pour 'done'
        // et on affiche les articles, avec l'avertissement. Les jeter derrière un
        // message d'échec serait faux : ils sont en base et lisibles.
        // La cause est celle que le serveur nomme (plafond du jour, pause, clé absente, rien
        // à noter), jamais une supposition.
        if (status === 'unranked') { reachedDone = true; setSearchUnranked(unrankedWarning(scoring, t, lang)); break; }
        if (status === 'error') throw new Error(t("search.corpusBuildFailed"));
        // `not_started` : le serveur ne connaît pas (ou plus) ce travail. Après un
        // redémarrage, il est relancé et repasse « en cours » ; s'il ne l'est pas en deux
        // minutes, on cesse d'attendre ce qui ne viendra pas.
        if (status === 'not_started') {
          if (unknownSince == null) unknownSince = Date.now();
          if (Date.now() - unknownSince >= 120_000) { stopped = "unknown"; break; }
        } else {
          unknownSince = null;
        }
        await new Promise((r) => setTimeout(r, pollDelay(Date.now() - t0, { intervalMs: 2000 })));
      }
      // Récupération + scoring (cosinus) terminés. Le cross-encoder Cohere réordonne
      // ENSUITE le sous-ensemble pertinent : on l'attend AUSSI pour que l'ordre soit
      // STABLE au moment de l'affichage (pas de réordonnancement sous les yeux de
      // l'utilisateur). Sans clé Cohere, l'étape est instantanée.
      if (activeSearchRef.current !== mySearch) return;   // supersédée juste avant l'affichage final
      setSearchBackendPhase('done');
      // Le rerank est attendu 80 s au plus avant l'affichage. S'il tourne encore, la liste
      // s'affiche quand même, le DIT, et le suivi continue : l'ordre affiné est proposé
      // quand il est prêt (followRerank), au lieu d'un abandon silencieux.
      // Le cross-encoder éteint, rien à attendre : le serveur répondrait `skipped` d'emblée,
      // et la requête de plus laissait l'étape du scoring décochée le temps de son aller-retour.
      const refines = waitsForRefinedRanking(crossEncoderOnRef.current);
      let rerankStill = false;
      if (reachedDone && refines) {
        setSearchFinalizing(true);
        // Read every 2 s (`pollJob`) for RERANK_WAIT_MS at most: still running then, the
        // list shows and `followRerank` takes over. Contact lost: the list shows as well.
        const wait = pollJob({
          intervalMs: 2000, firstDelayMs: 0,
          read: () => fetchUserScenarioPopulateStatus(sid),
          running: (st) => st.rerank_status === 'running',
        });
        const cap = setTimeout(() => wait.cancel(), RERANK_WAIT_MS);
        const out = await wait.promise;
        clearTimeout(cap);
        rerankStill = out.kind === "cancelled";
        setSearchFinalizing(false);
      }
      if (stopped) {
        // La page cesse de suivre une construction inachevée : elle le dit, et montre ce
        // qui est déjà là sans en faire une erreur (le serveur est peut-être injoignable).
        setSearchStillRunning(t(stopped === "lost" ? "search.stillRunning" : "search.buildNotFollowed"));
        try { await renderCorpus(); } catch { /* la liste déjà affichée reste */ }
      } else {
        // Tout est prêt (corpus final + scores + rerank) → on affiche UNE fois. Le
        // `loading` repasse à false dans le finally juste après : la page d'attente
        // disparaît et les résultats finaux (compteur == corpus) apparaissent ensemble.
        try {
          await renderCorpus();
        } catch {
          await new Promise((r) => setTimeout(r, 1500));
          await renderCorpus(); // une erreur ici remonte au catch externe (message lisible)
        }
      }
      if (refines && rerankStill && activeSearchRef.current === mySearch) followRerank(sid, mySearch);
      const corpus = { total: lastTotal };
      // Mettre à jour les listes locales (scénario désormais construit).
      // Identité d'une recherche = expression COMPLÈTE (facettes + ET/OU) + mode :
      // « A » et « (A) AND (B) » ne se remplacent pas l'une l'autre dans la liste.
      const _newKey = scenarioQueryText(newScenario);
      // A copy, its original or a search with decisions is not the search run again: it stays
      // on the list, as the server keeps it (`isKeptApart`).
      const _keptApart = new Set(userScenarios
        .filter(s => s.id !== newScenario.id && isKeptApart(s, userScenarios)).map(s => s.id));
      setUserScenarios(prev => {
        const filtered = prev.filter(s => _keptApart.has(s.id)
          || !(scenarioQueryText(s) === _newKey && s.mode === newScenario.mode && !s.pinned));
        return [{ ...newScenario, result_count: corpus.total, articleCount: corpus.total }, ...filtered].slice(0, 50);
      });
      setSavedSearches(prev => {
        const filtered = prev.filter(s => _keptApart.has(s.id) || !(
          (s.subQueries && s.subQueries.length >= 2 ? combinedQueryText(s.subQueries, s.combinator ?? "union") : s.query) === _newKey
          && s.mode === "boolean" && !s.pinned));
        return [{
          id: sid,
          query: newScenario.query,
          mode: newScenario.mode,
          timestamp: newScenario.created_at ? new Date(newScenario.created_at).getTime() : Date.now(),
          resultCount: corpus.total,
          name: undefined,
          pinned: false,
          subQueries: newScenario.sub_queries ?? null,
          combinator: newScenario.combinator ?? null,
          excludePreprints,
        }, ...filtered].slice(0, 50);
      });
    } catch (err) {
      if (activeSearchRef.current === mySearch) {
        setError(errorText(err));
        setResults([]);
      }
    } finally {
      if (startingSearchRef.current === mySearch) startingSearchRef.current = null;
      // Ne réinitialiser l'UI QUE si cette recherche est toujours l'active : une
      // recherche périmée ne doit pas remettre à zéro l'état de la nouvelle.
      if (activeSearchRef.current === mySearch) {
        setLoading(false);
        setLiveRefreshing(false);
        setRefreshLabel(null);
        setSearchBackendPhase(null);
        setSearchFinalizing(false);
        setSearchSourceProgress(null);
        setSearchCachedSources(null);
        setSearchPhase('idle');
        // `searchUnranked` N'EST PAS remis à zéro ici : il décrit le corpus AFFICHÉ,
        // qui reste à l'écran après la fin de la recherche. Il est effacé au lancement
        // de la suivante.
      }
    }
  }

  function _pollPipelineStatus(scenarioId: string) {
    // Polling de statut d'un pipeline en cours. Arrêter un poll précédent pour ce
    // scénario AVANT d'en assigner un nouveau, sinon l'ancien continue (orphelin) et
    // double les requêtes/setState. Partagé entre le lancement depuis cette session et
    // les pipelines déjà en cours au chargement de la liste (sinon, après un rechargement
    // de page, la carte affichait un article_count provisoire sans dire qu'un pipeline
    // tournait). The rules of every poll (`pollJob`): every 5 s, every 15 s after five
    // minutes. It never gives up while the pipeline runs, as before: a read failing while
    // the API restarts for a deploy would otherwise leave the card on its last step.
    pipelinePollRef.current[scenarioId]?.cancel();
    const job = pollJob({
      intervalMs: PIPELINE_POLL_MS,
      maxErrors: Infinity,
      // A 404 is no restart: the scenario is gone (deleted here or in another tab), and it
      // will not come back. The poll stops there instead of asking every 15 s for ever.
      read: () => fetchUserScenarioPipelineStatus(scenarioId).catch((e: unknown) => {
        if (e instanceof ApiError && e.status === 404) job.cancel();
        throw e;
      }),
      running: (status) => !(status.overall_status === 'done' || status.overall_status === 'error'
                             || status.overall_status === 'not_started'),
      onStatus: (status) => setPipelineStatuses(prev => ({ ...prev, [scenarioId]: status })),
    });
    pipelinePollRef.current[scenarioId] = job;
    void job.promise.then((out) => {
      if (pipelinePollRef.current[scenarioId] === job) delete pipelinePollRef.current[scenarioId];
      if (out.kind !== "done") return;
      // Rafraîchir la liste des scénarios pour mettre à jour article_count
      fetchUserScenarios().then(data => {
        setUserScenarios(data);
        setSavedSearches(data.map(u => ({
          id: u.id, query: u.query, mode: u.mode,
          timestamp: u.created_at ? new Date(u.created_at).getTime() : Date.now(),
          // Afficher article_count (corpus réel) si disponible, sinon result_count (snapshot recherche)
          resultCount: u.articleCount > 0 ? u.articleCount : (u.resultCount ?? u.result_count ?? 0),
          name: u.title !== u.query ? u.title : undefined,
          pinned: u.pinned,
          subQueries: u.sub_queries ?? null,
          combinator: u.combinator ?? null,
          excludePreprints: u.filters?.exclude_preprints === true,
        })));
      }).catch(console.warn);
    });
  }

  function _launchPipelineForScenario(scenarioId: string): Promise<void> {
    // Déclencher le pipeline complet dès qu'un scénario est épinglé. Pas de plafond
    // explicite : le serveur applique LIVE_MAX_PER_SOURCE (2000 par défaut), le MÊME
    // que le populate lancé depuis l'API - 500 ici donnait un corpus différent pour
    // la même requête selon le point d'entrée. Un corpus qui reste à construire
    // (recherche multi-facettes) l'est par une recherche exhaustive, comme toute recherche.
    // The promise is the caller's: a refused launch is said where it was clicked, instead
    // of going to the console while the button came back as if it had started.
    return startUserScenarioPipeline(scenarioId).then(() => _pollPipelineStatus(scenarioId));
  }

  // Saving a search as a scenario answers in its dialog: the dialog closed at once and a
  // refused save went to the console.
  const saveAction = useAction(() => saveAsScenario());
  const closeSaveDialog = () => { setShowSaveDialog(false); setSaveSearchName(""); saveAction.clear(); };
  // Escape closes the two dialogs of the page, the way their close and Cancel buttons do.
  useEscape(showDemo, () => setShowDemo(false));
  useEscape(showSaveDialog, closeSaveDialog);

  async function saveAsScenario() {
    if (!query.trim()) return;
    const _sub = buildSubQueries();
    // Nom par défaut = l'expression complète « (A) AND (B) » d'une recherche multi-facettes,
    // chaque facette raccourcie pour qu'elles se lisent toutes.
    const name = saveSearchName.trim() || compactQueryText({ query, sub_queries: _sub, combinator });
    // Chercher si une entrée non-épinglée existe déjà pour cette requête. Les
    // recherches multi-sous-requêtes créent toujours une entrée neuve (pas de dédup
    // par query/mode : la même requête principale peut porter des sous-requêtes/un
    // combinateur différents).
    const existing = _sub ? undefined
      : userScenarios.find(s => s.query === query && s.mode === "boolean" && !s.pinned && !s.duplicated_from);
    const launched = existing ? null : await questionForLaunch(searchQuestionText(query, extraQueries, combinator));
    if (existing) {
      // Mettre à jour : renommer + épingler + lancer pipeline
      const updated = await patchUserScenario(existing.id, { name, pinned: true });
      setUserScenarios(prev => prev.map(s => s.id === updated.id ? updated : s));
      setSavedSearches(prev => prev.map(s => s.id === updated.id ? { ...s, name, pinned: true } : s));
      await _launchPipelineForScenario(updated.id);
    } else {
      // Créer un nouveau scénario épinglé + lancer pipeline
      const newScenario = await createUserScenario({
        name,
        query: query.trim(),
        mode: "boolean",
        filters: { ...SEARCH_FILTERS, ...searchOptionFilters({ excludePreprints, includeLibrary, epmcFullText }), ...yearBoundsFilter(yearRange, filterOptions?.year) },
        result_count: searchTotalMatching ?? results.length,
        pinned: true,
        search_strategy: booleanStrategy ?? undefined,
        ...(launched ? { scoring_question: launched.question, scoring_question_by: launched.by } : {}),
        ...(_sub ? { sub_queries: _sub, combinator } : {}),
      });
      setUserScenarios(prev => [newScenario, ...prev]);
      setSavedSearches(prev => [{
        id: newScenario.id,
        query: newScenario.query,
        mode: newScenario.mode,
        timestamp: newScenario.created_at ? new Date(newScenario.created_at).getTime() : Date.now(),
        // result_count = snapshot de la recherche (sera remplacé par article_count après pipeline)
        resultCount: newScenario.result_count ?? results.length,
        name,
        pinned: true,
        subQueries: newScenario.sub_queries ?? null,
        combinator: newScenario.combinator ?? null,
        excludePreprints: newScenario.filters?.exclude_preprints === true,
      }, ...prev]);
      await _launchPipelineForScenario(newScenario.id);
    }
    setShowSaveDialog(false);
    setSaveSearchName("");
  }

  // A review created by the wizard: pinned, so the server starts its whole pipeline (search
  // included, with its period and its preprints) at once; the page follows it and opens it.
  // The question typed is the one the scores judge on: the reviewer wrote it.
  async function launchNewReview(d: NewReviewDraft) {
    // The question is the scenario's query, as on the search screen; the strategy shown
    // (and maybe edited) travels with it and is what the search runs.
    const created = await createUserScenario({
      name: compactQueryText({ query: d.question }),
      query: d.question,
      mode: "boolean",
      filters: {
        ...SEARCH_FILTERS,
        ...searchOptionFilters(d),
        ...(d.eligibility.year_min !== null ? { year_min: d.eligibility.year_min } : {}),
        ...(d.eligibility.year_max !== null ? { year_max: d.eligibility.year_max } : {}),
      },
      result_count: 0,
      pinned: true,
      kind: "review",
      search_strategy: d.strategy ?? undefined,
      scoring_question: d.question,
      scoring_question_by: "reviewer",
      eligibility: eligibilityPayload(d.eligibility),
    });
    setUserScenarios(prev => [created, ...prev.filter(s => s.id !== created.id)]);
    setSavedSearches(prev => [{
      id: created.id,
      query: created.query,
      mode: created.mode,
      timestamp: created.created_at ? new Date(created.created_at).getTime() : Date.now(),
      resultCount: 0,
      name: created.title,
      pinned: true,
      subQueries: null,
      combinator: null,
      excludePreprints: d.excludePreprints,
    }, ...prev.filter(s => s.id !== created.id)]);
    _pollPipelineStatus(created.id);
    setShowNewReview(false);
    setRequestedScenarioId(created.id);
    setActiveTab("scenarios");
  }

  function handleReplaySearch(s: SavedSearch) {
    // Recherche multi-facettes : restaurer TOUTES les facettes avec leurs opérateurs
    // (le ET/OU fait partie de la recherche) - pas seulement la requête principale.
    const sub = s.subQueries && s.subQueries.length >= 2 ? s.subQueries : null;
    setQuery(sub ? sub[0].text : s.query);
    setMainKindOverride(sub ? sub[0].kind : "auto");
    setExtraQueries(sub
      ? sub.slice(1).map((q) => ({ kind: q.kind, text: q.text, ...(q.op ? { op: q.op } : {}) }))
      : []);
    setCombinator(sub ? (s.combinator ?? "union") : "union");
    // Les mêmes bornes d'années, lues dans les filtres du scénario.
    setYearRange(yearRangeOf(userScenarios.find((u) => u.id === s.id)?.filters, filterOptions?.year));
    // La même recherche : avec ou sans préprints, comme elle a été faite.
    setExcludePreprints(!!s.excludePreprints);
    const replayed = userScenarios.find((u) => u.id === s.id)?.filters;
    setIncludeLibrary(replayed?.databases_only === false);
    setEpmcFullText(replayed?.europepmc_full_text === true);
    setActiveTab("search");
    // The search runs once the state above is the screen's: through the state, on the next
    // render, instead of a click on the button found in the page 100 ms later (missed when
    // the tab took longer to draw, and run on whatever the page held then).
    setReplayNonce((n) => n + 1);
  }

  async function handleDeleteSavedSearch(id: string) {
    await deleteUserScenario(id);
    // Its pipeline's poll would read a scenario that no longer exists.
    pipelinePollRef.current[id]?.cancel();
    delete pipelinePollRef.current[id];
    setUserScenarios(prev => prev.filter(s => s.id !== id));
    setSavedSearches(prev => prev.filter(s => s.id !== id));
  }

  async function handleTogglePin(id: string) {
    const current = userScenarios.find(s => s.id === id);
    if (!current) return;
    const updated = await patchUserScenario(id, { pinned: !current.pinned });
    setUserScenarios(prev => prev.map(s => s.id === updated.id ? updated : s));
    setSavedSearches(prev => prev.map(s => s.id === id ? { ...s, pinned: !s.pinned } : s));
  }

  async function handleRenameScenario(id: string, name: string): Promise<UserScenario> {
    const updated = await patchUserScenario(id, { name });
    setUserScenarios(prev => prev.map(s => s.id === updated.id ? updated : s));
    setSavedSearches(prev => prev.map(s => s.id === id ? { ...s, name: updated.title } : s));
    return updated;
  }

  async function handleDuplicateScenario(
    id: string, choice: { name: string; copyDecisions: boolean },
  ): Promise<UserScenario> {
    const copy = await duplicateUserScenario(id, choice);
    setUserScenarios(prev => [copy, ...prev]);
    setSavedSearches(prev => [{
      id: copy.id,
      query: copy.query,
      mode: copy.mode,
      timestamp: copy.created_at ? new Date(copy.created_at).getTime() : Date.now(),
      resultCount: copy.articleCount,
      name: copy.title,
      pinned: copy.pinned,
      subQueries: copy.sub_queries ?? null,
      combinator: copy.combinator ?? null,
      excludePreprints: copy.filters?.exclude_preprints === true,
    }, ...prev]);
    return copy;
  }

  async function handlePopulateUserScenario(id: string) {
    // Lancer le pipeline complet (PubMed + PICO + metadata + fulltext + clustering)
    await _launchPipelineForScenario(id);
  }

  function handleReset() {
    setResults([]);
    setError(null);
    setPage(1);
    setSelectedResult(null);
    setSelectedDocument(null);
    detailRequest.reset();
    setDetailLoading(false);
    const b = yearSliderBounds(filterOptions?.year);
    setYearRange([b.min, b.max]);
  }

  const hasResults = dedupedResults.length > 0;

  const detailView = useMemo<DetailView | null>(() => {
    if (!selectedResult) return null;
    const doc = selectedDocument?.document;
    const excerpt = getReadableExcerpt(selectedResult, selectedDocument);
    return {
      id: doc?.id ?? selectedResult.documentId ?? null,
      title: doc?.title ?? selectedResult.title ?? "Sans titre",
      abstract: doc?.abstract ?? "",
      excerpt,
      source: doc?.source ?? selectedResult.source ?? "-",
      year: doc?.year?.toString() ?? selectedResult.year?.toString() ?? "-",
      url: doc?.url ?? selectedResult.url ?? "",
      externalId: doc?.externalId ?? "-",
      projectContext: doc?.projectContext ?? selectedResult.projectContext ?? "-",
      sourceType: doc?.sourceType ?? selectedResult.sourceType ?? "-",
      disease: doc?.diseaseOrCondition ?? selectedResult.diseaseOrCondition ?? "-",
      scenario: doc?.scenarioType ?? selectedResult.scenarioType ?? "-",
      geography: doc?.geographicScope ?? selectedResult.geographicScope ?? "-",
      evidence: doc?.evidenceCategory ?? selectedResult.evidenceCategory ?? "-",
      chunkCount: selectedDocument?.chunks?.length ?? 0,
      // types normalisés + biblio (renvoyés par /documents/{id}, sinon « - »)
      articleType: doc?.articleType ?? doc?.sourceType ?? "-",
      studyDesign: doc?.studyDesign ?? "-",
      authors: doc?.authors ?? "-",
      journal: doc?.journal ?? "-",
      doi: doc?.doi ?? "-",
      country: doc?.country ?? "-",
    };
  }, [selectedDocument, selectedResult]);

  const tabs: Array<{ id: AppTab; label: string; icon: React.ReactNode }> = [
    { id: "search", label: t("nav.search"), icon: <BookOpen size={14} /> },
    // A user key sees its own reviews there, and lands there (lot B).
    { id: "scenarios", label: t(userKey ? "nav.myReviews" : "nav.scenarios"), icon: <Activity size={14} /> },
    ...(terrainShown
      ? [{ id: "terrain" as const, label: t("nav.terrain"), icon: <Cloud size={14} className="text-brand-400" /> }]
      : []),
    ...(libraryShown ? [{ id: "stats" as const, label: t("nav.stats"), icon: <BarChart2 size={14} /> }] : []),
    ...(forecastPreview
      ? [{ id: "forecast" as const, label: t("nav.forecast"), icon: <TrendingUp size={14} /> }]
      : []),
  ];

  if (inviteToken) {
    return <InvitePage token={inviteToken} hasKey={apiKeySet && !accessRefused} />;
  }

  if (!apiKeySet || accessRefused) {
    return (
      <AccessKeyScreen
        refused={accessRefused}
        onSubmit={(key, remember) => {
          setApiKey(key, remember);
          // A fresh start with the key: every page loads again, nothing kept from the refusal.
          globalThis.location?.reload();
        }}
      />
    );
  }

  // #ops opens for any key: the server lists only the forecasts this key owns or was invited
  // to (api/forecast_sharing.py), and says when there is none.
  if (opsTarget) {
    return (
      <ErrorBoundary resetKey="ops" label="nav.forecast">
        <Suspense fallback={<div className="p-6 text-sm text-forest-400">{t("forecast.loading")}</div>}>
          <OperationsPage forecastId={opsTarget.id} />
        </Suspense>
      </ErrorBoundary>
    );
  }

  return (
    <div className="min-h-screen bg-[image:var(--app-shell)] text-white">
      <header className="border-b border-white/8 bg-[rgb(var(--surface)/0.8)] backdrop-blur-xl">
        <div className="mx-auto max-w-[1380px] px-6 py-6">
          <div className="flex flex-col gap-6 xl:flex-row xl:items-center xl:justify-between">
            <div className="max-w-3xl">
              <div className="flex items-center gap-4 mb-2">
                <img src="/literev-logo.png" alt="LiteRev" className="h-14 w-auto object-contain" />
                <h1 className="text-3xl font-bold tracking-tight text-white">Evidence to Scenario</h1>
              </div>
            </div>

            {/* Wraps at phone width: in one row the toolbar ran 150 px past a 390 px screen. */}
            <div className="flex min-w-0 flex-wrap items-center gap-3 sm:gap-6">
              {/* The demo video (docs/demo-video.md), served under /demo/ by the build. */}
              <button
                type="button"
                onClick={() => setShowDemo(true)}
                className="flex items-center gap-1.5 rounded-xl border border-gold-400/30 bg-gold-400/10 px-3 py-1.5 text-xs font-medium text-gold-400 transition hover:bg-gold-400/20"
              >
                <PlayCircle size={14} />
                {t("header.demoVideo")}
              </button>
              <div className="flex items-center gap-1 rounded-xl border border-white/10 bg-white/5 p-0.5 text-xs" title={t("header.languageLabel")}
                role="group" aria-label={t("header.languageLabel")}>
                {(["fr", "en"] as const).map((l) => (
                  <button
                    key={l}
                    type="button"
                    onClick={() => setLang(l)}
                    aria-pressed={lang === l}
                    className={`rounded-lg px-2 py-1 font-semibold transition ${
                      lang === l ? "bg-pill text-onpill" : "text-white/50 hover:text-white"
                    }`}
                  >
                    {l.toUpperCase()}
                  </button>
                ))}
              </div>
              <ThemeSwitch />
              <AccessKeyButton onRemove={handleRemoveApiKey} />
              <img src="/logo.jpg" alt="LiteRev arbre" className="h-20 w-20 rounded-2xl object-cover shadow-xl opacity-90" />
            </div>
          </div>

          {/* Indicateur global : ce qui tourne, et ce qui vient de finir, sur toutes les pages */}
          {(activity.length > 0 || finishedActivity.length > 0) && (
            <div className="mt-4 space-y-1.5">
              {activity.map((a) => (
                <div key={a.scenario_id} className="flex flex-wrap items-center gap-2 rounded-xl border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-100/90">
                  <RotateCcw size={12} className="animate-spin text-amber-300 shrink-0" />
                  <span className="font-medium">{a.kind === "pipeline" ? t("activity.pipelineRunning") : t("activity.searchRunning")}</span>
                  <span className="truncate max-w-[28rem] text-white/80">«{a.query}»</span>
                  {a.step && <span className="text-muted">· {t("activity.step")} {pipelineStepLabel(t, a.step)}</span>}
                  <span className="text-muted">· {t("activity.provisional")}</span>
                  <button type="button" onClick={() => openActivity(a)} className="ml-auto rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/80 hover:bg-white/10">
                    {a.scenario_id === currentSearchSid ? t("activity.viewResults") : t("activity.openScenario")}
                  </button>
                </div>
              ))}
              {finishedActivity.map((a) => (
                <div key={`done-${a.scenario_id}`} className="flex flex-wrap items-center gap-2 rounded-xl border border-emerald-500/20 bg-emerald-500/5 px-3 py-2 text-xs text-emerald-100/90">
                  <span className="font-medium">{t("activity.finished")}</span>
                  <span className="truncate max-w-[28rem] text-white/80">«{a.query}»</span>
                  <span className="text-white/60">· {a.article_count.toLocaleString()} {t("activity.articles")}</span>
                  <button type="button" onClick={() => openActivity(a)} className="ml-auto rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/80 hover:bg-white/10">
                    {a.scenario_id === currentSearchSid ? t("activity.viewResults") : t("activity.openScenario")}
                  </button>
                  <button type="button" onClick={() => setFinishedActivity((prev) => prev.filter((x) => x.scenario_id !== a.scenario_id))} className="text-muted hover:text-white/80" aria-label={t("a11y.dismiss")}>×</button>
                </div>
              ))}
            </div>
          )}

          {/* The pages, as tabs: a screen reader hears which one is open, the arrow keys move
              along them, and the bar wraps at phone width instead of running off the screen. */}
          <div role="tablist" aria-label={t("a11y.mainTabs")}
            className="mt-6 flex max-w-full flex-wrap gap-1 rounded-2xl border border-white/10 bg-forest-900/60 p-1 w-fit">
            {tabs.map((tab) => (
              <button
                key={tab.id}
                type="button"
                role="tab"
                aria-selected={activeTab === tab.id}
                tabIndex={activeTab === tab.id ? 0 : -1}
                onKeyDown={moveFocusAmongTabs}
                onClick={() => setActiveTab(tab.id)}
                  className={`flex items-center gap-2 rounded-xl px-4 py-2 text-sm transition ${
                  activeTab === tab.id
                    ? "bg-pill text-onpill font-semibold shadow-inner"
                    : "text-white/60 hover:text-white hover:bg-white/8"
                }`}
              >
                {tab.icon}
                {tab.label}
              </button>
            ))}
          </div>
        </div>
      </header>

      {/* The owner's admin monitor: renders nothing without an admin key stored in this
          browser (set by opening the app with #admin). Fixed in the bottom-right corner. */}
      <AdminMonitor />

      {showNewReview && (
        <NewReviewWizard onClose={() => setShowNewReview(false)} onLaunch={launchNewReview} />
      )}
      {showDemo && (
        <Backdrop onClose={() => setShowDemo(false)}
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="demo-dialog-title"
            className="w-full max-w-5xl rounded-2xl border border-white/10 bg-forest-950 p-4 shadow-2xl"
          >
            <div className="mb-3 flex items-center justify-between gap-4">
              <h2 id="demo-dialog-title" className="text-sm font-semibold text-white">
                {demoMinutes
                  ? t("header.demoVideoTitle").replace("{minutes}", String(demoMinutes))
                  : t("header.demoVideoTitleShort")}
              </h2>
              <button
                type="button"
                onClick={() => setShowDemo(false)}
                aria-label={t("header.demoVideoClose")}
                className="rounded-lg p-1 text-white/60 hover:bg-white/10 hover:text-white"
              >
                <X size={16} />
              </button>
            </div>
            <video
              key={lang}
              src={`/demo/literev-demo-${lang}.mp4`}
              poster={`/demo/literev-demo-${lang}.jpg`}
              controls
              autoPlay
              playsInline
              onLoadedMetadata={(e) => {
                const seconds = e.currentTarget.duration;
                setDemoMinutes(Number.isFinite(seconds) && seconds > 0 ? Math.max(1, Math.round(seconds / 60)) : null);
              }}
              className="w-full rounded-xl bg-black"
            >
              {/* The subtitles the recording writes beside the video (docs/demo-video.md),
                  offered in the player's menu and off by default. */}
              <track kind="captions" src={`/demo/literev-demo-${lang}.vtt`} srcLang={lang}
                label={t("header.demoVideoSubtitles")} />
            </video>
            <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-white/50">
              <span>{t("header.demoVideoNote")}</span>
              <a
                href={`/demo/literev-demo-${lang}.mp4`}
                target="_blank"
                rel="noopener noreferrer"
                className="text-brand-300 hover:text-brand-200"
              >
                {t("header.demoVideoOpen")}
              </a>
            </div>
          </div>
        </Backdrop>
      )}

      <main className="mx-auto max-w-[1380px] px-6 py-8">

        {/* Each page behind an error boundary of its own (audit A9-17): a view that throws
            while rendering is replaced by a message and a retry, and the tab bar above stays
            to leave it. There was one boundary, around the whole application, and a render
            error anywhere left a blank screen. */}
        {activeTab === "stats" && libraryShown && (
          <ErrorBoundary resetKey="stats" label="nav.stats">
            <Suspense fallback={<div className="text-sm text-forest-400">{t("stats.loading")}</div>}>
            <StatsView corpusStats={corpusStats} fulltextStats={fulltextStats} scenarios={userScenarios} onRefresh={() => { fetchCorpusStats().then(setCorpusStats).catch(console.error); fetchFulltextStats().then(setFulltextStats).catch(console.error); }} />
            </Suspense>
          </ErrorBoundary>
        )}


        {activeTab === "forecast" && forecastPreview && (
          <ErrorBoundary resetKey="forecast" label="nav.forecast">
            <Suspense fallback={<div className="text-sm text-forest-400">{t("forecast.loading")}</div>}>
              <ForecastWorkspace />
            </Suspense>
          </ErrorBoundary>
        )}

        {activeTab === "terrain" && terrainShown && (
          <ErrorBoundary resetKey="terrain" label="nav.terrain">
            <Suspense fallback={
              <div className="flex items-center justify-center py-16 text-forest-400">
                <RotateCcw size={18} className="mr-2 animate-spin" />
                {t("terrain.loading")}
              </div>
            }>
            <TerrainView />
            </Suspense>
          </ErrorBoundary>
        )}

        {activeTab === "scenarios" && (
          <ErrorBoundary resetKey="scenarios" label="nav.scenarios">
          <ScenariosView
            // The spinner is for the first read only: an activation of the tab, or a change of
            // language, reads the list again behind the list on screen (audit A9-20).
            loading={loadingScenarios && !scenariosLoaded}
            refreshing={loadingScenarios && scenariosLoaded}
            error={scenariosError}
            savedSearches={savedSearches}
            userScenarios={userScenarios}
            onReplaySearch={handleReplaySearch}
            onDeleteSearch={handleDeleteSavedSearch}
            onTogglePin={handleTogglePin}
            onPopulateUserScenario={handlePopulateUserScenario}
            pipelineStatuses={pipelineStatuses}
            openScenarioId={requestedScenarioId}
            onOpenedScenario={() => setRequestedScenarioId(null)}
            // A key that may search may create a review; a read-only or invited key may not.
            onNewReview={searchReadOnly || searchGuest ? undefined : () => setShowNewReview(true)}
            folders={folders}
            onCreateFolder={async (name: string, color: string) => {
              const f = await createFolder(name, color);
              setFolders(prev => [f, ...prev]);   // nouveau dossier EN HAUT, visible immédiatement
              return f;
            }}
            onDeleteFolder={async (folderId: string) => {
              await deleteFolder(folderId);
              setFolders(prev => prev.filter(f => f.id !== folderId));
            }}
            onRenameFolder={async (folderId: string, name: string, color: string) => {
              const f = await updateFolder(folderId, name, color, 0);
              setFolders(prev => prev.map(x => x.id === folderId ? f : x));
            }}
            onAssignFolder={async (scenarioId: string, folderId: string | null) => {
              await assignScenarioToFolder(scenarioId, folderId);
              setUserScenarios(prev => prev.map(s => s.id === scenarioId ? { ...s, folder_id: folderId } : s));
            }}
            onRenameScenario={handleRenameScenario}
            onDuplicateScenario={handleDuplicateScenario}
          />
          </ErrorBoundary>
        )}



        {activeTab === "search" && (
          <ErrorBoundary resetKey="search" label="nav.search">
          <div className="grid gap-6 xl:grid-cols-[280px_minmax(0,1fr)]">
            <aside className="xl:sticky xl:top-8 xl:self-start">
              <div className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
                <div className="flex items-center justify-between">
                  <h2 className="text-lg font-semibold text-white">{t("search.filters")}</h2>
                  <button
                    type="button"
                    onClick={handleReset}
                    title={t("search.resetFiltersTooltip")}
                    className="flex items-center gap-1 rounded-xl border border-white/10 px-2 py-1 text-xs text-forest-400 transition hover:border-white/20 hover:text-white/80"
                  >
                    <RotateCcw size={12} />
                    {t("search.reset")}
                  </button>
                </div>

                <div className="mt-5 space-y-4">
                  {/* Rendu UNIQUEMENT quand les filtres sont chargés : sinon le
                      curseur Années affiche brièvement les bornes de repli (1990)
                      avant de sauter à l'année réelle du corpus (ex. 1845). React 19
                      regroupe setFilterOptions + setYearRange en un seul rendu, donc
                      le bloc apparaît directement aux bonnes bornes, sans clignotement. */}
                  {filterOptions && (
                  <div>
                    <span className="mb-2 block text-sm font-medium text-white/80">
                      {t("search.years")}{" "}
                      <span className="font-mono text-brand-300 text-xs">
                        {yearRange[0]} - {yearRange[1]}
                      </span>
                    </span>
                    {(() => {
                      const { min: minYear, max: maxYear } = yearSliderBounds(filterOptions?.year);
                      const range = maxYear - minYear || 1;
                      const leftPct = ((yearRange[0] - minYear) / range) * 100;
                      const rightPct = ((yearRange[1] - minYear) / range) * 100;
                      return (
                        <div className="relative h-8 flex items-center">
                          <div className="absolute w-full h-1.5 rounded-full bg-white/10" />
                          <div
                            className="absolute h-1.5 rounded-full bg-brand-500"
                            style={{ left: `${leftPct}%`, width: `${rightPct - leftPct}%` }}
                          />
                          <input
                            type="range"
                            min={minYear} max={maxYear}
                            value={yearRange[0]}
                            aria-label={t("a11y.yearFrom")}
                            onChange={(e) => {
                              const v = Number(e.target.value);
                              if (v <= yearRange[1]) setYearRange([v, yearRange[1]]);
                            }}
                            className="range-dual absolute w-full h-1.5 bg-transparent cursor-pointer"
                            style={{ zIndex: 4 }}
                          />
                          <input
                            type="range"
                            min={minYear} max={maxYear}
                            value={yearRange[1]}
                            aria-label={t("a11y.yearTo")}
                            onChange={(e) => {
                              const v = Number(e.target.value);
                              if (v >= yearRange[0]) setYearRange([yearRange[0], v]);
                            }}
                            className="range-dual absolute w-full h-1.5 bg-transparent cursor-pointer"
                            style={{ zIndex: 5 }}
                          />
                        </div>
                      );
                    })()}
                    <div className="flex justify-between text-[10px] text-faint mt-1">
                      <span>{yearSliderBounds(filterOptions?.year).min}</span>
                      <span>{yearSliderBounds(filterOptions?.year).max}</span>
                    </div>
                    <p className="mt-2 text-[10px] leading-snug text-faint">{t("search.yearsHint")}</p>
                  </div>
                  )}
                </div>
              </div>
            </aside>

            <section className="space-y-6">
              <section className="rounded-3xl border border-white/10 bg-white/5 p-5 shadow-2xl">
                {/* Une seule recherche : l'utilisateur saisit librement, en langage
                    naturel ou en requête booléenne. La requête booléenne définit le
                    corpus. Le seuil sémantique n'intervient plus ici (uniquement sur
                    la page scénario pour sélectionner les articles pertinents). */}
                <div className="mb-3 flex items-start gap-2 text-xs text-forest-300">
                  <span>
                    {t("search.explainerPart1")} <span className="text-white/50">{t("search.explainerExample1")}</span>{" "}
                    {t("search.explainerPart2")} <span className="text-white/50">{t("search.explainerExample2")}</span>.
                  </span>
                </div>

                <div className="flex flex-col gap-3 lg:flex-row">
                  <input
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    onBlur={() => { void askScoringQuestion(questionText); }}
                    onKeyDown={(e) => e.key === "Enter" && handleSearch()}
                    placeholder={t("search.queryPlaceholder")}
                    aria-label={t("a11y.searchQuery")}
                    className="min-h-14 flex-1 rounded-2xl border border-white/10 bg-forest-950/80 px-4 text-white outline-none placeholder:text-forest-500 focus:border-brand-400"
                  />
                  <button
                    id="search-btn"
                    type="button"
                    onClick={handleSearch}
                    disabled={loading || searchReadOnly || searchGuest}
                    title={searchReadOnly ? t("search.readOnlyNote") : searchGuest ? t("search.guestNote") : undefined}
                    className="min-h-14 rounded-2xl bg-brand-400 px-6 font-semibold text-forest-950 transition hover:bg-brand-300 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {loading ? t("search.searching") : t("search.searchButton")}
                  </button>
                </div>
                {searchReadOnly && (
                  <p className="text-xs text-muted">{t("search.readOnlyNote")}</p>
                )}
                {searchGuest && !searchReadOnly && (
                  <p className="text-xs text-muted" data-testid="guest-search-note">{t("search.guestNote")}</p>
                )}

                {/* Chip type détecté (parité avec les sous-requêtes) : auto → Booléen → Naturel */}
                {query.trim() && (() => {
                  const eff = mainKindOverride === "boolean" || mainKindOverride === "natural"
                    ? mainKindOverride
                    : (looksBoolean(query.trim()) ? "boolean" : "natural");
                  const isAuto = mainKindOverride !== "boolean" && mainKindOverride !== "natural";
                  return (
                    <div className="mt-2 flex items-center gap-2 text-[11px] text-forest-400">
                      <span className="opacity-60">{t("search.mainQueryShort")} :</span>
                      <button
                        type="button"
                        onClick={() => setMainKindOverride((k) =>
                          k === "auto" ? "boolean" : k === "boolean" ? "natural" : "auto")}
                        title={t("search.subQueryKindHint")}
                        className={`rounded-lg border px-2 py-1 transition ${
                          eff === "boolean"
                            ? "border-brand-400/40 bg-brand-500/15 text-brand-300"
                            : "border-white/10 bg-white/5 text-forest-300 hover:text-white"
                        }`}
                      >
                        {eff === "boolean" ? t("search.subQueryKindBoolean") : t("search.subQueryKindNatural")}
                        <span className="ml-1 opacity-50">{isAuto ? t("search.subQueryAuto") : "✎"}</span>
                      </button>
                    </div>
                  );
                })()}

                <label className="mt-3 flex items-start gap-2 text-xs text-forest-300 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={includeLive}
                    onChange={(e) => setIncludeLive(e.target.checked)}
                    className="mt-0.5 h-4 w-4 accent-brand-400 shrink-0"
                  />
                  <span>
                    <span>{t("search.includeLive")}</span>
                    {/* Une seule recherche, exhaustive : ce qu'elle prend et combien de temps
                        elle peut durer, chiffres du serveur. Il y avait un choix entre
                        « exhaustive » et « standard » ; avec le plafond de production, la
                        standard ne différait plus que par ce qu'elle laissait de côté. */}
                    <span className="block text-forest-500 mt-0.5">
                      {t("search.includeLiveHint")
                        .replace("{n}", searchLimits.per_source.toLocaleString())
                        .replace("{ranked}", searchLimits.ranked_per_source.toLocaleString())
                        .replace("{minutes}", Math.round(searchLimits.budget_s / 60).toLocaleString())}
                    </span>
                  </span>
                </label>

                {/* Sans préprints : les serveurs de préprints ne sont pas interrogés, et ceux
                    que rendent les autres bases sortent du corpus avant le screening ; la
                    carte PRISMA du scénario dit combien. Vaut aussi pour la bibliothèque
                    locale, d'où une case visible même sans les sources en direct. */}
                <label className="mt-2 flex items-start gap-2 text-xs text-forest-300 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={excludePreprints}
                    onChange={(e) => setExcludePreprints(e.target.checked)}
                    className="mt-0.5 h-4 w-4 accent-brand-400 shrink-0"
                  />
                  <span>
                    {t("search.excludePreprints")}
                    <span className="block text-forest-500 mt-0.5">{t("search.excludePreprintsHint")}</span>
                  </span>
                </label>
                {includeLive && ([
                  ["includeLibrary", includeLibrary, setIncludeLibrary],
                  ["epmcFullText", epmcFullText, setEpmcFullText],
                ] as const).map(([key, checked, set]) => (
                  <label key={key} className="mt-2 flex items-start gap-2 text-xs text-forest-300 cursor-pointer select-none">
                    <input type="checkbox" checked={checked} onChange={(e) => set(e.target.checked)}
                      className="mt-0.5 h-4 w-4 accent-brand-400 shrink-0" />
                    <span>
                      {t(`newReview.${key}`)}
                      <span className="block text-forest-500 mt-0.5">{t(`newReview.${key}Hint`)}</span>
                    </span>
                  </label>
                ))}

                {/* Recherche multi-sous-requêtes (avancé) : combine la requête
                    principale ci-dessus avec des sous-requêtes additionnelles, par
                    union (OU) ou intersection (ET). */}
                <SubQueriesPanel
                  extraQueries={extraQueries} setExtraQueries={setExtraQueries} combinator={combinator}
                  setCombinator={setCombinator} facetPreview={facetPreview} handleSearch={handleSearch} />

                {/* Répartition lexicale : compte par facette + total union/intersection */}
                {facetPreview && facetPreview.facets.length > 0 && (
                  <div className="mt-3 rounded-2xl border border-brand-400/20 bg-brand-400/5 p-3 text-xs">
                    <div className="flex items-center gap-2 text-brand-300/80">
                      <span>{t("search.facetBreakdown")}</span>
                      {facetPreviewLoading && <span className="text-muted">{t("search.translating")}</span>}
                    </div>
                    <div className="mt-1.5 space-y-0.5 text-forest-300">
                      {facetPreview.facets.map((f, idx) => (
                        <div key={idx} className="space-y-0.5">
                          <div className="flex items-baseline justify-between gap-3">
                            <span className="min-w-0 truncate">
                              <span className="opacity-50">{idx === 0 ? t("search.mainQueryShort") : `#${idx}`}</span>{" "}
                              {f.text}
                            </span>
                            <span className="shrink-0 tabular-nums opacity-80">{f.count}</span>
                          </div>
                          {/* Requête booléenne COMPILÉE de la facette (auditable) - affichée
                              quand elle diffère du texte saisi, c.-à-d. pour une facette
                              naturelle traduite (une facette booléenne EST déjà son texte). */}
                          {f.boolean && f.boolean.trim() !== f.text.trim() && (
                            <div className="break-words pl-3">
                              <span className="opacity-50">{t("search.translatedTo")} </span>
                              <code className="font-mono text-brand-300/70">{f.boolean}</code>
                            </div>
                          )}
                        </div>
                      ))}
                    </div>
                    <div className="mt-2 border-t border-white/10 pt-2 text-forest-200">
                      {combinator === "union" ? t("search.combinatorUnion") : t("search.combinatorIntersection")}:{" "}
                      <span className="font-semibold text-brand-300">{facetPreview.combined}</span>{" "}
                      {t("search.matchesInLibrary")}
                      <span className="ml-1 opacity-50">
                        ({t("search.unionShort")} {facetPreview.union} · {t("search.interShort")} {facetPreview.intersection})
                      </span>
                    </div>
                    <p className="mt-1 text-[10px] text-forest-500">{t("search.facetLiveNote")}</p>
                  </div>
                )}

                {/* Ce que chaque base recevra, AVANT de lancer la recherche : c'est ici,
                    et non après coup dans les notes PRISMA, qu'il faut dire qu'OpenAlex
                    recevra la requête en neuf morceaux et que DOAJ n'en prendra qu'une
                    forme réduite. Affiché seulement quand une base doit l'adapter. */}
                {sourcePlan && (sourcePlan.body.length > 0
                  || Object.keys(sourcePlan.parts).length > 0
                  || sourcePlan.reduced.length > 0) && (
                  <SourcePlanPanel plan={sourcePlan} className="mt-3" />
                )}

                {(translatingQuery || booleanStrategy?.general) && (
                  <div className="mt-3 rounded-2xl border border-brand-400/20 bg-brand-400/5 p-3">
                    <div className="flex items-center gap-2 text-xs text-brand-300/80">
                      <span>{t("search.booleanQuery")}</span>
                      {translatingQuery && <span className="text-muted">{t("search.translating")}</span>}
                    </div>
                    {booleanStrategy?.general && (
                      <code className="mt-1.5 block break-words font-mono text-xs text-white/80">
                        {booleanStrategy.general}
                      </code>
                    )}
                    {/* Réponse du modèle coupée à son plafond de tokens : la recherche part
                        sur la requête telle que saisie, et l'écran le dit. */}
                    {booleanStrategy?.truncated && (
                      <p className="mt-1.5 text-[11px] text-amber-300/90">{t("search.strategyTruncated")}</p>
                    )}
                  </div>
                )}

                {/* La question sur laquelle les deux scores jugeront, PROPOSÉE avant la
                    recherche. La stratégie dit quels articles entrent ; cette phrase dit
                    comment ils sont ordonnés et où tombe le seuil. Modifiable ici, et
                    ensuite dans l'onglet Stratégie du scénario. */}
                {(scoringQuestionLoading || scoringQuestion) && (
                  <div className="mt-3 rounded-2xl border border-white/10 bg-white/[0.03] p-3">
                    <div className="flex flex-wrap items-center gap-2 text-xs text-brand-300/80">
                      <span>{t("search.scoringQuestion")}</span>
                      {scoringQuestionLoading && (
                        <span className="text-muted">{t("search.scoringQuestionWriting")}</span>
                      )}
                      {scoringQuestion && !scoringQuestionLoading && (
                        <span className="text-[10px] text-faint">
                          {questionByReviewer
                            ? t("search.scoringQuestionByReviewer")
                            : t("search.scoringQuestionByModel")}
                        </span>
                      )}
                      {scoringQuestion && !questionEditing && (
                        <span className="ml-auto flex gap-1">
                          <button
                            type="button"
                            onClick={() => { setQuestionDraft(scoringQuestion); setQuestionEditing(true); }}
                            className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition"
                          >
                            {t("search.scoringQuestionEdit")}
                          </button>
                          <button
                            type="button"
                            disabled={scoringQuestionLoading}
                            onClick={() => {
                              // Une autre proposition : la phrase redevient celle du modèle,
                              // donc la proposition automatique reprend la main.
                              void askScoringQuestion(questionText, true);
                            }}
                            className="rounded-lg border border-white/15 bg-white/5 px-2 py-0.5 text-[10px] text-white/70 hover:bg-white/10 transition disabled:opacity-40"
                          >
                            {t("search.scoringQuestionAnother")}
                          </button>
                        </span>
                      )}
                    </div>
                    {questionEditing ? (
                      <div className="mt-1.5 space-y-2">
                        <textarea
                          value={questionDraft}
                          onChange={e => setQuestionDraft(e.target.value)}
                          rows={4}
                          aria-label={t("search.scoringQuestion")}
                          className="w-full rounded-xl border border-white/15 bg-white/[0.03] p-2 text-[12px]
                                     leading-5 text-white/85 outline-none focus:border-brand-400/50"
                        />
                        <div className="flex gap-2">
                          <button
                            type="button"
                            onClick={() => {
                              const next = questionDraft.trim();
                              if (!next) return;
                              keepScoringQuestion(next);
                              setQuestionEditing(false);
                            }}
                            className="rounded-lg border border-brand-400/40 bg-brand-500/15 px-2.5 py-1 text-[11px] text-brand-200 hover:bg-brand-500/25 transition"
                          >
                            {t("search.scoringQuestionKeep")}
                          </button>
                          <button
                            type="button"
                            onClick={() => setQuestionEditing(false)}
                            className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 text-[11px] text-white/60 hover:bg-white/10 transition"
                          >
                            {t("search.scoringQuestionCancel")}
                          </button>
                        </div>
                      </div>
                    ) : scoringQuestion ? (
                      <p className="mt-1.5 whitespace-pre-wrap break-words text-[12px] leading-5 text-white/80">
                        {scoringQuestion}
                      </p>
                    ) : null}
                    <p className="mt-1.5 text-[11px] text-muted leading-5">
                      {t(crossEncoderOn ? "search.scoringQuestionHint" : "search.scoringQuestionHintSemantic")}
                    </p>
                  </div>
                )}

                {/* Une correction PROPOSÉE pour la requête saisie : la recherche attend le
                    choix, et rien ne change sans l'accord de l'utilisateur. */}
                {pendingProposal?.proposed_query && (
                  <QueryProposal
                    entered={pendingProposal.entered_query ?? pendingProposal.general}
                    proposed={pendingProposal.proposed_query}
                    reason={pendingProposal.proposal_reason}
                    onAccept={() => proposalChoiceRef.current?.("accept")}
                    onKeep={() => proposalChoiceRef.current?.("keep")}
                  />
                )}
              </section>

              {error && (
                <div className="rounded-2xl border border-rose-400/30 bg-rose-500/10 p-4 text-sm text-rose-100">
                  {error}
                </div>
              )}

              {/* La page a cessé de suivre une construction inachevée : dit, et non
                  présenté comme un compte final (ni comme un échec). */}
              {searchStillRunning && !loading && (
                <div className="flex items-start gap-2 rounded-2xl border border-gold-500/30 bg-gold-500/10 p-4 text-sm text-gold-200">
                  <AlertTriangle size={14} className="mt-0.5 shrink-0" />
                  <span>{searchStillRunning}</span>
                </div>
              )}

              {loading && searchPhase !== 'idle' && (
                <SearchProgress
                  includeLive={includeLive} excludePreprints={excludePreprints}
                  crossEncoderOn={crossEncoderOn} pendingProposal={pendingProposal}
                  searchPhase={searchPhase} searchElapsed={searchElapsed}
                  searchBackendPhase={searchBackendPhase} searchSourceProgress={searchSourceProgress}
                  searchCachedSources={searchCachedSources} searchFinalizing={searchFinalizing} />
              )}

              {!loading && !error && !hasResults && !searchStillRunning && (
                <div className="rounded-3xl border border-dashed border-white/10 bg-white/5 p-10 text-center text-forest-300">
                  {t("search.launchPrompt")}
                </div>
              )}

              {hasResults && (
                <SearchResults
                  crossEncoderOn={crossEncoderOn} query={query} detailLoading={detailLoading}
                  selectedResult={selectedResult} page={page} setPage={setPage}
                  saveSearchName={saveSearchName} setSaveSearchName={setSaveSearchName}
                  setShowSaveDialog={setShowSaveDialog} showSaveDialog={showSaveDialog}
                  currentSearchSid={currentSearchSid} searchSourceBreakdown={searchSourceBreakdown}
                  searchTotalMatching={searchTotalMatching} searchRelevantCount={searchRelevantCount}
                  searchRerank={searchRerank} setSearchRerank={setSearchRerank}
                  searchFulltextDocs={searchFulltextDocs} searchAbstractDocs={searchAbstractDocs}
                  searchLiveNewCount={searchLiveNewCount} searchScoreType={searchScoreType}
                  liveRefreshing={liveRefreshing} refreshLabel={refreshLabel}
                  searchUnranked={searchUnranked} sortBy={sortBy} setSortBy={setSortBy}
                  reloadSearchTop={reloadSearchTop} dedupedResults={dedupedResults}
                  uniqueDocCount={uniqueDocCount} totalPages={totalPages} pagedResults={pagedResults}
                  loadDocumentDetail={loadDocumentDetail} saveAction={saveAction}
                  closeSaveDialog={closeSaveDialog} detailView={detailView} />
              )}
            </section>
          </div>
          </ErrorBoundary>
        )}
      </main>
    </div>
  );
}
