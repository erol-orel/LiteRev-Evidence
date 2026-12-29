// The enrichment of the articles (PICO, metadata, full text), for one scenario or the corpus.
import React from "react";
import { useI18n } from "../../i18n/LanguageProvider";
import {
  Database, RefreshCw, Zap, Globe, CheckCircle2, AlertCircle, Info, Microscope, Loader2,
} from "lucide-react";
import {
  errorText, startEnrichmentBatch, fetchEnrichmentJobs, type EnrichmentJob, type EnrichmentKind,
  fetchEnrichmentStatus, type EnrichmentStatus, type EnrichmentScope,
} from "../../lib/api";
import { pollJob, type PollHandle } from "../../lib/poll";
import { useIsKnownNotMaster, useIsMaster } from "../../lib/access";
import { SectionHeader } from "./shared";

// ─── Section: Enrichissement LLM Batch ────────────────────────────────────────

// Un lot de liens d'accès ouvert interroge Unpaywall article par article (8 s au plus
// chacun) : il garde son plafond par exécution, que le bouton dit.
const FULLTEXT_BATCH_CAP = 1000;
const ENRICHMENT_KINDS: EnrichmentKind[] = ["pico", "metadata", "fulltext"];

export function EnrichmentSection({ scenarioId }: { scenarioId?: string }) {
  const { t } = useI18n();
  // A batch (POST /pico/extract, /metadata/extract, /fulltext/fetch) is the master key's: the
  // server refuses it to a user key, even on its own scenario, whose pipeline enriches the
  // relevant articles by itself. The coverage stays readable by every key.
  const master = useIsMaster();
  const notMaster = useIsKnownNotMaster();
  const [status, setStatus] = React.useState<EnrichmentStatus | null>(null);
  const [loadingStatus, setLoadingStatus] = React.useState(false);
  // Les lots tels que le SERVEUR les décrit : ils tournent en arrière-plan, et un lot
  // lancé avant d'ouvrir l'onglet (ou avant un rechargement) se suit aussi.
  const [jobs, setJobs] = React.useState<Partial<Record<EnrichmentKind, EnrichmentJob | null>>>({});
  const [starting, setStarting] = React.useState<EnrichmentKind | null>(null);
  const [lastResult, setLastResult] = React.useState<{ type: string; msg: string; error: boolean } | null>(null);
  // Vide : tout ce qui reste à traiter. Le défaut était 100 000, un nombre que le
  // bouton affichait tel quel (« Lancer (100000 articles) »).
  const [limit, setLimit] = React.useState<number | null>(null);
  // Sur un scénario, le défaut est le sous-ensemble PERTINENT : un enrichissement
  // coûte un appel de modèle par article, et c'est ce sous-ensemble que les
  // analyses lisent. Hors scénario la question ne se pose pas.
  const [scope, setScope] = React.useState<EnrichmentScope>(scenarioId ? "relevant" : "all");
  const pollRef = React.useRef<PollHandle<unknown> | null>(null);
  const lastStatusRef = React.useRef<Partial<Record<EnrichmentKind, string>>>({});

  const loadStatus = React.useCallback(async () => {
    setLoadingStatus(true);
    try {
      const s = await fetchEnrichmentStatus(scenarioId, scenarioId ? scope : undefined);
      setStatus(s);
    } catch {/* ignore */} finally {
      setLoadingStatus(false);
    }
  }, [scenarioId, scope]);

  React.useEffect(() => { loadStatus(); }, [loadStatus]);

  // Ce qu'un lot terminé a fait, dit dans la langue de l'écran.
  const describe = React.useCallback((kind: EnrichmentKind, job: EnrichmentJob): { msg: string; error: boolean } => {
    if (job.status === "error") {
      return { msg: `${t("scenarioDetail.enrichment.errorPrefix")} ${job.error ?? ""}`, error: true };
    }
    const r = job.result ?? {};
    if (kind === "fulltext") {
      return { msg: t("scenarioDetail.enrichment.resultTexts")
        .replace("{n}", String(r.fetched ?? 0)).replace("{na}", String(r.not_available ?? 0))
        .replace("{errors}", String(r.errors ?? 0)), error: false };
    }
    return { msg: t("scenarioDetail.enrichment.resultExtracted")
      .replace("{n}", String(r.extracted ?? 0)).replace("{skipped}", String(r.skipped ?? 0))
      .replace("{errors}", String(r.errors ?? 0)), error: false };
  }, [t]);

  // Suivre les lots du serveur jusqu'à ce qu'aucun ne tourne, sans plafond. Un lot qui
  // vient de finir dit ce qu'il a fait et rafraîchit les compteurs.
  const follow = React.useCallback(() => {
    pollRef.current?.cancel();
    const h = pollJob({
      intervalMs: 3000, firstDelayMs: 0,
      read: () => fetchEnrichmentJobs(scenarioId),
      running: r => ENRICHMENT_KINDS.some(k => r.jobs[k]?.status === "running"),
      onStatus: r => {
        setJobs(r.jobs);
        for (const k of ENRICHMENT_KINDS) {
          const job = r.jobs[k];
          if (lastStatusRef.current[k] === "running" && job && job.status !== "running") {
            setLastResult({ type: k, ...describe(k, job) });
            void loadStatus();
          }
          lastStatusRef.current[k] = job?.status;
        }
      },
    });
    pollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "lost") setLastResult({ type: "", msg: t("jobs.lostContact"), error: true });
    });
  }, [scenarioId, describe, loadStatus, t]);

  React.useEffect(() => {
    follow();
    return () => { pollRef.current?.cancel(); };
  }, [follow]);

  const run = async (type: EnrichmentKind) => {
    setStarting(type);
    setLastResult(null);
    const sc = scenarioId ? scope : undefined;
    const lim = type === "fulltext" ? Math.min(limit ?? FULLTEXT_BATCH_CAP, FULLTEXT_BATCH_CAP) : limit;
    try {
      const out = await startEnrichmentBatch(type, scenarioId, lim, sc);
      setJobs(prev => ({ ...prev, [type]: out.job }));
      lastStatusRef.current[type] = "running";
      follow();
    } catch (e) {
      setLastResult({ type, msg: `${t("scenarioDetail.enrichment.errorPrefix")} ${errorText(e)}`, error: true });
    } finally {
      setStarting(null);
    }
  };

  const anyRunning = ENRICHMENT_KINDS.some(k => jobs[k]?.status === "running");
  const cardsRead = status ? Math.min(status.total, status.pico.count + (status.pico.rewrite ?? 0)) : 0;
  const cardsPct = status?.total ? Math.floor((1000 * cardsRead) / status.total) / 10 : 0;
  const JOBS = [
    {
      key: "pico" as const,
      label: t("scenarioDetail.enrichment.picoLabel"),
      desc: t("scenarioDetail.enrichment.picoDesc"),
      icon: <Microscope size={15} className="text-brand-400" />,
      // A card to improve is a card: the same count as the reading cards beside it.
      stat: status ? `${cardsRead} / ${status.total} (${cardsPct}%)` : "-",
      pct: cardsPct,
      todo: status ? status.pico.todo : null,
      rewrite: status?.pico.rewrite ?? 0,
      cap: limit ?? Infinity,
      color: "bg-brand-500",
    },
    {
      key: "metadata" as const,
      label: t("scenarioDetail.enrichment.metadataLabel"),
      desc: t("scenarioDetail.enrichment.metadataDesc"),
      icon: <Database size={15} className="text-gold-400" />,
      stat: status ? `${status.metadata.count} / ${status.total} (${status.metadata.pct}%)` : "-",
      pct: status ? status.metadata.pct : 0,
      todo: status ? status.metadata.todo : null,
      cap: limit ?? Infinity,
      color: "bg-gold-500",
    },
    {
      key: "fulltext" as const,
      label: t("scenarioDetail.enrichment.fulltextLabel"),
      desc: t("scenarioDetail.enrichment.fulltextDesc"),
      icon: <Globe size={15} className="text-forest-300" />,
      stat: status ? `${status.fulltext.count} / ${status.total} (${status.fulltext.pct}%)` : "-",
      pct: status ? status.fulltext.pct : 0,
      todo: status ? status.fulltext.todo : null,
      cap: Math.min(limit ?? FULLTEXT_BATCH_CAP, FULLTEXT_BATCH_CAP),
      color: "bg-forest-400",
    },
  ];

  return (
    <div className="space-y-5">
      <SectionHeader
        icon={<Zap size={16} className="text-gold-400" />}
        title={t("scenarioDetail.enrichment.title")}
        subtitle={t(scenarioId
          ? "scenarioDetail.enrichment.subtitleScenario"
          : "scenarioDetail.enrichment.subtitle")}
      />

      {/* The auto-enrichment note: corpus-wide (no scenarioId) and on every scenario. */}
      <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3 flex items-start gap-3">
        <Info size={14} className="text-brand-400 shrink-0 mt-0.5" />
        <div className="text-xs text-brand-200/80 leading-relaxed">
          <strong className="text-brand-300">{t("scenarioDetail.enrichment.autoEnrichmentTitle")}</strong>{t("scenarioDetail.enrichment.autoEnrichmentBody")}
        </div>
      </div>

      {/* Portée : un enrichissement coûte un appel de modèle PAR ARTICLE, et le
          sous-ensemble pertinent est une fraction du scénario. Le choix est posé
          avant le bouton, avec les deux comptes, pour qu'on sache ce qu'on lance. */}
      {scenarioId && (
        <div className="rounded-2xl border border-white/8 bg-white/3 px-4 py-3 space-y-2">
          <div className="flex items-center gap-2 flex-wrap">
            <label className="text-xs text-white/50 shrink-0">{t("scenarioDetail.enrichment.scopeLabel")}</label>
            {(["relevant", "all"] as EnrichmentScope[]).map(opt => {
              const n = status?.by_scope?.[opt]?.total;
              const on = scope === opt;
              return (
                <button
                  key={opt}
                  onClick={() => setScope(opt)}
                  aria-pressed={on}
                  disabled={anyRunning || starting !== null}
                  className={`rounded-xl border px-3 py-1.5 text-xs transition disabled:opacity-50 ${
                    on
                      ? "border-brand-500/40 bg-brand-500/15 text-brand-200"
                      : "border-white/10 text-white/50 hover:text-white hover:bg-white/8"
                  }`}
                >
                  {t(opt === "relevant"
                    ? "scenarioDetail.enrichment.scopeRelevant"
                    : "scenarioDetail.enrichment.scopeAll")}
                  {typeof n === "number" ? ` (${n.toLocaleString()})` : ""}
                </button>
              );
            })}
          </div>
          <p className="text-[11px] text-faint leading-relaxed">
            {t(scope === "relevant"
              ? "scenarioDetail.enrichment.scopeRelevantHint"
              : "scenarioDetail.enrichment.scopeAllHint")}
          </p>
        </div>
      )}

      {/* Paramètre lot */}
      <div className="flex items-center gap-3 rounded-2xl border border-white/8 bg-white/3 px-4 py-3">
        <label className="text-xs text-white/50 shrink-0">{t("scenarioDetail.enrichment.batchSizeLabel")}</label>
        <input
          type="number"
          min={1} step={100}
          value={limit ?? ""}
          placeholder={t("scenarioDetail.enrichment.batchSizeAll")}
          aria-label={t("scenarioDetail.enrichment.batchSizeLabel")}
          onChange={e => {
            const v = Math.floor(Number(e.target.value));
            setLimit(e.target.value === "" || !Number.isFinite(v) || v <= 0 ? null : v);
          }}
          className="w-24 rounded-lg border border-white/10 bg-white/5 px-2 py-1 text-xs text-white text-center placeholder:text-faint focus:outline-none focus:border-brand-500/50"
        />
        <span className="text-xs text-faint">{t("scenarioDetail.enrichment.articlesPerRun")}</span>
        <button
          onClick={loadStatus}
          disabled={loadingStatus}
          className="ml-auto flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-1.5 text-xs text-white/50 hover:text-white hover:bg-white/8 transition"
        >
          <RefreshCw size={11} className={loadingStatus ? "animate-spin" : ""} />
          {t("common.refresh")}
        </button>
      </div>

      {/* Cartes de jobs */}
      <div className="grid gap-4 sm:grid-cols-3">
        {JOBS.map(job => (
          <div key={job.key} className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
            <div className="flex items-start gap-2.5">
              {job.icon}
              <div className="flex-1 min-w-0">
                <p className="text-sm font-semibold text-white">{job.label}</p>
                <p className="text-xs text-muted mt-0.5 leading-relaxed">{job.desc}</p>
              </div>
            </div>

            {/* Barre de progression */}
            <div className="space-y-1">
              <div className="flex justify-between text-[10px] text-muted">
                <span>{t("scenarioDetail.enrichment.coverage")}</span>
                <span>{job.stat}</span>
              </div>
              <div className="h-1.5 rounded-full bg-white/5 overflow-hidden">
                <div
                  className={`h-full rounded-full transition-all ${job.color}`}
                  style={{ width: `${job.pct}%` }}
                />
              </div>
              {/* Ce que CE bouton traiterait, annoncé avant qu'on le presse. */}
              {typeof job.todo === "number" && (
                <p className="text-[10px] text-faint">
                  {job.todo > 0
                    ? t("scenarioDetail.enrichment.toProcess")
                        .replace("{n}", Math.min(job.todo, job.cap).toLocaleString())
                      + (job.todo > job.cap
                          ? " " + t("scenarioDetail.enrichment.cappedBy")
                              .replace("{n}", job.todo.toLocaleString())
                          : "")
                      + ((job.rewrite ?? 0) > 0
                          ? " · " + t("scenarioDetail.enrichment.picoRewrite").replace("{n}", (job.rewrite ?? 0).toLocaleString())
                          : "")
                    : t("scenarioDetail.enrichment.nothingToProcess")}
                </p>
              )}
              {/* Le lot tourne sur le serveur : où il en est, lu chez lui. */}
              {jobs[job.key]?.status === "running" && (
                <p className="text-[10px] text-brand-300/80">
                  {t("scenarioDetail.enrichment.progress")
                    .replace("{done}", (jobs[job.key]!.processed ?? 0).toLocaleString())
                    .replace("{total}", jobs[job.key]!.total != null ? jobs[job.key]!.total!.toLocaleString() : "?")}
                </p>
              )}
            </div>

            {(() => {
              // Le VRAI nombre : ce qui reste à traiter, borné par la taille de lot choisie
              // (et, pour les liens d'accès ouvert, par leur plafond par exécution).
              const n = typeof job.todo === "number" ? Math.min(job.todo, job.cap) : null;
              const isRunning = jobs[job.key]?.status === "running";
              if (!master) return null;
              return (
                <button
                  onClick={() => run(job.key)}
                  disabled={isRunning || starting !== null || n === 0}
                  className="w-full flex items-center justify-center gap-2 rounded-xl bg-brand-500/15 border border-brand-500/25 py-2 text-xs font-medium text-brand-300 hover:bg-brand-500/25 transition disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {isRunning || starting === job.key ? (
                    <><Loader2 size={12} className="animate-spin" /> {t("scenarioDetail.enrichment.running")}</>
                  ) : (
                    <><Zap size={12} /> {(job.key === "fulltext"
                      ? t("scenarioDetail.enrichment.launchLinks").replace("{cap}", FULLTEXT_BATCH_CAP.toLocaleString())
                      : t("scenarioDetail.enrichment.launch"))
                      .replace("{n}", n != null ? n.toLocaleString() : "?")}</>
                  )}
                </button>
              );
            })()}
          </div>
        ))}
      </div>
      {notMaster && (
        <p className="text-[11px] text-muted">{t("scenarioDetail.enrichment.masterOnly")}</p>
      )}

      {/* Résultat dernier job */}
      {lastResult && (
        <div className={`flex items-start gap-2.5 rounded-2xl border px-4 py-3 text-xs ${
          lastResult.error
            ? "border-red-500/20 bg-red-500/5 text-red-300"
            : "border-brand-500/20 bg-brand-500/5 text-brand-200"
        }`}>
          {lastResult.error ? <AlertCircle size={13} className="mt-0.5 shrink-0" /> : <CheckCircle2 size={13} className="mt-0.5 shrink-0" />}
          <span>{lastResult.type && <><strong className="font-semibold capitalize">{lastResult.type}</strong> : </>}{lastResult.msg}</span>
        </div>
      )}
    </div>
  );
}
