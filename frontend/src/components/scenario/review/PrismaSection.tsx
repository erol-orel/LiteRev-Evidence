// The PRISMA 2020 flow of a scenario, from the sources searched to the articles included.
import { SOURCE_LABELS_MAP } from "../../../lib/sourceLabels";
import React, { useState, useEffect } from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { formatDate } from "../../../lib/formatDate";
import { useCrossEncoderOn } from "../../../lib/crossEncoder";
import { Database, RefreshCw, Shield, Loader2, BookOpen, Sparkles, ClipboardList, FileText } from "lucide-react";
import {
  errorText, fetchScenarioPrisma, prismaExportUrl, retryFailedSources, type PrismaTitleAbstract,
  type ScenarioPrisma,
} from "../../../lib/api";
import { useCanWrite } from "../../../lib/access";
import { ExportButton } from "../../ExportButton";
import { ErrorBox, LoadingSpinner, SectionHeader } from "../shared";

// ─── Section: PRISMA ──────────────────────────────────────────────────────────

// ─── PRISMA 2020 SVG Diagram ──────────────────────────────────────────────────
// Layout PRISMA 2020 officiel :
//   Phase 1 : Identification par source (noeuds en haut, un par base)
//   Phase 2 : Regroupement (total) + deduplication
//   Phase 3 : Screening titre/résumé
//   Phase 4 : Eligibilité (texte intégral)
//   Phase 5 : Inclus
// Inspiré du template officiel PRISMA 2020 (Page, McKenzie et al. 2021)

function PrismaStageCard({
  color,
  label,
  icon,
  children,
}: {
  color: string;
  label: string;
  icon: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <div className={`rounded-2xl border p-4 space-y-3 ${color}`}>
      <div className="flex items-center gap-2">
        {icon}
        <span className="text-[10px] font-bold uppercase tracking-widest opacity-70">{label}</span>
      </div>
      {children}
    </div>
  );
}

function PrismaBigNum({ value, sub }: { value: number; sub?: string }) {
  return (
    <div>
      <span className="text-3xl font-black font-mono">{value.toLocaleString()}</span>
      {sub && <p className="text-[10px] opacity-60 mt-0.5">{sub}</p>}
    </div>
  );
}

function PrismaRow({ label, value, accent }: { label: string; value: number | string; accent?: string }) {
  return (
    <div className="flex items-center justify-between text-[11px]">
      <span className="opacity-60">{label}</span>
      <span className={`font-mono font-semibold ${accent ?? ""}`}>{typeof value === "number" ? value.toLocaleString() : value}</span>
    </div>
  );
}


/** The full-text stage, once it has a decision (api/fulltext_stage.py, api/review.py
 *  `_eligibility_flow`): the reports sought, those not retrieved ("full text not available" is
 *  no exclusion), those assessed, excluded with their reasons, included, and those awaiting.
 *  Nothing before its first decision: no eligibility stage happened. */
export function PrismaFullTextCard({ eligibility }: { eligibility: ScenarioPrisma["eligibility"] }) {
  const { t } = useI18n();
  if (!eligibility?.fulltext_stage) return null;
  const n = (v: number | undefined) => v ?? 0;
  return (
    <PrismaStageCard
      color="border-teal-800/50 bg-teal-950/30 text-teal-200"
      label={t("scenarioDetail.prisma.fullTextStage")}
      icon={<FileText size={13} className="text-teal-400" />}
    >
      <div className="grid grid-cols-3 gap-3">
        <PrismaBigNum value={n(eligibility.reports_sought)} sub={t("scenarioDetail.prisma.fullTextSought")} />
        <PrismaBigNum value={n(eligibility.fulltext_excluded)} sub={t("scenarioDetail.prisma.fullTextExcludedLabel")} />
        <PrismaBigNum value={n(eligibility.fulltext_included)} sub={t("scenarioDetail.prisma.fullTextIncludedLabel")} />
      </div>
      <div className="space-y-1 border-t border-white/5 pt-2">
        <PrismaRow label={t("scenarioDetail.prisma.fullTextNotRetrieved")} value={n(eligibility.reports_not_retrieved)} />
        <PrismaRow label={t("scenarioDetail.prisma.fullTextAssessed")} value={n(eligibility.fulltext_assessed)} />
        <PrismaRow label={t("scenarioDetail.prisma.fullTextAwaiting")} value={n(eligibility.fulltext_awaiting)}
          accent={n(eligibility.fulltext_awaiting) > 0 ? "text-amber-300" : undefined} />
      </div>
      {(eligibility.fulltext_excluded_by_reason?.length ?? 0) > 0 && (
        <div className="space-y-0.5 border-t border-white/5 pt-2">
          <p className="text-[9px] font-bold uppercase tracking-wider text-muted">{t("scenarioDetail.prisma.fullTextReasons")}</p>
          {eligibility.fulltext_excluded_by_reason!.map(r => (
            <div key={r.reason} className="flex items-start justify-between gap-2 text-[10px]">
              <span className="text-white/50">{t(`scenarioDetail.fullText.reasons.${r.reason}`)}</span>
              <span className="font-mono text-white/70 shrink-0">{r.articles.toLocaleString()}</span>
            </div>
          ))}
        </div>
      )}
    </PrismaStageCard>
  );
}

/** The publication period as the diagram writes it: 2015-2024, ≥ 2015, ≤ 2024. */
function periodText(p: { year_min: number | null; year_max: number | null }): string {
  if (p.year_min && p.year_max) return `${p.year_min}-${p.year_max}`;
  return p.year_min ? `≥ ${p.year_min}` : p.year_max ? `≤ ${p.year_max}` : "-";
}

/** Who set the similarity threshold and when, as far as the server recorded it: never a name
 *  it does not hold (api/review.py, `_automation_provenance`). */
function thresholdWho(auto: PrismaTitleAbstract["automation"] | undefined,
                      t: (k: string) => string, lang: string): string {
  if (!auto?.threshold_chosen) return t("scenarioDetail.prisma.whoDefault");
  const date = auto.threshold_set_at ? formatDate(auto.threshold_set_at, lang) : "";
  const name = auto.threshold_set_by === "master" ? t("scenarioDetail.prisma.masterKey") : auto.threshold_set_by;
  if (name && date) return t("scenarioDetail.prisma.whoSet").replace("{name}", name).replace("{date}", date);
  if (date) return t("scenarioDetail.prisma.whoSetDate").replace("{date}", date);
  return t("scenarioDetail.prisma.whoChosen");
}

function PrismaConnector() {
  return (
    <div className="flex justify-center">
      <div className="flex flex-col items-center gap-0.5">
        <div className="w-px h-3 bg-white/20" />
        <div className="w-0 h-0 border-l-[5px] border-l-transparent border-r-[5px] border-r-transparent border-t-[6px] border-t-white/20" />
      </div>
    </div>
  );
}

export function PrismaSection({ scenarioId }: { scenarioId: string }) {
  const { t, lang } = useI18n();
  // Querying a failed source again writes on this scenario: never offered to a read-only key.
  const mayWrite = useCanWrite();
  // Le seuil de rerank, même stocké, ne figure pas au PRISMA tant que le cross-encoder est
  // éteint : la porte le lit 0, il ne retire rien.
  const ceOn = useCrossEncoderOn();
  const [data, setData] = useState<ScenarioPrisma | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Les notes de méthode du premier cadre : repliées par défaut. Elles disent comment la
  // recherche a été faite (champs interrogés, requêtes découpées, tranches d'années,
  // préprints, repli mots-clés, plafonds) : nécessaires pour une section Méthodes, mais
  // une douzaine de paragraphes au-dessus des chiffres les noyait.
  const [showNotes, setShowNotes] = useState(false);
  const [retry, setRetry] = useState<{ busy: boolean; msg: string | null; error: boolean }>(
    { busy: false, msg: null, error: false });

  useEffect(() => {
    let alive = true;    // the answer for the scenario shown, never a slower previous one
    setLoading(true);
    setError(null);
    fetchScenarioPrisma(scenarioId)
      .then((d) => { if (alive) setData(d); })
      .catch((e) => { if (alive) setError(errorText(e)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [scenarioId]);

  if (loading) return <LoadingSpinner text={t("scenarioDetail.prisma.calculatingFlow")} />;
  if (error || !data) return <ErrorBox message={error ?? t("scenarioDetail.common.errorPrisma")} />;

  // Garde-fous : selon l'avancement du scénario, l'API peut renvoyer un payload
  // partiel (section ou champ absent). Le panneau PRISMA ne doit jamais planter
  // pour autant - on substitue des objets vides / des 0 (PrismaBigNum appelle
  // value.toLocaleString() sans condition, donc un undefined ferait crasher l'app).
  const num = (v: unknown): number => (typeof v === "number" && isFinite(v) ? v : 0);
  const ident = data.identification ?? ({} as ScenarioPrisma["identification"]);
  const sem = data.semantic_screening ?? ({} as ScenarioPrisma["semantic_screening"]);
  const ft = data.full_text ?? ({} as ScenarioPrisma["full_text"]);
  const mc = data.manual_curation ?? ({} as ScenarioPrisma["manual_curation"]);
  const ev = data.evidence ?? ({} as ScenarioPrisma["evidence"]);
  // The title and abstract stage as the exported diagram draws it, closing on itself:
  // screened = retained + excluded + not yet screened (api/review.py, `_title_abstract_flow`).
  const ta = data.title_abstract ?? ({} as PrismaTitleAbstract);
  const ftStage = Boolean(data.eligibility?.fulltext_stage);
  const thrPct = `${(num(sem.threshold) * 100).toFixed(0)}%`;

  // Toutes les sources LANCÉES, pas seulement celles qui ont rapporté quelque chose :
  // filtrer sur « > 0 » faisait disparaître du tableau les sources en échec, coupées par
  // le budget ou sans clé d'API, alors que le compte affiché juste au-dessus les
  // comptait. Un relecteur lisait « 7 sources interrogées » sans pouvoir voir que PubMed
  // n'en faisait pas partie.
  // Chaque source sous SON nom : des chiffres antérieurs au repli côté serveur portent
  // encore les enregistrements sous la clé d'écriture du fetcher (« preprint »,
  // « biorxiv », « medrxiv ») à côté d'une issue sous le nom de la source, ce qui donnait
  // deux puces, « preprint 249 » sans issue et « preprints 0 · a répondu ».
  const SOURCE_OF_RECORD_KEY: Record<string, string> = {
    preprint: "preprints", biorxiv: "biorxiv_medrxiv", medrxiv: "biorxiv_medrxiv",
  };
  const outcomesKnown = ident.source_outcomes != null;
  const outcomes = ident.source_outcomes ?? {};
  // Le plafond propre des passages classés par pertinence (Crossref, et OpenAlex en
  // standard), quand il est sous le plafond commun : la production lève ce dernier à
  // 100 000 et ces deux passages gardent leurs 2 000 plus pertinents.
  const rankedCap = typeof ident.source_caps?.crossref === "number"
    && ident.per_source_cap != null && ident.source_caps.crossref < ident.per_source_cap
    ? ident.source_caps.crossref : null;
  const counts: Record<string, number> = {};
  for (const [key, v] of Object.entries(ident.by_source ?? {})) {
    const src = SOURCE_OF_RECORD_KEY[key] ?? key;
    counts[src] = (counts[src] ?? 0) + num(v);
  }
  const allSourceNames = Array.from(new Set([...Object.keys(counts), ...Object.keys(outcomes)]));
  const SEARCHED = new Set(["ok", "empty", "cached"]);
  const activeSources = allSourceNames
    .map((src) => [src, counts[src] ?? 0] as [string, number])
    .filter(([src, v]) => v > 0 || outcomes[src] != null)
    .sort((a, b) => b[1] - a[1]);
  // Le dénominateur honnête : les sources dont la réponse est DANS ces chiffres. Quand la
  // recherche n'a pas enregistré d'issues (chiffres antérieurs au registre des sources),
  // on n'en invente pas : un `?? "ok"` faisait lire « 6 sources interrogées », en vert,
  // pour une recherche dont on ne sait pas ce que chaque source a fait.
  const searchedCount: number | null = ident.sources_searched
    ?? (outcomesKnown ? activeSources.filter(([src]) => SEARCHED.has(outcomes[src] ?? "")).length : null);
  const launchedCount: number | null = ident.sources_launched
    ?? (outcomesKnown ? activeSources.length : null);
  const notSearched = [
    ...(ident.sources_failed ?? []),
    ...(ident.sources_cut_off ?? []),
    ...(ident.sources_skipped ?? []),
  ];
  // Celles qu'une relance PEUT rattraper : une source en échec ou coupée par le budget.
  // Une source SAUTÉE ne l'est pas (pas de clé, préprints exclus) : la relancer ne ferait
  // que la sauter de nouveau.
  const failedSources = [...(ident.sources_failed ?? []), ...(ident.sources_cut_off ?? [])];
  // Combien de notes de méthode sont repliées : compté sur LES MÊMES conditions que les
  // blocs rendus plus bas, pour que le lien ne promette jamais un nombre qui n'y est pas.
  const methodNotes = [
    (ident.sources_capped?.length ?? 0) > 0,
    (ident.unranked_sources ?? []).some((s) => ident.sources_capped?.includes(s)),
    (ident.title_abstract_sources?.length ?? 0) > 0,
    (ident.facets_skipped?.length ?? 0) > 0,
    Boolean(ident.local_match_capped),
    Boolean(ident.preprints_excluded),
    ident.per_source_cap != null,
    ident.method !== "rebuild" && Boolean(ident.computed_at),
  ].filter(Boolean).length
    + Object.keys(ident.split_queries ?? {}).length
    + Object.keys(ident.year_slices ?? {}).length;
  // Les sources dont la réponse incomplète a fait garder le corpus d'avant la recherche.
  const keptBecause = (ident.kept_previous_failed_sources?.length ?? 0) > 0
    ? (ident.kept_previous_failed_sources ?? [])
    : [...(ident.sources_failed ?? []), ...(ident.sources_cut_off ?? [])];
  // Un paragraphe par requête distincte RÉELLEMENT soumise : les sources à la limite d'URL
  // reçoivent la même réduction, arXiv la sienne (syntaxe `all:`), OpenAIRE la sienne
  // (quatre opérateurs au plus). Les chiffres antérieurs n'ont qu'une requête pour toutes.
  const fallbackGroups: Array<[string, string[]]> = (() => {
    const perSource = ident.keyword_fallback_queries ?? {};
    const groups = new Map<string, string[]>();
    for (const s of ident.keyword_fallback_sources ?? []) {
      const q = perSource[s] ?? ident.keyword_fallback_query ?? "";
      groups.set(q, [...(groups.get(q) ?? []), s]);
    }
    return Array.from(groups.entries());
  })();
  // Le repli mots-clés compte aussi parmi les notes repliées : un paragraphe par requête.
  const methodNotesTotal = methodNotes + fallbackGroups.length;
  const outcomeStyle = (o?: string): string =>
    o == null ? "bg-slate-800/60 text-slate-300"
      : o === "error" ? "bg-rose-900/40 text-rose-300"
      : o === "cut_by_budget" ? "bg-amber-900/40 text-amber-300"
      : o === "skipped" ? "bg-slate-800/60 text-slate-400"
      : o === "empty" ? "bg-emerald-900/20 text-emerald-300/60"
      : "bg-emerald-900/40 text-emerald-300";

  const totalRecords = num(ident.total_records ?? ident.total_records_identified);
  // L'ensemble de preuves tel que le serveur le compte, par la porte de pertinence,
  // et non une addition de deux compteurs qui ignorent le seuil de rerank : poser ce
  // second seuil faisait tomber /counts et l'onglet Corpus pendant que l'étape 4
  // continuait d'afficher le chiffre d'avant comme « ensemble de preuves final ».
  const evidenceTotal = num(ev.total ?? (num(ev.ai_auto_selected) + num(ev.manually_rescued)));
  // The last box, the number the exported diagram shows too (`included.total_included`): the
  // studies the full-text stage included, or, before its first decision, the records retained
  // at title and abstract. The card showed the relevance gate there, and the two disagreed.
  const includedTotal = num(data.included?.total_included ?? ta.retained);

  return (
    <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
      <SectionHeader
        icon={<Shield size={14} className="text-brand-400" />}
        title={t("scenarioDetail.prisma.title")}
        subtitle={t("scenarioDetail.prisma.subtitle")}
      />

      {/* The diagram as a file, drawn by the server from the same answer as this card: the
          numbers of the file are the card's (api/review.py, prisma_flow). */}
      <div data-testid="prisma-export" className="flex flex-wrap items-center justify-end gap-2"
           title={t("scenarioDetail.prisma.exportHint")}>
        <span className="text-[11px] text-muted">{t("scenarioDetail.prisma.exportLabel")}</span>
        {(["svg", "png", "docx"] as const).map((f) => (
          <ExportButton key={f} href={prismaExportUrl(scenarioId, f, lang)}
            label={t(f === "svg" ? "scenarioDetail.prisma.exportSvg"
              : f === "png" ? "scenarioDetail.prisma.exportPng" : "scenarioDetail.prisma.exportDocx")}
            title={t("scenarioDetail.prisma.exportHint")} />
        ))}
      </div>

      <div className="max-w-xl mx-auto space-y-1">

        {/* ── Stage 1: Identification ── */}
        <PrismaStageCard
          color="border-emerald-800/50 bg-emerald-950/30 text-emerald-200"
          label={t("scenarioDetail.prisma.stage1")}
          icon={<Database size={13} className="text-emerald-400" />}
        >
          <PrismaBigNum value={totalRecords} sub={
            searchedCount == null
              ? t("scenarioDetail.prisma.outcomesNotRecorded")
                  .replace("{reported}", String(activeSources.length))
              : (launchedCount ?? searchedCount) > searchedCount
                ? t("scenarioDetail.prisma.sourcesSearchedOfLaunched")
                    .replace("{searched}", String(searchedCount))
                    .replace("{launched}", String(launchedCount))
                : `${searchedCount} ${searchedCount !== 1 ? t("scenarioDetail.prisma.sourceSearchedPlural") : t("scenarioDetail.prisma.sourceSearchedSingular")}`
          } />
          {/* « records identified » = étape PRISMA d'identification : compté AVANT
              déduplication (norme PRISMA 2020), donc légitimement ≥ au corpus dédupliqué
              affiché ailleurs. La note l'explicite pour éviter la lecture « incohérence ». */}
          {/* figures_from="corpus" : scénario antérieur à la comptabilité par source - les
              nombres viennent du corpus DÉJÀ dédupliqué, donc « doublons : 0 » par
              construction. Le dire, plutôt que d'afficher un « avant déduplication » faux. */}
          <div className="text-center text-[10px] text-emerald-300/50 -mt-1">
            {ident.figures_from === "corpus"
              ? t("scenarioDetail.prisma.recordsIdentifiedNoteCorpus")
              : t("scenarioDetail.prisma.recordsIdentifiedNote")}
          </div>
          {/* Une reconstruction n'interroge AUCUNE source : elle rejoue la requête sur
              la bibliothèque locale. Le panneau appelait le résultat une recherche. */}
          {ident.method === "rebuild" && (
            <div className="text-center text-[10px] text-amber-300/80 -mt-0.5">
              {t("scenarioDetail.prisma.rebuiltFromLibrary")}
              {ident.last_search?.computed_at
                ? " " + t("scenarioDetail.prisma.lastRealSearch")
                    .replace("{date}", formatDate(ident.last_search.computed_at, lang))
                    .replace("{sources}", String(ident.last_search.sources_searched ?? 0))
                    .replace("{records}", (ident.last_search.records_identified_databases ?? 0).toLocaleString())
                : ""}
            </div>
          )}
          <div className="space-y-1">
            <PrismaRow label={t("scenarioDetail.prisma.duplicatesRemoved")} value={num(ident.duplicates_removed)} />
            {num(ident.duplicates_confirmed_by_reviewer) > 0 && (
              <p className="pl-2 text-[11px] text-muted">{t("scenarioDetail.prisma.duplicatesConfirmed").replace("{n}", num(ident.duplicates_confirmed_by_reviewer).toLocaleString(lang))}</p>
            )}
            {ident.unique_records != null && (
              <PrismaRow label={t("scenarioDetail.prisma.uniqueRecords")} value={num(ident.unique_records)} />
            )}
            {ident.figures_from === "search_run" && (
              <>
                {/* Les notices sans résumé ne sont plus retirées : la ligne ne reste que
                    pour des chiffres enregistrés avant (elle y porte un nombre). */}
                {num(ident.removed_no_abstract) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedNoAbstract")} value={num(ident.removed_no_abstract)} />
                )}
                {/* Une recherche sans préprints : un critère d'éligibilité appliqué par
                    l'outil, sur sa propre ligne (PRISMA 2020). */}
                {ident.preprints_excluded && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedPreprints")} value={num(ident.removed_preprints)} />
                )}
                {/* Out of the period OR off the strategy: never all "not matching the query". */}
                {ident.period && ident.removed_out_of_period != null && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedPeriodOnly").replace("{period}", periodText(ident.period))} value={num(ident.removed_out_of_period)} />
                )}
                <PrismaRow label={ident.period && ident.removed_out_of_period == null
                  ? t("scenarioDetail.prisma.removedOutOfPeriod").replace("{period}", periodText(ident.period))
                  : t("scenarioDetail.prisma.removedNotMatching")} value={num(ident.removed_not_matching)} />
                {num(ident.removed_other_reasons) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedOtherReasons")} value={num(ident.removed_other_reasons)} />
                )}
                {/* Passés au screening sans que la recherche les apparie, chacun sur sa
                    ligne pour que l'arithmétique tienne : le corpus d'avant une fédération
                    incomplète, et les liens qu'un relecteur a jugés (jamais supprimés). */}
                {num(ident.kept_previous_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptPreviousLinks")} value={`+${num(ident.kept_previous_links).toLocaleString()}`} accent="text-amber-300" />
                )}
                {num(ident.kept_reviewed_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptReviewedLinks")} value={`+${num(ident.kept_reviewed_links).toLocaleString()}`} />
                )}
                {/* Ajoutés à la main (fichier déposé ou panneau de recherche en direct) et non
                    retrouvés par la recherche : gardés eux aussi, sur leur ligne. */}
                {num(ident.kept_added_links) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptAddedLinks")} value={`+${num(ident.kept_added_links).toLocaleString()}`} />
                )}
                {/* Le corpus a changé depuis la recherche (reconstruction, pages tardives d'une
                    source, doublons marqués ensuite) : l'écart a sa ligne, dans son sens, pour
                    que identifiés − doublons − retraits (± depuis) = passés au screening. */}
                {num(ident.added_after_search) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.addedAfterSearch")} value={`+${num(ident.added_after_search).toLocaleString()}`} accent="text-amber-300" />
                )}
                {num(ident.removed_after_search) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedAfterSearch")} value={`−${num(ident.removed_after_search).toLocaleString()}`} accent="text-amber-300" />
                )}
                {/* A bulk rule's exclusions: removed before screening, never among the
                    records screened, the machine-derived ones as automation tools. */}
                {num(ta.removed_by_automation_rules) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedByAutomationRules")} value={`−${num(ta.removed_by_automation_rules).toLocaleString()}`} />
                )}
                {num(ta.removed_by_other_rules) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.removedByOtherRules")} value={`−${num(ta.removed_by_other_rules).toLocaleString()}`} />
                )}
                <PrismaRow label={t("scenarioDetail.prisma.recordsScreened")} value={num(ta.records_screened ?? ident.records_screened)} accent="text-emerald-300" />
                {/* Gardées SANS résumé : elles passent au screening (comptées ci-dessus),
                    jugées sur leur titre par un relecteur, jamais pertinentes sur un score. */}
                {num(ident.kept_no_abstract) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptNoAbstract")} value={num(ident.kept_no_abstract)} />
                )}
              </>
            )}
            <PrismaRow label={t("scenarioDetail.prisma.embeddedSearchable")} value={num(ident.embedded)} />
          </div>
          {/* La bibliothèque locale a sa propre ligne : PRISMA 2020 la range dans
              « autres méthodes », pas dans les bases interrogées. */}
          {num(ident.records_identified_library) > 0 && (
            <div className="space-y-1">
              <PrismaRow label={t("scenarioDetail.prisma.identifiedDatabases")} value={num(ident.records_identified_databases)} />
              <PrismaRow label={t("scenarioDetail.prisma.identifiedLibrary")} value={num(ident.records_identified_library)} />
            </div>
          )}
          {/* The files a reviewer imported, by the database or the method they declared. */}
          {num(ident.imported_records) > 0 && (
            <div className="space-y-1" data-testid="prisma-imports">
              {(ident.imported_by_source ?? []).map((r) => (
                <PrismaRow key={`${r.origin}-${r.name}`} value={num(r.records)}
                  label={t(r.origin === "database" ? "scenarioDetail.prisma.importedDatabase" : "scenarioDetail.prisma.importedOther").replace("{name}", r.name)} />
              ))}
            </div>
          )}
          {/* A trial register is no database: PRISMA 2020 counts it apart. */}
          {num(ident.records_from_registers) > 0 && (
            <div className="space-y-1" data-testid="prisma-registers">
              <PrismaRow label={t("scenarioDetail.prisma.identifiedDatabasesOnly")} value={num(ident.records_from_databases)} />
              <PrismaRow label={t("scenarioDetail.prisma.identifiedRegisters")
                .replace("{sources}", (ident.register_sources ?? []).map((r) => SOURCE_LABELS_MAP[r] ?? r).join(", "))}
                value={num(ident.records_from_registers)} />
            </div>
          )}
          {/* Les RECHERCHES. PRISMA demande les enregistrements identifiés sur toute la
              revue, et une revue vivante est cherchée plusieurs fois : les lignes
              au-dessus sont la dernière recherche. Deux cas, et ils se disent
              différemment : la somme EXACTE quand les recherches sont connues, et un
              PLANCHER pour une revue cherchée avant qu'elles soient gardées, dont
              l'histoire ne peut pas être reconstituée. */}
          {num(ident.rounds_count) > 1 && (
            <div className="space-y-1 rounded-xl border border-gold-500/20 bg-gold-500/5 p-2">
              <PrismaRow
                label={t("scenarioDetail.prisma.identifiedAllSearches").replace("{n}", String(num(ident.rounds_count)))}
                value={num(ident.records_identified_databases_all) + num(ident.records_identified_library_all)} />
              <p className="text-[11px] text-muted leading-5">
                {t("scenarioDetail.prisma.identifiedAllSearchesHint")}
              </p>
              {/* Une source rejouée du cache, déjà comptée par une recherche précédente de
                  la même requête, n'est pas recomptée : les recherches ci-dessous, chacune
                  entière, totalisent alors plus que la somme, et la carte dit de combien. */}
              {num(ident.records_replayed_not_counted) > 0 && (
                <p className="text-[11px] text-muted leading-5">
                  {t("scenarioDetail.prisma.identifiedAllSearchesReplayed")
                    .replace("{n}", num(ident.records_replayed_not_counted).toLocaleString())}
                </p>
              )}
              <div className="flex flex-wrap gap-1.5">
                {(ident.rounds ?? []).map((r, i) => {
                  const skipped = Object.entries(r.replayed_not_counted ?? {}).filter(([, n]) => n > 0);
                  const nSkipped = skipped.reduce((acc, [, n]) => acc + n, 0);
                  return (
                    <span key={i} className="rounded px-2 py-0.5 text-[10px] font-mono text-white/60 bg-white/5">
                      {formatDate(r.computed_at, lang, undefined, `#${i + 1}`)}
                      {" "}{(r.records_identified_databases + r.records_identified_library).toLocaleString()}
                      {nSkipped > 0 && (
                        <span className="text-muted">
                          {" · "}{t("scenarioDetail.prisma.identifiedRoundReplayed")
                            .replace("{n}", nSkipped.toLocaleString())
                            .replace("{sources}", skipped.map(([s]) => s).join(", "))}
                        </span>
                      )}
                    </span>
                  );
                })}
              </div>
            </div>
          )}
          {num(ident.rounds_count) <= 1 && num(ident.records_identified_floor) > 0 && (
            <div className="space-y-1 rounded-xl border border-gold-500/20 bg-gold-500/5 p-2">
              <PrismaRow label={t("scenarioDetail.prisma.identifiedFloor")}
                         value={num(ident.records_identified_floor)} />
              <p className="text-[11px] text-muted leading-5">
                {t("scenarioDetail.prisma.identifiedFloorHint")}
              </p>
            </div>
          )}
          {/* L'issue de chaque source, nommée. Une source à zéro reste dans le tableau :
              c'est la seule façon de lire qu'elle a échoué plutôt que de ne rien trouver. */}
          {activeSources.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-1 border-t border-white/5">
              {activeSources.map(([src, cnt]) => (
                <span key={src}
                      // La RAISON de l'échec dans l'infobulle : l'issue était servie nue,
                      // et diagnostiquer « openalex : échec » demandait les journaux du
                      // serveur.
                      title={[outcomes[src] ? t(`scenarioDetail.prisma.outcome.${outcomes[src]}`) : null,
                              ident.source_error_reasons?.[src] || null,
                              ident.query_fallbacks?.[src]?.detail || null]
                        .filter(Boolean).join(" : ") || undefined}
                      className={`rounded px-2 py-0.5 text-[10px] font-mono ${outcomeStyle(outcomes[src])}`}>
                  {SOURCE_LABELS_MAP[src] ?? src.toUpperCase()} {cnt.toLocaleString()}
                  {/* « n / total » quand l'API a annoncé plus que ce qu'on a gardé : au
                      plafond par source, le compte seul se lisait comme le total. */}
                  {(ident.source_totals?.[src] ?? 0) > cnt
                    ? ` / ${(ident.source_totals?.[src] ?? 0).toLocaleString()}`
                    : ""}
                  {ident.sources_capped?.includes(src) ? ` · ${t("scenarioDetail.prisma.capped")}` : ""}
                  {outcomes[src] && !SEARCHED.has(outcomes[src])
                    ? ` · ${t(`scenarioDetail.prisma.outcome.${outcomes[src]}`)}`
                    : ""}
                  {/* Beside the count, what it answers when it is not the whole strategy:
                      a reduced form (an API limit), or the general strategy searched in
                      place of the model's variant. A count alone read as the strategy's. */}
                  {(ident.keyword_fallback_sources ?? []).includes(src)
                    ? ` · ${t("scenarioDetail.prisma.reducedChip")}` : ""}
                  {ident.query_fallbacks?.[src]
                    ? ` · ${t("scenarioDetail.prisma.generalStrategyChip")}` : ""}
                  {(ident.register_sources ?? []).includes(src)
                    ? ` · ${t("scenarioDetail.prisma.registerChip")}` : ""}
                </span>
              ))}
            </div>
          )}
          {/* Le paragraphe qu'un relecteur peut citer : la recherche est-elle complète ?
              Et, juste dessous, le bouton qui y remédie : les sources en échec ne sont PAS
              mémorisées, celles qui ont répondu le sont (SOURCE_CACHE_TTL_S), donc une
              relance n'interroge que les premières. Sans ce bouton, la seule issue connue
              était de relancer la recherche entière. */}
          {(notSearched.length > 0 || ident.federation_incomplete) && (
            <div className="pt-1 space-y-1">
              <p className="text-[10px] text-amber-300/80 leading-relaxed">
                {notSearched.length > 0 && t("scenarioDetail.prisma.coverageIncomplete")
                  .replace("{sources}", notSearched.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                {ident.federation_incomplete ? ` ${t("scenarioDetail.prisma.federationIncomplete")}` : ""}
                {/* La raison, en clair sous le paragraphe : une infobulle ne se cite pas
                    dans un rapport, et c'est ce paragraphe qu'un relecteur recopie. */}
                {Object.entries(ident.source_error_reasons ?? {}).map(([src, why]) => (
                  <span key={src} className="block text-rose-300/70">
                    {(SOURCE_LABELS_MAP[src] ?? src)} : {why}
                  </span>
                ))}
              </p>
              {failedSources.length > 0 && mayWrite && (
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={retry.busy}
                    onClick={() => {
                      setRetry({ busy: true, msg: null, error: false });
                      retryFailedSources(scenarioId)
                        .then((r) => setRetry({ busy: false, error: false,
                          msg: t("scenarioDetail.prisma.retryStarted")
                            .replace("{sources}", r.retrying.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", ")) }))
                        .catch((e: Error) => setRetry({ busy: false, msg: errorText(e), error: true }));
                    }}
                    className="flex items-center gap-1.5 rounded-lg border border-amber-400/30 bg-amber-500/10 px-2.5 py-1 text-[10px] font-semibold text-amber-200 hover:bg-amber-500/20 transition disabled:opacity-50"
                  >
                    {retry.busy ? <Loader2 size={10} className="animate-spin" /> : <RefreshCw size={10} />}
                    {t("scenarioDetail.prisma.retryFailed")
                      .replace("{sources}", failedSources.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                  </button>
                  <span className="text-[10px] text-faint">{t("scenarioDetail.prisma.retryHint")}</span>
                  {retry.msg && (
                    <span className={retry.error ? "text-[10px] text-rose-300" : "text-[10px] text-brand-300"}>{retry.msg}</span>
                  )}
                </div>
              )}
            </div>
          )}
          {/* Le corpus d'avant la recherche, gardé parce qu'une source n'a pas répondu en
              entier : une relance pendant une panne d'Europe PMC faisait tomber le corpus
              de ce que seul son booléen natif apporte. Combien, pourquoi, et quoi faire. */}
          {num(ident.kept_previous_links) > 0 && keptBecause.length > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.keptPreviousNote")
                .replace("{n}", num(ident.kept_previous_links).toLocaleString())
                .replace("{sources}", keptBecause.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {/* A source searched with the general strategy because the one the model wrote
              for it found less (PubMed): its count answers that strategy, said here and
              not folded with the method notes. */}
          {Object.entries(ident.query_fallbacks ?? {}).map(([src, fb]) => (
            <p key={`fallback-${src}`} data-testid="query-fallback"
               className="text-[10px] text-amber-300/80 pt-1 leading-relaxed break-words">
              {t("scenarioDetail.prisma.queryFallbackNote")
                .replace("{source}", SOURCE_LABELS_MAP[src] ?? src)
                .replace("{first}", num(fb.first_found).toLocaleString())
                .replace("{detail}", fb.detail ? ` (${fb.detail})` : "")
                .replace("{found}", num(fb.found).toLocaleString())
                .replace("{sent}", fb.sent)}
            </p>
          ))}
          {/* ── Les notes de MÉTHODE, repliées ───────────────────────────────────
              Comment la recherche a été faite : plafonds atteints, champs interrogés,
              requêtes découpées, tranches d'années, préprints, repli mots-clés, date.
              Chacune compte pour une section Méthodes, et toutes ensemble faisaient une
              douzaine de paragraphes au-dessus des chiffres. Elles tiennent derrière un
              seul lien, qui dit combien il y en a ; rien n'est retiré. Ce qui APPELLE une
              action (une source en échec, le corpus gardé d'une recherche incomplète)
              reste au-dessus, visible. */}
          {methodNotesTotal > 0 && (
            <button
              type="button"
              onClick={() => setShowNotes((v) => !v)}
              className="w-full pt-1 text-left text-[10px] text-emerald-300/60 underline underline-offset-2 hover:text-emerald-300"
            >
              {showNotes
                ? t("scenarioDetail.prisma.methodNotesHide")
                : t("scenarioDetail.prisma.methodNotesShow").replace("{n}", String(methodNotesTotal))}
            </button>
          )}
          {showNotes && (<>
          {/* La stratégie RÉELLEMENT soumise, quand elle n'a pas été la même pour toutes.
              Sans cette ligne, les notices des sources en repli se lisaient comme le
              produit de la requête booléenne affichée au-dessus. */}
          {/* Le plafond, nommé : « pubmed 2 000 » se lisait comme un total. Cinq sources
              étaient au plafond sur le scénario de contrôle de production, sans un mot. */}
          {(ident.sources_capped?.length ?? 0) > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t(ident.search_mode === "exhaustive"
                  ? "scenarioDetail.prisma.cappedNoteExhaustive"
                  : "scenarioDetail.prisma.cappedNote")
                .replace("{sources}", (ident.sources_capped ?? [])
                  .map((s) => `${SOURCE_LABELS_MAP[s] ?? s} (${num(counts[s]).toLocaleString()} / ${num(ident.source_totals?.[s]).toLocaleString()})`)
                  .join(", "))}
            </p>
          )}
          {/* Une source dont l'ordre n'est pas la pertinence (Semantic Scholar, endpoint
              bulk) : plafonnée, elle garde un sous-ensemble ARBITRAIRE, pas ses notices les
              plus pertinentes. La note sur le plafond disait le contraire pour toutes. */}
          {(ident.unranked_sources ?? []).some((s) => ident.sources_capped?.includes(s)) && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.unrankedNote")
                .replace("{sources}", (ident.unranked_sources ?? [])
                  .filter((s) => ident.sources_capped?.includes(s))
                  .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {/* Les champs interrogés (PRISMA-S) quand ils ne sont pas ceux par défaut, et les
              sources qui ont reçu le booléen entier en plusieurs requêtes. */}
          {(ident.title_abstract_sources?.length ?? 0) > 0 && (
            <p className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.titleAbstractNote")
                .replace("{sources}", (ident.title_abstract_sources ?? [])
                  .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
            </p>
          )}
          {Object.entries(ident.split_queries ?? {}).map(([src, parts]) => (
            <p key={src} className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.splitNote")
                .replace("{source}", SOURCE_LABELS_MAP[src] ?? src)
                .replace("{n}", String(parts.length))}
            </p>
          ))}
          {/* PubMed au-delà des 10 000 notices qu'eutils rend par requête : lue en entier,
              par tranches d'années. Le total affiché reste celui de la requête entière. */}
          {Object.entries(ident.year_slices ?? {}).map(([src, years]) => {
            const over = Object.entries(ident.year_slices_capped?.[src] ?? {});
            return (
              <p key={`years-${src}`} className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
                {t("scenarioDetail.prisma.yearSlicesNote")
                  .replace("{source}", SOURCE_LABELS_MAP[src] ?? src)
                  .replace("{n}", String(years.length))
                  .replace("{years}", years.join(", "))}
                {ident.sources_capped?.includes(src) && (
                  <span className="block">{t("scenarioDetail.prisma.yearSlicesShared")}</span>
                )}
                {over.length > 0 && (
                  <span className="block text-amber-300/80">
                    {t("scenarioDetail.prisma.yearSlicesCapped")
                      .replace("{years}", over.map(([y, n]) => `${y} (${num(n).toLocaleString()})`).join(", "))}
                  </span>
                )}
              </p>
            );
          })}
          {/* Les facettes OU d'une recherche multi-facettes trop longues pour être
              fédérées : aucune base ne les a reçues, la bibliothèque locale seule. */}
          {(ident.facets_skipped?.length ?? 0) > 0 && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed break-words">
              {t("scenarioDetail.prisma.facetsSkipped")}
              {(ident.facets_skipped ?? []).map((f, i) => (
                <span key={i} className="block">
                  · {f.length > 160 ? `${f.slice(0, 160)}…` : f}
                </span>
              ))}
            </p>
          )}
          {/* La correspondance locale a atteint sa borne de lignes : le corpus peut en
              manquer, et la carte le dit plutôt qu'un total qui se lirait complet. */}
          {ident.local_match_capped && (
            <p className="text-[10px] text-amber-300/80 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.localMatchCapped")}
            </p>
          )}
          {/* L'exclusion des préprints et ses trois moyens, à citer dans une section
              Méthodes : serveurs non interrogés, exclusion dans la requête, retrait. */}
          {ident.preprints_excluded && (
            <p className="text-[10px] text-emerald-300/60 pt-1 leading-relaxed">
              {t("scenarioDetail.prisma.preprintsExcluded")}
              {(ident.preprint_sources_not_searched?.length ?? 0) > 0 && (
                <span className="block">
                  · {t("scenarioDetail.prisma.preprintsNotSearched")
                    .replace("{sources}", (ident.preprint_sources_not_searched ?? [])
                      .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                </span>
              )}
              {(ident.preprints_excluded_at_source?.length ?? 0) > 0 && (
                <span className="block">
                  · {t("scenarioDetail.prisma.preprintsAtSource")
                    .replace("{sources}", (ident.preprints_excluded_at_source ?? [])
                      .map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))}
                </span>
              )}
              <span className="block">
                · {t("scenarioDetail.prisma.preprintsRemoved")
                  .replace("{n}", num(ident.removed_preprints).toLocaleString())}
              </span>
            </p>
          )}
          {fallbackGroups.map(([q, srcs]) => (
            <p key={q} className="text-[10px] text-amber-300/80 pt-1 leading-relaxed break-words">
              {t("scenarioDetail.prisma.keywordFallback")
                .replace("{sources}", srcs.map((s) => SOURCE_LABELS_MAP[s] ?? s).join(", "))
                .replace("{keywords}", q)}
            </p>
          ))}
          {ident.per_source_cap != null && (
            <div className="text-center text-[9px] text-emerald-300/40">
              {ident.search_mode === "exhaustive"
                ? t("scenarioDetail.prisma.exhaustiveCap")
                    .replace("{cap}", ident.per_source_cap.toLocaleString())
                    .replace("{crossrefCap}", (ident.source_caps?.crossref ?? ident.per_source_cap).toLocaleString())
                : (rankedCap != null
                    ? t("scenarioDetail.prisma.perSourceCapRanked").replace("{rankedCap}", rankedCap.toLocaleString())
                    : t("scenarioDetail.prisma.perSourceCap"))
                    .replace("{cap}", ident.per_source_cap.toLocaleString())}
              {/* Une source découpée reçoit le plafond PAR MORCEAU de requête : la carte
                  annonçait un plafond par source pour ce qui en vaut plusieurs (audit A1-27). */}
              {Object.keys(ident.split_queries ?? {}).length > 0 && (
                <> {t("scenarioDetail.prisma.perSourceCapParts")
                  .replace("{sources}", Object.entries(ident.split_queries ?? {})
                    .map(([s, parts]) => `${SOURCE_LABELS_MAP[s] ?? s} (${parts.length})`).join(", "))}</>
              )}
            </div>
          )}
          {/* La date de la recherche (PRISMA-S, item 9) : elle était stockée avec les
              chiffres et ne s'affichait que pour une reconstruction. Une section Méthodes
              la demande, et c'est sur cette carte qu'on la cherche. */}
          {ident.method !== "rebuild" && ident.computed_at && (
            <div className="text-center text-[9px] text-emerald-300/40">
              {t("scenarioDetail.prisma.searchedOn").replace("{date}", formatDate(ident.computed_at, lang))}
            </div>
          )}
          </>)}
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── Stage 2: AI Semantic Pre-screening ── */}
        <PrismaStageCard
          color="border-violet-800/50 bg-violet-950/30 text-violet-200"
          label={t("scenarioDetail.prisma.stage2")}
          icon={<Sparkles size={13} className="text-violet-400" />}
        >
          <div className="grid grid-cols-2 gap-3">
            <div>
              <PrismaBigNum value={num(sem.above_threshold)} sub={t("scenarioDetail.prisma.aboveThresholdPreselected")} />
            </div>
            <div>
              <PrismaBigNum value={num(sem.below_threshold)} sub={t("scenarioDetail.prisma.belowThresholdDeprioritised")} />
            </div>
          </div>
          {/* Le TOTAL de l'étape, et son addition. Les deux grands nombres sont le corpus
              SCORÉ partagé par le seuil ; les notices sans résumé ne passent pas par lui et
              figuraient sur une ligne à part, sans jamais être additionnées : l'étape 2 ne
              retombait donc pas sur les « notices passées au screening » de l'étape 1, et
              le total n'était écrit nulle part. */}
          <p className="text-[10px] text-violet-200/70 leading-relaxed">
            {t(num(sem.no_abstract) > 0 ? "scenarioDetail.prisma.stage2TotalNoAbs"
                                        : "scenarioDetail.prisma.stage2Total")
              .replace("{total}", (num(sem.above_threshold) + num(sem.below_threshold)
                                   + num(sem.no_abstract)).toLocaleString())
              .replace("{above}", num(sem.above_threshold).toLocaleString())
              .replace("{below}", num(sem.below_threshold).toLocaleString())
              .replace("{noabs}", num(sem.no_abstract).toLocaleString())}
          </p>
          <div className="space-y-1">
            {/* Les notices sans résumé ne passent pas par le seuil : ni au-dessus ni
                au-dessous, elles attendent un relecteur qui les juge sur leur titre. */}
            {num(sem.no_abstract) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.noAbstractByTitle")} value={num(sem.no_abstract)} accent="text-amber-300" />
            )}
            <PrismaRow label={t("scenarioDetail.prisma.similarityThreshold")} value={`≥ ${(num(sem.threshold) * 100).toFixed(0)}%`} />
            {/* Le second seuil, quand il est posé : il retire des articles de l'ensemble de
                preuves, et l'étape 4 contredisait l'étape 2 sans que rien ne dise pourquoi. */}
            {ceOn && num(sem.rerank_threshold) > 0 && (
              <>
                <PrismaRow label={t("scenarioDetail.prisma.rerankThreshold")} value={`≥ ${num(sem.rerank_threshold).toFixed(2)}`} />
                <PrismaRow label={t("scenarioDetail.prisma.belowRerankThreshold")} value={num(sem.below_rerank_threshold)} />
              </>
            )}
            <PrismaRow label={t("scenarioDetail.prisma.method")} value={sem.method ?? "-"} />
            <PrismaRow
              label={t("scenarioDetail.prisma.fullTextsAvailable")}
              value={`${num(ft.with_fulltext).toLocaleString()} (${num(ft.pct).toFixed(0)}%)`}
              accent="text-violet-300"
            />
          </div>
          {/* Note traduite côté client : `ft.note` du backend est en français quelle
              que soit la langue choisie. */}
          <p className="text-[9px] opacity-40 italic">{t("scenarioDetail.prisma.fullTextNote")}</p>
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── Stage 3: title and abstract screening, as the exported diagram draws it ── */}
        <PrismaStageCard
          color="border-amber-800/50 bg-amber-950/30 text-amber-200"
          label={t("scenarioDetail.prisma.stage3")}
          icon={<ClipboardList size={13} className="text-amber-400" />}
        >
          <div className="grid grid-cols-3 gap-3">
            <div>
              <PrismaBigNum value={num(ta.included_by_reviewer ?? mc.included)} sub={t("scenarioDetail.prisma.includedByReviewer")} />
            </div>
            <div>
              <PrismaBigNum value={num(ta.excluded ?? mc.excluded)} sub={t("scenarioDetail.prisma.excluded")} />
            </div>
            <div>
              <PrismaBigNum value={num(ta.not_yet_screened ?? mc.pending)} sub={t("scenarioDetail.prisma.notYetScreened")} />
            </div>
          </div>
          <div className="space-y-1 border-t border-white/5 pt-2" data-testid="prisma-ta-excluded">
            <PrismaRow label={t("scenarioDetail.prisma.excludedByReviewer")} value={num(ta.excluded_by_reviewer ?? mc.excluded)} />
            {/* Once the queue is finished, or the threshold declared, the records below it,
                never screened, are excluded by the automation tool: named, with its threshold
                and who set it (the owner's decision of 25 December 2026). */}
            {num(ta.excluded_by_automation_tool) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.excludedByTool").replace("{thr}", thrPct)
                .replace("{who}", thresholdWho(ta.automation, t, lang))} value={num(ta.excluded_by_automation_tool)} />
            )}
            {num(ta.excluded_below_rerank) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.excludedByRerank").replace("{thr}", num(sem.rerank_threshold).toFixed(2))}
                value={num(ta.excluded_below_rerank)} />
            )}
            {num(ta.excluded_by_learned_ranking) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.excludedByLearned")} value={num(ta.excluded_by_learned_ranking)} />
            )}
            {num(ta.no_abstract_not_screened) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.noAbstractNotScreened")} value={num(ta.no_abstract_not_screened)} />
            )}
            {num(ta.awaiting_in_queue) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.awaitingInQueue")} value={num(ta.awaiting_in_queue)} accent="text-amber-300" />
            )}
            {num(ta.below_threshold_not_yet_screened) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.belowNotYet")} value={num(ta.below_threshold_not_yet_screened)} />
            )}
            {num(ta.no_abstract_not_yet_screened) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.noAbstractNotYet")} value={num(ta.no_abstract_not_yet_screened)} />
            )}
            {num(ta.not_scored) > 0 && (
              <PrismaRow label={t("scenarioDetail.prisma.notScored")} value={num(ta.not_scored)} />
            )}
            <PrismaRow label={t("scenarioDetail.prisma.rescued")} value={num(mc.manually_rescued)} accent="text-green-400" />
            <PrismaRow label={t("scenarioDetail.prisma.vetoed")} value={num(mc.manually_vetoed)} accent="text-red-400" />
            {/* « Screening terminé » disait oui dès la PREMIÈRE décision : un article
                hors sujet écarté sur 6 564 et la carte annonçait une revue achevée.
                On affiche la couverture, qui est la seule chose qu'un lecteur peut
                vérifier. */}
            <PrismaRow
              label={t("scenarioDetail.prisma.screeningComplete")}
              value={mc.screening_by_threshold
                ? t("scenarioDetail.prisma.byThreshold")
                : mc.screening_complete
                ? t("scenarioDetail.prisma.yes")
                : t("scenarioDetail.prisma.screenedOf")
                    .replace("{screened}", num(mc.screened).toLocaleString())
                    .replace("{total}", num(mc.to_screen).toLocaleString())}
              accent={mc.screening_complete ? undefined : "text-amber-300"}
            />
          </div>
          {/* Le POURQUOI des exclusions. Une restriction de portée appliquée en un clic
              peut représenter l'essentiel du total : sans le motif, elle se lit comme un
              millier de décisions article par article, et ne peut pas s'écrire dans une
              section Méthodes. */}
          {(mc.excluded_by_reason?.length ?? 0) > 0 && (
            <div className="space-y-0.5 border-t border-white/5 pt-2">
              <p className="text-[9px] font-bold uppercase tracking-wider text-muted">
                {t("scenarioDetail.prisma.exclusionReasons")}
              </p>
              {/* La dernière ligne regroupe, quand il y en a, les motifs au-delà des douze
                  premiers : la liste somme ainsi au total des exclus. */}
              {mc.excluded_by_reason!.map(r => (
                <div key={r.other ? "__other" : r.reason} className="flex items-start justify-between gap-2 text-[10px]">
                  <span className={`break-words min-w-0 ${r.other ? "text-muted italic" : "text-white/50"}`}>
                    {r.other
                      ? t("scenarioDetail.prisma.otherReasons").replace("{n}", String(r.reasons ?? 0))
                      : r.reason}
                  </span>
                  <span className="font-mono text-white/70 shrink-0">{r.articles.toLocaleString()}</span>
                </div>
              ))}
            </div>
          )}
        </PrismaStageCard>

        <PrismaConnector />

        {/* ── The full-text stage, once it has a vote ── */}
        {data.eligibility?.fulltext_stage && (
          <>
            <PrismaFullTextCard eligibility={data.eligibility} />
            <PrismaConnector />
          </>
        )}

        {/* ── Stage 4: the last box, the exported diagram's: the studies included once the
            full-text stage has decisions, else the records retained at title and abstract,
            with no eligibility figure (none was assessed). ── */}
        <PrismaStageCard
          color="border-cyan-800/50 bg-cyan-950/30 text-cyan-200"
          label={t(ftStage ? "scenarioDetail.prisma.stage4Included" : "scenarioDetail.prisma.stage4Retained")}
          icon={<BookOpen size={13} className="text-cyan-400" />}
        >
          <PrismaBigNum
            value={includedTotal}
            sub={ftStage ? t("scenarioDetail.prisma.studiesIncluded")
              : mc.screening_complete ? t("scenarioDetail.prisma.retainedFinal") : t("scenarioDetail.prisma.retainedSoFar")}
          />
          <div className="space-y-1">
            {!ftStage && (
              <>
                <PrismaRow label={t("scenarioDetail.prisma.includedByReviewer")} value={num(ta.included_by_reviewer)} />
                {num(ta.kept_by_threshold) > 0 && (
                  <PrismaRow label={t("scenarioDetail.prisma.keptByThreshold")} value={num(ta.kept_by_threshold)} />
                )}
              </>
            )}
            {/* The relevant set the analyses read is the relevance gate: while the queue is
                screened, it also holds the records still in it. Said apart, never as the
                included. */}
            {evidenceTotal !== includedTotal && (
              <PrismaRow label={t("scenarioDetail.prisma.relevantSet")} value={evidenceTotal} />
            )}
            <PrismaRow label={t("scenarioDetail.prisma.withFullTextLabel")} value={`${num(ev.with_fulltext).toLocaleString()} ${t("scenarioDetail.prisma.withFullTextOf")} ${evidenceTotal.toLocaleString()}`} />
          </div>
          {!ftStage && (
            <p data-testid="prisma-not-assessed" className="text-[10px] text-cyan-200/70 leading-relaxed">
              {t("scenarioDetail.prisma.eligibilityNotAssessed")}
            </p>
          )}
        </PrismaStageCard>
      </div>

      {!mc.screening_complete && (
        <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 mt-2">
          <p className="text-[10px] text-amber-400">
            <span className="font-semibold">{t("scenarioDetail.prisma.manualScreeningInProgress")}</span> · {num(ta.not_yet_screened ?? mc.pending).toLocaleString()} {t("scenarioDetail.prisma.articlesStillPending")}
          </p>
        </div>
      )}
    </div>
  );
}
