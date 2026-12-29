"""UMAP/HDBSCAN clustering of a scenario corpus and its per-language summaries.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import Depends, Query
from sqlalchemy import text

from .core import (_msg, _norm_lang, app, engine, logger, may_spend, require_api_key_if_forced,
                   register_job_registry)
from .documents import _llm_lang_directive
from .scenario_store import (_get_scenario_name, _get_scenario_threshold, _get_user_scenario_or_404,
                             relevance_order_sql, relevant_gate_tail_sql)
from llm_usage import is_transient_llm_error
from llm_usage import model_for as _model

# ── Encoder JSON pour types numpy ────────────────────────────────────────────
class _NumpyEncoder(json.JSONEncoder):
    def default(self, obj):
        import numpy as np
        if isinstance(obj, (np.integer,)): return int(obj)
        if isinstance(obj, (np.floating,)): return float(obj)
        if isinstance(obj, np.ndarray): return obj.tolist()
        return super().default(obj)

# ── Tâches de clustering en cours ────────────────────────────────────────────
_clustering_jobs: dict[str, dict] = {}  # scenario_id -> {"status": "running"|"done"|"error", "result": ...}


def _forget_clustering_result(scenario_id: str) -> None:
    """Oublie le dernier clustering gardé en mémoire pour ce scénario, sauf un calcul en
    cours. Appelé quand le sous-ensemble pertinent change (mark_corpus_moved) :
    sans cela, `/clustering` resservait de mémoire ce que la base venait de périmer."""
    job = _clustering_jobs.get(scenario_id)
    if job is not None and job.get("status") != "running":
        _clustering_jobs.pop(scenario_id, None)


def _hdbscan_min_cluster_size(n_docs: int) -> int:
    """La taille minimale d'un thème pour HDBSCAN. PURE.

    C'était `max(3, n // 15)` : sur les 1 043 articles pertinents de HPAI_last, tout thème
    de moins de 69 articles finissait « non classé », et sur 3 000 articles le seuil
    montait à 200. Un thème de 30 articles est un thème. Au cinquantième, 1 043 articles
    font des thèmes à partir de 20, et le plancher de 5 garde HDBSCAN loin du bruit sur
    un petit corpus."""
    return max(5, int(n_docs) // 50)


#: Seconds UMAP's process is given before it is terminated and the map falls back to PCA.
UMAP_TIMEOUT_S = max(10, int(os.getenv("UMAP_TIMEOUT_S", "60") or 60))
#: Articles above which UMAP is not started: it would be terminated at the timeout anyway.
#: Measured on 1,536-dimension vectors, 4 cores, a process of its own (WP-19): about 12 s to
#: start (imports and numba's compilation) then 5.5 s per thousand articles, 30 s for 3,000
#: (CLUSTER_MAX_DOCS), 44 s for 6,000; 8,000 is the last size under the 60 s timeout there.
UMAP_MAX_DOCS = max(100, int(os.getenv("UMAP_MAX_DOCS", "8000") or 8000))
#: The share of the documents that must carry a stored vector for the map to be drawn from
#: the vectors (the others are left out, and counted); under it, from TF-IDF, for all.
VECTOR_MIN_SHARE = 0.5
_REPO_ROOT = Path(__file__).resolve().parent.parent


def _umap_2d(matrix, n_neighbors: int, timeout: float | None = None) -> tuple[Any, dict]:
    """UMAP's 2D projection of `matrix`, computed in a process of its own
    (`api.umap_projection`) that is terminated at `timeout` seconds. Returns (projection or
    None, what happened): `status` is `done`, `timeout`, `skipped` (more rows than
    UMAP_MAX_DOCS), `unavailable` (umap is not installed) or `error`.

    It ran in a daemon thread joined with a 60 s timeout: past it, the clustering fell back
    while UMAP went on beside it, holding a core and its memory, and nothing could stop it
    (audit A7-13)."""
    import numpy as np
    timeout = UMAP_TIMEOUT_S if timeout is None else float(timeout)
    info: dict[str, Any] = {"timeout_s": timeout, "max_docs": UMAP_MAX_DOCS}
    n = int(matrix.shape[0])
    if n > UMAP_MAX_DOCS:
        return None, {**info, "status": "skipped"}
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="literev-umap-") as tmp:
        src, dst = os.path.join(tmp, "in.npy"), os.path.join(tmp, "out.npy")
        np.save(src, np.asarray(matrix, dtype=np.float32))
        try:
            # `run` kills the process when the timeout expires, then reaps it.
            res = subprocess.run([sys.executable, "-m", "api.umap_projection", src, dst, str(int(n_neighbors))],
                                 cwd=str(_REPO_ROOT), capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            logger.warning(f"UMAP terminated after {timeout:.0f} s on {n} documents")
            return None, {**info, "status": "timeout", "seconds": round(time.monotonic() - t0, 1)}
        except Exception as e:                               # noqa: BLE001 - no process at all
            logger.warning(f"UMAP process: {e}")
            return None, {**info, "status": "error"}
        seconds = round(time.monotonic() - t0, 1)
        if res.returncode != 0 or not os.path.exists(dst):
            tail = (res.stderr or "").strip().splitlines()[-1:] or [""]
            status = "unavailable" if "No module named 'umap'" in (res.stderr or "") else "error"
            logger.warning(f"UMAP process ended with {res.returncode} on {n} documents: {tail[0][:200]}")
            return None, {**info, "status": status, "seconds": seconds}
        out = np.load(dst)
    if out.shape != (n, 2):
        return None, {**info, "status": "error", "seconds": seconds}
    return out, {**info, "status": "done", "seconds": seconds}


def _stored_vectors(docs: list) -> tuple[list[int], Any]:
    """The positions of the documents whose stored vector is usable, and their matrix
    (float32), or ([], None). A vector of another dimension than most is not usable."""
    import numpy as np
    from collections import Counter
    vecs = []
    for i, d in enumerate(docs):
        es = d.get("embedding_str")
        if es:
            # Parsing numpy en float32 (4 octets/valeur) : la liste de floats Python
            # (~24 octets/valeur, 1536 par doc) pesait ~900 Mo pour 25 000 docs.
            v = np.fromstring(es.strip("[]"), sep=",", dtype=np.float32)
            if v.size:
                vecs.append((i, v))
    if not vecs:
        return [], None
    dim = Counter(v.size for _, v in vecs).most_common(1)[0][0]
    kept = [(i, v) for i, v in vecs if v.size == dim]
    return [i for i, _ in kept], np.stack([v for _, v in kept]).astype(np.float32, copy=False)


def _cluster_core(
    docs: list,
    texts: list[str],
    *,
    openai_key: str | None = None,
    allow_openai_embeddings: bool = False,
    tfidf_min_df: int = 2,
) -> dict:
    """Cœur partagé du clustering (utilisé par l'endpoint à la demande ET le pipeline).

    Chaîne : embeddings (pgvector DB → OpenAI optionnel → repli TF-IDF) → UMAP 2D (dans
    un processus à part, arrêté à UMAP_TIMEOUT_S, `_umap_2d`) → HDBSCAN, avec repli
    K-Means+SVD si UMAP/HDBSCAN échoue. Retourne labels, projection 2D, méthode, les
    artefacts TF-IDF nécessaires à la construction des clusters (feature_names, matrice),
    et `docs` : les documents PROJETÉS, auxquels labels et projection correspondent.

    Un document sans vecteur stocké était placé au CENTROÏDE du corpus (audit A7-14) : un
    amas de points au milieu de la carte, rangés dans le groupe qui l'entoure. Quand la
    carte se dessine sur les vecteurs, il en est laissé dehors, et compté
    (`n_docs_no_vector`) ; quand moins de VECTOR_MIN_SHARE des documents en ont un, la carte
    se dessine sur le TF-IDF de tous, et personne n'est laissé dehors.
    """
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.cluster import KMeans
    from sklearn.decomposition import TruncatedSVD, PCA

    # 1) Embeddings pgvector stockés en DB (privilégiés)
    embeddings_matrix = None
    embedding_source = "tfidf"
    n_no_vector = 0
    if any(d.get("embedding_str") for d in docs):
        try:
            keep, matrix = _stored_vectors(docs)
            if len(keep) >= 5 and len(keep) >= VECTOR_MIN_SHARE * len(docs):
                n_no_vector = len(docs) - len(keep)
                if n_no_vector:
                    docs = [docs[i] for i in keep]
                    texts = [texts[i] for i in keep]
                embeddings_matrix = matrix
                embedding_source = "db_pgvector"
        except Exception as e:
            logger.warning(f"_cluster_core: embeddings DB inutilisables: {e}")

    vectorizer = TfidfVectorizer(max_features=800, stop_words="english",
                                 min_df=tfidf_min_df, max_df=0.9, ngram_range=(1, 2))
    X_tfidf = vectorizer.fit_transform(texts)
    feature_names = vectorizer.get_feature_names_out()

    # 2) Sinon, génération OpenAI (optionnelle)
    if embeddings_matrix is None and allow_openai_embeddings and openai_key:
        try:
            from llm_usage import MeteredOpenAI as _OAI
            _oai = _OAI(api_key=openai_key, timeout=90.0)
            all_vecs: list = []
            batch_texts = [t[:2000] for t in texts]
            for i in range(0, len(batch_texts), 100):
                resp = _oai.embeddings.create(model=_model("embedding"),
                                              input=batch_texts[i:i + 100])
                all_vecs.extend([e.embedding for e in resp.data])
            embeddings_matrix = np.array(all_vecs, dtype=np.float32)
            embedding_source = "openai_api"
        except Exception as e:
            logger.warning(f"_cluster_core: embeddings OpenAI échoués: {e}")

    umap_input = embeddings_matrix if embeddings_matrix is not None else X_tfidf.toarray()

    # 3) UMAP 2D dans un processus à part, arrêté à UMAP_TIMEOUT_S
    embedding_2d, umap_info = _umap_2d(umap_input, min(10, len(docs) - 1))
    del umap_input
    labels = None
    method_used = "kmeans_fallback"

    # 4) HDBSCAN sur la projection 2D
    if embedding_2d is not None:
        try:
            import hdbscan as hdbscan_lib
            clusterer = hdbscan_lib.HDBSCAN(
                min_cluster_size=_hdbscan_min_cluster_size(len(docs)), min_samples=2,
                metric="euclidean", cluster_selection_method="eom",
            )
            labels = clusterer.fit_predict(embedding_2d)
            method_used = "embeddings_umap_hdbscan" if embeddings_matrix is not None else "tfidf_umap_hdbscan"
        except Exception as e:
            logger.warning(f"_cluster_core HDBSCAN: {e}")

    # 5) Repli K-Means + SVD (si UMAP a expiré ou HDBSCAN a échoué)
    projection = "umap"
    if labels is None:
        n_clusters = max(3, min(8, len(docs) // 15))
        svd = TruncatedSVD(n_components=min(50, X_tfidf.shape[1] - 1, len(docs) - 1), random_state=42)
        X_reduced = svd.fit_transform(X_tfidf)
        labels = KMeans(n_clusters=n_clusters, random_state=42, n_init=5, max_iter=100).fit_predict(X_reduced)
        if embedding_2d is None:
            embedding_2d = PCA(n_components=2, random_state=42).fit_transform(X_reduced)
            projection = "pca"
        method_used = "kmeans_fallback"

    return {
        "labels": labels,
        "embedding_2d": embedding_2d,
        "method": method_used,
        "feature_names": feature_names,
        # Matrice TF-IDF gardée CREUSE (la version dense pesait 160 Mo pour
        # 25 000 docs × 800 termes) ; les moyennes par cluster se font dessus.
        "X_dense": X_tfidf,
        "embedding_source": embedding_source,
        # Les documents projetés (sans ceux qui n'ont pas de vecteur), et ce que la carte
        # dit d'elle-même : combien sont laissés dehors, et si UMAP l'a dessinée.
        "docs": docs,
        "n_no_vector": n_no_vector,
        "projection": {"method": projection, "umap": umap_info},
    }


CLUSTER_MAX_DOCS = max(200, int(os.getenv("CLUSTER_MAX_DOCS", "3000")))


#: Ce qu'un article doit porter pour être placé sur la carte des thèmes : un résumé.
#: Le titre seul ne fait pas un point exploitable par TF-IDF ni par UMAP.
_CLUSTERABLE_SQL = "d.abstract IS NOT NULL AND LENGTH(d.abstract) > 50"


def _clustering_docs(scenario_id: str, threshold: float, cap: int | None = None,
                     counts: dict | None = None) -> tuple[list, int]:
    """Documents à clusteriser pour un scénario : le sous-ensemble PERTINENT (≥ seuil
    sémantique OU inclus manuellement ; jamais les exclus) qui porte un résumé, plafonné
    aux `cap` plus pertinents DANS L'ORDRE DE PERTINENCE de l'application
    (`relevance_order_sql` : inclus d'abord, puis reranké, puis similarité), avec le
    vecteur du résumé. Renvoie (docs, nombre total d'articles PERTINENTS).

    Sans plafond, 25 000 documents = 25 000 embeddings à parser puis UMAP sur une
    matrice 25 000 × 1536 : 88 s et un pic de 3 Go de RAM - de quoi faire tuer le
    processus API sur le serveur. Les clusters sont visuellement identiques sur les
    3 000 articles les plus pertinents.

    Trois écarts avec le reste de l'application ont été refermés :
      - le plafond triait par similarité seule, en ignorant le rerank, alors que sur un
        corpus thématique le cosinus classe le hors-sujet au-dessus du sujet (cf.
        scenario_store) : les 3 000 dessinés n'étaient pas les 3 000 plus pertinents ;
      - un filtre `project_context = 'literev'` écartait des articles que tous les
        compteurs disent pertinents : « pertinent » veut dire la même chose partout ;
      - les articles sans résumé exploitable sortaient AUSSI du total, si bien que
        « 3 000 sur N » sous-estimait le sous-ensemble pertinent. Le total les compte
        désormais, et `counts` (s'il est fourni) reçoit le détail : `relevant`,
        `clusterable` (avec un résumé) et `no_abstract` (laissés hors de la carte)."""
    cap = CLUSTER_MAX_DOCS if cap is None else max(5, int(cap))
    _relevant = f"""
        FROM literature_document d
        JOIN article_scenarios asn ON asn.document_id = d.id
        WHERE asn.scenario_id = :sid
          AND (d.is_duplicate IS NULL OR d.is_duplicate = FALSE)
          AND {relevant_gate_tail_sql('d', 'asn', ':thr')}
    """
    with engine.connect() as conn:
        _n = conn.execute(text(f"""
            SELECT COUNT(*) AS relevant,
                   COUNT(*) FILTER (WHERE {_CLUSTERABLE_SQL}) AS clusterable
            {_relevant}
        """), {"sid": scenario_id, "thr": threshold}).mappings().first() or {}
        n_total = int(_n.get("relevant") or 0)
        n_clusterable = int(_n.get("clusterable") or 0)
        if counts is not None:
            counts.update({"relevant": n_total, "clusterable": n_clusterable,
                           "no_abstract": max(0, n_total - n_clusterable)})
        docs = list(conn.execute(text(f"""
            SELECT d.id, d.title, d.abstract, d.year, d.journal,
                   (
                       SELECT c.embedding::text
                       FROM document_chunk c
                       WHERE c.document_id = d.id
                         AND c.embedding IS NOT NULL
                       -- Vecteur représentatif = le résumé (title_abstract) en
                       -- priorité pour TOUS les docs (cohérent) ; repli 1er chunk.
                       ORDER BY (c.chunk_type = 'title_abstract') DESC, c.id
                       LIMIT 1
                   ) AS embedding_str
            {_relevant}
              AND {_CLUSTERABLE_SQL}
            ORDER BY {relevance_order_sql('d', 'asn')}
            LIMIT :cap
        """), {"sid": scenario_id, "thr": threshold, "cap": cap}).mappings().all())
    return docs, n_total


# ── Caches de visualisation persistés en DB (scenario_settings) ───────────────
# Un SEUL couple load/save par visualisation, partagé par le pipeline, le
# précalcul et les endpoints - plus de duplication ni de cache /tmp éphémère.

_VIZ_COLS = {
    "clustering": ("clustering_json", "clustering_generated_at"),
    "kg": ("knowledge_graph_json", "kg_generated_at"),
    "concepts": ("concept_graph_json", "concept_graph_generated_at"),
}


def _save_viz_cache(scenario_id: str, col: str, payload: dict) -> bool:
    """Upsert un JSON de visualisation dans scenario_settings (colonnes de _VIZ_COLS).
    Renvoie True si la base l'a bien reçu."""
    _jc, _at = _VIZ_COLS[col]
    try:
        with engine.begin() as _c:
            _c.execute(text(f"""
                INSERT INTO scenario_settings (scenario_id, {_jc}, {_at}, updated_at)
                VALUES (:sid, CAST(:p AS jsonb), NOW(), NOW())
                ON CONFLICT (scenario_id) DO UPDATE
                SET {_jc} = CAST(:p AS jsonb), {_at} = NOW(), updated_at = NOW()
            """), {"sid": scenario_id, "p": json.dumps(payload, default=str)})
        return True
    except Exception as _e:
        logger.warning(f"_save_viz_cache {col} {scenario_id}: {_e}")
        return False


# Durée de vie du cache de visualisation en base. Le cache est REFAIT à chaque
# reconstruction du corpus (recherche, pipeline), c'est cela qui le tient à jour ; une
# expiration courte ne faisait que relancer un calcul de 40 s (clustering) ou de
# plusieurs secondes (graphe) sous les yeux de l'utilisateur le lendemain de la construction.
VIZ_CACHE_TTL_S = int(os.getenv("VIZ_CACHE_TTL_S", str(30 * 86400)) or 30 * 86400)


def _load_viz_cache(scenario_id: str, col: str, ttl: int = VIZ_CACHE_TTL_S) -> dict | None:
    """Lit le JSON de visualisation en cache s'il est frais (< ttl secondes)."""
    _jc, _at = _VIZ_COLS[col]
    try:
        with engine.connect() as _c:
            row = _c.execute(text(
                f"SELECT {_jc} AS j, {_at} AS at, corpus_moved_at AS moved "
                f"FROM scenario_settings WHERE scenario_id = :sid"
            ), {"sid": scenario_id}).mappings().first()
        if row and row["j"]:
            fresh = True
            if row["at"]:
                from datetime import datetime as _dt, timezone as _tz
                _ts = row["at"]
                if _ts.tzinfo is None:
                    _ts = _ts.replace(tzinfo=_tz.utc)
                fresh = (_dt.now(_tz.utc) - _ts).total_seconds() < ttl
            if fresh:
                data = dict(row["j"])
                data["from_cache"] = True
                # QUAND il a été construit, et si le corpus a bougé depuis. Un résultat
                # payé n'est plus effacé par un mouvement du corpus (cf.
                # `mark_corpus_moved`) : il est servi, et il doit donc DIRE qu'il décrit
                # l'ensemble d'avant. Servir l'ancien corpus en le présentant comme
                # l'actuel serait pire que de l'avoir effacé.
                from .scenario_store import is_stale
                data["built_at"] = row["at"].isoformat() if row["at"] else None
                data["stale"] = is_stale(row["at"], row["moved"])
                data["corpus_moved_at"] = row["moved"].isoformat() if row["moved"] else None
                return data
    except Exception as _e:
        logger.warning(f"_load_viz_cache {col} {scenario_id}: {_e}")
    return None


_CLUSTER_NOISE_TEXT = {
    "fr": ("Non-classés", "Bruit de fond (articles non regroupés)."),
    "en": ("Unclassified", "Background noise (articles not grouped)."),
}
_CLUSTER_MESSAGES = {
    "insufficient_corpus": {
        "fr": "Corpus insuffisant pour le clustering (minimum 5 articles avec abstract requis)",
        "en": "Not enough articles for clustering (at least 5 articles with an abstract are required)",
    },
    # The computation ended and the articles form no group: said, or "0 clusters" reads as a fault.
    "no_groups": {
        "fr": "Aucun groupe thématique : ces articles sont trop peu nombreux, ou trop proches les uns "
              "des autres, pour se séparer en thèmes. La carte les montre tous.",
        "en": "No thematic group: these articles are too few, or too close to each other, to separate "
              "into themes. The map shows them all.",
    },
    "running": {
        "fr": "Calcul en cours. Revenez dans 30-60s.",
        "en": "Computing. Check back in 30-60 s.",
    },
}


def _cluster_summary_llm(client, title: str | None, docs: list, lang: str | None) -> str:
    """Résumé LLM d'UN cluster à partir de ses articles représentatifs (titre+résumé),
    dans la langue demandée. Partagé par le clustering complet et la (re)génération
    des résumés seuls quand la langue du cache ne correspond pas à celle demandée."""
    english = _norm_lang(lang) == "en"
    lang_word = "in English" if english else "en français"
    llm_ctx = "\n\n".join(
        f"Titre: {d.get('title') or ''}\nRésumé: {(d.get('abstract') or '')[:350]}"
        for d in docs
    )
    completion = client.chat.completions.create(
        model=_model("bulk"),
        messages=[{"role": "user", "content": (
            f"Scénario : {title or 'scénario'}.\n"
            f"Articles représentatifs du cluster :\n{llm_ctx}\n\n"
            f"Rédigez un résumé concis (3-4 phrases, max 120 mots) {lang_word} : "
            f"thématique commune, évidences clés, valeur opérationnelle pour la pratique clinique et la santé publique. "
            f"Ne pas utiliser de tiret cadratin (em dash) : une virgule, deux-points ou un tiret simple (-)."
        ) + _llm_lang_directive(lang)}],
        # 120 mots en français dépassent 200 jetons au compteur de Claude : le 30 octobre
        # 2026 un résumé de Haiku s'arrêtait au milieu d'une phrase. Un plafond ne se paie pas.
        max_tokens=400, temperature=0.3,
    )
    return (completion.choices[0].message.content or "").strip()


def _clusters_have_lang(payload: dict | None, lang: str) -> bool:
    """True si CHAQUE cluster dense du payload porte un résumé dans `lang`
    (clusters[].summaries[lang]). Un cache d'avant le suivi de la langue (résumé
    unique `summary`, langue inconnue) ou un cache de pipeline (sans résumés) → False :
    les résumés sont alors (re)générés dans la langue demandée, sans re-clusteriser."""
    if not isinstance(payload, dict):
        return False
    dense = [c for c in (payload.get("clusters") or []) if isinstance(c, dict) and not c.get("is_noise")]
    return all(lang in (c.get("summaries") or {}) for c in dense)


CLUSTER_MAX_POINTS = max(500, int(os.getenv("CLUSTER_MAX_POINTS", "4000")))


def _sample_points(points: list, keep: int) -> list:
    """Sous-échantillon DÉTERMINISTE de `keep` points, à pas régulier (les points sont
    dans l'ordre du corpus, donc l'échantillon couvre tout le nuage)."""
    n = len(points)
    if keep >= n or keep <= 0:
        return list(points)
    step = n / float(keep)
    return [points[int(i * step)] for i in range(keep)]


def _localize_clusters_payload(payload: dict, lang: str | None, max_points: int | None = None) -> dict:
    """Vue du payload de clustering dans la langue demandée : `summary` de chaque
    cluster = son résumé dans cette langue (repli : le résumé existant), libellés du
    cluster « bruit » et message localisés. Ne modifie pas l'objet en cache.

    Les points de la projection UMAP sont plafonnés à `max_points` au total (répartis
    au prorata des clusters, ≥ 5 par cluster) : 25 000 points = 2,5 Mo de JSON et
    25 000 cercles SVG dans le navigateur, pour un nuage visuellement identique à
    4 000 points. Le cache garde tous les points (`points_total` par cluster)."""
    want = _norm_lang(lang) or "fr"
    noise_name, noise_summary = _CLUSTER_NOISE_TEXT[want]
    cap = CLUSTER_MAX_POINTS if max_points is None else max(0, int(max_points))
    out = dict(payload)
    clusters = []
    total_points = sum(len(c.get("points") or []) for c in (out.get("clusters") or []) if isinstance(c, dict))
    ratio = (cap / float(total_points)) if (cap and total_points > cap) else 1.0
    shown = 0
    for c in out.get("clusters") or []:
        if not isinstance(c, dict):
            continue
        cc = dict(c)
        if cc.get("is_noise"):
            cc["cluster_name"] = noise_name
            cc["summary"] = noise_summary
        else:
            summaries = cc.get("summaries") or {}
            if want in summaries:
                cc["summary"] = summaries[want]
        pts = cc.get("points") or []
        cc["points_total"] = len(pts)
        if ratio < 1.0 and len(pts) > 50:            # small clusters are served whole
            cc["points"] = _sample_points(pts, max(50, int(len(pts) * ratio)))
        shown += len(cc.get("points") or [])
        clusters.append(cc)
    out["clusters"] = clusters
    out["points_total"] = total_points
    out["points_shown"] = shown
    code = out.get("message_code")
    if code is None and clusters and all(c.get("is_noise") for c in clusters):
        code = out["message_code"] = "no_groups"      # read, not stored: the results kept say it too
    if code in _CLUSTER_MESSAGES:
        out["message"] = _CLUSTER_MESSAGES[code][want]
    out["lang"] = want
    return out


def _clustering_running_payload(scenario_id: str, lang: str | None) -> dict:
    want = _norm_lang(lang) or "fr"
    return {"scenario_id": scenario_id, "status": "running", "message_code": "running",
            "message": _CLUSTER_MESSAGES["running"][want], "clusters": [], "lang": want}


def _summarize_clusters_in_lang(scenario_id: str, payload: dict, lang: str) -> dict:
    """(Re)génère les RÉSUMÉS des clusters dans `lang` SANS recalculer le clustering
    (embeddings/UMAP/HDBSCAN conservés) : les 5 articles les plus proches du centre de
    chaque cluster sont relus en base et résumés par le LLM. Renvoie une COPIE du
    payload avec clusters[].summaries[lang] (+ `summary` dans cette langue)."""
    from concurrent.futures import ThreadPoolExecutor as _TPE
    want = _norm_lang(lang) or "fr"
    out = json.loads(json.dumps(payload, cls=_NumpyEncoder, default=str))
    dense = [c for c in (out.get("clusters") or []) if isinstance(c, dict) and not c.get("is_noise")]
    picks: dict[int, list[int]] = {}
    need: set[int] = set()
    for c in dense:
        cx, cy = float(c.get("center_x") or 0.0), float(c.get("center_y") or 0.0)
        pts = [p for p in (c.get("points") or []) if isinstance(p, dict) and p.get("id") is not None]
        pts.sort(key=lambda p: (float(p.get("x") or 0.0) - cx) ** 2 + (float(p.get("y") or 0.0) - cy) ** 2)
        ids = [int(p["id"]) for p in pts[:5]]
        rep_id = (c.get("representative_doc") or {}).get("id")
        if not ids and rep_id is not None:
            ids = [int(rep_id)]
        picks[int(c["cluster_id"])] = ids
        need.update(ids)
    rows: dict[int, dict] = {}
    if need:
        with engine.connect() as conn:
            for r in conn.execute(text(
                "SELECT id, title, abstract FROM literature_document WHERE id = ANY(CAST(:ids AS bigint[]))"
            ), {"ids": sorted(need)}).mappings():
                rows[int(r["id"])] = dict(r)
    try:
        title = _get_scenario_name(scenario_id)
    except Exception:
        title = scenario_id
    openai_key = os.getenv("OPENAI_API_KEY")
    client = None
    if openai_key:
        from llm_usage import MeteredOpenAI as _OAI
        client = _OAI(api_key=openai_key, timeout=90.0)

    def _one(c: dict) -> tuple[str, bool]:
        """Le résumé du cluster, et si son échec est le SIEN : rien à lire, une réponse vide
        ou inutilisable. Une panne, un appel refusé (quota, budget, configuration) ou
        l'absence de clé ne disent rien du cluster, et un affichage suivant peut les
        réparer : ils ne comptent pas pour l'abandon (audit A7-15). Un résumé déjà écrit
        dans cette langue est gardé, pas repayé."""
        done = (c.get("summaries") or {}).get(want)
        if done:
            return done, False
        if client is None:
            return "", False
        docs = [rows[i] for i in picks.get(int(c["cluster_id"]), []) if i in rows]
        if not docs:
            return "", True
        try:
            text_ = _cluster_summary_llm(client, title, docs, want)
        except Exception as _e:
            logger.error(f"Résumé cluster {c.get('cluster_id')} ({want}) {scenario_id}: {_e}")
            return "", not is_transient_llm_error(_e)
        return text_, not text_

    if dense:
        with _TPE(max_workers=4) as ex:
            results = list(ex.map(_one, dense))
    else:
        results = []
    texts = [r[0] for r in results]
    _own_failures = sum(1 for _t, own in results if own)
    # ── Un résumé RATÉ n'est pas un résumé ──────────────────────────────────
    # La chaîne vide rendue par `_one` sur un échec (ou sans clé) était écrite dans
    # `summaries[want]`, donc `_clusters_have_lang` répondait True pour toujours et la
    # synthèse de groupe restait vide définitivement, sans un mot. On ne POSE la clé que
    # si le résumé existe, et on compte les échecs.
    _failed = 0
    for c, s in zip(dense, texts, strict=True):
        summaries = dict(c.get("summaries") or {})
        if s:
            summaries[want] = s
            c["summaries"] = summaries
            c["summary"] = s
        else:
            _failed += 1
            c["summaries"] = summaries
            c.setdefault("summary", "")
    out["lang"] = want
    out["from_cache"] = False
    out["summaries_failed"] = _failed
    out["summaries_total"] = len(dense)
    # Les passes qui ont laissé des résumés manquants POUR UNE RAISON DU CLUSTER, d'affilée :
    # au-delà de SUMMARIES_MAX_ATTEMPTS, l'affichage ne relance plus une passe payante (audit
    # A7-15). Une passe dont les seuls manques sont des pannes ou des refus ne compte pas :
    # trois affichages pendant une panne de quelques minutes, ou un budget du jour épuisé,
    # abandonnaient les résumés pour de bon.
    _attempts = dict(out.get("summaries_attempts") or {})
    if not _failed:
        _attempts[want] = 0
    elif _own_failures:
        _attempts[want] = int(_attempts.get(want) or 0) + 1
    out["summaries_attempts"] = _attempts
    if _failed:
        logger.warning(f"Résumés de clusters {scenario_id} ({want}) : {_failed}/{len(dense)} "
                       f"non générés (passe {_attempts.get(want, 0)}/{SUMMARIES_MAX_ATTEMPTS}) ; "
                       + ("ils ne seront plus retentés à l'affichage." if _summaries_given_up(out, want)
                          else "ils seront retentés au prochain affichage."))
    return out


#: Passes de résumé laissant des manques, d'affilée, après lesquelles l'affichage cesse de
#: relancer la relocalisation (un rafraîchissement forcé repart de zéro).
SUMMARIES_MAX_ATTEMPTS = 3


def _summaries_given_up(payload: dict | None, lang: str) -> bool:
    """Vrai quand les résumés dans `lang` ont manqué SUMMARIES_MAX_ATTEMPTS passes de suite."""
    if not isinstance(payload, dict):
        return False
    return int((payload.get("summaries_attempts") or {}).get(lang) or 0) >= SUMMARIES_MAX_ATTEMPTS


def _persist_clustering_result(scenario_id: str, result: dict) -> None:
    """Cache DB, et LUI SEUL.

    Il y avait une seconde copie sous /tmp, étiquetée « compat », avec son propre TTL de
    24 h. Elle était lue AVANT tout calcul, et sur un succès réécrite en base avec un
    horodatage frais. Conséquence mesurée en production : bouger le seuil vidait bien
    `clustering_json`, puis la copie /tmp du POOL PRÉCÉDENT ressuscitait et se
    réinstallait en base. Le scénario HPAI affichait ainsi « 602 articles, 5 clusters »
    alors que son sous-ensemble pertinent en comptait 201, avec clustering_generated_at
    égal à updated_at à la microseconde près, après le PATCH du seuil. Trois scénarios sur
    les dix-neuf qui portent un clustering annonçaient plus d'articles que leur corpus
    pertinent n'en contient, ce qui est arithmétiquement impossible.

    Une invalidation ne peut pas atteindre ce qu'elle ne connaît pas, et un cache que
    l'invalidation n'atteint pas n'est pas un cache, c'est une seconde vérité. Le cache DB
    est durable, porte son horodatage et se vide avec le reste ; /tmp disparaît de toute
    façon à chaque déploiement, donc il ne servait même pas de filet.

    Renvoie True si la base a reçu le résultat : la copie gardée en mémoire par le job
    ne sert alors plus que de relais, jamais de seconde vérité (cf. _served_from_memory)."""
    return _save_viz_cache(scenario_id, "clustering",
                           json.loads(json.dumps(result, cls=_NumpyEncoder, default=str)))


def _served_from_memory(job: dict | None) -> dict | None:
    """Le résultat d'un job terminé que `/clustering` peut servir quand la base n'a rien.

    Seulement s'il n'a PAS été écrit en base. Un résultat écrit puis absent a été
    périmé depuis (seuil, découpage, screening, living review) : le resservir de mémoire
    présentait le corpus d'avant comme l'actuel, jusqu'au redémarrage suivant, alors que
    toutes les invalidations ne vident que la base. Restent servis de mémoire les
    résultats que la base n'a jamais reçus : un corpus trop petit, ou une écriture en échec."""
    if job and job.get("status") == "done" and isinstance(job.get("result"), dict) \
            and not job.get("persisted"):
        return job["result"]
    return None


def _relocalize_clustering_background(scenario_id: str, payload: dict, lang: str) -> None:
    """Thread : résumés des clusters dans la langue demandée (structure conservée),
    puis mise en cache - la page interroge /clustering?poll=true jusqu'à « done »."""
    try:
        result = _summarize_clusters_in_lang(scenario_id, payload, lang)
        _persisted = _persist_clustering_result(scenario_id, result)
        _clustering_jobs[scenario_id] = {"status": "done", "result": result,
                                         "persisted": _persisted}
    except Exception as e:
        logger.error(f"Clustering {scenario_id} résumés {lang}: {e}", exc_info=True)
        _clustering_jobs[scenario_id] = {"status": "error", "error": str(e)}


def _build_clusters_payload(scenario_id: str, docs: list, cc: dict, *,
                            with_summaries: bool = False, openai_key: str | None = None,
                            title: str | None = None, lang: str | None = None,
                            n_docs_total: int | None = None,
                            n_docs_no_abstract: int | None = None) -> dict:
    """Construit le payload de clustering CANONIQUE (un seul format, partagé par le
    pipeline ET le calcul en arrière-plan). `with_summaries` active le résumé LLM
    par cluster, rangé par LANGUE dans clusters[].summaries (`summary` = celui de la
    langue demandée) pour que le cache serve chaque langue sans mélange.
    Schéma figé : clusters[].representative_doc + embedding_source.

    `n_docs_total` est le sous-ensemble pertinent ENTIER : ce que la carte ne montre pas
    est compté dans `n_docs_left_out`, et, quand on le sait, détaillé entre les articles
    sans résumé (`n_docs_no_abstract`) et ceux que le plafond CLUSTER_MAX_DOCS a laissés
    (`n_docs_capped`). C'est ce qui rend juste le « N sur M » de l'interface."""
    import numpy as np
    docs = cc.get("docs", docs)                          # the projected documents
    labels = cc["labels"]; embedding_2d = cc["embedding_2d"]; method_used = cc["method"]
    feature_names = cc["feature_names"]; X_dense = cc["X_dense"]; embedding_source = cc["embedding_source"]
    want = _norm_lang(lang) or "fr"
    noise_name, noise_summary = _CLUSTER_NOISE_TEXT[want]
    _client = None
    if with_summaries and openai_key:
        from llm_usage import MeteredOpenAI as _OAI
        _client = _OAI(api_key=openai_key, timeout=90.0)
    clusters = []
    for label in sorted(set(labels)):
        label_int = int(label)
        idxs = [i for i, l in enumerate(labels) if int(l) == label_int]
        coords = embedding_2d[idxs]
        cluster_tfidf = np.asarray(X_dense[idxs].mean(axis=0)).ravel()   # dense ou creuse
        top_indices = cluster_tfidf.argsort()[-10:][::-1]
        top_words = [str(feature_names[i]) for i in top_indices if cluster_tfidf[i] > 0]
        center = np.mean(coords, axis=0)
        distances = np.linalg.norm(coords - center, axis=1)
        rep = docs[idxs[int(np.argmin(distances))]]
        points = [
            {"id": int(docs[i]["id"]), "title": str(docs[i]["title"] or ""),
             "year": int(docs[i]["year"]) if docs[i].get("year") else None,
             "x": float(embedding_2d[i, 0]), "y": float(embedding_2d[i, 1])}
            for i in idxs
        ]
        resume = noise_summary if label_int == -1 else ""
        summaries: dict[str, str] = {}
        if _client is not None and label_int != -1:
            try:
                top5 = np.argsort(distances)[:5]
                resume = _cluster_summary_llm(
                    _client, title or scenario_id, [docs[idxs[int(t)]] for t in top5], want)
            except Exception as _e:
                logger.error(f"Résumé cluster {label_int}: {_e}")
            summaries[want] = resume
        clusters.append({
            "cluster_id": label_int,
            "cluster_name": f"Cluster {label_int + 1}" if label_int != -1 else noise_name,
            "is_noise": label_int == -1,
            "n_docs": len(idxs),
            "center_x": float(center[0]), "center_y": float(center[1]),
            "top_words": top_words,
            "summary": resume,
            "summaries": summaries,
            "representative_doc": {
                "id": int(rep["id"]),
                "title": str(rep["title"] or ""),
                "year": int(rep["year"]) if rep.get("year") else None,
                "journal": str(rep.get("journal") or ""),
            },
            "points": points,
        })
    _total = int(n_docs_total) if n_docs_total is not None else len(docs) + int(cc.get("n_no_vector") or 0)
    _left_out = max(0, _total - len(docs))
    # Sans vecteur stocké, un document n'est plus posé au centroïde : il est hors de la
    # carte, et compté avec les autres absents (audit A7-14).
    _no_vector = int(cc.get("n_no_vector") or 0)
    _left = {"n_docs_left_out": _left_out, "cluster_max_docs": CLUSTER_MAX_DOCS,
             "n_docs_no_vector": _no_vector}
    if n_docs_no_abstract is not None:
        _left["n_docs_no_abstract"] = int(n_docs_no_abstract)
        _left["n_docs_capped"] = max(0, _left_out - int(n_docs_no_abstract) - _no_vector)
    return {
        "scenario_id": scenario_id,
        "n_docs": len(docs),
        # Articles PERTINENTS au total, ceux sans résumé compris ; > n_docs quand une
        # partie n'est pas sur la carte (plafond CLUSTER_MAX_DOCS, ou pas de résumé),
        # ce que l'interface indique.
        "n_docs_total": _total,
        **_left,
        "n_clusters": len([c for c in clusters if not c["is_noise"]]),
        "method": method_used,
        "embedding_source": embedding_source,
        # How the map was drawn: UMAP, or PCA when UMAP was terminated at its timeout,
        # skipped above UMAP_MAX_DOCS or unavailable. The interface says which.
        "projection": cc.get("projection") or {"method": "umap"},
        "clusters": sorted(clusters, key=lambda x: (x["is_noise"], -x["n_docs"])),
        "lang": want if with_summaries else None,
        "from_cache": False,
    }


def _run_clustering_background(scenario_id: str, lang: str | None = None) -> None:
    """Calcule le clustering dans un thread séparé et stocke le résultat en cache DB."""
    want = _norm_lang(lang) or "fr"

    try:
        # Clustering sur le SOUS-ENSEMBLE PERTINENT (≥ seuil sémantique OU inclus
        # manuellement ; jamais les exclus) - comme le knowledge graph et l'Assistant
        # RAG. Sinon les topics étaient dilués par les centaines d'articles hors-sujet
        # ramenés par la fédération.
        _thr = _get_scenario_threshold(scenario_id)
        _counts: dict = {}
        docs, _n_total = _clustering_docs(scenario_id, _thr, counts=_counts)

        if len(docs) < 5:
            result = {
                "scenario_id": scenario_id, "n_docs": len(docs), "n_docs_total": _n_total,
                "n_docs_no_abstract": _counts.get("no_abstract"),
                "message_code": "insufficient_corpus",
                "message": _CLUSTER_MESSAGES["insufficient_corpus"][want],
                "clusters": [], "from_cache": False, "lang": want,
            }
            _clustering_jobs[scenario_id] = {"status": "done", "result": result}
            return

        texts = [f"{d['title']} {d['abstract'] or ''}" for d in docs]

        # ── Embeddings → UMAP → HDBSCAN (cœur partagé _cluster_core) ────────
        # Les vecteurs stockés, sinon TF-IDF : jamais un plongement OpenAI de chaque
        # article ici. Ce chemin est celui de la reconstruction, déclarée ONE_CALL (les
        # résumés des groupes) ; il pouvait plonger tout le sous-ensemble pertinent quand
        # aucun vecteur n'était en base (audit A3-19). Le pipeline appelait déjà le cœur
        # sans clé.
        _cc = _cluster_core(docs, texts, openai_key=None,
                            allow_openai_embeddings=False, tfidf_min_df=2)
        # La clé ne sert qu'aux résumés des groupes, un appel par groupe.
        openai_key = os.getenv("OPENAI_API_KEY")
        logger.info(f"Clustering {scenario_id}: {len(_cc['docs'])} docs projected "
                    f"({_cc['n_no_vector']} without a vector left out), source={_cc['embedding_source']}, "
                    f"method={_cc['method']}, projection={_cc['projection']}")

        # Construction du payload (helper PARTAGÉ avec le pipeline - plus de copie).
        result = _build_clusters_payload(
            scenario_id, docs, _cc, with_summaries=True, openai_key=openai_key,
            lang=want, n_docs_total=_n_total, n_docs_no_abstract=_counts.get("no_abstract"),
        )
        # Cache DB (durable) + mémoire. La copie en mémoire sait qu'elle est en base :
        # cf. _served_from_memory.
        _persisted = _persist_clustering_result(scenario_id, result)
        _clustering_jobs[scenario_id] = {"status": "done", "result": result,
                                         "persisted": _persisted}

    except Exception as e:
        logger.error(f"Clustering {scenario_id} error: {e}", exc_info=True)
        _clustering_jobs[scenario_id] = {"status": "error", "error": str(e)}


#: Le verrou qui garantit un seul calcul de clustering en vol par scénario. Il n'y en
#: avait pas : le test et l'écriture du job étaient deux instructions séparées, et
#: `force_refresh` sautait le test.
_clustering_start_lock = threading.Lock()
register_job_registry("clustering", _clustering_jobs, lock=_clustering_start_lock)


@app.get("/user-scenarios/{scenario_id}/clustering")
def get_user_scenario_clustering(scenario_id: str, force_refresh: bool = False,
                                 lang: str | None = Query(None),
                                 poll: bool = False,
                                 # Un rafraîchissement FORCÉ recalcule et paie les
                                 # résumés : il demande la clé, comme toute écriture.
                                 # Le GET simple reste une lecture de cache.
                                 _: None = Depends(require_api_key_if_forced)) -> dict[str, Any]:
    """Clustering pour un scénario utilisateur, dans la langue demandée (`lang`).

    Le cache (DB, puis job en mémoire) n'est servi tel quel que s'il porte les résumés
    dans CETTE langue. Sinon la structure (embeddings/UMAP/HDBSCAN) est conservée et
    seuls les résumés sont régénérés en arrière-plan → réponse « running », la page
    interroge alors `?poll=true`. Auparavant le cache était renvoyé quelle que soit la
    langue : résumés en français sous le toggle anglais.

    `poll=true` est le sondage de la page pendant un calcul : il LIT seulement, ne lance
    ni ne relance rien (un calcul en erreur le reste jusqu'à la prochaine ouverture), et
    dit lequel des quatre états il décrit (`get_user_scenario_clustering_status`). C'était
    une seconde route, `/clustering/status`, qui servait à l'octet près le même résultat
    une fois le calcul fini (audit A0-13) : elle répond 307 vers celle-ci le temps d'une
    version, puis disparaît."""
    if poll:
        return get_user_scenario_clustering_status(scenario_id, lang)
    import threading
    _get_user_scenario_or_404(scenario_id)
    want = _norm_lang(lang) or "fr"
    if not force_refresh:
        cached = _load_viz_cache(scenario_id, "clustering")
        if not cached:
            cached = _served_from_memory(_clustering_jobs.get(scenario_id))
        if cached:
            if (_clusters_have_lang(cached, want) or not cached.get("clusters")
                    or not os.getenv("OPENAI_API_KEY") or _summaries_given_up(cached, want)
                    or not may_spend()):
                # Servi tel quel, y compris quand les résumés ont manqué trois passes de
                # suite : l'affichage ne relance plus une passe payante (audit A7-15) ; le
                # payload le dit, et un rafraîchissement forcé repart de zéro.
                out = _localize_clusters_payload(cached, want)
                out["summaries_given_up"] = _summaries_given_up(cached, want)
                return out
            # La relance sous le verrou des calculs : testée hors du verrou, deux lectures
            # simultanées démarraient deux relocalisations payantes du même scénario.
            with _clustering_start_lock:
                job = _clustering_jobs.get(scenario_id)
                if not job or job.get("status") != "running":
                    _clustering_jobs[scenario_id] = {"status": "running"}
                    threading.Thread(target=_relocalize_clustering_background,
                                     args=(scenario_id, cached, want), daemon=True).start()
            return _clustering_running_payload(scenario_id, want)
    if not may_spend():
        # Nothing stored, and a read-only key starts no computation (UMAP, HDBSCAN and the
        # paid cluster summaries): it reads the status, "not started" or the one running.
        return get_user_scenario_clustering_status(scenario_id, lang)
    # ── UN seul calcul à la fois, `force_refresh` compris ───────────────────
    # `or force_refresh` passait OUTRE le verrou : chaque appel avec
    # force_refresh=true démarrait un fil de plus, sans borne, chacun refaisant
    # UMAP/HDBSCAN et payant les résumés de clusters. Un rafraîchissement forcé demande
    # un nouveau calcul, pas N calculs simultanés du même scénario, et le dernier à
    # finir écrasait de toute façon les autres.
    with _clustering_start_lock:
        job = _clustering_jobs.get(scenario_id)
        if job and job.get("status") == "running":
            return _clustering_running_payload(scenario_id, want)
        _clustering_jobs[scenario_id] = {"status": "running"}
    threading.Thread(target=_run_clustering_background,
                     args=(scenario_id, want), daemon=True).start()
    return _clustering_running_payload(scenario_id, want)


def get_user_scenario_clustering_status(scenario_id: str, lang: str | None = None) -> dict:
    """Statut du clustering pour un scénario utilisateur (résultat dans la langue demandée) :
    la réponse de `GET /clustering?poll=true`. Une lecture, jamais un lancement."""
    _get_user_scenario_or_404(scenario_id)
    want = _norm_lang(lang) or "fr"
    # Le statut DIT toujours lequel des quatre états il décrit. Un résultat terminé ne
    # portait aucun champ `status`, si bien que l'interface déduisait « terminé » de
    # « il y a au moins un cluster » : un corpus trop petit pour être groupé (zéro
    # cluster, qui EST un résultat) faisait tourner le sondage indéfiniment, une requête
    # toutes les cinq secondes jusqu'à la fermeture de l'onglet.
    job = _clustering_jobs.get(scenario_id)
    if not job:
        _db = _load_viz_cache(scenario_id, "clustering")
        if _db:
            return {**_localize_clusters_payload(_db, want), "status": "done"}
        return {"scenario_id": scenario_id, "status": "not_started",
                "message": _msg(want, "Aucun calcul lancé.", "No computation started.")}
    if job["status"] == "running":
        return {"scenario_id": scenario_id, "status": "running",
                "message": _CLUSTER_MESSAGES["running"][want]}
    if job["status"] == "error":
        return {"scenario_id": scenario_id, "status": "error",
                "error": job.get("error") or _msg(want, "Erreur inconnue", "Unknown error")}
    if job.get("persisted"):
        # La base fait foi : vidée depuis, ce résultat décrit un corpus qui n'existe plus.
        _db = _load_viz_cache(scenario_id, "clustering")
        if _db:
            return {**_localize_clusters_payload(_db, want), "status": "done"}
        return {"scenario_id": scenario_id, "status": "not_started",
                "message": _msg(want, "Aucun calcul lancé.", "No computation started.")}
    return {**_localize_clusters_payload(job["result"], want), "status": "done"}


def _load_cluster_names(scenario_id: str) -> dict | None:
    """The clusters of the cached clustering, by name, size and summary only, with when it
    was built and whether the corpus has moved since, and how many articles it drew:
    {"clusters", "built_at", "stale", "corpus_moved_at", "n_docs", "n_docs_total",
    "n_docs_left_out", "n_docs_capped", "n_docs_no_abstract", "cluster_max_docs"} (the counts
    None on a cache that predates them), or None when nothing fresh is cached. Never raises.

    `_load_viz_cache` hands over the whole cache, every point of every cluster (megabytes on
    a large corpus), for a prompt that reads four fields of each cluster: the database now
    builds those four and nothing else (audit A7-05). Same freshness rule."""
    _jc, _at = _VIZ_COLS["clustering"]
    try:
        with engine.connect() as _c:
            row = _c.execute(text(f"""
                SELECT CASE WHEN jsonb_typeof({_jc}->'clusters') = 'array' THEN (
                           SELECT jsonb_agg(jsonb_build_object(
                                      'cluster_id', c->'cluster_id', 'cluster_name', c->'cluster_name',
                                      'n_docs', c->'n_docs', 'summary', c->'summary') ORDER BY k)
                           FROM jsonb_array_elements({_jc}->'clusters') WITH ORDINALITY AS t(c, k))
                       END AS clusters,
                       {_jc}->'n_docs' AS n_docs, {_jc}->'n_docs_total' AS n_docs_total,
                       {_jc}->'n_docs_left_out' AS n_docs_left_out, {_jc}->'n_docs_capped' AS n_docs_capped,
                       {_jc}->'n_docs_no_abstract' AS n_docs_no_abstract,
                       {_jc}->'cluster_max_docs' AS cluster_max_docs,
                       {_at} AS at, corpus_moved_at AS moved
                FROM scenario_settings WHERE scenario_id = :sid AND {_jc} IS NOT NULL
            """), {"sid": scenario_id}).mappings().first()
    except Exception as _e:                                  # noqa: BLE001 - never blocks an answer
        logger.warning(f"_load_cluster_names {scenario_id}: {_e}")
        return None
    if not row:
        return None
    if row["at"]:
        from datetime import datetime as _dt, timezone as _tz
        _ts = row["at"] if row["at"].tzinfo else row["at"].replace(tzinfo=_tz.utc)
        if (_dt.now(_tz.utc) - _ts).total_seconds() >= VIZ_CACHE_TTL_S:
            return None
    from .scenario_store import is_stale
    return {"clusters": [c for c in (row["clusters"] or []) if isinstance(c, dict)],
            "built_at": row["at"].isoformat() if row["at"] else None,
            "stale": is_stale(row["at"], row["moved"]),
            "corpus_moved_at": row["moved"].isoformat() if row["moved"] else None,
            **{k: _count(row[k]) for k in _DRAWN_KEYS}}


#: What `_load_cluster_names` says of the articles the clustering drew, from its cache.
_DRAWN_KEYS = ("n_docs", "n_docs_total", "n_docs_left_out", "n_docs_capped", "n_docs_no_abstract",
               "cluster_max_docs")


def _count(value) -> int | None:
    try:
        return None if value is None or isinstance(value, bool) else int(value)
    except (TypeError, ValueError):
        return None


def _drawn_note(cached: dict) -> str:
    """The sentence of the block that says how many relevant articles the clustering drew, when
    some were left out (the CLUSTER_MAX_DOCS cap, or no abstract): the groups are a projection,
    not the corpus, and their sizes are no share of it. "" when every article is on the map."""
    left = cached.get("n_docs_left_out")
    drawn, total = cached.get("n_docs"), cached.get("n_docs_total")
    if not left or drawn is None or total is None:
        return ""
    why = []
    if cached.get("n_docs_capped"):
        why.append(f"{cached['n_docs_capped']} au-dela du plafond de {cached.get('cluster_max_docs')} "
                   "articles les plus pertinents (CLUSTER_MAX_DOCS)")
    if cached.get("n_docs_no_abstract"):
        why.append(f"{cached['n_docs_no_abstract']} sans resume")
    reason = f" ({'; '.join(why)})" if why else ""
    return (f"ATTENTION : ce clustering porte sur {drawn} des {total} articles pertinents ; {left} sont "
            f"hors de la carte{reason}. Les tailles des groupes ne sont pas des parts du corpus : n'en "
            "tirer aucune proportion du corpus pertinent, et le dire si la question en demande une.\n")


def clusters_to_prompt(scenario_id: str, max_chars: int = 2000) -> str:
    """The scenario's clusters as a block for a prompt, or "" when none is computed.

    The assistant answers from article passages, so a question about a cluster had no
    ground to stand on: it could not name a cluster, say how large it was, or tell one from
    another, and it said so honestly, which read as a refusal. The clusters are a
    projection over the relevant subset, already computed and cached for the screen, so
    naming them here costs a cache read and no model call.

    Only what identifies a cluster is sent: its name, its size and the first lines of its
    summary, and only that is read (`_load_cluster_names`). A clustering computed before the
    last move of the corpus describes the corpus of before: it is refused for narrowing
    (`subsets._cluster_membership`), and here it is labelled as such in the block, with both
    dates, so the answer can say so (audit A7-17)."""
    cached = _load_cluster_names(scenario_id)
    clusters = (cached or {}).get("clusters") or []
    if not clusters:
        return ""
    lines = []
    for c in clusters:
        name = str(c.get("cluster_name") or f"Cluster {c.get('cluster_id')}")
        summary = " ".join(str(c.get("summary") or "").split())[:240]
        lines.append(f"- {name} ({c.get('n_docs')} articles) : {summary}")
    stale = ""
    if cached.get("stale"):
        stale = (f"ATTENTION : ce clustering a ete calcule le {str(cached.get('built_at'))[:10]}, AVANT le "
                 f"dernier mouvement du corpus ({str(cached.get('corpus_moved_at'))[:10]}) : ses groupes et "
                 "leurs tailles decrivent le corpus d'avant, pas le sous-ensemble pertinent actuel. Le "
                 "dire dans toute reponse qui s'appuie sur eux.\n")
    block = ("GROUPES THEMATIQUES (clustering de la projection, calcule sur le sous-ensemble "
             f"pertinent ; {len(clusters)} groupes). " + _drawn_note(cached) + "Un groupe nomme \"Unclassified\" ou "
             "\"Background noise\" rassemble les articles que l'algorithme n'a pas groupes, ce "
             "n'est pas un theme. Les groupes sont numerotes par l'algorithme et affiches par "
             "taille : citer le NOM, jamais une position dans une liste.\n" + stale + "\n".join(lines))
    return block[:max_chars]
