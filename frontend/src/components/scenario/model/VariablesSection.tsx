/* eslint-disable @typescript-eslint/no-explicit-any -- the untyped API payloads read in this file; typing them comes with TypeScript strict mode */
// The variables of a predictive scenario, its model spec, the outcome templates and the
// public data fetched for it.
import React, { useState, useEffect, useRef } from "react";
import { useI18n } from "../../../i18n/LanguageProvider";
import { formatDate } from "../../../lib/formatDate";
import { isActivationKey } from "../../../lib/a11y";
import {
  Brain, ChevronDown, ChevronUp, Database, RotateCcw, AlertTriangle, Globe, Upload, CheckCircle2,
  Info, Loader2, Bell, Sparkles, ClipboardList, X, Plus, Sliders,
} from "lucide-react";
import {
  errorText, uploadModelData, getScenarioVariables, fetchModelEvidence, generateScenarioVariables,
  getVariablesGenerationStatus, validateScenarioVariables, getModelRun, getModelDataset,
  autoFetchModelData, type DataConnector, type AutoFetchResponse, getScenarioModelSpec,
  getModelTrainStatus, listOutcomeTemplates, applyOutcomeTemplate, type OutcomeTemplate,
  type ScenarioDetail, type ModelEvidence, type ScenarioVariables, editModelSpec,
  type EditSpecPayload, type ModelRun, type ModelDataset, type ModelSpecResponse, type ProvArticle,
  modelDataTemplateUrl, hasOneHealth,
} from "../../../lib/api";
import { ExportButton } from "../../ExportButton";
import { pollJob, type PollHandle } from "../../../lib/poll";
import { useResourceCache } from "../../../lib/scenarioResource";
import { ArticleSourceLink, ErrorBox, MoreList, SectionHeader } from "../shared";
import { specKey, useDataConnectors } from "../sharedValues";
import { CostHint } from "../../CostHint";

// Familles sélectionnables (alignées sur model_trainer + _ALGO_FAMILIES côté API).
// prophet/sarimax = prévision de série temporelle (nécessite une colonne date).
const ALGO_FAMILY_OPTIONS = [
  "lightgbm", "xgboost", "gradient_boosting", "random_forest", "extremal_rf",
  "logistic_regression", "linear_regression", "elasticnet", "svm", "mlp", "knn",
  "prophet", "sarimax",
];
const TASK_TYPE_OPTIONS = ["classification", "regression", "count", "survival"];
const DTYPE_OPTIONS = ["float", "int", "bool", "category", "datetime"];

// Éditeur de spec : ajuster l'algorithme (parmi les candidats suggérés par
// l'évidence ou toute famille valide), le type de tâche, et ajouter/supprimer des
// variables - puis ré-entraîner. Le backend reconstruit le data_template et
// incrémente la version.
function SpecEditor({ scenarioId, spec, onApplied }: { scenarioId: string; spec: ModelSpecResponse; onApplied: () => void }) {
  const { t } = useI18n();
  const curFamily = spec.algorithm?.family ?? "gradient_boosting";
  const curTask = spec.outcome?.task_type ?? "classification";
  const [open, setOpen] = useState(false);
  const [family, setFamily] = useState(curFamily);
  const [taskType, setTaskType] = useState(curTask);
  const [removed, setRemoved] = useState<Set<string>>(new Set());
  const [added, setAdded] = useState<{ name: string; dtype: string; importance: string }[]>([]);
  const [addName, setAddName] = useState("");
  const [addDtype, setAddDtype] = useState("float");
  const [busy, setBusy] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [err, setErr] = useState<string | null>(null);

  // Candidats issus de l'évidence en tête de liste, puis les autres familles.
  const candidates = (spec.algorithm?.candidates ?? []).filter(c => ALGO_FAMILY_OPTIONS.includes(c));
  const familyOptions = Array.from(new Set([...candidates, ...ALGO_FAMILY_OPTIONS]));
  const feats = spec.features ?? [];
  const remainingCount = feats.filter(f => f.machine_name && !removed.has(f.machine_name)).length + added.length;
  const dirty = family !== curFamily || taskType !== curTask || removed.size > 0 || added.length > 0;

  const toggleRemove = (mn?: string) => {
    if (!mn) return;
    setRemoved(prev => { const n = new Set(prev); if (n.has(mn)) n.delete(mn); else n.add(mn); return n; });
  };
  const addFeature = () => {
    const name = addName.trim();
    if (!name) return;
    setAdded(prev => [...prev, { name, dtype: addDtype, importance: "medium" }]);
    setAddName("");
  };

  const apply = async () => {
    setBusy(true); setErr(null); setWarnings([]);
    try {
      const payload: EditSpecPayload = { retrain: true };
      if (family !== curFamily) payload.algorithm_family = family;
      if (taskType !== curTask) payload.task_type = taskType;
      if (removed.size > 0) payload.remove_features = Array.from(removed);
      if (added.length > 0) payload.add_features = added;
      const res = await editModelSpec(scenarioId, payload);
      setWarnings(res.warnings ?? []);
      setRemoved(new Set()); setAdded([]);
      onApplied();
    } catch (e) { setErr(errorText(e)); }
    finally { setBusy(false); }
  };

  return (
    <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-3">
      <button onClick={() => setOpen(o => !o)} className="w-full flex items-center justify-between">
        <span className="text-[10px] font-bold uppercase tracking-wider text-faint flex items-center gap-1.5">
          <Sliders size={12} /> {t("scenarioDetail.specEditor.title")}
        </span>
        {open ? <ChevronUp size={14} className="text-muted" /> : <ChevronDown size={14} className="text-muted" />}
      </button>
      {open && (
        <div className="space-y-3">
          <p className="text-[11px] text-muted">{t("scenarioDetail.specEditor.subtitle")}</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <label className="block">
              <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.algorithm")}</span>
              <select value={family} onChange={e => setFamily(e.target.value)}
                className="mt-1 w-full rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
                {familyOptions.map(f => (
                  <option key={f} value={f}>{f}{candidates.includes(f) ? ` · ${t("scenarioDetail.specEditor.suggested")}` : ""}</option>
                ))}
              </select>
            </label>
            <label className="block">
              <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.taskType")}</span>
              <select value={taskType} onChange={e => setTaskType(e.target.value)}
                className="mt-1 w-full rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
                {TASK_TYPE_OPTIONS.map(tt => <option key={tt} value={tt}>{t(`scenarioDetail.specEditor.task_${tt}`)}</option>)}
              </select>
            </label>
          </div>
          <div>
            <span className="text-[10px] text-muted uppercase tracking-wider">{t("scenarioDetail.specEditor.variables")} ({remainingCount})</span>
            <div className="mt-1.5 space-y-1">
              {feats.map(f => {
                const gone = f.machine_name ? removed.has(f.machine_name) : false;
                return (
                  <div key={f.machine_name} className={`flex items-center gap-2 text-[11px] rounded-lg px-2 py-1 border ${gone ? "border-rose-500/20 bg-rose-500/5" : "border-white/8 bg-white/2"}`}>
                    <span className={`flex-1 truncate ${gone ? "line-through text-muted" : "text-white/70"}`} title={f.name || f.machine_name}>{f.name || f.machine_name}</span>
                    <span className="text-[9px] text-faint font-mono">{f.dtype}</span>
                    <button onClick={() => toggleRemove(f.machine_name)} className="text-muted hover:text-rose-300"
                      title={gone ? t("scenarioDetail.specEditor.restore") : t("scenarioDetail.specEditor.remove")}
                      aria-label={`${gone ? t("scenarioDetail.specEditor.restore") : t("scenarioDetail.specEditor.remove")} ${f.name || f.machine_name}`}>
                      {gone ? <RotateCcw size={12} /> : <X size={12} />}
                    </button>
                  </div>
                );
              })}
              {added.map((a, i) => (
                <div key={`add-${i}`} className="flex items-center gap-2 text-[11px] rounded-lg px-2 py-1 border border-brand-500/25 bg-brand-500/5">
                  <span className="flex-1 truncate text-brand-200" title={a.name}>{a.name}</span>
                  <span className="text-[9px] text-faint font-mono">{a.dtype}</span>
                  <span className="text-[9px] text-brand-300/60">{t("scenarioDetail.specEditor.new")}</span>
                  <button onClick={() => setAdded(prev => prev.filter((_, j) => j !== i))} className="text-muted hover:text-rose-300"
                    aria-label={`${t("scenarioDetail.specEditor.remove")} ${a.name}`}><X size={12} /></button>
                </div>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <input value={addName} onChange={e => setAddName(e.target.value)} placeholder={t("scenarioDetail.specEditor.newVarName")}
              aria-label={t("scenarioDetail.specEditor.newVarName")}
              onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); addFeature(); } }}
              className="flex-1 min-w-[120px] rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white" />
            <select value={addDtype} onChange={e => setAddDtype(e.target.value)} aria-label={t("a11y.variableType")}
              className="rounded-lg bg-forest-950/60 border border-white/10 px-2 py-1.5 text-xs text-white">
              {DTYPE_OPTIONS.map(d => <option key={d} value={d}>{d}</option>)}
            </select>
            <button onClick={addFeature} disabled={!addName.trim()}
              className="flex items-center gap-1 rounded-lg border border-white/15 text-white/70 px-2.5 py-1.5 text-xs hover:bg-white/5 disabled:opacity-40">
              <Plus size={12} /> {t("scenarioDetail.specEditor.add")}
            </button>
          </div>
          {warnings.map((w, i) => (
            <p key={i} className="text-[11px] text-amber-300 flex items-start gap-1.5"><AlertTriangle size={12} className="mt-px shrink-0" />{w}</p>
          ))}
          {err && <p className="text-[11px] text-rose-300">{err}</p>}
          <button onClick={apply} disabled={busy || !dirty || remainingCount === 0}
            className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 text-onsolid font-semibold py-2 text-xs hover:brightness-90 transition disabled:opacity-40">
            <RotateCcw size={12} className={busy ? "animate-spin" : ""} />
            {busy ? t("scenarioDetail.specEditor.applying") : t("scenarioDetail.specEditor.applyRetrain")}
          </button>
          {remainingCount === 0 && <p className="text-[10px] text-rose-300/70 text-center">{t("scenarioDetail.specEditor.needOne")}</p>}
        </div>
      )}
    </div>
  );
}

// Outcomes GESICA prêts à l'emploi : appliquer une cible bien définie (surcharge urgences,
// occupation lits, volume/pic d'appels) en un clic, puis téléverser l'extract hospitalier.
function OutcomeTemplatePicker({ scenarioId, onApplied }: { scenarioId: string; onApplied: () => void }) {
  const { t } = useI18n();
  const [templates, setTemplates] = useState<OutcomeTemplate[]>([]);
  const [applying, setApplying] = useState<string | null>(null);
  const [applied, setApplied] = useState<string | null>(null);
  useEffect(() => { listOutcomeTemplates().then(setTemplates).catch(() => setTemplates([])); }, []);
  if (templates.length === 0) return null;
  const apply = (id: string) => {
    setApplying(id);
    applyOutcomeTemplate(scenarioId, id).then(() => { setApplied(id); onApplied(); }).catch(() => {}).finally(() => setApplying(null));
  };
  return (
    <div className="rounded-2xl border border-white/8 bg-white/2 p-4 space-y-2">
      <div className="flex items-center gap-1.5">
        <ClipboardList size={13} className="text-brand-400" />
        <span className="text-[11px] font-semibold text-white/75 uppercase tracking-wider">{t("scenarioDetail.outcomeTemplates.title")}</span>
      </div>
      <p className="text-[10px] text-muted leading-snug">{t("scenarioDetail.outcomeTemplates.hint")}</p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1">
        {templates.map(tpl => (
          <div key={tpl.id} className="rounded-xl border border-white/8 bg-white/3 p-3 space-y-1.5">
            <div className="flex items-center justify-between gap-2">
              <span className="text-[11px] font-semibold text-white/85">{tpl.name}</span>
              <span className="rounded bg-brand-500/15 text-brand-300 px-1.5 py-0.5 text-[8px] font-mono uppercase">{tpl.outcome.task_type}</span>
            </div>
            <p className="text-[10px] text-muted leading-snug">{tpl.description}</p>
            <div className="flex items-center justify-between gap-2">
              <span className="text-[8px] font-mono text-faint truncate">{tpl.algorithm.family}{tpl.algorithm.quantile ? ` · q${tpl.algorithm.quantile}` : ""}</span>
              <button type="button" onClick={() => apply(tpl.id)} disabled={applying !== null}
                className="flex items-center gap-1 shrink-0 rounded-lg bg-brand-500 text-onsolid font-semibold px-2.5 py-1 text-[10px] hover:brightness-90 transition disabled:opacity-50">
                {applying === tpl.id ? <Loader2 size={10} className="animate-spin" /> : <Plus size={10} />}
                {applied === tpl.id ? t("scenarioDetail.outcomeTemplates.applied") : t("scenarioDetail.outcomeTemplates.apply")}
              </button>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

export function VariablesSection({ detail, scenarioId, onGoToModel }: { detail: ScenarioDetail; scenarioId: string; onGoToModel?: () => void }) {
  const { t, lang } = useI18n();
  // État du modèle entraîné + des données branchées, pour relier ce panneau au
  // "Modèle Prédictif" : on montre par variable si elle est branchée, et quel
  // algorithme a réellement été entraîné.
  const [modelRun, setModelRun] = useState<ModelRun | null>(null);
  const [modelDataset, setModelDataset] = useState<ModelDataset | null>(null);
  const [modelSpec, setModelSpec] = useState<ModelSpecResponse | null>(null);
  // The three reads of the latest reload, for the scenario shown: an earlier reload (or the
  // previous scenario) answering last wrote over them.
  const modelSeq = React.useRef(0);
  React.useEffect(() => () => { modelSeq.current += 1; }, []);
  const resources = useResourceCache();
  // `fromCache`: the opening read takes the spec the page already holds; a read again after
  // a change (an upload, a generation, a template) asks the server.
  const reloadModelState = React.useCallback((fromCache: boolean = false) => {
    const mine = ++modelSeq.current;
    const mineOnly = <T,>(set: (v: T) => void) => (v: T) => { if (modelSeq.current === mine) set(v); };
    getModelRun(scenarioId).then(mineOnly(setModelRun)).catch(() => mineOnly(setModelRun)(null));
    getModelDataset(scenarioId).then(mineOnly(setModelDataset)).catch(() => mineOnly(setModelDataset)(null));
    const readSpec = () => getScenarioModelSpec(scenarioId);
    (fromCache ? resources.read(specKey(scenarioId), readSpec) : resources.revalidate(specKey(scenarioId), readSpec))
      .then(mineOnly(setModelSpec)).catch(() => mineOnly(setModelSpec)(null));
  }, [scenarioId, resources]);
  React.useEffect(() => { reloadModelState(true); }, [reloadModelState]);

  // machine_name -> article source (le plus récent / cité) pour chaque variable.
  const sourceByVar: Record<string, ProvArticle | null> = {};
  (modelSpec?.features ?? []).forEach(f => { if (f.machine_name) sourceByVar[f.machine_name] = f.best_article ?? null; });

  const trained = modelRun?.status === "ready";
  const trainedMetricValue = (() => {
    if (!trained || !modelRun?.metrics || !modelRun.metric) return null;
    const v = modelRun.metrics[modelRun.metric];
    return typeof v === "number" ? v : null;
  })();
  const val = modelDataset?.validation;
  const dataStatusFor = (machineName?: string): "plugged" | "missing_user" | "public" | "unknown" => {
    if (!machineName || !val) return "unknown";
    if ((val.matched_features ?? []).includes(machineName)) return "plugged";
    if ((val.missing_public ?? []).includes(machineName)) return "public";
    if ((val.missing_user ?? []).includes(machineName)) return "missing_user";
    return "unknown";
  };

  const [file, setFile] = useState<File | null>(null);
  const [uploading, setLoading] = useState(false);
  const [uploadResult, setUploadResult] = useState<any | null>(null);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // LLM Variables auto-fill
  const [llmVars, setLlmVars] = useState<ScenarioVariables | null>(null);
  const [llmLoading, setLlmLoading] = useState(false);
  const [llmGenerating, setLlmGenerating] = useState(false);
  const [llmGenStatus, setLlmGenStatus] = useState<string | null>(null);
  const [llmValidating, setLlmValidating] = useState(false);
  const [llmError, setLlmError] = useState<string | null>(null);
  const llmPollRef = useRef<PollHandle<unknown> | null>(null);
  // Anti-setState-après-démontage : garde-fou pour le suivi d'entraînement lancé
  // depuis l'upload (le poll ci-dessous peut survivre au démontage).
  const mountedRef = useRef(true);
  const trainPollRef = useRef<PollHandle<unknown> | null>(null);

  // Ce que l'extraction a LU de chaque entrée du modèle. Deux mesures différentes vivent
  // côte à côte : `evidence_count` compte les articles dont le résumé MENTIONNE le nom de
  // la variable, celle-ci les articles dont l'extraction la RAPPORTE, parce que le codebook
  // la leur a demandée par son nom. Lecture seule, sans appel de modèle.
  const [modelEv, setModelEv] = useState<ModelEvidence | null>(null);

  const loadLlmVars = React.useCallback(() => {
    setLlmLoading(true);
    getScenarioVariables(scenarioId)
      .then(d => { setLlmVars(d); setLlmLoading(false); })
      .catch(() => { setLlmLoading(false); });
    fetchModelEvidence(scenarioId, lang).then(setModelEv).catch(() => setModelEv(null));
  }, [scenarioId, lang]);

  React.useEffect(() => {
    loadLlmVars();
    return () => { llmPollRef.current?.cancel(); };
  }, [loadLlmVars]);

  // Démontage : stoppe le suivi d'entraînement et bloque tout setState tardif.
  React.useEffect(() => () => {
    mountedRef.current = false;
    trainPollRef.current?.cancel();
  }, []);

  // Suivre la génération jusqu'à ce que le serveur ne la dise plus en cours. Une erreur
  // réseau passagère n'affiche plus « Erreur de génération » : seules plusieurs de suite
  // arrêtent le suivi, et l'écran dit alors que la génération continue sans doute.
  const followGeneration = React.useCallback(() => {
    llmPollRef.current?.cancel();   // pas d'orphelin
    const h = pollJob({
      intervalMs: 5000,
      read: () => getVariablesGenerationStatus(scenarioId),
      running: s => s.status === "running",
    });
    llmPollRef.current = h as PollHandle<unknown>;
    h.promise.then(out => {
      if (out.kind === "cancelled") return;
      setLlmGenStatus(null);
      setLlmGenerating(false);
      if (out.kind === "lost") { setLlmError(t("jobs.lostContact")); return; }
      if (out.status.status === "error") {
        setLlmError(out.status.error ?? t("scenarioDetail.variables.genError"));
        return;
      }
      loadLlmVars();
      reloadModelState();   // le model_spec devient "ready" à la fin de la génération
                            // → rafraîchir pour afficher « Ajuster le modèle » sans reload
    });
  }, [scenarioId, loadLlmVars, reloadModelState, t]);

  // Polling si generation en cours
  React.useEffect(() => {
    if (!llmVars || llmVars.status !== 'generating') return;
    setLlmGenStatus(t("scenarioDetail.variables.genInProgress"));
    followGeneration();
    return () => { llmPollRef.current?.cancel(); };
  }, [llmVars, followGeneration, t]);

  const handleGenerateLlm = async () => {
    setLlmGenerating(true);
    setLlmGenStatus(t("scenarioDetail.variables.genStarting"));
    setLlmError(null);
    try {
      await generateScenarioVariables(scenarioId);
      followGeneration();
    } catch (e) {
      setLlmGenerating(false);
      setLlmGenStatus(null);
      setLlmError(errorText(e));
    }
  };

  const handleValidateLlm = async () => {
    setLlmValidating(true);
    try {
      await validateScenarioVariables(scenarioId, {});
      loadLlmVars();
      reloadModelState();   // garder le spec (et « Ajuster le modèle ») synchrone après validation
    } catch (e) {
      setLlmError(errorText(e));
    } finally {
      setLlmValidating(false);
    }
  };

  const handleDragOver = (e: React.DragEvent) => {
    e.preventDefault();
  };

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault();
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      setFile(e.dataTransfer.files[0]);
      setUploadResult(null);
      setUploadError(null);
    }
  };

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    if (e.target.files && e.target.files.length > 0) {
      setFile(e.target.files[0]);
      setUploadResult(null);
      setUploadError(null);
    }
  };

  const handleUpload = async () => {
    if (!file) return;
    setLoading(true);
    setUploadError(null);
    setUploadResult(null);
    try {
      // Branche les données sur le pipeline modèle : validation + (si suffisant)
      // entraînement automatique. Plus besoin de cliquer "Entraîner".
      const res = await uploadModelData(scenarioId, file);
      setUploadResult(res);
      setFile(null);
      // Rafraîchit l'état modèle/données ; si l'entraînement a démarré, on le suit.
      getModelDataset(scenarioId).then(setModelDataset).catch(() => {});
      if (res.training_started) {
        // Suivi jusqu'à la fin RÉELLE de l'entraînement. Une erreur réseau y mettait fin
        // en silence (`.catch(() => {})`) : le modèle affiché restait le précédent.
        trainPollRef.current?.cancel();
        const h = pollJob({
          intervalMs: 3000, firstDelayMs: 2000,
          read: () => getModelTrainStatus(scenarioId),
          running: s => s.status === "running",
        });
        trainPollRef.current = h as PollHandle<unknown>;
        h.promise.then(out => {
          if (!mountedRef.current || out.kind === "cancelled") return;   // composant démonté
          if (out.kind === "lost") { setUploadError(t("jobs.lostContact")); return; }
          if (out.status.status === "error") {
            setUploadError(out.status.error ?? t("scenarioDetail.variables.uploadError"));
          }
          getModelRun(scenarioId).then(r => { if (mountedRef.current) setModelRun(r); }).catch(() => {});
        });
      }
    } catch (err) {
      setUploadError(errorText(err, t("scenarioDetail.variables.uploadError")));
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-4">

      {/* Banniere LLM Variables - pretes a valider */}
      {llmVars && !llmVars.status && !llmVars._validated && llmVars.predictor_variables && llmVars.predictor_variables.length > 0 && (
        <div className="rounded-2xl border border-gold-500/30 bg-gold-500/8 px-4 py-3 flex items-start gap-3">
          <Bell size={14} className="text-gold-400 shrink-0 mt-0.5" />
          <div className="flex-1 min-w-0">
            <p className="text-xs font-semibold text-gold-300 mb-1">
              {t("scenarioDetail.variables.llmBannerTitle")}
            </p>
            <p className="text-[10px] text-gold-200/70 leading-relaxed">
              {llmVars.predictor_variables?.length ?? 0} {t("scenarioDetail.variables.llmBannerBodyPart1")} {llmVars._meta?.pico_articles_used ?? '?'} {t("scenarioDetail.variables.llmBannerBodyPart2")}{llmVars._meta?.relevant_total != null ? `${t("scenarioDetail.variables.llmBannerBodyRelevantPrefix")}${llmVars._meta.relevant_total}${t("scenarioDetail.variables.llmBannerBodyRelevantSuffix")}` : ''}{llmVars._meta?.corpus_total != null ? `, ${llmVars._meta.corpus_total}${t("scenarioDetail.variables.llmBannerBodyCorpusSuffix")}` : (llmVars._meta?.relevant_total != null ? ')' : '')}{t("scenarioDetail.variables.llmBannerBodyClose")}
            </p>
          </div>
          <button onClick={handleValidateLlm} disabled={llmValidating}
            className="shrink-0 flex items-center gap-1.5 rounded-xl bg-gold-500/20 hover:bg-gold-500/30 border border-gold-500/30 text-gold-300 font-semibold px-3 py-1.5 text-xs transition disabled:opacity-50">
            {llmValidating ? (<Loader2 size={11} className="animate-spin" />) : (<CheckCircle2 size={11} />)}
            {t("scenarioDetail.variables.validate")}
          </button>
        </div>
      )}

      {/* Banniere : variables validees */}
      {llmVars && llmVars._validated && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-2.5 flex items-center gap-2">
          <CheckCircle2 size={12} className="text-brand-400 shrink-0" />
          <p className="text-[10px] text-brand-300">
            {/* A spec written without a date (the demo's seed) said "validated on ." */}
            {llmVars._generated_at
              ? `${t("scenarioDetail.variables.validatedBannerPrefix")} ${formatDate(llmVars._generated_at, lang)}.`
              : t("scenarioDetail.variables.validatedBanner")}
          </p>
        </div>
      )}

      {/* Etat vide : pas d'articles disponibles */}
      {llmVars && llmVars.status === 'empty' && (
        <div className="rounded-2xl border border-slate-500/20 bg-slate-500/5 px-4 py-3 flex items-start gap-3">
          <div className="text-xs text-slate-300/80">
            <strong className="text-slate-200">{t("scenarioDetail.variables.emptyTitle")}</strong> : {(llmVars as any).message ?? t("scenarioDetail.variables.emptyDefaultMsg")}
          </div>
        </div>
      )}

      {/* Pas encore générés : un GET ne lance plus la génération (un appel de modèle que
          personne n'authentifiait) ; le bouton ci-dessous est la voie, et il porte la clé. */}
      {llmVars && llmVars.status === 'not_generated' && (
        <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 px-4 py-3 flex items-start gap-3">
          <Sparkles size={14} className="text-brand-300 shrink-0 mt-0.5" />
          <div className="text-xs text-brand-100/80">
            <strong className="text-brand-300">{t("scenarioDetail.variables.notGeneratedTitle")}</strong> : {(llmVars as any).message ?? t("scenarioDetail.variables.notGeneratedDefaultMsg")}
          </div>
        </div>
      )}

      {/* Bouton generer + erreur */}
      <div className="flex items-center gap-3 flex-wrap">
        <button onClick={handleGenerateLlm} disabled={llmGenerating || llmLoading}
          className="flex items-center gap-1.5 rounded-xl border border-brand-500/30 bg-brand-500/10 hover:bg-brand-500/20 text-brand-300 font-medium px-3 py-1.5 text-xs transition disabled:opacity-50">
          {llmGenerating ? (<Loader2 size={11} className="animate-spin" />) : (<Brain size={11} />)}
          {t("scenarioDetail.variables.generateFromPico")}
        </button>
        <CostHint kind="variables" calls={1} />
        {llmGenStatus && (
          <span className="text-[10px] text-gold-400 flex items-center gap-1">
            <Loader2 size={10} className="animate-spin" />{llmGenStatus}
          </span>
        )}
        {llmError && <span className="text-[10px] text-rose-400">{llmError}</span>}
      </div>

      {/* Variables LLM generees */}
      {llmVars && !llmVars.status && llmVars.predictor_variables && llmVars.predictor_variables.length > 0 && (
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <SectionHeader
              icon={<Brain size={14} className="text-brand-400" />}
              title={t("scenarioDetail.variables.modelVariablesTitle")}
              subtitle={`${llmVars._meta?.pico_articles_used != null
                ? `${t("scenarioDetail.variables.modelVariablesSubtitlePart1")} ${llmVars._meta.pico_articles_used} ${t("scenarioDetail.variables.modelVariablesSubtitlePart2")}`
                : t("scenarioDetail.variables.modelVariablesSubtitleNoCount")}${llmVars._meta?.relevant_total != null ? ` · ${llmVars._meta.relevant_total}${t("scenarioDetail.variables.modelVariablesSubtitleRelevant")}` : ''}${llmVars._meta?.corpus_total != null ? `${t("scenarioDetail.variables.modelVariablesSubtitleCorpusPrefix")}${llmVars._meta.corpus_total}${t("scenarioDetail.variables.modelVariablesSubtitleCorpusSuffix")}` : ''}`}
            />
            <div className="flex gap-2">
              {llmVars._validated ? (
                <span className="rounded-full bg-brand-500/10 border border-brand-500/20 px-2.5 py-1 text-[10px] font-semibold text-brand-300">{t("scenarioDetail.variables.validated")}</span>
              ) : (
                <span className="rounded-full bg-gold-500/10 border border-gold-500/20 px-2.5 py-1 text-[10px] font-semibold text-gold-300">{t("scenarioDetail.variables.pendingValidation")}</span>
              )}
            </div>
          </div>

          {/* Lien opérationnel avec le Modèle Prédictif */}
          <div className="rounded-2xl border border-white/10 bg-white/2 px-4 py-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-[11px]">
            <span className="flex items-center gap-1.5 text-white/60">
              <span className={`h-1.5 w-1.5 rounded-full ${llmVars._validated ? 'bg-brand-400' : 'bg-gold-400'}`} />
              {llmVars._validated ? t("scenarioDetail.variables.specValidated") : t("scenarioDetail.variables.specToValidate")}
            </span>
            <span aria-hidden="true" className="text-white/20">·</span>
            <span className="flex items-center gap-1.5 text-white/60">
              <Database size={11} />
              {modelDataset?.status === 'ready' ? `${modelDataset.n_rows?.toLocaleString() ?? '?'} ${t("scenarioDetail.variables.rowsPlugged")}` : t("scenarioDetail.variables.noDataPlugged")}
            </span>
            <span aria-hidden="true" className="text-white/20">·</span>
            <span className="flex items-center gap-1.5 text-white/60">
              <Brain size={11} />
              {trained ? `${t("scenarioDetail.variables.modelPrefix")} ${modelRun?.family}${trainedMetricValue != null ? ` · ${modelRun?.metric} ${trainedMetricValue.toFixed(3)}` : ''}` : t("scenarioDetail.variables.modelNotTrained")}
            </span>
            {onGoToModel && (
              <button onClick={onGoToModel}
                className="ml-auto flex items-center gap-1 rounded-lg border border-brand-500/30 bg-brand-500/10 text-brand-300 px-2.5 py-1 font-semibold hover:bg-brand-500/20 transition">
                {t("scenarioDetail.common.openPredictiveModel")}
              </button>
            )}
          </div>

          {/* Outcome principal LLM */}
          {llmVars.primary_outcome && (
            <div className="rounded-2xl border border-gold-500/10 bg-gold-500/5 p-4 space-y-1">
              <p className="text-[10px] font-bold uppercase tracking-wider text-gold-400">{t("scenarioDetail.variables.primaryOutcome")}</p>
              <p className="text-sm font-medium text-gold-200">{llmVars.primary_outcome.name}</p>
              <p className="text-xs text-white/55">{llmVars.primary_outcome.definition}</p>
              <p className="text-[10px] text-faint">{t("scenarioDetail.variables.measurement")} {llmVars.primary_outcome.measurement} - {t("scenarioDetail.variables.timeframe")} {llmVars.primary_outcome.timeframe}{llmVars.primary_outcome.unit ? ` · ${t("scenarioDetail.variables.unit")} ${llmVars.primary_outcome.unit}` : ''}</p>
              <ArticleSourceLink a={modelSpec?.outcome?.best_article} />
            </div>
          )}

          {/* Seuils d'interprétation de l'outcome (issus des évidences) */}
          {llmVars.alert_thresholds && (
            <div className="rounded-2xl border border-white/10 bg-white/3 p-4 space-y-2.5">
              <p className="text-[10px] font-bold uppercase tracking-wider text-white/50">
                {t("scenarioDetail.variables.outcomeThresholdsTitle")} <span className="text-faint normal-case font-normal">{t("scenarioDetail.variables.outcomeThresholdsSubtitle")}</span>
              </p>
              {(["green", "orange", "red"] as const).map((lvl) => {
                const band0 = llmVars.alert_thresholds?.[lvl];
                if (!band0) return null;
                const cfg = {
                  green:  { dot: "bg-emerald-400", cls: "text-emerald-300", def: t("scenarioDetail.variables.thresholdNormal") },
                  orange: { dot: "bg-amber-400",   cls: "text-amber-300",   def: t("scenarioDetail.variables.thresholdTension") },
                  red:    { dot: "bg-rose-400",     cls: "text-rose-300",    def: t("scenarioDetail.variables.thresholdAlert") },
                }[lvl];
                // Articles sources de la modalité (pool pertinent), résolus côté serveur.
                const band = modelSpec?.alert_thresholds?.[lvl];
                const srcArts = band?.provenance_articles?.length
                  ? band.provenance_articles
                  : (band?.best_article ? [band.best_article] : []);
                return (
                  <div key={lvl} className="flex items-start gap-2.5">
                    <span className={`mt-1 h-2 w-2 shrink-0 rounded-full ${cfg.dot}`} />
                    <div className="min-w-0">
                      <p className="text-xs">
                        <span className={`font-semibold ${cfg.cls}`}>{band0.label || cfg.def}</span>
                        {band0.range && <span className="ml-2 font-mono text-white/70">{band0.range}</span>}
                      </p>
                      {(band0.rationale || band0.description) && (
                        <p className="text-[10px] text-muted leading-snug">{band0.rationale || band0.description}</p>
                      )}
                      <MoreList items={srcArts} initial={3}
                        render={(a, i) => <ArticleSourceLink key={i} a={a} label={t("scenarioDetail.common.ref")} />} />
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="border-b border-white/5 text-[10px] text-white/50 uppercase tracking-wider">
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableVariable")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableType")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableDefinition")}</th>
                  <th className="py-2.5 px-3">{t("scenarioDetail.variables.tableSource")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableEvidence")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableAvailability")}</th>
                  <th className="py-2.5 px-3 text-center">{t("scenarioDetail.variables.tableImportance")}</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/5 text-xs">
                {llmVars.predictor_variables?.map((v, i) => (
                  <tr key={i} className="hover:bg-white/1">
                    <td className="py-3 px-3">
                      <p className="font-mono text-brand-300 font-medium">{v.name}</p>
                      {v.machine_name && <p className="text-[10px] text-faint font-mono mt-0.5">{t("scenarioDetail.variables.columnPrefix")} {v.machine_name}</p>}
                      {v.machine_name && <ArticleSourceLink a={sourceByVar[v.machine_name]} />}
                    </td>
                    <td className="py-3 px-3">
                      <span className="rounded bg-white/5 border border-white/10 px-1.5 py-0.5 text-[10px] text-white/50">{v.type}</span>
                    </td>
                    <td className="py-3 px-3 text-white/70 leading-5 max-w-[200px]">{v.definition}</td>
                    <td className="py-3 px-3 text-white/50 font-mono text-[11px]">
                      {(v.source === 'seir' || v._seir_role === 'derived')
                        ? t("scenarioDetail.variables.seirSourceLabel")
                        : v._seir_role === 'parameter'
                        ? t("scenarioDetail.variables.seirParamSourceLabel")
                        : v.data_source}
                    </td>
                    {/* La preuve, en deux mesures qui ne disent pas la même chose : les
                        articles dont l'extraction RAPPORTE la variable (le codebook la leur
                        a demandée), et à défaut les articles qui la MENTIONNENT. Jamais un
                        zéro quand le registre ne sait pas : une mention n'est pas une
                        lecture, et l'absence de jointure n'est pas l'absence de preuve. */}
                    <td className="py-3 px-3 text-center">
                      {(() => {
                        // Rapproché par POSITION : les deux listes sortent du même spec
                        // stocké, et le nom affiché ici peut être une traduction.
                        const ev = modelEv?.variables?.[i];
                        if (ev?.register_count != null && ev.register_variable) {
                          const top = ev.register_values.slice(0, 3)
                            .map(x => `${x.label} ${x.n}`).join(", ");
                          // Le nom de la QUESTION est affiché, pas seulement en infobulle :
                          // deux prédicteurs qui posent la même question du codebook
                          // portent le même nombre, et sans ce nom le lecteur y verrait
                          // une coïncidence ou une erreur.
                          return (
                            <span title={`${ev.register_name || ev.register_variable}${top ? ` - ${top}` : ""}`}
                              className="inline-flex flex-col items-center gap-0.5">
                              <span className="font-mono text-[11px] text-brand-300">
                                {ev.register_level} <span className="text-[9px] uppercase tracking-wider text-faint">{t("scenarioDetail.variables.evidenceRead")}</span>
                              </span>
                              <span className="max-w-[120px] truncate text-[9.5px] text-muted">{ev.register_name || ev.register_variable}</span>
                            </span>
                          );
                        }
                        if (v.evidence_count != null) {
                          return (
                            <span title={t("scenarioDetail.variables.evidenceMentionedHint")}
                              className="inline-flex flex-col items-center gap-0.5">
                              <span className="font-mono text-[11px] text-white/55">
                                {v.evidence_level ?? v.evidence_count} <span className="text-[9px] uppercase tracking-wider text-faint">{t("scenarioDetail.variables.evidenceMentioned")}</span>
                              </span>
                            </span>
                          );
                        }
                        return <span className="text-faint">-</span>;
                      })()}
                    </td>
                    <td className="py-3 px-3 text-center">
                      {(() => {
                        // Le sous-modèle SEIR prend le pas : une variable DÉRIVÉE est
                        // remplie automatiquement ; un PARAMÈTRE (R0/CFR…) n'est pas une
                        // feature du prédicteur (il alimente le SEIR).
                        if (v._seir_role === 'parameter') {
                          return (
                            <span title={t("scenarioDetail.variables.tipSeirParam")} className="inline-flex items-center gap-1.5 text-[10px] font-semibold text-muted">
                              <span className="h-1.5 w-1.5 rounded-full bg-white/30" />{t("scenarioDetail.variables.statusSeirParam")}
                            </span>
                          );
                        }
                        if (v._seir_role === 'derived' || v.source === 'seir') {
                          return (
                            <span title={t("scenarioDetail.variables.tipSeirDerived")} className="inline-flex items-center gap-1.5 text-[10px] font-semibold text-violet-300">
                              <span className="h-1.5 w-1.5 rounded-full bg-violet-400" />{t("scenarioDetail.variables.statusSeirDerived")}
                            </span>
                          );
                        }
                        // Statut clair (pastille + libellé + couleur, jamais la couleur
                        // seule - accessibilité). Sans jeu de données chargé, on déduit
                        // la disponibilité de la source déclarée de la variable.
                        let st = dataStatusFor(v.machine_name);
                        if (st === 'unknown') {
                          const auto = !!(v as any).public_provider
                            || (v as any).source === 'public_api'
                            || /public|api|m[ée]t[ée]o|open[- ]?data|open-?meteo/i.test(v.data_source ?? '');
                          st = auto ? 'public' : 'missing_user';
                        }
                        const cfg = ({
                          plugged:      { dot: 'bg-emerald-400', cls: 'text-emerald-300', label: t("scenarioDetail.variables.statusPlugged") },
                          public:       { dot: 'bg-sky-400',     cls: 'text-sky-300',     label: t("scenarioDetail.variables.statusPublic") },
                          missing_user: { dot: 'bg-amber-400',   cls: 'text-amber-300',   label: t("scenarioDetail.variables.statusMissingUser") },
                        } as const)[st as 'plugged' | 'public' | 'missing_user'];
                        const tip = st === 'plugged' ? t("scenarioDetail.variables.tipPlugged")
                          : st === 'public' ? t("scenarioDetail.variables.tipPublic")
                          : t("scenarioDetail.variables.tipMissingUser");
                        return (
                          <span title={`${v.machine_name ?? ''} - ${tip}`} className={`inline-flex items-center gap-1.5 text-[10px] font-semibold ${cfg.cls}`}>
                            <span className={`h-1.5 w-1.5 rounded-full ${cfg.dot}`} />
                            {cfg.label}
                          </span>
                        );
                      })()}
                    </td>
                    <td className="py-3 px-3 text-center">
                      <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${
                        v.importance === 'high' ? 'bg-brand-500/15 text-brand-300' :
                        v.importance === 'medium' ? 'bg-gold-500/15 text-gold-300' :
                        'bg-white/5 text-muted'
                      }`}>{v.importance}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {/* Les deux dénominateurs, dits une fois sous le tableau : « lu » se compte sur
              les articles que l'extraction a lus, « mentionné » sur les pertinents. */}
          {modelEv?.status === "ok" && (
            <p className="text-[10px] leading-4 text-faint">
              {t("scenarioDetail.variables.evidenceNote")
                .replace("{matched}", String(modelEv.matched))
                .replace("{total}", String(modelEv.n_variables))
                .replace("{read}", String(modelEv.denominator))
                .replace("{relevant}", String(modelEv.evidence_count_denominator ?? "?"))}
            </p>
          )}

          {/* Algorithme recommande */}
          {llmVars.recommended_algorithm && (
            <div className="rounded-2xl border border-white/8 bg-white/3 p-4 space-y-2">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <p className="text-[10px] font-bold uppercase tracking-wider text-faint">{t("scenarioDetail.variables.recommendedAlgorithm")}</p>
                {trained && (
                  <span className="rounded-full bg-brand-500/15 text-brand-300 px-2 py-0.5 text-[10px] font-semibold">
                    {t("scenarioDetail.variables.trainedPrefix")} {modelRun?.family}{trainedMetricValue != null ? ` · ${modelRun?.metric} ${trainedMetricValue.toFixed(3)}` : ''}
                  </span>
                )}
              </div>
              <p className="text-sm font-semibold text-white">{llmVars.recommended_algorithm.primary}</p>
              <p className="text-xs text-white/55">{llmVars.recommended_algorithm.rationale}</p>
              {llmVars.recommended_algorithm.alternatives?.length > 0 && (
                <p className="text-[10px] text-faint">{t("scenarioDetail.variables.alternatives")} {llmVars.recommended_algorithm.alternatives.join(', ')}</p>
              )}
              <ArticleSourceLink a={modelSpec?.algorithm?.best_article} />
            </div>
          )}

          {/* Outcomes GESICA prêts à l'emploi (surcharge urgences, appels, occupation lits…) :
              des cibles hospitalières, d'une revue One Health seulement ; une revue générique
              (une question clinique, d'éducation...) n'en a que faire. */}
          {hasOneHealth(detail) && (
            <OutcomeTemplatePicker scenarioId={scenarioId} onApplied={() => reloadModelState()} />
          )}

          {/* Éditeur de spec : choisir l'algorithme (candidats de l'évidence),
              le type de tâche, ajouter/supprimer des variables, puis ré-entraîner. */}
          {/* Keyed on the spec's version: the editor seeds its selects from the spec
              once, at mount, and kept showing the previous family and task after a
              template, a proposal or another edit changed them (audit A8-33). */}
          {modelSpec?.status === "ready" && (
            <SpecEditor key={`spec-${modelSpec.version ?? 0}-${modelSpec.algorithm?.family ?? ""}-${modelSpec.outcome?.task_type ?? ""}`}
              scenarioId={scenarioId} spec={modelSpec} onApplied={() => reloadModelState()} />
          )}
        </div>
      )}

    {/* L'outcome et les variables (générés par LLM) sont présentés plus haut dans
        cet onglet ; les anciens encadrés (vides pour les scénarios utilisateur) ont
        été retirés. Restent les bases de données requises et l'import de données. */}
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
        {/* Sources de données requises par le MODÈLE (et non la source de la
            littérature). On préfère required_databases du spec généré ; à défaut
            on liste detail.databases. */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Globe size={14} className="text-brand-400" />}
            title={t("scenarioDetail.variables.requiredSourcesTitle")}
            subtitle={t("scenarioDetail.variables.requiredSourcesSubtitle")}
          />
          {(() => {
            const feeds = ((llmVars as any)?.required_databases as string[] | undefined)
              ?? detail.databases ?? [];
            return feeds.length > 0 ? (
              <div className="space-y-2">
                {feeds.map((db, i) => (
                  <div key={i} className="flex items-center gap-2.5 rounded-xl border border-white/5 bg-white/3 px-3 py-2.5 text-xs text-white/70">
                    <Database size={12} className="text-brand-400 shrink-0" />
                    <span>{db}</span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-faint italic">{t("scenarioDetail.variables.requiredSourcesEmpty")}</p>
            );
          })()}
        </div>

        {/* Auto-remplissage des variables publiques (Phase 2) */}
        <AutoFetchPanel
          scenarioId={scenarioId}
          spec={modelSpec}
          onFetched={() => { getModelDataset(scenarioId).then(setModelDataset).catch(() => {}); }}
        />

        {/* Zone d'upload interactif */}
        <div className="rounded-3xl border border-white/10 bg-white/3 p-5 space-y-4">
          <SectionHeader
            icon={<Upload size={14} className="text-brand-400" />}
            title={t("scenarioDetail.variables.importTitle")}
            subtitle={t("scenarioDetail.variables.importSubtitle")}
          />

          <div
            role="button"
            tabIndex={0}
            onDragOver={handleDragOver}
            onDrop={handleDrop}
            onClick={() => fileInputRef.current?.click()}
            onKeyDown={(e) => { if (isActivationKey(e)) fileInputRef.current?.click(); }}
            className="border-2 border-dashed border-white/10 hover:border-brand-500/30 bg-white/2 hover:bg-white/5 rounded-2xl p-6 text-center cursor-pointer transition flex flex-col items-center gap-2"
          >
            <input
              type="file"
              ref={fileInputRef}
              onChange={handleFileChange}
              accept=".csv,.xlsx,.xls"
              className="hidden"
            />
            <Upload size={24} aria-hidden="true" className="text-white/35" />
            <p className="text-xs text-white/70 font-medium">{t("scenarioDetail.variables.dropHere")}</p>
            <p className="text-[10px] text-faint">{t("scenarioDetail.variables.acceptedFormats")}</p>
            {file && (
              <div className="mt-2 rounded-lg bg-brand-500/10 border border-brand-500/20 px-2.5 py-1 text-[11px] text-brand-300 font-mono">
                {file.name} ({(file.size / 1024).toFixed(1)} KB)
              </div>
            )}
          </div>

          {/* The blank template: the exact headers the upload expects, and what each column
              is. Retyping the column names listed above made a typo a missing column. */}
          {modelSpec?.status === "ready" && (
            <div data-testid="data-template" className="flex flex-wrap items-center gap-2"
                 title={t("scenarioDetail.variables.templateHint")}>
              <span className="text-[11px] text-muted">{t("scenarioDetail.variables.templateLabel")}</span>
              {(["csv", "xlsx"] as const).map((f) => (
                <ExportButton key={f} href={modelDataTemplateUrl(scenarioId, f, lang)}
                  label={t(f === "csv" ? "scenarioDetail.variables.templateCsv" : "scenarioDetail.variables.templateXlsx")}
                  title={t("scenarioDetail.variables.templateHint")} />
              ))}
            </div>
          )}

          {file && (
            <button
              onClick={handleUpload}
              disabled={uploading}
              className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 hover:bg-brand-400 text-forest-950 font-semibold py-2 text-xs transition disabled:opacity-50"
            >
              <RotateCcw size={12} className={uploading ? "animate-spin" : ""} />
              {uploading ? t("scenarioDetail.variables.importing") : t("scenarioDetail.variables.launchImport")}
            </button>
          )}

          {uploadError && <ErrorBox message={uploadError} />}

          {uploadResult && (
            <div className="rounded-2xl border border-brand-500/20 bg-brand-500/5 p-4 space-y-3">
              <div className="flex items-center gap-1.5 text-brand-300 text-xs font-semibold">
                <CheckCircle2 size={14} /> {t("scenarioDetail.variables.dataPlugged")}
              </div>
              <div className="rounded-lg bg-forest-900/50 p-2 text-[10px] font-mono text-white/50 space-y-1">
                <div>{t("scenarioDetail.variables.rows")} <span className="text-brand-300">{uploadResult.n_rows}</span> · {t("scenarioDetail.variables.columns")} <span className="text-brand-300">{uploadResult.n_cols}</span></div>
                {uploadResult.validation?.matched_features && (
                  <div>{t("scenarioDetail.variables.recognizedVariables")} <span className="text-brand-300">{uploadResult.validation.matched_features.length}</span></div>
                )}
                {(uploadResult.validation?.missing_user?.length ?? 0) > 0 && (
                  <div className="text-gold-300">{t("scenarioDetail.variables.toProvide")} {uploadResult.validation!.missing_user!.join(", ")}</div>
                )}
              </div>
              {uploadResult.training_started ? (
                <div className="flex items-start gap-1.5 text-[11px] text-brand-300">
                  <Loader2 size={12} className="animate-spin shrink-0 mt-0.5" />
                  <span>{t("scenarioDetail.variables.trainingStartedPrefix")} <strong>{t("scenarioDetail.variables.trainingStartedTab")}</strong>.</span>
                </div>
              ) : (
                <div className="flex items-start gap-1 text-[10px] text-muted">
                  <Info size={10} className="shrink-0 mt-0.5" />
                  <span>{uploadResult.validation?.readiness?.reasons?.[0] ?? t("scenarioDetail.variables.insufficientData")}</span>
                </div>
              )}
              {onGoToModel && (
                <button onClick={onGoToModel} className="text-[10px] font-semibold text-brand-300 hover:text-brand-200">
                  {t("scenarioDetail.common.openPredictiveModel")}
                </button>
              )}
            </div>
          )}
        </div>
    </div>
    </div>
  );
}

// Heuristic default: map a public variable's machine_name to a likely connector+variable.
function _guessConnector(mn: string, connectors: DataConnector[]): { id: string; var: string } | null {
  const n = (mn || "").toLowerCase();
  const first = (cid: string): { id: string; var: string } | null => {
    const c = connectors.find(x => x.id === cid);
    return c && c.variables[0] ? { id: cid, var: c.variables[0].machine_name } : null;
  };
  const match = (cid: string): { id: string; var: string } | null => {
    const c = connectors.find(x => x.id === cid);
    const v = c?.variables.find(v => {
      const vn = v.machine_name.toLowerCase();
      return n.includes(vn.split("_")[0]) || vn.includes(n.split("_")[0]);
    });
    return c && v ? { id: cid, var: v.machine_name } : first(cid);
  };
  if (/(temp|humid|precip|wind|weather|met[eé]o)/.test(n)) return match("open-meteo-weather");
  if (/(pm2|pm10|no2|o3|ozone|air|pollut)/.test(n)) return match("open-meteo-air-quality");
  if (/(rsv|sars|sewage)/.test(n)) return match("eawag-wastewater");   // per-virus loads (archive)
  // clinical influenza-like-illness / ARI consultation incidence → FOPH Sentinella (live)
  if (/(ili|ari|grippal|grippe|influenza.?like|consultation|sentinella|incidence)/.test(n)) return match("foph-sentinella-ili");
  if (/(wastewater|viral.?load|influenza|flu|ww)/.test(n)) return match("foph-wastewater");  // live influenza WW
  return null;
}

const _REGION_OPTS = ["geneva", "lausanne", "sion", "neuchatel", "fribourg", "jura"];

// Slice 3b - per-variable pickers: for each PUBLIC data-template column, choose a
// connector + variable, set a shared region/date window + frequency, and fetch the
// dataset automatically instead of uploading a CSV.
function AutoFetchPanel({ scenarioId, spec, onFetched }: {
  scenarioId: string; spec: ModelSpecResponse | null; onFetched: () => void;
}) {
  const { t } = useI18n();
  const connectors = useDataConnectors();
  const [region, setRegion] = useState("geneva");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [freq, setFreq] = useState("W");
  const [autoTrain, setAutoTrain] = useState(true);
  const [sel, setSel] = useState<Record<string, { enabled: boolean; connectorId: string; variable: string }>>({});
  const [fetching, setFetching] = useState(false);
  const [result, setResult] = useState<AutoFetchResponse | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const publicFeatures = (spec?.features ?? []).filter(f => f.source === "public_api" && f.machine_name);

  useEffect(() => {
    if (!publicFeatures.length || !connectors.length) return;
    setSel(prev => {
      const next = { ...prev };
      for (const f of publicFeatures) {
        const mn = f.machine_name!;
        if (next[mn]) continue;
        const g = _guessConnector(mn, connectors);
        next[mn] = { enabled: !!g, connectorId: g?.id ?? "", variable: g?.var ?? "" };
      }
      return next;
    });
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [connectors.length, publicFeatures.length]);

  if (!publicFeatures.length) return null;   // nothing public → panel hidden entirely
  const AF = "scenarioDetail.variables.autoFetch";
  const varsFor = (cid: string) => connectors.find(c => c.id === cid)?.variables ?? [];
  const setRow = (mn: string, patch: Partial<{ enabled: boolean; connectorId: string; variable: string }>) =>
    setSel(prev => ({ ...prev, [mn]: { ...prev[mn], ...patch } }));

  const doFetch = async () => {
    const mappings = publicFeatures
      .filter(f => { const s = sel[f.machine_name!]; return s?.enabled && s.connectorId && s.variable; })
      .map(f => ({ template_column: f.machine_name!, connector_id: sel[f.machine_name!].connectorId, connector_variable: sel[f.machine_name!].variable }));
    if (!mappings.length || !startDate || !endDate) { setErr(t(`${AF}.needSelection`)); return; }
    setFetching(true); setErr(null); setResult(null);
    try {
      const res = await autoFetchModelData(scenarioId, { region, start_date: startDate, end_date: endDate, frequency: freq, mappings, auto_train: autoTrain });
      setResult(res); onFetched();
    } catch (e) { setErr(errorText(e)); }
    finally { setFetching(false); }
  };

  return (
    <div className="rounded-3xl border border-brand-500/20 bg-brand-500/5 p-5 space-y-4">
      <SectionHeader icon={<Database size={14} className="text-brand-400" />} title={t(`${AF}.title`)} subtitle={t(`${AF}.subtitle`)} />
      <div className="grid grid-cols-2 gap-2 text-[11px]">
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.region`)}</span>
          <select value={region} onChange={e => setRegion(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80">
            {_REGION_OPTS.map(r => <option key={r} value={r}>{r}</option>)}
          </select>
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.frequency`)}</span>
          <select value={freq} onChange={e => setFreq(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80">
            <option value="W">{t(`${AF}.freqWeekly`)}</option>
            <option value="D">{t(`${AF}.freqDaily`)}</option>
            <option value="MS">{t(`${AF}.freqMonthly`)}</option>
          </select>
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.from`)}</span>
          <input type="date" value={startDate} onChange={e => setStartDate(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80" />
        </label>
        <label className="space-y-1"><span className="text-white/50">{t(`${AF}.to`)}</span>
          <input type="date" value={endDate} onChange={e => setEndDate(e.target.value)} className="w-full rounded-lg bg-forest-900/60 border border-white/10 px-2 py-1.5 text-white/80" />
        </label>
      </div>
      <div className="space-y-1.5">
        {publicFeatures.map(f => {
          const mn = f.machine_name!; const s = sel[mn] ?? { enabled: false, connectorId: "", variable: "" };
          return (
            <div key={mn} className="flex items-center gap-2 rounded-xl border border-white/5 bg-white/3 px-2.5 py-2 text-[11px]">
              <input type="checkbox" checked={s.enabled} onChange={e => setRow(mn, { enabled: e.target.checked })} className="accent-brand-500"
                aria-label={f.name || mn} />
              <span className="w-28 shrink-0 truncate text-white/70" title={f.name || mn}>{f.name || mn}</span>
              <select value={s.connectorId} onChange={e => setRow(mn, { connectorId: e.target.value, variable: varsFor(e.target.value)[0]?.machine_name ?? "" })}
                aria-label={`${f.name || mn}: ${t(`${AF}.pickConnector`)}`}
                className="flex-1 min-w-0 rounded-lg bg-forest-900/60 border border-white/10 px-1.5 py-1 text-white/80">
                <option value="">{t(`${AF}.pickConnector`)}</option>
                {connectors.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
              <select value={s.variable} onChange={e => setRow(mn, { variable: e.target.value })} disabled={!s.connectorId}
                aria-label={`${f.name || mn}: ${t(`${AF}.pickVariable`)}`}
                className="flex-1 min-w-0 rounded-lg bg-forest-900/60 border border-white/10 px-1.5 py-1 text-white/80 disabled:opacity-40">
                <option value="">{t(`${AF}.pickVariable`)}</option>
                {varsFor(s.connectorId).map(v => <option key={v.machine_name} value={v.machine_name}>{v.label}</option>)}
              </select>
            </div>
          );
        })}
      </div>
      <label className="flex items-center gap-1.5 text-[10px] text-white/50">
        <input type="checkbox" checked={autoTrain} onChange={e => setAutoTrain(e.target.checked)} className="accent-brand-500" />
        {t(`${AF}.autoTrain`)}
      </label>
      <button onClick={doFetch} disabled={fetching}
        className="w-full flex items-center justify-center gap-1.5 rounded-xl bg-brand-500 hover:bg-brand-400 text-forest-950 font-semibold py-2 text-xs transition disabled:opacity-50">
        {fetching ? <Loader2 size={12} className="animate-spin" /> : <Database size={12} />}
        {fetching ? t(`${AF}.fetching`) : t(`${AF}.fetch`)}
      </button>
      {err && <ErrorBox message={err} />}
      {result && (
        <div className="rounded-lg bg-forest-900/50 p-2 text-[10px] font-mono text-white/50 space-y-1">
          <div>{t(`${AF}.rows`)} <span className="text-brand-300">{result.n_rows}</span> · {t(`${AF}.filled`)} <span className="text-brand-300">{(result.filled_columns || []).join(", ") || "-"}</span></div>
          {(result.still_needed_user_columns?.length ?? 0) > 0 && (
            <div className="text-gold-300">{t(`${AF}.stillNeeded`)} {result.still_needed_user_columns.join(", ")}</div>
          )}
          {Object.keys(result.fetch_errors || {}).length > 0 && (
            <div className="text-rose-300">{t(`${AF}.errors`)} {Object.entries(result.fetch_errors).map(([k, v]) => `${k}: ${v}`).join(" · ")}</div>
          )}
          {result.training_started && <div className="text-brand-300">{t(`${AF}.trainingStarted`)}</div>}
        </div>
      )}
    </div>
  );
}
