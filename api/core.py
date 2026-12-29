"""Configuration, database engine, FastAPI app, middleware, auth and shared helpers.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import logging
import os
import re
import contextvars as _contextvars
import hashlib as _hashlib
import secrets as _secrets
import threading
import time
import time as _time_mod
from collections import defaultdict
from dataclasses import dataclass as _dataclass, replace as _replace
from contextlib import asynccontextmanager as _asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi import Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import PlainTextResponse
from sqlalchemy import create_engine, text

# The language of the request and the sentences written in both: re-exported for the
# modules of the package, which import them from here.
from .messages import (LANG_HEADER, RequestLanguageMiddleware, TwoLanguageError,  # noqa: F401
                       asked_lang, both, norm_lang, pick, request_lang, say)

def _msg(lang, fr: str, en: str) -> str:
    """Texte utilisateur dans la langue demandée : le `lang` que la route a reçu, sinon la
    langue de la requête (en-tête X-LiteRev-Lang, api/messages.py), sinon le français (le
    défaut historique, celui des tâches de fond). Pour les messages d'état renvoyés par
    l'API et affichés tels quels par l'interface. Un message nouveau s'écrit `say(en, fr)`."""
    if isinstance(lang, str) and lang.strip():
        return en if lang.strip().lower().startswith("en") else fr
    asked = asked_lang()
    if asked:
        return en if asked == "en" else fr
    return fr


def coded(code: str, message: str, **params: Any) -> dict[str, Any]:
    """Un refus que l'interface traduit (WP-25, audit A6-26, A3-31) : `code` le nomme dans
    les fichiers de langue (`errors.api.<code>`, et `params` en remplit les `{noms}`), et
    `message` est la phrase française qu'un onglet resté ouvert sur l'ancienne interface lit
    encore (elle lit `detail.message`). Les routes prédictives répondaient une phrase
    française à l'interface anglaise. À passer en `detail=` d'une HTTPException."""
    out: dict[str, Any] = {"code": code, "message": message}
    given = {k: v for k, v in params.items() if v is not None}
    if given:
        out["params"] = given
    return out

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("literev-api")

# ─── Aucune clé d'API dans un message ────────────────────────────────────────────────
#: Les clés des sources mesurées, celles qu'un texte d'erreur peut citer : OpenAlex et NCBI
#: les prennent en paramètre d'URL (`api_key`), et une erreur HTTP de requests cite l'URL
#: appelée ; NCBI répète la sienne dans le corps d'un 429 ; Semantic Scholar et CORE les
#: prennent en en-tête, et une trace peut les porter. La raison d'échec d'une source est
#: enregistrée avec la recherche puis servie par sa carte PRISMA, sans clé d'API. Le nom
#: date du temps où une seule clé voyageait dans l'URL (audit A2-08 : trois noms manquaient).
URL_KEY_SETTINGS = ("OPENALEX_API_KEY", "NCBI_API_KEY", "SEMANTIC_SCHOLAR_API_KEY", "CORE_API_KEY")
#: Les autres secrets du processus : jamais dans une URL, mais une ligne de journal qui en
#: porterait un par accident sort caviardée elle aussi.
_OTHER_KEY_SETTINGS = ("WRITE_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY", "ADMIN_API_KEY",
                       "ANTHROPIC_API_KEY", "LOCAL_LLM_API_KEY")
_URL_KEY_PARAM_RE = re.compile(r"(?i)\b(api[_-]?key=)[^&\s'\"<>]+")
#: Le champ `api-key` (ou `api_key`, `apiKey`) d'un corps JSON : NCBI répond à un dépassement
#: de quota par `{"error": "API rate limit exceeded", "api-key": "<valeur>", ...}`.
_KEY_FIELD_RE = re.compile(r"(?i)(\"api[_-]?key\"\s*:\s*\")[^\"]*(\")")
#: The key headers themselves, however a line prints them: `X-Admin-Key: v`, `x-api-key=v`,
#: `"x-admin-key": "v"`, `(b'x-admin-key', b'v')`. A refused key is not the configured one,
#: so its value is unknown to the process and only its name can catch it: a typo of the real
#: key is still most of the real key.
_KEY_HEADER_RE = re.compile(
    r"(?i)((?:\bx[-_])?(?:admin|api)[-_]?key['\"]?\s*(?:[:=]|,)\s*(?:b?['\"])?)([^\s&'\"<>,;)}\]]+)")
#: A bearer credential however a line prints it (`Authorization: Bearer v`): the Anthropic SDK
#: sends its key that way, and a key it refused is not the configured one, so only its place
#: can catch it. Eight characters at least: "Bearer token" in prose is not a credential.
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=\-]{8,}")
#: An Anthropic key by its prefix, wherever it appears.
_ANTHROPIC_KEY_RE = re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{8,}")


def redact_keys(text: object) -> str:
    """`text` sans aucune valeur de clé : le paramètre `api_key` d'une URL, le champ
    `api-key` d'un corps JSON, les en-têtes X-API-Key et X-Admin-Key sous toutes leurs
    formes, et la valeur de chaque réglage de URL_KEY_SETTINGS et _OTHER_KEY_SETTINGS (la
    clé admin comprise) où qu'elle apparaisse, brute ou encodée pour une URL. À appliquer
    AVANT de tronquer : une clé coupée en deux ne se reconnaît plus."""
    from urllib.parse import quote, quote_plus
    out = _URL_KEY_PARAM_RE.sub(r"\1<redacted>", "" if text is None else str(text))
    out = _KEY_FIELD_RE.sub(r"\1<redacted>\2", out)
    out = _KEY_HEADER_RE.sub(r"\1<redacted>", out)
    out = _BEARER_RE.sub(r"\1<redacted>", out)
    out = _ANTHROPIC_KEY_RE.sub("<redacted>", out)
    values = [(name, (os.getenv(name) or "").strip()) for name in URL_KEY_SETTINGS + _OTHER_KEY_SETTINGS]
    # The admin key as this process holds it, should the environment no longer carry it.
    values.append(("ADMIN_API_KEY", (globals().get("ADMIN_API_KEY") or "").strip()))
    for name, value in values:
        if len(value) >= 8:
            for form in {value, quote(value, safe=""), quote_plus(value)}:
                out = out.replace(form, f"<{name}>")
    return out


def redact_keys_in(value: Any) -> Any:
    """`value` with `redact_keys` applied to every string it holds, at any depth (the keys of
    a dict included): a JSON structure stored or served whole, such as the detail of a daily
    run (api/scheduled_jobs.py), which copies the error of each search, and the error of a
    request names its URL, `api_key=` with it. Numbers, booleans and None pass unchanged."""
    if isinstance(value, str):
        return redact_keys(value)
    if isinstance(value, dict):
        return {(redact_keys(k) if isinstance(k, str) else k): redact_keys_in(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [redact_keys_in(v) for v in value]
    return value


class _RedactKeysFilter(logging.Filter):
    """Tout enregistrement qui passe ici sort sans valeur de clé : le message, la trace
    (`exc_info`, rendue une fois et gardée dans `exc_text`, que le formateur reprend telle
    quelle au lieu de la rendre lui-même) et la pile (`stack_info`).

    Posé sur le logger de l'API, et par `install_log_redaction` sur chaque handler en
    place : la trace « Exception in ASGI application » passe par le logger d'uvicorn, pas
    par celui de l'API, et le filtre d'un logger ne voit que ses propres enregistrements.
    Un filtre de handler voit tout ce que ce handler écrit, d'où qu'il vienne (audit
    A11-06, A4-09)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
            clean = redact_keys(message)
            if clean != message:
                record.msg, record.args = clean, None
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = redact_keys(record.exc_text)
            if record.stack_info:
                record.stack_info = redact_keys(record.stack_info)
        except Exception:                                   # noqa: BLE001 - jamais bloquant
            pass
        return True


logger.addFilter(_RedactKeysFilter())

#: Les loggers dont les handlers écrivent le journal du serveur. uvicorn pose les siens sur
#: `uvicorn` et `uvicorn.access` (sans propagation vers la racine) et y fait remonter
#: `uvicorn.error` ; gunicorn fait de même avec les siens ; tout le reste remonte à la racine.
_LOG_ROOTS = ("", "uvicorn", "uvicorn.error", "uvicorn.access",
              "gunicorn", "gunicorn.error", "gunicorn.access")


def install_log_redaction() -> int:
    """Pose le filtre de caviardage sur chaque handler des loggers de `_LOG_ROOTS`, une fois
    par handler. Appelé à l'import, et de nouveau au démarrage de l'application : uvicorn
    configure ses handlers avant d'importer l'application, mais un handler posé plus tard
    (un outil, un test) est couvert par l'appel suivant. Renvoie le nombre de handlers
    couverts."""
    covered = 0
    for name in _LOG_ROOTS:
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, _RedactKeysFilter) for f in handler.filters):
                handler.addFilter(_RedactKeysFilter())
            covered += 1
    return covered


install_log_redaction()

# ─── Chargement .env ─────────────────────────────────────────────────────────────────
# La liste des fichiers, leur ordre et leur analyse vivent dans env_files, et c'est le SEUL
# chargeur du dépôt. Il y en avait sept, chacun avec sa liste dans son ordre, et
# /etc/literev-api.env - le fichier que l'unité systemd passe réellement au service -
# n'était premier dans aucune : voir l'en-tête de env_files.py. Cette liste-ci ne le
# contenait même pas. Le service y survivait parce que systemd peuple l'environnement AVANT
# Python et que rien n'écrase une variable déjà présente ; ce qui se payait ailleurs, en
# clés lues dans un fichier que l'API refusait.
#
# env_files n'importe que la bibliothèque standard : le démarrage de l'API ne dépend
# toujours pas de python-dotenv.
from env_files import load_env as _load_env  # noqa: E402

#: Les fichiers effectivement LUS par ce processus, dans l'ordre de priorité - et non la
#: liste de ceux à essayer, que portait l'ancien nom. Celle-là vit dans
#: env_files.SEARCH_PATH ; celle-ci dit ce que cette machine-ci avait.
ENV_FILES_LOADED = _load_env()

DB_URL = os.getenv("DB_URL")
if not DB_URL:
    raise RuntimeError("La variable d'environnement DB_URL est requise et n'est pas configurée.")

#: The contact address LiteRev gives the open services that ask for one (OpenAlex, Crossref,
#: PubMed, Unpaywall). The one place it is written.
CONTACT_EMAIL = "info@literev.com"

# ReliefWeb : appname OBLIGATOIRE et PRÉ-APPROUVÉ depuis le 1er novembre 2025
# (« From 1 November 2025, API users will require a pre-approved appname », apidoc.reliefweb.int).
# Vide = flux ReliefWeb désactivé ; l'ingestion répond alors 503 en l'expliquant.
RELIEFWEB_APPNAME = os.getenv("RELIEFWEB_APPNAME") or ""
WRITE_API_KEY = os.getenv("WRITE_API_KEY")
if not WRITE_API_KEY:
    raise RuntimeError("La variable d'environnement WRITE_API_KEY est requise et n'est pas configurée.")

# The owner's key to the admin monitor (GET /admin/monitor, /admin/limits), asked for on 29
# October 2026: a live view of the OpenAI spend and of the processes running, and the limits
# that can be changed from it. Distinct from the write key, which does NOT open it. Optional:
# unset, shorter than ADMIN_KEY_MIN_CHARS or equal to the write key, the admin routes answer
# 404, as if they did not exist on this deployment. Never logged: `redact_keys` masks it.
ADMIN_API_KEY = (os.getenv("ADMIN_API_KEY") or "").strip()
ADMIN_KEY_MIN_CHARS = 32

#: Every connection the API opens runs without JIT (9 December 2026). That day at 16:04 UTC the
#: database server ran out of memory: the kernel killed an IDLE backend of the API's pool that
#: held 6.6 GB of private memory (`anon-rss`), with `work_mem` at 4 MB and `shared_buffers` at
#: 128 MB, so memory kept between requests, not a query running; systemd then stopped PostgreSQL
#: and the site answered 500 for three hours (docs/ops-runbook.md, section 38). LLVM's
#: compilation is the one allocation of a backend that `work_mem` does not bound, and it already
#: cost 5 to 6 s per page open where it was left on (`scenario_counts`, 5 November). A query
#: that would gain from it can still `SET LOCAL jit = on`.
DB_SESSION_OPTIONS = "-c jit=off"
#: A backend lives at most this long in the pool (seconds): whatever memory a heavy request
#: left in it goes back to the server when SQLAlchemy replaces it at its next checkout. 30
#: minutes before 9 December 2026; a new connection on the private network costs a few ms.
DB_POOL_RECYCLE_S = 600

# Configurer le pool DB de manière optimale pour éviter la saturation (M-3)
engine = create_engine(
    DB_URL,
    pool_pre_ping=True,
    pool_size=10,         # Taille de base du pool de connexions (M-3)
    max_overflow=20,      # Nombre max de connexions temporaires supplémentaires (M-3)
    pool_timeout=30,      # Timeout d'attente d'une connexion du pool (M-3)
    pool_recycle=DB_POOL_RECYCLE_S,
    connect_args={"options": DB_SESSION_OPTIONS},
)
# ── Observabilité optionnelle : Sentry ────────────────────────────────────────
# Activé UNIQUEMENT si SENTRY_DSN est défini dans l'environnement. Sans DSN c'est
# un no-op ; si le paquet sentry-sdk n'est pas installé on dégrade proprement
# (les erreurs restent visibles via le middleware de logs + journalctl).
#: The headers whose VALUE never leaves the server, in Sentry's spellings (lower case, `-` or
#: `_`, an `http_` prefix for a WSGI environment). Sentry's own filter masks Authorization,
#: Cookie and X-Api-Key, not X-Admin-Key, and its default scrubber knows `x_api_key` only.
_SENTRY_SECRET_HEADERS = frozenset({"x_admin_key", "x_api_key", "authorization", "cookie", "set_cookie",
                                    "admin_api_key", "write_api_key", "anthropic_api_key"})
_SENTRY_FILTERED = "[Filtered]"


def _sentry_secret_name(name: object) -> bool:
    if not isinstance(name, str):
        return False
    norm = name.strip().lower().replace("-", "_")
    return norm in _SENTRY_SECRET_HEADERS or norm.removeprefix("http_") in _SENTRY_SECRET_HEADERS


def _scrub_sentry_value(value: Any, depth: int = 0) -> Any:
    """`value` with every secret header masked and every string through `redact_keys`, however
    deep (request headers, cookies, body, query string, messages, exception values, the local
    variables of each frame, breadcrumbs). A header list of pairs is masked by its name."""
    if depth > 40:
        return value
    if isinstance(value, str):
        return redact_keys(value)
    if isinstance(value, dict):
        return {k: (_SENTRY_FILTERED if _sentry_secret_name(k) else _scrub_sentry_value(v, depth + 1))
                for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            if isinstance(item, (list, tuple)) and len(item) == 2 and _sentry_secret_name(item[0]):
                out.append(type(item)((item[0], _SENTRY_FILTERED)))
            else:
                out.append(_scrub_sentry_value(item, depth + 1))
        return type(value)(out) if isinstance(value, tuple) else out
    return value


def _scrub_sentry_event(event: dict, hint: dict | None = None) -> dict | None:
    """Sentry's `before_send` and `before_send_transaction`: the event leaves without the admin
    key, the write key or any key `redact_keys` knows. A 503 of PUT /admin/limits, or any 500,
    is captured with the request's headers, and the Starlette integration reads them from the
    request itself, not from a log line: `_RedactKeysFilter` never sees them. Never raises: a
    scrub that fails drops the event rather than send it unscrubbed."""
    try:
        return _scrub_sentry_value(event)
    except Exception:                                       # noqa: BLE001 - never sent unscrubbed
        return None


def _init_sentry(dsn: str | None) -> bool:
    """Sentry, only when SENTRY_DSN is set, with the scrub above on every event and transaction,
    and the admin header added to the denylist of its own scrubber where the SDK has one."""
    if not dsn:
        return False
    try:
        import sentry_sdk
        options: dict[str, Any] = {
            "dsn": dsn,
            "environment": os.getenv("SENTRY_ENVIRONMENT", "production"),
            "traces_sample_rate": float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0),
            "send_default_pii": False,
            "before_send": _scrub_sentry_event,
            "before_send_transaction": _scrub_sentry_event,
        }
        try:
            from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber
            options["event_scrubber"] = EventScrubber(denylist=list(DEFAULT_DENYLIST) + sorted(
                {"x-admin-key", "x_admin_key", "http_x_admin_key", "x-api-key", "admin_api_key",
                 "anthropic_api_key"}))
        except Exception:                                   # noqa: BLE001 - an SDK without it: before_send does it
            pass
        sentry_sdk.init(**options)
        logger.info("Sentry activé (capture des erreurs backend).")
        return True
    except Exception as _se:
        logger.warning(f"Sentry non initialisé ({redact_keys(_se)}) ; erreurs via journalctl uniquement.")
        return False


_SENTRY_DSN = os.getenv("SENTRY_DSN")
_init_sentry(_SENTRY_DSN)

@_asynccontextmanager
async def lifespan(_app):
    """What the API does once it starts, before it serves its first request: the startup of
    `schema_boot` (the redaction of keys in every log handler, the database check, the
    background workers, the relaunch of what a restart cut). It ran from
    `@app.on_event("startup")`, the hook FastAPI deprecates in favour of this one (audit
    A4-08). The tables, columns and indexes a request reads are not created here but when
    `main` imports the `api` modules, before the server even binds, so a request never
    creates one (WP-17). Read lazily: `schema_boot` is loaded after this module.

    At its shutdown (a deploy, a restart of the service), after its last request: the pipelines
    still running are marked as cut by a restart, so the next start resumes them from their
    step without counting them as a process that died (`mark_pipelines_cut_by_shutdown`)."""
    from .schema_boot import mark_pipelines_cut_by_shutdown, startup_event  # lazy: loaded after this module
    startup_event()
    yield
    mark_pipelines_cut_by_shutdown()


app = FastAPI(title="LiteRev API", version="0.4.0", lifespan=lifespan)

# Limiteur de débit in-memory robuste par IP (H-2)
class InMemoryRateLimiter:
    def __init__(self, requests_limit: int, window_seconds: int):
        self.requests_limit = requests_limit
        self.window_seconds = window_seconds
        # Stocke les timestamps des requêtes pour chaque IP
        self.history: dict[str, list[float]] = defaultdict(list)
        self._last_sweep = time.time()

    def is_allowed(self, ip: str) -> bool:
        now = time.time()
        # Balayage périodique : purge les IP sans requête récente. Sans cela, la dict
        # `history` ne perdait JAMAIS ses clés (une IP qui ne revient pas gardait son
        # entrée vide indéfiniment) → croissance mémoire non bornée avec des IP
        # distinctes / des X-Forwarded-For tournants.
        if now - self._last_sweep > self.window_seconds:
            self._last_sweep = now
            cutoff = now - self.window_seconds
            self.history = defaultdict(list, {
                k: recent for k, v in self.history.items()
                if (recent := [t for t in v if t > cutoff])
            })
        # Filtrer les anciens timestamps hors de la fenêtre
        self.history[ip] = [t for t in self.history[ip] if now - t < self.window_seconds]
        if len(self.history[ip]) >= self.requests_limit:
            return False
        self.history[ip].append(now)
        return True

# Le frontend est volubile (tableau de bord = nombreux appels, recherche = gros
# payloads) : limites généreuses pour éviter les faux positifs, plus strictes
# sur les endpoints coûteux (RAG, recherche, génération de briefs).
def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """Integer setting read from the environment; the default when unset or invalid."""
    try:
        return max(minimum, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float, minimum: float | None = None) -> float:
    """Decimal setting read from the environment; the default when unset or invalid, and
    at least `minimum` when one is given. Five settings had each their own try/except
    (audit A4-13)."""
    try:
        value = float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return value if minimum is None else max(minimum, value)


# Per-IP limits, requests per minute. Overridable for an event where a whole room
# shares one public IP (a presentation, a workshop): RATE_LIMIT_GENERAL_PER_MIN and
# RATE_LIMIT_EXPENSIVE_PER_MIN in the API environment, then restart the service.
# /health reports the values in force.
RATE_LIMIT_GENERAL_PER_MIN = _env_int("RATE_LIMIT_GENERAL_PER_MIN", 600, minimum=1)
RATE_LIMIT_EXPENSIVE_PER_MIN = _env_int("RATE_LIMIT_EXPENSIVE_PER_MIN", 30, minimum=1)
general_limiter = InMemoryRateLimiter(requests_limit=RATE_LIMIT_GENERAL_PER_MIN, window_seconds=60)
expensive_limiter = InMemoryRateLimiter(requests_limit=RATE_LIMIT_EXPENSIVE_PER_MIN, window_seconds=60)
# Un plafond pour TOUT le processus sur les routes coûteuses, en plus de la limite par
# adresse : celle-ci borne une salle, pas ce qu'une journée peut coûter quand les adresses
# changent (les routes de l'assistant paient un appel de modèle chacune). Un seul compteur,
# sans clé d'adresse ; une requête qui porte la clé d'écriture n'y est pas comptée (c'est
# le travail de l'exploitant : pipeline, diagnostic), la limite par adresse continue de
# s'y appliquer. Réglable par RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN ; /health le rapporte.
RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN = _env_int("RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN", 120, minimum=1)
global_expensive_limiter = InMemoryRateLimiter(requests_limit=RATE_LIMIT_EXPENSIVE_GLOBAL_PER_MIN,
                                               window_seconds=60)
_PROCESS_STARTED_AT = _time_mod.time()
_SLOW_REQUEST_MS = _env_int("SLOW_REQUEST_MS", 2000, minimum=0)


def _process_stats() -> dict[str, Any]:
    """Mémoire résidente (courante et pic), threads, uptime et état du pool DB du
    processus API - lisible dans /health sans accès au serveur."""
    out: dict[str, Any] = {"uptime_s": int(_time_mod.time() - _PROCESS_STARTED_AT)}
    try:
        with open("/proc/self/status") as _f:
            for _line in _f:
                if _line.startswith("VmRSS:"):
                    out["rss_mb"] = round(int(_line.split()[1]) / 1024.0, 1)
                elif _line.startswith("VmHWM:"):
                    out["rss_peak_mb"] = round(int(_line.split()[1]) / 1024.0, 1)
                elif _line.startswith("Threads:"):
                    out["threads"] = int(_line.split()[1])
    except Exception:                                  # noqa: BLE001 - non Linux
        pass
    try:
        out["db_pool"] = engine.pool.status()
    except Exception:                                  # noqa: BLE001
        pass
    return out

# Nb de sauts de proxy DE CONFIANCE devant l'app (défaut 1 = un seul nginx). L'IP
# client réelle est le N-ième saut en partant de la FIN du X-Forwarded-For ; les
# entrées avant ce point sont contrôlables par le client (spoofing). Passer à 2 si
# un CDN/LB s'ajoute devant nginx - sinon on limiterait sur l'IP du CDN (limite
# globale) ou on ferait confiance à un XFF spoofé. Borné à >= 1 ; parse tolérant.
_TRUSTED_PROXY_HOPS = _env_int("TRUSTED_PROXY_HOPS", 1, minimum=1)

# Endpoints coûteux à protéger : RAG (`/ask*` et les deux `/rag`) et les générations
# payantes ci-dessous. `/search` N'EST PAS dans cette liste : il reste sur la limite
# générale, parce que la page de recherche en émet plusieurs par frappe.
# ATTENTION : un segment {param} ne doit matcher QU'UN seul segment de chemin.
# Sinon `/user-scenarios/{id}/rag` capturerait tout `/user-scenarios/*` (corpus,
# prisma, clustering, evidence-brief, ...) et tout le détail scénario serait
# soumis à la limite "coûteuse" (30/min) → faux 429 sur de très nombreuses pages.
EXPENSIVE_PATHS = {
    # Couvre /ask/stream/filtered (sous-chemins), la seule route /ask* depuis WP-31 ; le
    # préfixe garde aussi sur la limite coûteuse un client qui appelle encore /ask.
    "/ask",
    "/user-scenarios/{scenario_id}/rag",
    # La projection SEIR : jusqu'à 1 000 tirages sur 3 650 jours, soit une centaine de
    # secondes de CPU par requête, sans clé. Elle n'était pas dans cette classe.
    "/scenarios/{scenario_id}/seir/projection",
    # La traduction d'une requête en stratégie booléenne : un appel au modèle par
    # chaîne distincte, et une ligne de cache persistée par chaîne.
    "/search-strategy",
    # La question de scoring, quand on en demande une au modèle plutôt que de l'écrire :
    # un appel par stratégie distincte, et une ligne de cache persistée.
    "/user-scenarios/{scenario_id}/scoring-question",
    "/scoring-question",
    # Les actions recommandées : un GET y déclenche une génération payante (cf. son
    # commentaire). La carte des concepts n'y est PLUS : sa lecture est un cache, la passe
    # payante vit derrière POST .../concept-graph/annotate, qui porte la clé, et un
    # rafraîchissement demande la clé aussi ; la laisser ici faisait partager à un onglet
    # gratuit le budget de l'assistant (429 pour une salle sur une seule adresse).
    "/scenarios/{scenario_id}/recommended-actions",
    # Les exports d'articles : jusqu'à 20 000 identifiants rendus avec leurs résumés, en
    # xlsx par openpyxl, et l'export d'une sélection recompose tout le plan (groupes,
    # concepts, devis, pays) à chaque appel. Des secondes de CPU et des dizaines de Mo par
    # requête anonyme, sur l'unique processus qui sert tout le reste.
    "/user-scenarios/{scenario_id}/articles/export",
    "/user-scenarios/{scenario_id}/subset/export",
    # Le balayage des candidats aux paramètres épidémiologiques : servi depuis un cache par
    # empreinte du corpus (WP-18), mais un cache froid relance une expression régulière sur
    # chaque morceau de texte intégral du sous-ensemble pertinent, des secondes de base par
    # appel anonyme.
    "/scenarios/{scenario_id}/epidemic-parameters/candidates",
    # The reviewers' own extraction workbook filled again at each download: every relevant
    # paper's rows and quotes written by openpyxl into their file.
    "/user-scenarios/{scenario_id}/extraction-template/export",
}

def _compile_expensive_patterns(paths: set[str]) -> list[re.Pattern]:
    """Compile chaque route coûteuse en regex ancrée.

    - `{param}` → exactement un segment de chemin (``[^/]+``).
    - Un sous-chemin est autorisé (``/ask`` couvre ``/ask/stream/filtered`` ;
      ``/user-scenarios/{id}/rag`` couvre un éventuel ``/rag/stream``), mais une
      route paramétrée ne déborde JAMAIS sur ses routes sœurs (``/prisma`` etc.).
    """
    compiled: list[re.Pattern] = []
    for p in paths:
        segments = [
            r"[^/]+" if seg.startswith("{") and seg.endswith("}") else re.escape(seg)
            for seg in p.split("/")
        ]
        compiled.append(re.compile("^" + "/".join(segments) + r"(?:/.*)?$"))
    return compiled

_EXPENSIVE_PATTERNS = _compile_expensive_patterns(EXPENSIVE_PATHS)

def client_ip(request: Request) -> str:
    """L'IP réelle du client derrière le proxy inverse.

    On ne fait confiance qu'aux `_TRUSTED_PROXY_HOPS` derniers sauts, qui sont notre
    infrastructure, et on prend le client réel juste avant : les entrées antérieures
    du X-Forwarded-For sont écrites par le client et donc falsifiables. Les segments
    vides sont ignorés, et on retombe sur l'adresse de la connexion quand l'en-tête
    est absent ou illisible.

    Écrite ICI parce que deux endroits en ont besoin : la limitation de débit, qui
    compte par IP, et l'enregistrement de la provenance d'un scénario. Deux copies
    auraient divergé, et celle qui se trompe de saut accorde à un en-tête forgé le
    crédit d'une adresse réelle."""
    forwarded_for = request.headers.get("X-Forwarded-For")
    ip = ""
    if forwarded_for:
        parts = [p.strip() for p in forwarded_for.split(",") if p.strip()]
        if parts:
            ip = parts[-_TRUSTED_PROXY_HOPS] if len(parts) >= _TRUSTED_PROXY_HOPS else parts[0]
    if not ip:
        ip = request.client.host if request.client else "unknown"
    return ip[:45]                     # une adresse IPv6 tient en 45 signes


#: Every path of the admin monitor's routes (api/admin.py: the monitor, the limits, the memory
#: snapshot), with any method or trailing part:
#: the middleware gates them before the router (`admin_refusal`). The older /admin/*
#: maintenance routes take the write key and are not matched.
ADMIN_PATH = re.compile(r"^/admin/(?:monitor|limits|memory|users|scenario-owners|scenario-profiles)(?:/.*)?$")


def _route_path(request: Request) -> str:
    """The path the router matches: the request's path without the application's root path,
    as Starlette's router reads it."""
    path = request.scope.get("path") or ""
    root = request.scope.get("root_path") or ""
    if root and path.startswith(root) and path[len(root):len(root) + 1] in ("", "/"):
        return path[len(root):] or "/"
    return path


#: The only routes that answer without a key, as (method, path); None for any method. Each
#: one is here on purpose, and nothing else is:
#:  - /health, read by the deploy and the monitors;
#:  - the unsubscribe link of an alert digest (WP-33): a subscriber clicks it from a mail
#:    client and has no key. Its token, signed by the server, is its credential, and the
#:    route keeps its own limits (api/alerts.py, `unsubscribe_by_token`). The keyed
#:    DELETE on the same path stays behind the gate.
#:  - an invitation to a review, seen then accepted (api/members.py): the person invited may
#:    have no key yet. Its token is the credential, a wrong one counts against the address
#:    like a wrong key (`user_key_failures`), and the accepting route resolves a key sent with
#:    it itself.
#: A handler of an open route never reads the caller (`caller_of`): the gate did not set
#: one. tests/test_an_alert_can_be_left_without_a_key.py pins this list.
OPEN_ROUTES: tuple[tuple[str | None, str], ...] = (
    (None, "/health"),
    ("GET", "/alerts/unsubscribe"),
    ("POST", "/alerts/unsubscribe"),
    ("POST", "/invitations/preview"),
    ("POST", "/invitations/accept"),
)


def is_open_route(request: Request) -> bool:
    path, method = _route_path(request), request.method.upper()
    return any(p == path and (m is None or m == method) for m, p in OPEN_ROUTES)


# ─── Compressed answers (audit A0-07) ────────────────────────────────────────────────
#: An answer of at least this many bytes leaves gzip-compressed when the client accepts it.
#: Nothing was: 311 KB of JSON for the scenario list on every page.
GZIP_MINIMUM_SIZE = 1024
#: nginx's gzip_comp_level (deploy.sh, step 7), not Starlette's default 9. Every Starlette
#: release up to 1.0 compresses inside the async send, on the API's only event loop: while
#: a large answer is compressed, every other request waits, the assistant's event streams
#: included (later releases move a body of 128 KiB or more to a worker thread, but the
#: server keeps whatever pip installed first). Measured on a 26.8 MB JSON answer (WP-15
#: review): an 11-byte request behind it waited 1.36 s at level 9 and 0.64 s at level 5,
#: for an output 1.4% larger. The corpus pages of 19 to 109 MB are WP-16's and A0-02's.
GZIP_COMPRESS_LEVEL = 5
#: Content types never compressed: an event stream must leave event by event (the
#: assistant's answer, token by token), and an already compressed format (an xlsx is a
#: zip) would only cost CPU. A trailing slash or dot names a family.
NEVER_COMPRESSED = ("text/event-stream", "application/zip", "application/gzip",
                    "application/x-gzip", "application/vnd.openxmlformats-officedocument.",
                    "image/png", "image/jpeg", "image/gif", "image/webp", "font/woff", "font/woff2",
                    "audio/", "video/")
#: The mark an answer carries between the two layers of CompressionMiddleware.
_LEAVE_ALONE = (b"content-encoding", b"identity")


def _raw_headers(message: dict) -> list:
    """The header list of an `http.response.start` message, as a list of byte pairs."""
    return [(bytes(k), bytes(v)) for k, v in (message.get("headers") or [])]


def is_never_compressed(content_type: str) -> bool:
    media = (content_type or "").partition(";")[0].strip().lower()
    return any(media.startswith(t) if t.endswith(("/", ".")) else media == t
               for t in NEVER_COMPRESSED)


class _MarkUncompressed:
    """Inner layer: marks an answer of a NEVER_COMPRESSED type `Content-Encoding: identity`."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        async def mark(message) -> None:
            if message["type"] == "http.response.start":
                headers = _raw_headers(message)
                names = {k.lower() for k, _ in headers}
                ctype = next((v.decode("latin-1") for k, v in headers if k.lower() == b"content-type"), "")
                if b"content-encoding" not in names and is_never_compressed(ctype):
                    message["headers"] = headers + [_LEAVE_ALONE]
            await send(message)

        await self.app(scope, receive, mark)


class CompressionMiddleware:
    """Starlette's GZipMiddleware, minus the answers that must not be compressed.

    The GZipMiddleware of the Starlette versions this API can run on (fastapi>=0.100, so
    starlette 0.27 and later; the server keeps whatever pip installed first) holds a
    stream's chunks in its compressor until the stream ends: only 0.46 and later leave
    `text/event-stream` alone, so the assistant's answer would arrive in one block at the
    end. Every one of them passes untouched an answer that already declares a
    Content-Encoding. So the inner layer marks the answers to leave alone with
    `Content-Encoding: identity`, and this outer layer takes the mark off before the answer
    leaves: nothing of it reaches the client. The level is GZIP_COMPRESS_LEVEL, nginx's."""

    def __init__(self, app, minimum_size: int = GZIP_MINIMUM_SIZE,
                 compresslevel: int = GZIP_COMPRESS_LEVEL) -> None:
        self.app = app
        self.gzip = GZipMiddleware(_MarkUncompressed(app), minimum_size=minimum_size,
                                   compresslevel=compresslevel)

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def unmark(message) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [(k, v) for k, v in _raw_headers(message)
                                      if (k.lower(), v.strip().lower()) != _LEAVE_ALONE]
            await send(message)

        await self.gzip(scope, receive, unmark)


# Added FIRST, so innermost: it sees the router's answer whole. Outside the limiter below,
# a `BaseHTTPMiddleware` that relays every answer as a stream, GZipMiddleware compressed
# even a 22-byte answer and dropped every Content-Length.
app.add_middleware(CompressionMiddleware, minimum_size=GZIP_MINIMUM_SIZE,
                   compresslevel=GZIP_COMPRESS_LEVEL)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    client_ip_value = client_ip(request)

    path = request.url.path

    # Ignorer le rate limiting pour l'endpoint health
    if path == "/health":
        return await call_next(request)

    # Vérifier si le chemin est coûteux (match précis par segment, cf.
    # _compile_expensive_patterns) : seules les routes d'EXPENSIVE_PATHS (RAG, assistant,
    # projection SEIR, générations payantes) sont throttlées agressivement, pas tout
    # /user-scenarios/*.
    is_expensive = any(rx.match(path) for rx in _EXPENSIVE_PATTERNS)

    limiter = expensive_limiter if is_expensive else general_limiter
    if not limiter.is_allowed(client_ip_value):
        logger.warning(f"Rate limit exceeded for IP: {client_ip_value} on path: {path}")
        # IMPORTANT : dans un BaseHTTPMiddleware, lever HTTPException ne passe pas
        # par les gestionnaires d'exceptions FastAPI → cela remonte en 500.
        # On retourne donc directement une réponse 429 propre, avec Retry-After
        # pour que clients et proxies temporisent au lieu de marmarteler.
        from starlette.responses import JSONResponse as _JSONResponse
        return _JSONResponse(
            status_code=429,
            content={"detail": say("Too many requests. Please try again later.",
                                   "Trop de requêtes. Réessayez dans un moment.")},
            headers={"Retry-After": str(limiter.window_seconds)},
        )

    # The admin monitor's routes are gated BEFORE the router: the router answers a wrong
    # method (405 with its Allow header) and a trailing slash (307 to the real path) before
    # any dependency runs, so a request without the key learnt that the routes exist and which
    # methods they take, on a deployment without the key too. Here every method and every
    # sub-path of /admin/monitor and /admin/limits meets the gate first: 404 where the feature
    # does not exist, 429 or 401 without the key, and the router only once the key has passed.
    # A CORS preflight never reaches this point (CORSMiddleware is the outer one).
    if ADMIN_PATH.match(_route_path(request)):
        refused = admin_refusal(request, request.headers.get("x-admin-key"))
        if refused is not None:
            from starlette.responses import JSONResponse as _JSONResponse
            status, detail, headers = refused
            return _JSONResponse(status_code=status, content={"detail": detail}, headers=headers or None)

    # Every other route needs a key, the master one or a user's (`access_refusal`): only the
    # OPEN_ROUTES answer without one, and the admin routes passed their own gate just above.
    elif access_gate_enabled() and request.method != "OPTIONS" and not is_open_route(request):
        from starlette.concurrency import run_in_threadpool as _in_thread
        from starlette.responses import JSONResponse as _JSONResponse
        refused = await _in_thread(access_refusal, request)
        if refused is not None:
            status, detail = refused
            return _JSONResponse(status_code=status, content={"detail": detail})
        # Set on every request the gate passes, so that nothing carries over: the route runs
        # in a copy of this context (the thread pool included), and `may_spend` reads it.
        _caller = getattr(request.state, "caller", None)
        _read_only_request.set(bool(_caller is not None and _caller.read_only))

    # Le plafond du processus sur les routes coûteuses : une adresse qui change ne le remet
    # pas à zéro. La clé d'écriture en dispense (le travail de l'exploitant n'attend pas
    # derrière le trafic anonyme).
    if is_expensive and not key_is_valid(request.headers.get("x-api-key")) \
            and not global_expensive_limiter.is_allowed("*"):
        logger.warning(f"Global ceiling on expensive routes reached: {path} (ip {client_ip_value})")
        from starlette.responses import JSONResponse as _JSONResponse
        return _JSONResponse(
            status_code=429,
            content={"detail": say("The server's ceiling on expensive requests is reached for "
                                   "this minute. Please try again later.",
                                   "Le plafond du serveur sur les requêtes coûteuses est atteint "
                                   "pour cette minute. Réessayez dans un moment.")},
            headers={"Retry-After": str(global_expensive_limiter.window_seconds)},
        )

    # Observabilité : loguer toute exception NON gérée avec son contexte
    # (méthode + chemin + IP) pour qu'elle soit repérable dans journalctl, puis
    # la relancer telle quelle (Starlette renvoie son 500 habituel - aucun
    # changement de comportement). Les HTTPException sont déjà converties en
    # réponses en amont et ne remontent donc pas ici.
    # Les enregistrements de tâches finies, oubliés au plus tard une heure après (WP-19).
    maybe_prune_finished_jobs()
    _t0 = _time_mod.perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        logger.error(
            f"Unhandled error on {request.method} {path} from {client_ip_value}: {exc}",
            exc_info=True,
        )
        raise
    _ms = (_time_mod.perf_counter() - _t0) * 1000.0
    if _ms >= _SLOW_REQUEST_MS:
        # The compression sits inside this middleware: `bytes` is the size on the wire, and
        # says so when it is compressed.
        _gz = " gzip" if response.headers.get("content-encoding") == "gzip" else ""
        logger.warning(
            f"slow request: {request.method} {path} {int(_ms)} ms status={response.status_code} "
            f"bytes={response.headers.get('content-length', '?')}{_gz} ip={client_ip_value}"
        )
    return response

# ─── CORS ────────────────────────────────────────────────────────────────────────────
# The browser calls the API on the site's own origin: nginx serves `/api` beside the pages,
# and the Vite dev server and `vite preview` relay `/api` the same way
# (frontend/vite.config.ts). A same-origin request needs no CORS, so this list only
# concerns a page served from ANOTHER origin. It named `literev.im`, a domain that is not
# production, opened eight local origins in production, and left the real site out (audit
# A4-10). It is now FRONTEND_URL alone (the production site when unset; several origins
# separated by commas), and the local origins, on any port, only behind the development
# flag CORS_DEV_ORIGINS=1.
PRODUCTION_ORIGIN = "https://literev-scenario.com"


def public_base_url() -> str:
    """The site's address in the links the API writes into what it sends out (an alert
    email, an export file): PUBLIC_BASE_URL, without its trailing slash, else the production
    site. Read at call time. The two places that write such links had the production host
    written by hand, so a staging or a local deployment sent people to production."""
    return (os.getenv("PUBLIC_BASE_URL") or "").strip().rstrip("/") or PRODUCTION_ORIGIN
#: http://localhost and http://127.0.0.1 on any port: the development servers.
DEV_ORIGIN_REGEX = r"^http://(localhost|127\.0\.0\.1)(:\d+)?$"


def cors_origins(frontend_url: str | None, dev: bool) -> tuple[list[str], str | None]:
    """The origins CORS allows, and the pattern of the local ones (None outside development).

    An `Origin` header never ends with a slash, so a FRONTEND_URL written with one would
    match nothing: the slash is dropped. Nothing usable listed means the production site."""
    listed = [o.strip().rstrip("/") for o in (frontend_url or "").split(",")]
    origins = list(dict.fromkeys(o for o in listed if o)) or [PRODUCTION_ORIGIN]
    return origins, (DEV_ORIGIN_REGEX if dev else None)


FRONTEND_URL = os.getenv("FRONTEND_URL") or PRODUCTION_ORIGIN
CORS_DEV_ORIGINS = (os.getenv("CORS_DEV_ORIGINS") or "").strip().lower() in ("1", "true", "yes", "on")
ALLOWED_ORIGINS, ALLOWED_ORIGIN_REGEX = cors_origins(FRONTEND_URL, CORS_DEV_ORIGINS)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=ALLOWED_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ─── Four headers on every answer (audit A0-08) ──────────────────────────────────────
#: Sent by the API itself, so they hold without nginx too (a call on localhost:8000, a
#: development server): HTTPS only for a year (a browser ignores the header over plain
#: HTTP), no MIME sniffing, no framing by another site, and only the origin sent along to
#: another site. nginx adds the same four to the pages and assets it serves, and none of
#: them to an answer of the API that already carries it (deploy.sh, step 7): one copy of
#: each on the wire. tests/test_compressed_answers_and_safe_headers.py keeps the two lists
#: equal.
SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("Strict-Transport-Security", "max-age=31536000"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "SAMEORIGIN"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
)
_SECURITY_HEADERS_RAW = tuple((name.lower().encode("latin-1"), value.encode("latin-1"))
                              for name, value in SECURITY_HEADERS)


class SecurityHeadersMiddleware:
    """SECURITY_HEADERS on every HTTP answer that does not set them itself, a 500 included.

    Plain ASGI rather than `BaseHTTPMiddleware`: it only touches the first message of the
    answer, so a stream (the assistant's events, an export) leaves as it is produced.

    Starlette's ServerErrorMiddleware, which turns an unhandled exception into a 500, sits
    outside every user middleware, this one included: its 500 left with none of the four
    headers. So an exception that reaches this layer before any answer started gets the
    same plain 500 here, with the headers, and is raised again: ServerErrorMiddleware sees
    the answer started, sends nothing more, and passes the exception on to the server's
    log. The app registers no 500 handler; one added later would have its answer replaced
    by this one, and would have to be sent from here instead."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = False

        async def send_with_headers(message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = _raw_headers(message)
                present = {k.lower() for k, _ in headers}
                headers += [(k, v) for k, v in _SECURITY_HEADERS_RAW if k not in present]
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            if not started:
                await PlainTextResponse("Internal Server Error", status_code=500)(
                    scope, receive, send_with_headers)
            raise


# The language of each request (X-LiteRev-Lang, else `lang`), for `say` and `_msg`: outside
# the limiter and the key gate, so that their refusals speak it too.
app.add_middleware(RequestLanguageMiddleware)

# Added last, so outermost: the answers the middlewares added before it produce themselves
# (a 429 of the limiter, a refused CORS preflight) carry the headers too.
app.add_middleware(SecurityHeadersMiddleware)

# ─────────────────────────────────────────────────────────────────────────────
# Auth
# ─────────────────────────────────────────────────────────────────────────────
def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    # WRITE_API_KEY est toujours défini ici : sans lui, ce module lève à l'import. Une
    # branche 503 « serveur non configuré » ne pouvait donc jamais s'exécuter (audit A4-13).
    # Comparaison en octets (`key_is_valid`) : `compare_digest` lève TypeError sur une
    # chaîne qui porte un caractère non ASCII, et un en-tête `X-API-Key` mal formé
    # répondait 500 avec sa trace au lieu de 401 (audit A11-16).
    # Une clé d'utilisateur écrit aussi, sur ses scénarios : le contrôle d'accès, avant le
    # routeur, a refusé ceux des autres et les routes de tout le serveur (`access_refusal`).
    # Sans ce contrôle (ACCESS_GATE=0), rien ne la bornerait : elle ne vaut alors rien.
    if not key_is_valid(x_api_key) and not (access_gate_enabled() and resolve_caller(x_api_key) is not None):
        raise HTTPException(status_code=401, detail=say("Invalid API key", "Clé d'API invalide"))


def require_api_key_if_forced(force_refresh: bool = False,
                              x_api_key: str | None = Header(default=None)) -> None:
    """La clé seulement quand la requête DEMANDE un recalcul.

    Une route de lecture qui accepte `?force_refresh=true` n'est plus une lecture : le
    rafraîchissement forcé du clustering recalculait UMAP/HDBSCAN et payait les résumés,
    sans clé et sans borne. Le GET simple reste ouvert, le recalcul demande la clé.
    Une clé en lecture seule ne le demande pas : un recalcul écrit et se paie."""
    if force_refresh:
        require_api_key(x_api_key)
        refuse_read_only(x_api_key)


def require_api_key_if_refresh(refresh: bool = False,
                               x_api_key: str | None = Header(default=None)) -> None:
    """La clé seulement quand la requête demande `?refresh=true`.

    Même règle que ci-dessus pour la carte des concepts : le rafraîchissement recalcule la
    carte sur toute la base et ÉCRASE le cache servi à tout le monde, ce qui n'est plus une
    lecture. Le GET simple reste ouvert. Une clé en lecture seule ne le demande pas."""
    if refresh:
        require_api_key(x_api_key)
        refuse_read_only(x_api_key)


def refuse_read_only(x_api_key: str | None) -> None:
    """403 for a read-only user key (`Caller.read_only`), on a READ that writes: the gate
    refuses its other methods before the router, and a GET that recomputes and stores a
    paid result (`?refresh=true`, `?force_refresh=true`) is a write all the same."""
    if access_gate_enabled() and not key_is_valid(x_api_key):
        caller = resolve_caller(x_api_key)
        if caller is not None and caller.read_only:
            raise HTTPException(status_code=403, detail=read_only_refusal())


def key_is_valid(x_api_key: str | None) -> bool:
    """Vrai quand la requête porte la clé d'écriture.

    Pour une route de LECTURE qui peut faire un travail de plus pour un administrateur
    (régénérer une stratégie dégradée) : sans clé, ou avec une mauvaise clé, la lecture
    reste une lecture, elle ne devient pas un 401. Comparaison en octets : `compare_digest`
    refuse une chaîne qui porte un caractère non ASCII."""
    if not WRITE_API_KEY or not isinstance(x_api_key, str) or not x_api_key:
        return False
    return _secrets.compare_digest(x_api_key.encode("utf-8"), WRITE_API_KEY.encode("utf-8"))


# ─── The admin key ───────────────────────────────────────────────────────────────────
def admin_key_state() -> str:
    """Whether the admin routes exist on this deployment: `configured`, or why not (`unset`,
    `too_short`, `same_as_write_key`). Never the value."""
    key = ADMIN_API_KEY or ""
    if not key:
        return "unset"
    if len(key) < ADMIN_KEY_MIN_CHARS:
        return "too_short"
    if WRITE_API_KEY and _secrets.compare_digest(key.encode("utf-8"), WRITE_API_KEY.encode("utf-8")):
        return "same_as_write_key"
    return "configured"


def warn_admin_key_state() -> str:
    """One startup line when the admin routes are off, saying why, never the value."""
    state = admin_key_state()
    why = {"unset": "ADMIN_API_KEY is not set",
           "too_short": f"ADMIN_API_KEY is shorter than {ADMIN_KEY_MIN_CHARS} characters",
           "same_as_write_key": "ADMIN_API_KEY is the write key, which must not open the admin routes"}
    if state in why:
        logger.warning(f"{why[state]}: the admin monitor (/admin/*) answers 404 on this deployment. "
                       "Generate one with: python3 -c \"import secrets; print(secrets.token_hex(32))\"")
    return state


warn_admin_key_state()


#: The shortest master key (WRITE_API_KEY) the startup takes without a warning (WP-39): the
#: admin key's floor. It opens everything, every user's scenarios included, since the keys
#: became per user (`access_refusal`).
WRITE_KEY_MIN_CHARS = ADMIN_KEY_MIN_CHARS


def warn_write_key_length() -> bool:
    """Says LOUDLY at startup when the master key is shorter than WRITE_KEY_MIN_CHARS, never
    its value nor its length, and returns True then. The API still starts: refusing would
    take production down at the next deploy over a key the owner set, and every page with
    it; the warning, in the journal at each start, asks for a longer one instead."""
    if len((WRITE_API_KEY or "").strip()) >= WRITE_KEY_MIN_CHARS:
        return False
    logger.error(
        f"SECURITY: WRITE_API_KEY is shorter than {WRITE_KEY_MIN_CHARS} characters. It is the "
        "master key: it opens every route and every user's scenarios. The API starts anyway; "
        "rotate it in /etc/literev-api.env (docs/ops-runbook.md, \"Rotate WRITE_API_KEY\"): "
        "openssl rand -hex 32")
    return True


warn_write_key_length()


def admin_key_is_valid(x_admin_key: str | None) -> bool:
    """True when the header carries the admin key, compared in bytes (like `key_is_valid`)."""
    if admin_key_state() != "configured" or not isinstance(x_admin_key, str) or not x_admin_key:
        return False
    return _secrets.compare_digest(x_admin_key.encode("utf-8"), ADMIN_API_KEY.encode("utf-8"))


class _FailedAttempts:
    """Refused admin keys per client address, in memory: past `limit` in `window_s` seconds,
    every attempt from that address is refused (429) until the window has passed, the right key
    included, so that the status itself cannot be used to tell a right guess.

    Bounded in memory AND in time per call, whatever the number of addresses. The expired
    entries are swept at most once per window (as `InMemoryRateLimiter` does), never at every
    refused key: a scan of every address at every refusal cost 16 ms a call at 40,000 addresses,
    under the lock, and a flood of new addresses inside one window expires nothing, so the scan
    never shrank the table. Past `max_tracked` addresses, the one refused longest ago is
    forgotten (`OrderedDict`, oldest first): each call is O(1). Forgetting it resets that
    address's count, which only an attacker holding `max_tracked` other addresses can bring
    about, and such an attacker is not slowed by a per-address limit anyway; what stands against
    a guess is the key itself (ADMIN_KEY_MIN_CHARS, 64 hex characters as the runbook makes it)."""

    def __init__(self, limit: int, window_s: float, max_tracked: int = 10_000):
        from collections import OrderedDict
        self.limit, self.window_s, self.max_tracked = limit, window_s, max(1, int(max_tracked))
        self._seen: OrderedDict[str, list[float]] = OrderedDict()
        self._lock = threading.Lock()
        self._last_sweep = time.time()

    def _recent(self, ip: str, now: float) -> list[float]:
        kept = [t for t in self._seen.get(ip, []) if now - t < self.window_s]
        if kept:
            self._seen[ip] = kept
        else:
            self._seen.pop(ip, None)
        return kept

    def _sweep(self, now: float) -> None:
        """Drop every address with no refusal left in the window: once per window at most."""
        if now - self._last_sweep < self.window_s:
            return
        self._last_sweep = now
        for ip in [ip for ip, times in self._seen.items() if not times or now - times[-1] >= self.window_s]:
            del self._seen[ip]

    def blocked(self, ip: str) -> bool:
        with self._lock:
            return len(self._recent(ip, time.time())) >= self.limit

    def record(self, ip: str) -> None:
        with self._lock:
            now = time.time()
            self._sweep(now)
            # Moved to the end (the most recent), and no longer than `limit` times: the count
            # that blocks an address never needs more.
            times = [t for t in self._seen.pop(ip, []) if now - t < self.window_s]
            times.append(now)
            self._seen[ip] = times[-self.limit:]
            while len(self._seen) > self.max_tracked:
                self._seen.popitem(last=False)

    def tracked(self) -> int:
        with self._lock:
            return len(self._seen)

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()
            self._last_sweep = time.time()


ADMIN_FAILURE_LIMIT = 10
ADMIN_FAILURE_WINDOW_S = 600
admin_failures = _FailedAttempts(ADMIN_FAILURE_LIMIT, ADMIN_FAILURE_WINDOW_S)


def admin_refusal(request: Request, x_admin_key: str | None) -> tuple[int, str, dict[str, str]] | None:
    """Why a request to an admin route is refused, as (status, detail, headers), or None when
    its key opens it. 404 when the deployment has no admin key (the feature does not exist
    there); 429 for an address past ADMIN_FAILURE_LIMIT refused keys in ADMIN_FAILURE_WINDOW_S
    seconds; 401 for a missing or wrong key, the write key included (and counted)."""
    if admin_key_state() != "configured":
        return 404, "Not Found", {}
    ip = client_ip(request)
    if admin_failures.blocked(ip):
        return 429, "Too many refused admin keys; try again later.", {"Retry-After": str(ADMIN_FAILURE_WINDOW_S)}
    if not admin_key_is_valid(x_admin_key):
        admin_failures.record(ip)
        logger.warning("admin: a request with a missing or wrong admin key was refused")
        return 401, "Invalid admin key", {}
    return None


def require_admin_key(request: Request, x_admin_key: str | None = Header(default=None)) -> None:
    """The admin routes' gate, as a dependency (`admin_refusal`). The same gate runs before the
    router, in the middleware (`ADMIN_PATH`), whatever the method or a trailing slash."""
    refused = admin_refusal(request, x_admin_key)
    if refused is not None:
        status, detail, headers = refused
        raise HTTPException(status_code=status, detail=detail, headers=headers or None)



# ─── Per-user keys: every read needs a key, a user sees only its own scenarios ──────────
# Until 31 October 2026 every GET answered without a key: the list of scenarios (names and
# queries), their counts and their full exports, to anyone. The owner asked for a key on
# everything and one key per user, so that the users' scenarios are not shared. Two callers:
#  - the master key (WRITE_API_KEY), which sees and does everything, as before;
#  - a user key, issued from the admin panel and stored as its SHA-256 only (`api_users`):
#    it sees the shared library and the scenarios it owns (`user_scenarios.owner_user_id`),
#    nothing else, and the routes that act on the whole server stay the master's.
# The scenarios created before the keys have no owner: the master key alone sees them, until
# the admin panel hands one to a user. Every scenario is a user scenario: there is no shared
# showcase that every key reads (the built-in scenarios of the GESICA catalogue were removed
# on 7 November 2026). /health stays open (the deploy and the monitors read
# it), and the admin routes keep their own key (X-Admin-Key), gated before this one.

def access_gate_enabled() -> bool:
    """On unless ACCESS_GATE says 0: the test suite turns it off by default (tests/conftest.py)
    and the access tests turn it back on. Read at each request."""
    return (os.getenv("ACCESS_GATE") or "1").strip().lower() not in ("0", "false", "no", "off")


@_dataclass(frozen=True)
class Caller:
    kind: str                     # "master" | "user"
    user_id: str | None = None
    name: str | None = None
    #: A user key that may only look (`api_users.read_only`): the public demo tour's. Every
    #: request but a read is refused 403 (`access_refusal`), and so is a read that asks for
    #: a recomputation (`require_api_key_if_forced`, `require_api_key_if_refresh`).
    read_only: bool = False
    #: The parts of the interface this key tries before everyone (`api_users.previews`,
    #: `caller_previews`): what changes is what the interface shows, never what the server
    #: lets the key do.
    previews: tuple[str, ...] = ()
    #: A key made by accepting an invitation (`api_users.guest`, api/members.py): it works
    #: inside the reviews it was invited to, and starts nothing of its own (`access_refusal`).
    guest: bool = False


#: The three kinds of key the gate knows, as `GET /access/me` names them (`caller_role`).
ROLE_MASTER, ROLE_USER, ROLE_READ_ONLY = "master", "user", "read_only"


def caller_role(caller: Caller) -> str:
    """The role of a key, as the interface reads it to show only what the key can do: `master`
    (every route), `user` (the shared library and its own scenarios, read and write) or
    `read_only` (reads only, `access_refusal`). Pure."""
    if caller.kind == "master":
        return ROLE_MASTER
    return ROLE_READ_ONLY if caller.read_only else ROLE_USER


#: The previews a key can be given (delivery 2, 11 November 2026): a new part of the interface
#: shown to the keys that try it, while every other key keeps the interface as it is.
#:   review_steps  the review page as the poster's seven steps in a left rail, with three
#:                 tools at every step, instead of its nine tabs.
PREVIEW_REVIEW_STEPS = "review_steps"
#:   forecast      the forecast workspace (api/forecasts.py): Today, Season, Decisions, Data,
#:                 Model and Setup, and the light Operations entry (#ops) for the services.
PREVIEW_FORECAST = "forecast"
#:   one_health    not a preview of what is coming but a capability kept for some keys: the
#:                 reviews this key CREATES extract with the One Health template (T2.4 / T4.5:
#:                 five covariate sheets, its codebook, its coverage cards; api/extraction.py).
#:                 A review made by any other key extracts with the common study card and its
#:                 own grid (`scenario_store.new_scenario_profile`). It decides the profile of a
#:                 new review, never what the key may do in an existing one.
PREVIEW_ONE_HEALTH = "one_health"
KNOWN_PREVIEWS: tuple[str, ...] = (PREVIEW_REVIEW_STEPS, PREVIEW_FORECAST, PREVIEW_ONE_HEALTH)


def caller_previews(caller: Caller) -> tuple[str, ...]:
    """The previews a key sees: every one for the master key (the owner tries them first),
    those the admin panel switched on for a user key (`PUT /admin/users/{id}/previews`), a
    retired one left out. Pure."""
    if caller.kind == "master":
        return KNOWN_PREVIEWS
    return tuple(p for p in KNOWN_PREVIEWS if p in caller.previews)


MASTER_CALLER = Caller("master")
USER_KEY_PREFIX = "lrk_"
_ACCESS_CACHE_TTL_S = 30.0
_user_keys: dict[str, tuple[float, Caller | None]] = {}
#: scenario id -> (expiry, owner's id or None).
_scenario_owners: dict[str, tuple[float, str | None]] = {}
#: (scenario id, user id) -> (expiry, the user's role in that review or None).
_member_roles: dict[tuple[str, str], tuple[float, str | None]] = {}
_access_lock = threading.Lock()


def hash_user_key(key: str) -> str:
    """What `api_users` keeps of a key. A key is 32 random bytes, so one SHA-256 suffices:
    there is no password to stretch, and the lookup stays an index read."""
    return _hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_user_key() -> str:
    return USER_KEY_PREFIX + _secrets.token_urlsafe(32)


def forget_access_cache() -> None:
    """After a key is issued or revoked, a scenario changes hands, or a review's members
    change."""
    with _access_lock:
        _user_keys.clear()
        _scenario_owners.clear()
        _member_roles.clear()


def _schema_is_older(e: BaseException) -> bool:
    """Is this database error a column or table the startup has not added yet (SQLSTATE
    42703 or 42P01), and not a passing failure (a dropped connection, a timeout)."""
    orig = getattr(e, "orig", None) or e
    return (getattr(orig, "sqlstate", None) in ("42703", "42P01")
            or type(orig).__name__ in ("UndefinedColumn", "UndefinedTable"))


def resolve_caller(x_api_key: str | None) -> Caller | None:
    """The caller a key names, or None. The master key first, compared in bytes; a user key
    by its hash, kept 30 s in memory (a revocation clears it).

    A lookup that fails for any reason but an older schema (`_schema_is_older`) answers None,
    and is not kept: the key is refused for this request rather than opened without its
    restrictions (read-only, guest), and the next request asks the database again."""
    if key_is_valid(x_api_key):
        return MASTER_CALLER
    if not isinstance(x_api_key, str) or not x_api_key.startswith(USER_KEY_PREFIX) or len(x_api_key) > 200:
        return None
    digest = hash_user_key(x_api_key)
    now = time.time()
    with _access_lock:
        hit = _user_keys.get(digest)
    if hit and hit[0] > now:
        return hit[1]
    caller = None
    try:
        with engine.begin() as conn:
            row = conn.execute(text(
                "SELECT id, name, read_only FROM api_users WHERE key_hash = :h AND revoked_at IS NULL"),
                {"h": digest}).first()
            if row:
                caller = Caller("user", row[0], row[1], bool(row[2]))
                conn.execute(text("UPDATE api_users SET last_used_at = NOW() WHERE id = :id"), {"id": row[0]})
    except Exception as e:                                   # noqa: BLE001 - said below
        if not _schema_is_older(e):
            logger.warning(f"resolve_caller: the key could not be looked up, refused: {redact_keys(e)}")
            return None
        logger.debug(f"resolve_caller: {e}")
        caller = _resolve_caller_without_flag(digest)
    if caller is not None:
        try:
            previews, guest = _extras_of(caller.user_id)
        except Exception as e:                               # noqa: BLE001 - said below
            logger.warning(f"resolve_caller: the key's flags could not be read, refused: {redact_keys(e)}")
            return None
        caller = _replace(caller, previews=previews, guest=guest)
    with _access_lock:
        _user_keys[digest] = (now + _ACCESS_CACHE_TTL_S, caller)
    return caller


def _extras_of(user_id: str | None) -> tuple[tuple[str, ...], bool]:
    """(the previews switched on for a user key, whether the key was made by an invitation),
    read apart from the key itself, like `_previews_of`: a database without `guest` yet gives
    no guest, and the key opens as it did. Any other failure is raised: `resolve_caller`
    then refuses the key rather than open a guest key as a full one."""
    if not user_id:
        return (), False
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT previews, guest FROM api_users WHERE id = :id"),
                               {"id": user_id}).first()
    except Exception as e:                                   # noqa: BLE001 - no column yet
        if not _schema_is_older(e):
            raise
        logger.debug(f"_extras_of: {e}")
        return _previews_of(user_id), False
    if not row:
        return (), False
    return tuple(str(p) for p in (row[0] or ())), bool(row[1])


def _previews_of(user_id: str | None) -> tuple[str, ...]:
    """The previews switched on for a user key, read apart from the key itself: a database
    whose `api_users` has no `previews` yet (its ADD COLUMN failed) gives none, and the key
    still opens, read-only or not, as it did."""
    if not user_id:
        return ()
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT previews FROM api_users WHERE id = :id"), {"id": user_id}).first()
    except Exception as e:                                   # noqa: BLE001 - no column yet: none
        logger.debug(f"_previews_of: {e}")
        return ()
    return tuple(str(p) for p in (row[0] or ())) if row else ()


def _resolve_caller_without_flag(digest: str) -> Caller | None:
    """The user a key names on a database whose `api_users` has no `read_only` yet (the
    startup's ADD COLUMN failed): then no key can have been issued read-only, since the
    admin panel writes that column, so every key there is a full user key. Without this,
    one failed ALTER would refuse every user key with a 401."""
    try:
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT id, name FROM api_users WHERE key_hash = :h AND revoked_at IS NULL"),
                {"h": digest}).first()
    except Exception:                                        # noqa: BLE001 - no table: no user
        return None
    return Caller("user", row[0], row[1]) if row else None


def scenario_record(scenario_id: str) -> tuple[bool, str | None]:
    """(the scenario exists among the user scenarios, its owner's id or None). A scenario found
    is kept 30 s; an absence is not kept, so a scenario just created is seen at once."""
    now = time.time()
    with _access_lock:
        hit = _scenario_owners.get(scenario_id)
    if hit and hit[0] > now:
        return True, hit[1]
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT owner_user_id FROM user_scenarios WHERE id = :id"),
                               {"id": scenario_id}).first()
    except Exception:                                        # noqa: BLE001
        return False, None
    if row is None:
        return False, None
    with _access_lock:
        _scenario_owners[scenario_id] = (now + _ACCESS_CACHE_TTL_S, row[0])
    return True, row[0]


def caller_of(request: Request | None) -> Caller:
    """The caller the gate resolved for this request; the master when the gate is off."""
    caller = getattr(getattr(request, "state", None), "caller", None) if request is not None else None
    return caller if isinstance(caller, Caller) else MASTER_CALLER


#: What a write records as its author when the master key made it (`actor_of`).
MASTER_ACTOR = "master"


def actor_of(request: Request | None) -> str:
    """Who makes this write, as the columns that record it keep it (WP-39, the identity half):
    the id of the user key (`api_users.id`), or "master" for the master key, and for a write
    made with the gate turned off (tests, ACCESS_GATE=0), where only the master key writes.
    A reviewer's decision names its author: `screened_by`, `reviewer_N_by`, `imported_by`...
    A column left NULL is a write made before this, or by a job no one asked for."""
    caller = caller_of(request)
    return caller.user_id if caller.kind == "user" and caller.user_id else MASTER_ACTOR


def actor_name_sql(column: str) -> str:
    """The name to show for the author `column` holds: the user's name, "master" for the
    master key (the interface translates it), NULL when no one is recorded."""
    return (f"CASE WHEN {column} = '{MASTER_ACTOR}' THEN '{MASTER_ACTOR}' "
            f"ELSE (SELECT u.name FROM api_users u WHERE u.id = {column}) END")


# ─── Roles in a review (delivery 2, 13 November 2026) ─────────────────────────────────
# A review has an owner, reviewers and viewers, and people join by invitation (api/members.py).
#   owner     the key that made it (`user_scenarios.owner_user_id`): everything, its members
#             and invitations included; the master key acts as the owner of every review;
#   reviewer  reads everything, and does the review's work: screening decisions, the double
#             blind's votes, the review of extracted data, the duplicates, the assistant;
#   viewer    reads, and spends nothing (as a read-only key does, on this review only).
# A review's other actions (its search, settings, generations, deletion, members) stay its
# owner's: a reviewer or a viewer is refused 403 with a sentence saying so.
SCENARIO_OWNER, SCENARIO_REVIEWER, SCENARIO_VIEWER = "owner", "reviewer", "viewer"
#: The roles an invitation can give (`scenario_members.role`); the owner is never a row there.
MEMBER_ROLES: tuple[str, ...] = (SCENARIO_REVIEWER, SCENARIO_VIEWER)


def member_role(scenario_id: str, user_id: str) -> str | None:
    """The role `user_id` was given in this review (`scenario_members`), or None. Kept 30 s,
    like the owners; a change of members clears it (`forget_access_cache`)."""
    now = time.time()
    k = (str(scenario_id), str(user_id))
    with _access_lock:
        hit = _member_roles.get(k)
    if hit and hit[0] > now:
        return hit[1]
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT role FROM scenario_members WHERE scenario_id = :s AND user_id = :u"),
                               {"s": k[0], "u": k[1]}).first()
    except Exception as e:                                   # noqa: BLE001 - no table yet: no member
        logger.debug(f"member_role: {e}")
        return None
    role = row[0] if row and row[0] in MEMBER_ROLES else None
    with _access_lock:
        _member_roles[k] = (now + _ACCESS_CACHE_TTL_S, role)
    return role


def scenario_role(caller: Caller, scenario_id: str | None) -> str | None:
    """This caller's role in this review: `owner` for the master key and the key that made it,
    the role an invitation gave, or None (the review does not exist for this key)."""
    if caller.kind == "master":
        return SCENARIO_OWNER
    if not scenario_id or not caller.user_id:
        return None
    exists, owner = scenario_record(str(scenario_id))
    if not exists:
        return None
    if owner is not None and owner == caller.user_id:
        return SCENARIO_OWNER
    return member_role(str(scenario_id), caller.user_id)


def caller_owns(caller: Caller, scenario_id: str | None) -> bool:
    """Is this caller the review's owner: the master key always, a user key the reviews it
    made. What a member may do is `caller_may_open` and `caller_may_review`."""
    if caller.kind == "master" or not scenario_id:
        return True
    return scenario_role(caller, str(scenario_id)) == SCENARIO_OWNER


def caller_may_open(caller: Caller, scenario_id: str | None) -> bool:
    """May this caller open this review: its owner, or any of its members."""
    if caller.kind == "master" or not scenario_id:
        return True
    return scenario_role(caller, str(scenario_id)) is not None


def caller_may_review(caller: Caller, scenario_id: str | None) -> bool:
    """May this caller do this review's work (decide, vote, review, ask): its owner or one of
    its reviewers, with a key that writes."""
    if caller.read_only:
        return False
    if caller.kind == "master" or not scenario_id:
        return True
    return scenario_role(caller, str(scenario_id)) in (SCENARIO_OWNER, SCENARIO_REVIEWER)


#: What `require_scenario_access` asks of the caller.
_NEEDS = {"read": caller_may_open, "review": caller_may_review, "own": caller_owns}


def require_scenario_access(request: Request | None, scenario_id: str | None, need: str = "own") -> None:
    """For a scenario named in a request BODY (the gate reads paths and query strings only).
    `need` is what the route does with it: `read` (any member), `review` (the owner or a
    reviewer), `own` (the owner, the default). 404 for a key the review does not exist for, as
    if it did not exist; 403 for a member whose role does not reach."""
    if not scenario_id:
        return
    caller = caller_of(request)
    if not caller_may_open(caller, str(scenario_id)):
        raise HTTPException(status_code=404, detail=say("Scenario not found", "Scénario introuvable"))
    if not _NEEDS[need](caller, str(scenario_id)):
        raise HTTPException(status_code=403, detail=role_refusal(scenario_role(caller, str(scenario_id))))


def visible_scenarios_sql(who: Request | Caller | None, *, owner: str | None = None,
                          scenario_id: str | None = None, id_column: str | None = None,
                          param: str = "visible_uid") -> tuple[str, dict[str, Any]]:
    """The one condition that keeps, of what a list or a count reads over SEVERAL scenarios,
    the scenarios this caller may see: (SQL to AND into a WHERE or a JOIN, its parameters).

    Name the column that says whose a row is: `owner` for a row that carries its owner
    (`user_scenarios.owner_user_id`, `user_scenario_folders.owner_user_id`), or `scenario_id`
    for a row keyed by a scenario (`article_scenarios.scenario_id`). The master key, and the
    gate turned off, see every scenario ("TRUE"); a user key sees those it owns and those it
    was invited to (`scenario_members`), and none of another user's, nor those made before the
    keys (no owner). With `owner`, name the row's scenario id in `id_column` for the reviews
    shared with the key to count too: a row that is the key's own alone (a folder) leaves it
    out. The shared library is the documents, which this condition never touches.

    Every route that counts or lists over several scenarios at once goes through here, so
    that the rule is written once (`tests/test_a_user_counts_only_its_own_scenarios.py`)."""
    caller = who if isinstance(who, Caller) else caller_of(who)
    if caller.kind != "user":
        return "TRUE", {}
    if (owner is None) == (scenario_id is None):
        raise ValueError("visible_scenarios_sql: name exactly one of owner= or scenario_id=")
    if owner is not None:
        if id_column is None:
            return f"{owner} = :{param}", {param: caller.user_id}
        return (f"({owner} = :{param} OR {id_column} IN "
                f"(SELECT m.scenario_id FROM scenario_members m WHERE m.user_id = :{param}))",
                {param: caller.user_id})
    return (f"{scenario_id} IN (SELECT id FROM user_scenarios WHERE owner_user_id = :{param} "
            f"UNION ALL SELECT m.scenario_id FROM scenario_members m WHERE m.user_id = :{param})",
            {param: caller.user_id})


#: A scenario's own routes, under either of its prefixes; `by-owner` is a list, not a scenario.
_SCENARIO_PATH = re.compile(r"^/(?:user-scenarios|scenarios)/([^/]+)(?:/.*)?$")
_NOT_A_SCENARIO = frozenset({"by-owner"})
#: What a user key may call besides its scenarios' routes: the shared library, the helpers of
#: a new search, its own lists (filtered by their handlers) and the assistant. Everything else
#: that is not a scenario's route acts on the whole server and stays the master key's.
_USER_ROUTES = tuple((m, re.compile(p)) for m, p in (
    ("GET", r"^/user-scenarios$"), ("POST", r"^/user-scenarios$"),
    ("GET", r"^/user-scenarios/by-owner$"),
    ("GET", r"^/user-scenario-folders$"), ("POST", r"^/user-scenario-folders$"),
    ("PATCH", r"^/user-scenario-folders/[^/]+$"), ("DELETE", r"^/user-scenario-folders/[^/]+$"),
    ("GET", r"^/activity$"),
    # What the key may do (api/system.py, `access_me`): the interface hides what it cannot.
    ("GET", r"^/access/me$"),
    ("POST", r"^/ask/stream/filtered$"),
    ("POST", r"^/search-strategy$"), ("POST", r"^/source-query-plan$"),
    ("POST", r"^/scoring-question$"), ("POST", r"^/search-facets$"),
    # The PubMed count of a strategy, for the summary of the creation wizard (api/eligibility.py).
    ("POST", r"^/search/estimate$"),
    ("POST", r"^/alerts/subscribe$"), ("DELETE", r"^/alerts/unsubscribe$"),
    ("GET", r"^/codebook/templates$"), ("GET", r"^/corpus/year-bounds$"), ("GET", r"^/corpus/stats$"),
    ("GET", r"^/study-design-vocabulary$"), ("GET", r"^/documents/[^/]+$"),
    ("GET", r"^/evidence-summary/[^/]+$"), ("GET", r"^/geo/nuts/status$"), ("GET", r"^/geo/resolve$"),
    ("GET", r"^/model/connectors$"), ("GET", r"^/model/outcome-templates$"),
    ("GET", r"^/search/limits$"), ("GET", r"^/sources/health$"), ("GET", r"^/terrain/[^/]+$"),
    ("GET", r"^/enrichment/status$"), ("GET", r"^/reliefweb/status$"), ("GET", r"^/reliefweb/reports$"),
    # The Stats tab reads this list over every scenario: its handler keeps a user key's own
    # (`visible_scenarios_sql`).
    ("GET", r"^/corpus/stats/by-year/named$"),
    # The price of one call of each paid action, shown beside its button (api/costs.py).
    ("GET", r"^/costs/per-call$"),
    # The forecasts of the key (api/forecasts.py): each handler answers 404 for another key's.
    ("GET", r"^/forecast-templates$"),
    ("GET", r"^/forecasts$"), ("POST", r"^/forecasts$"),
    ("GET", r"^/forecasts/[^/]+$"), ("PATCH", r"^/forecasts/[^/]+$"),
    ("PUT", r"^/forecasts/[^/]+/services/[^/]+$"), ("DELETE", r"^/forecasts/[^/]+/services/[^/]+$"),
    ("GET", r"^/forecasts/[^/]+/feeds$"), ("POST", r"^/forecasts/[^/]+/feeds/refresh$"),
    ("GET", r"^/forecasts/[^/]+/runs$"), ("GET", r"^/forecasts/[^/]+/runs/[^/]+$"),
    ("POST", r"^/forecasts/[^/]+/runs$"), ("POST", r"^/forecasts/[^/]+/preview$"),
    ("GET", r"^/forecasts/[^/]+/backtests$"), ("GET", r"^/forecasts/[^/]+/backtests/[^/]+$"),
    ("POST", r"^/forecasts/[^/]+/backtests$"),
    ("GET", r"^/forecasts/[^/]+/season$"),
    ("GET", r"^/forecasts/[^/]+/decisions$"), ("POST", r"^/forecasts/[^/]+/decisions$"),
    ("GET", r"^/forecasts/[^/]+/questions$"), ("POST", r"^/forecasts/[^/]+/questions/refresh$"),
    ("GET", r"^/forecasts/[^/]+/questions/[^/]+/versions$"), ("PUT", r"^/forecasts/[^/]+/questions/[^/]+$"),
    ("POST", r"^/forecasts/[^/]+/questions/[^/]+/proposal$"),
    ("GET", r"^/forecasts/[^/]+/services/[^/]+/template$"), ("POST", r"^/forecasts/[^/]+/services/[^/]+/data$"),
    ("DELETE", r"^/forecasts/[^/]+/services/[^/]+/data$"), ("GET", r"^/forecasts/[^/]+/access-log$"),
    # Who shares a forecast and who hears of its levels (api/forecast_sharing.py): each handler
    # answers by the key's role in the forecast.
    ("GET", r"^/forecasts/[^/]+/members$"), ("PUT", r"^/forecasts/[^/]+/members/[^/]+$"),
    ("DELETE", r"^/forecasts/[^/]+/members/[^/]+$"),
    ("POST", r"^/forecasts/[^/]+/invitations$"), ("DELETE", r"^/forecasts/[^/]+/invitations/[^/]+$"),
    ("GET", r"^/forecasts/[^/]+/subscriptions$"), ("POST", r"^/forecasts/[^/]+/subscriptions$"),
    ("DELETE", r"^/forecasts/[^/]+/subscriptions/[^/]+$"), ("GET", r"^/forecasts/[^/]+/notifications$"),
))
#: Global routes a user key may call only for one of its scenarios, named in the query string
#: (`scenario_id=`, checked above): without it they list the whole server's.
_USER_ROUTES_FOR_A_SCENARIO = tuple((m, re.compile(p)) for m, p in (
    ("GET", r"^/enrichment/jobs$"),
))
#: Wrong keys per client address: past this many in the window, 429 (a key is 32 random
#: bytes, so this only spares the database a flood).
user_key_failures = _FailedAttempts(50, 600)
#: What a read-only key may send: reads. Everything else is refused before the router.
_READ_METHODS = frozenset({"GET", "HEAD"})
READ_ONLY_REFUSAL = "This key is read-only: it can open and read, not change anything."
READ_ONLY_REFUSAL_FR = "Cette clé est en lecture seule : elle ouvre et lit, elle ne change rien."


def read_only_refusal() -> str:
    """READ_ONLY_REFUSAL in the language of the request (English for a script)."""
    return say(READ_ONLY_REFUSAL, READ_ONLY_REFUSAL_FR)


#: True while the request being served carries a read-only key (set by the gate in
#: `rate_limit_middleware`). Read through `may_spend`.
_read_only_request: _contextvars.ContextVar[bool] = _contextvars.ContextVar(
    "literev_read_only_request", default=False)


def may_spend() -> bool:
    """False while a read-only key's request is served.

    A few reads produce on a cache miss what they show, and pay for it: the recommended
    actions, the variables in the other language, the cluster summaries in the other
    language, the automatic scoring of a corpus page. A read-only key (the public demo tour's)
    opens and reads, and changes nothing: those reads serve what is stored, as they do when
    the model is unavailable, and start nothing. A background job never sees a request's
    context, so it is never refused here."""
    return not _read_only_request.get()


#: What a reviewer may change in a review, besides reading it: the path after
#: `/user-scenarios/{id}` (or `/scenarios/{id}`), by method. Everything else that writes is
#: the owner's.
_REVIEWER_WRITES = tuple((m, re.compile(p)) for m, p in (
    ("POST", r"^/articles/[^/]+/screen$"),
    ("POST", r"^/articles/[^/]+/fulltext$"),
    ("POST", r"^/articles/[^/]+/extraction/review(?:/bulk)?$"),
    ("POST", r"^/double-blind/(?:register|decision|decision/change|fulltext/decision)$"),
    ("POST", r"^/neighbours/duplicates/decision$"),
    ("POST", r"^/rag$"), ("POST", r"^/questions$"),
    ("POST", r"^/articles/export$"), ("POST", r"^/subset/(?:export|preview)$"),
    ("DELETE", r"^/members/me$"),
))
#: What a viewer may send besides a read: the exports (read through a POST, for their filters)
#: and leaving the review.
_VIEWER_WRITES = tuple((m, re.compile(p)) for m, p in (
    ("POST", r"^/articles/export$"), ("POST", r"^/subset/(?:export|preview)$"),
    ("DELETE", r"^/members/me$"),
))


def role_refusal(role: str | None) -> str:
    """Why a member's request was refused, in the language of the request: what its role
    lets it do, and who can do the rest."""
    if role == SCENARIO_VIEWER:
        return say("You can read this review, not change it: you were invited as a viewer.",
                   "Vous pouvez lire cette revue, pas la modifier : vous y avez été invité en lecture.")
    return say("Only the review's owner can do this. As a reviewer, you screen, vote, review the "
               "extracted data and ask the assistant.",
               "Seul le propriétaire de la revue peut faire cela. En relecteur, vous triez, votez, "
               "relisez les données extraites et interrogez l'assistant.")


def scenario_refusal(caller: Caller, scenario_id: str, method: str = "GET",
                     rest: str = "") -> tuple[int, str] | None:
    """The one rule of a scenario's routes, for a key that is not the master's (the master
    passes before): a review does not exist (404) for a key that is neither its owner nor one
    of its members; a member reads it, and changes only what its role allows (`rest` is the
    path after the scenario's id), 403 otherwise."""
    role = scenario_role(caller, scenario_id)
    if role is None:
        return 404, say("Scenario not found", "Scénario introuvable")
    if role == SCENARIO_OWNER or method in _READ_METHODS:
        return None
    allowed = _REVIEWER_WRITES if role == SCENARIO_REVIEWER else _VIEWER_WRITES
    if any(m == method and rx.match(rest) for m, rx in allowed):
        return None
    return 403, role_refusal(role)


#: The query flags with which a read recomputes what it shows, and pays for it
#: (`require_api_key_if_forced`, `require_api_key_if_refresh`).
_RECOMPUTE_FLAGS = ("force_refresh", "refresh")


def _asks_recompute(query) -> bool:
    """Does this request's query string ask a recomputation (`?force_refresh=true`)."""
    return any(str(query.get(f) or "").strip().lower() in ("1", "true", "yes", "on") for f in _RECOMPUTE_FLAGS)


#: What a key made by an invitation may not call among a user key's routes: what starts work
#: of its own (a review, a folder, a search's helpers, an alert). It works inside the reviews
#: it was invited to.
_GUEST_REFUSED = tuple((m, re.compile(p)) for m, p in (
    ("POST", r"^/user-scenarios$"),
    ("POST", r"^/user-scenario-folders$"), ("PATCH", r"^/user-scenario-folders/[^/]+$"),
    ("DELETE", r"^/user-scenario-folders/[^/]+$"),
    ("POST", r"^/search-strategy$"), ("POST", r"^/source-query-plan$"),
    ("POST", r"^/scoring-question$"), ("POST", r"^/search-facets$"),
    ("POST", r"^/search/estimate$"),
    ("POST", r"^/alerts/subscribe$"), ("DELETE", r"^/alerts/unsubscribe$"),
    ("POST", r"^/forecasts$"),
))
GUEST_REFUSAL = ("A key made by an invitation works inside the reviews it was invited to: "
                 "it cannot start one of its own.")
GUEST_REFUSAL_FR = ("Une clé reçue par invitation travaille dans les revues où elle a été "
                    "invitée : elle n'en commence pas une à elle.")


def access_refusal(request: Request) -> tuple[int, str] | None:
    """Why the gate refuses this request, as (status, detail), or None; on a pass, the caller
    goes to `request.state.caller`. 401 without a valid key; for a user key, 404 on a scenario
    it neither owns nor was invited to (a scenario of another user does not exist for it), 403
    on what its role in a review does not allow (`scenario_refusal`), and 403 on a route that
    acts on the whole server."""
    ip = client_ip(request)
    if user_key_failures.blocked(ip):
        return 429, say("Too many refused keys; try again later.",
                        "Trop de clés refusées ; réessayez plus tard.")
    sent = request.headers.get("x-api-key")
    caller = resolve_caller(sent)
    if caller is None:
        # Only a key that was sent and refused counts: a request without one (the first page
        # of a visitor who has not typed a key yet) is a 401 and nothing more, so that a room
        # of first visitors behind one address does not lock that address out.
        if sent:
            user_key_failures.record(ip)
        return 401, say("An access key is required", "Une clé d'accès est requise")
    request.state.caller = caller
    if caller.kind == "master":
        return None
    path, method = _route_path(request), request.method.upper()
    if caller.read_only and method not in _READ_METHODS:
        return 403, read_only_refusal()
    not_found = say("Scenario not found", "Scénario introuvable")
    query = request.query_params
    # A viewer reads its review as a read-only key would, and spends nothing there
    # (`may_spend`): the caller the route sees says so.
    viewer = False
    # A scenario named in the query string (a count, a list of batches, an alert subscription):
    # one the key owns or was invited to, or it does not exist; a viewer only reads.
    for name in ("scenario_id", "sid"):
        sid = query.get(name)
        if not sid:
            continue
        role = scenario_role(caller, sid)
        if role is None:
            return 404, not_found
        if role == SCENARIO_VIEWER:
            if method not in _READ_METHODS:
                return 403, role_refusal(role)
            viewer = True
    m = _SCENARIO_PATH.match(path)
    if m and m.group(1) not in _NOT_A_SCENARIO:
        refused = scenario_refusal(caller, m.group(1), method, path[m.end(1):])
        if refused is not None:
            return refused
        role = scenario_role(caller, m.group(1))
        # A read that asks a recomputation is a generation, and pays: the review's owner's.
        if role != SCENARIO_OWNER and _asks_recompute(query):
            return 403, role_refusal(role)
        if viewer or role == SCENARIO_VIEWER:
            request.state.caller = _replace(caller, read_only=True)
        return None
    if caller.guest and any(meth == method and rx.match(path) for meth, rx in _GUEST_REFUSED):
        return 403, say(GUEST_REFUSAL, GUEST_REFUSAL_FR)
    if viewer:
        if _asks_recompute(query):
            return 403, role_refusal(SCENARIO_VIEWER)
        request.state.caller = _replace(caller, read_only=True)
    if any(meth == method and rx.match(path) for meth, rx in _USER_ROUTES):
        return None
    if query.get("scenario_id") and any(meth == method and rx.match(path)
                                        for meth, rx in _USER_ROUTES_FOR_A_SCENARIO):
        return None
    return 403, say("This needs the master key", "Il faut la clé maîtresse")


# Seuil minimal de similarité (cosinus) pour qu'un chunk soit jugé pertinent par
# le RAG question→passage. Volontairement bas : text-embedding-3-small produit des
# similarités Q→passage modestes, donc un seuil élevé écarterait de bons
# appariements. Ce plancher ne sert qu'à filtrer le bruit manifeste. Réglable via
# la variable d'environnement RAG_MIN_SIMILARITY.
RAG_MIN_SIMILARITY = _env_float("RAG_MIN_SIMILARITY", 0.18)

# Budget temps (s) de la fédération des sources lors du populate. Borne le temps
# d'attente quand une source est lente/bloquée (PubMed efetch timeout=90). Les sources
# non terminées continuent en arrière-plan ; le corpus est reconstruit avec ce qui est
# déjà ingéré. Réglable via l'env POPULATE_FEDERATION_BUDGET. Défaut 600 s (180 avant) :
# 180 s coupaient les sources lentes en pleine pagination (arXiv, trois secondes par
# page ; Semantic Scholar sans clé), et les pages réessayées après une erreur passagère
# ont besoin de place. Le populate tourne dans un THREAD de fond, donc un budget plus
# large ne bloque pas la requête - il retarde juste le passage à « done ».
# On NE le met pas à l'infini : une source réellement bloquée maintiendrait le job en vie.
POPULATE_FEDERATION_BUDGET = _env_float("POPULATE_FEDERATION_BUDGET", 600.0)

# Le budget d'une recherche EXHAUSTIVE : chaque base renvoie tout ce qu'elle apparie,
# soit des dizaines de pages là où le mode standard en lit deux. Le budget standard
# couperait Europe PMC à mi-chemin (13 810 notices sur la question HPAI) ; 45 minutes
# laissent finir une question de revue, et bornent encore une source réellement bloquée.
EXHAUSTIVE_FEDERATION_BUDGET = _env_float("EXHAUSTIVE_FEDERATION_BUDGET", 2700.0)


# ─── Disjoncteur OpenAI (quota épuisé) ───────────────────────────────────────
# Quand le compte OpenAI est à court de quota, l'API renvoie 429
# `insufficient_quota` sur CHAQUE appel, et le SDK retente 3× (back-off) → les
# boucles d'arrière-plan (embedding, PICO, rerank) inondent l'API/les logs et
# ralentissent tout. On détecte l'erreur quota et on met les boucles batch en
# pause courte au lieu de marteler. (Le vrai correctif reste : recharger le
# crédit OpenAI ; ceci rend juste la panne propre et non bloquante.)
_OPENAI_QUOTA_COOLDOWN_UNTIL = [0.0]
#: Ce qui a posé la pause en cours, avec l'échéance qu'elle a posée : (échéance, raison),
#: la raison None pour le quota épuisé, le cas historique. Une échéance écrite sans elle
#: (un test, une passe qui pose la sienne) se lit comme le quota.
_OPENAI_COOLDOWN_REASON: list = [(0.0, None)]
#: La pause d'UN rôle de modèle (`llm_usage.model_for`) : rôle → (échéance, raison).
#: Un 403 ou un 404 tient souvent à un seul modèle (un EMBEDDING_MODEL mal écrit, un projet
#: sans accès à ce modèle) : il ne pause que les appels de ce rôle, et un embedding refusé
#: n'arrête plus le PICO, la métadonnée ni l'extraction, dont le modèle répond. Un plafond
#: quotidien (le coût, les tokens) pause les seuls rôles de chat (`llm_usage.CHAT_ROLES`),
#: jusqu'à sa remise à zéro : l'embedding n'y est jamais soumis.
_OPENAI_ROLE_PAUSE: dict = {}
#: When each AI provider last refused a call for want of credit (OpenAI's `insufficient_quota`,
#: Claude's credit spent): provider -> epoch seconds. Read by the background watch of the
#: providers (api/sources.py, `watch_providers`), which tells the owner by email: on 1 December
#: 2026 the OpenAI credit ran out at 22:23 and nobody knew until the next day.
_PROVIDER_CREDIT_REFUSED_AT: dict = {}


def _is_openai_quota_error(exc: object) -> bool:
    """A provider's credit or quota spent: OpenAI's `insufficient_quota`, or Claude's credit
    exhausted (`llm_usage.LLMProviderQuotaExhausted`), which takes the same long pause."""
    from llm_usage import LLMProviderQuotaExhausted
    if isinstance(exc, LLMProviderQuotaExhausted):
        return True
    s = str(exc).lower()
    return "insufficient_quota" in s or "exceeded your current quota" in s


def _openai_in_cooldown() -> bool:
    return time.time() < _OPENAI_QUOTA_COOLDOWN_UNTIL[0]


#: La pause courte après un refus qui n'est pas un quota mais se répéterait à chaque appel
#: (la configuration, un appel refusé ici, `_pause_after_llm_error`) : les appels déjà
#: soumis la lisent au lieu d'essuyer le même refus les uns après les autres. Commune, ou
#: d'un seul rôle de modèle (`_OPENAI_ROLE_PAUSE`).
OPENAI_SHORT_COOLDOWN_S = 60

#: The long pause of a spent quota or credit: `_trip_openai_cooldown`'s default, named for the
#: pause of the Claude roles, which takes the same.
_CREDIT_PAUSE_S = 300


def _trip_openai_cooldown(seconds: int = _CREDIT_PAUSE_S, reason: str | None = None) -> None:
    """Suspend les appels OpenAI d'arrière-plan pendant `seconds`. Sans `reason`, c'est le
    quota épuisé (le cas historique) ; avec, une autre panne, dite telle quelle. La pause ne
    se raccourcit jamais : une pause longue en cours n'est pas remplacée par une courte."""
    until = time.time() + seconds
    if until <= _OPENAI_QUOTA_COOLDOWN_UNTIL[0]:
        return
    _OPENAI_QUOTA_COOLDOWN_UNTIL[0] = until
    _OPENAI_COOLDOWN_REASON[0] = (until, reason)
    if reason:
        logger.warning(f"OpenAI : {reason} → pause des appels OpenAI d'arrière-plan pendant {seconds}s.")
    else:
        logger.warning(
            f"OpenAI quota épuisé (insufficient_quota) → pause des appels OpenAI "
            f"d'arrière-plan pendant {seconds}s. Rechargez le crédit OpenAI."
        )


def _openai_pause_reason(role: str = "bulk") -> str | None:
    """Pourquoi les appels OpenAI d'arrière-plan du rôle `role` sont en pause, ou None s'ils ne
    le sont pas : la pause commune d'abord, puis celle du rôle. La sonde des `ProviderWatch`
    (les passes de chat sont du rôle « bulk », d'où le défaut) : un job arrêté par la pause
    dit laquelle, et une clé refusée ne se lit plus « quota épuisé ». La pause d'un plafond
    quotidien est celle des rôles de chat : lue pour « embedding », elle n'arrête rien."""
    common = _openai_common_pause()
    if common is not None:
        return common[1]
    until, why = _OPENAI_ROLE_PAUSE.get(role, (0.0, None))
    return why if time.time() < until else None


def _openai_common_pause() -> tuple[float, str] | None:
    """The common pause in force, as (deadline, reason), or None: the one every role reads
    first (`_openai_pause_reason`)."""
    if not _openai_in_cooldown():
        return None
    until, why = _OPENAI_COOLDOWN_REASON[0]
    deadline = _OPENAI_QUOTA_COOLDOWN_UNTIL[0]
    return deadline, (why if (why and until == deadline) else "the quota circuit breaker is open")


def _openai_role_pauses() -> dict[str, tuple[float, str]]:
    """The pauses of one model's role in force now (`_pause_openai_role`), role -> (deadline,
    reason). For the admin monitor, which showed only the common pause: a mistyped
    EMBEDDING_MODEL held every embedding step while the panel said "no pause". The pause after
    a refusal by a daily ceiling is one of them, on each chat role (`llm_usage.CHAT_ROLES`)."""
    now = time.time()
    return {role: (until, why) for role, (until, why) in list(_OPENAI_ROLE_PAUSE.items())
            if why and now < until}


def openai_pause_summary(roles: tuple[str, ...] | None = None) -> str | None:
    """What holds a process that calls the models of several roles: the common pause's reason,
    else the pause of each of `roles` (every role when None) in force, named by its role. The
    background worker calls the embedding model and the PICO's ("bulk"): reading the "bulk"
    role alone, its record said nothing of a paused embedding step."""
    common = _openai_common_pause()
    if common is not None:
        return common[1]
    held = [f"{role}: {why}" for role, (_, why) in sorted(_openai_role_pauses().items())
            if roles is None or role in roles]
    return "; ".join(held) or None


#: The instant (epoch seconds) the admin panel last lifted the daily ceiling's refusal: a
#: ceiling raised above today's spend, or the brake released while calls are allowed. A
#: pipeline the ceiling refused BEFORE it, still running its free steps then, ends afterwards
#: as ceiling-held; the relaunch of the background worker (`relaunch_budget_paused_pipelines`)
#: takes it from this instant on, instead of midnight. In memory: a restart forgets it, and
#: such a pipeline waits for midnight as before. A one-element list, cleared by the tests.
_CEILING_LIFTED_AT: list = [0.0]


def note_ceiling_lifted(at: float | None = None) -> None:
    """The panel lifted the ceiling's refusal now (or at `at`)."""
    _CEILING_LIFTED_AT[0] = float(at if at is not None else time.time())


def ceiling_lifted_at() -> float:
    """When the panel last lifted the ceiling's refusal, epoch seconds; 0 for never."""
    return float(_CEILING_LIFTED_AT[0] or 0.0)


def _pause_openai_role(role: str, seconds: int, reason: str) -> None:
    """Suspend les appels d'arrière-plan d'un seul rôle de modèle ; comme la pause commune, une
    pause en cours ne se raccourcit jamais."""
    _pause_openai_roles((role,), seconds, reason)


def _pause_openai_roles(roles, seconds: int, reason: str) -> None:
    """Suspend les appels d'arrière-plan de chacun des rôles `roles`, une ligne au journal pour
    tous ; pour chacun, une pause en cours ne se raccourcit jamais."""
    until = time.time() + seconds
    paused = []
    for role in roles:
        if until <= _OPENAI_ROLE_PAUSE.get(role, (0.0, None))[0]:
            continue
        _OPENAI_ROLE_PAUSE[role] = (until, reason)
        paused.append(role)
    if paused:
        logger.warning(f"OpenAI : {reason} → pause des appels « {', '.join(paused)} » d'arrière-plan "
                       f"pendant {seconds}s.")


def lift_openai_pause(matches) -> bool:
    """End at once every pause in force whose reason satisfies `matches` (a predicate on the
    reason text): the common one, and each model role's; True when one was lifted. For the
    admin panel: a ceiling raised above today's spend lifts the pause its refusal set on the
    chat roles (until midnight otherwise), and a brake released lifts its own, the common one.
    Any other pause (a quota, a refused key, a model refused on one role) is left to run its
    course."""
    lifted: list[str] = []
    common = _openai_common_pause()
    if common is not None and matches(common[1]):
        _OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
        _OPENAI_COOLDOWN_REASON[0] = (0.0, None)
        lifted.append(common[1])
    now = time.time()
    for role, entry in list(_OPENAI_ROLE_PAUSE.items()):
        until, why = entry
        if why and now < until and matches(why):
            # Only the entry read here: a pause set meanwhile, for another reason, stays.
            if _OPENAI_ROLE_PAUSE.get(role) == entry:
                _OPENAI_ROLE_PAUSE.pop(role, None)
                lifted.append(f"{role}: {why}")
    if lifted:
        logger.warning(f"OpenAI : pause levée depuis le panneau d'administration ({lifted[0][:160]}"
                       f"{f', et {len(lifted) - 1} autre(s)' if len(lifted) > 1 else ''}).")
    return bool(lifted)


def _is_provider_refusal_reason(reason: str) -> bool:
    """A pause set by a provider's refusal: a quota or a credit spent, a key or a configuration
    refused. Never the daily ceiling's nor the brake's (`llm_usage.is_hold_reason`), which a
    switch of provider does not lift: they count and refuse the calls of both."""
    from llm_usage import CREDIT_EXHAUSTED_MARKER, SPEND_LIMIT_MARKER, is_hold_reason
    if is_hold_reason(reason):
        return False
    return (reason == "the quota circuit breaker is open"
            or reason.startswith("calls refused by the provider")
            or reason.startswith((CREDIT_EXHAUSTED_MARKER, SPEND_LIMIT_MARKER)))


def lift_provider_pauses(to_provider: str | None = None) -> bool:
    """The provider of the chat roles was switched from the admin panel (`to_provider`, the one
    now in force): the pause a refusal of a provider set (an exhausted credit or quota, a
    refused key) is lifted at once, and so is each chat role's own pause for its model (a 403
    or a 404: their models changed with the provider). True when a pause was lifted. The next
    call meets the new provider; should it refuse, it pauses again.

    Never the daily ceiling's nor the brake's (`llm_usage.is_hold_reason`): since the ceiling
    holds the chat roles alone (#422), its pause is a pause of those roles, and a switch that
    cleared every role's pause lifted it, the worker and the jobs starting again only to be
    refused. Never the embedding role's own pause either: the embeddings stay on OpenAI,
    whatever answers the chat roles. And a common pause OpenAI's quota or key set is still
    OpenAI's for the embeddings: on a switch to Claude it is kept on the embedding role alone,
    for the time it had left, instead of being lifted and tripped again by the next embedding."""
    import math
    from llm_usage import CHAT_ROLES, CREDIT_EXHAUSTED_MARKER, SPEND_LIMIT_MARKER, is_hold_reason
    lifted = False
    common = _openai_common_pause()
    if common is not None and _is_provider_refusal_reason(common[1]):
        _OPENAI_QUOTA_COOLDOWN_UNTIL[0] = 0.0
        _OPENAI_COOLDOWN_REASON[0] = (0.0, None)
        lifted = True
        logger.warning(f"OpenAI : pause commune levée (changement de fournisseur) : {common[1][:160]}")
        left = math.ceil(common[0] - time.time())
        if (to_provider == "anthropic" and left > 0
                and not common[1].startswith((CREDIT_EXHAUSTED_MARKER, SPEND_LIMIT_MARKER))):
            _pause_openai_role("embedding", left, common[1])
    now = time.time()
    for role in CHAT_ROLES:
        entry = _OPENAI_ROLE_PAUSE.get(role)
        if entry and entry[1] and now < entry[0] and not is_hold_reason(entry[1]):
            # Only the entry read here: a pause set meanwhile, for another reason, stays.
            if _OPENAI_ROLE_PAUSE.get(role) == entry:
                _OPENAI_ROLE_PAUSE.pop(role, None)
                lifted = True
                logger.warning(f"Pause du rôle {role} levée (changement de fournisseur) : {entry[1][:160]}")
    return lifted


def _pause_claude_roles(seconds: int, reason: str) -> None:
    """The pause a refusal of the Anthropic account sets: every chat role Claude answers NOW
    (`llm_usage.model_for` names a Claude model), never the embedding role, whose calls go to
    OpenAI, nor a chat role on OpenAI: switched back to OpenAI while a Claude call was still
    running, or kept there by an `LLM_CLAUDE_MODEL_*` naming an OpenAI model, a role whose next
    call goes to OpenAI has nothing to wait for. As the common pause did, it holds the passes
    that read their role's pause and shows in the monitor with its reason; unlike it, the
    embeddings, the relevance scoring and the "Force index" button keep running on an OpenAI
    key and quota that are fine."""
    from llm_usage import CLAUDE_ROLES, is_claude_model, model_for
    for claude_role in CLAUDE_ROLES:
        try:
            on_claude = is_claude_model(model_for(claude_role))
        except Exception:                                     # noqa: BLE001 - jamais bloquant
            on_claude = True
        if on_claude:
            _pause_openai_role(claude_role, seconds, reason)


def _pause_openai_account(seconds: int = _CREDIT_PAUSE_S, reason: str | None = None) -> None:
    """The pause a refusal of the OpenAI account sets (its quota or credit spent, its key
    refused): the common pause while OpenAI answers every chat role, as before. Once the owner
    has switched them to Claude, only the roles OpenAI still answers: the embedding role, and a
    chat role an `LLM_CLAUDE_MODEL_*` keeps on an OpenAI model. On 30 October 2026, the OpenAI
    credit spent, each refused embedding set the common pause, which every role reads first
    (`_openai_pause_reason`): the PICO, the extraction and the briefs Claude answers stopped
    with the embeddings, five minutes at a time, again and again. The mirror of
    `_pause_claude_roles`. Without `reason`, the quota's, written as the common pause reads it,
    so the monitor and a switch of provider (`_is_provider_refusal_reason`) read both alike."""
    from llm_usage import CLAUDE_ROLES, is_claude_model, is_local_model, model_for
    on_openai = []
    for role in CLAUDE_ROLES:
        try:
            # A role the local server answers does not wait for OpenAI either.
            model = model_for(role)
            on_claude = is_claude_model(model) or is_local_model(model)
        except Exception:                                     # noqa: BLE001 - jamais bloquant
            on_claude = False
        if not on_claude:
            on_openai.append(role)
    if len(on_openai) == len(CLAUDE_ROLES):
        _trip_openai_cooldown(seconds, reason)
    else:
        _pause_openai_roles(("embedding", *on_openai), seconds, reason or "the quota circuit breaker is open")


def _pause_after_llm_error(exc: BaseException, role: str = "bulk") -> None:
    """La pause qu'un appel refusé pose sur les appels OpenAI d'arrière-plan de ce processus ;
    `role` est celui du modèle appelé (`llm_usage.model_for`).

    Longue et commune pour un quota épuisé ; courte (`OPENAI_SHORT_COOLDOWN_S`) pour un refus
    que l'appel suivant essuierait de même. Commune quand ce refus vaut pour TOUS les modèles :
    la clé refusée (401) ou un appel refusé ici par l'interrupteur ou le frein d'urgence. Des
    seuls rôles de chat (`llm_usage.CHAT_ROLES` : bulk, write, chat) pour un plafond quotidien
    (le budget de tokens, le plafond de dépense : `chat_only`), qui ne refuse jamais un
    embedding. Du seul rôle `role` pour un 403 ou un 404, qui tient souvent à un modèle (un
    nom mal écrit, un projet sans accès) : un EMBEDDING_MODEL faux, rencontré à chaque cycle du
    worker, tenait la pause commune les deux tiers du temps, et chaque passe payante du
    processus s'arrêtait pour de bon sur un refus qui n'était pas celui de son modèle. Aucune
    pause pour un appel resté sans réponse (délai, connexion, 5xx, 429 de débit) : un seul
    délai dépassé arrêtait toutes les passes. Ces échecs-là, c'est le `ProviderWatch` de chaque
    job qui les compte, et qui s'arrête après plusieurs d'affilée.

    Un refus du compte Anthropic (son crédit épuisé, longue ; sa clé refusée, courte) ne pause
    que les rôles que Claude sert (`_pause_claude_roles`) : les embeddings vont chez OpenAI, dont
    la clé et le quota ne sont pas en cause.

    La raison est écrite comme celle du `ProviderWatch`, puisque c'est elle que liront les
    autres jobs arrêtés par la pause.

    Le plafond quotidien de dépense (`LLMCostCeilingReached`) pose la pause jusqu'à sa
    remise à zéro, minuit à Genève, et non une minute : chaque appel de chat serait refusé
    jusque-là. Elle tient les rôles de CHAT, quel que soit `role`, et jamais l'embedding : le
    plafond ne compte et ne refuse que les modèles de chat, décision du propriétaire du 29
    octobre 2026. Elle était commune : le plafond atteint au matin par l'extraction de la nuit,
    elle arrêtait aussi l'étape d'embedding du pipeline, le scoring, la phase d'embedding du
    worker et l'embedding du texte intégral, et une nouvelle recherche ne pouvait plus être
    scorée de la journée, pour des embeddings d'environ 1,50 dollar par jour. Avec une pause
    d'une minute, le worker de fond retentait un appel (refusé avant tout envoi, donc gratuit)
    et l'écrivait au journal chaque minute pendant des heures ; il s'arrête maintenant une
    fois, avec la raison, et reprend seul à minuit.

    Jamais au-delà du PROCHAIN minuit vu d'ici : une pause qui dépassait la remise à zéro
    tenait le worker de fond, chaque étape gardée par un `ProviderWatch` et la relance du
    lendemain arrêtés toute une journée sans rien dépenser. Arrondie à la seconde
    SUPÉRIEURE : tronquée, elle finissait juste avant minuit, et le premier appel, encore
    refusé pour la journée finie, reposait une pause."""
    import math
    import llm_usage as _lu
    from llm_usage import (LLMCallBlocked, LLMProviderError, LLMProviderQuotaExhausted,
                           is_configuration_llm_error, is_key_llm_error)
    if isinstance(exc, LLMProviderError) and exc.provider == "local":
        # The university's node (`local_provider`): its key, its model or its outage say nothing
        # of OpenAI's account nor of Claude's, and each job's ProviderWatch counts its failures.
        # A 401 from it paused every OpenAI call before this line.
        return
    if isinstance(exc, LLMProviderQuotaExhausted):
        # Claude's credit spent, or its spend limit reached: the same long pause as OpenAI's
        # quota, with its own reason (the monitor shows it), and never a silent switch of the
        # calls to the other provider. On the roles Claude answers only: the common pause also
        # held the OpenAI embeddings, and the "Force index" button then blamed OpenAI's quota.
        _PROVIDER_CREDIT_REFUSED_AT["anthropic"] = time.time()
        _pause_claude_roles(_CREDIT_PAUSE_S, str(exc)[:300])
    elif isinstance(exc, LLMProviderError) and exc.provider == "anthropic" and is_key_llm_error(exc):
        # The Anthropic key refused: every Claude call is refused the same way, no OpenAI call is.
        _pause_claude_roles(OPENAI_SHORT_COOLDOWN_S,
                            f"calls refused by the provider (configuration): {str(exc)[:200]}")
    elif _is_openai_quota_error(exc):
        _PROVIDER_CREDIT_REFUSED_AT["openai"] = time.time()
        _pause_openai_account()
    elif isinstance(exc, LLMCallBlocked):
        _resumes_at = getattr(exc, "resumes_at", None)
        _seconds = OPENAI_SHORT_COOLDOWN_S
        if isinstance(_resumes_at, (int, float)) and _resumes_at > 0:
            _now = time.time()
            try:
                _resumes_at = min(float(_resumes_at), _lu.budget_resets_at().timestamp())
            except Exception:                                 # noqa: BLE001 - jamais bloquant
                pass
            # Bornée : jamais moins que la pause courte, jamais plus d'un jour et quelques heures.
            _seconds = math.ceil(min(max(_resumes_at - _now, OPENAI_SHORT_COOLDOWN_S), 26 * 3600))
        _reason = f"calls refused: {str(exc)[:200]}"
        if getattr(exc, "chat_only", False):
            # Un plafond quotidien : les rôles de chat seuls, l'embedding reste libre.
            _pause_openai_roles(_lu.CHAT_ROLES, _seconds, reason=_reason)
        else:
            _trip_openai_cooldown(_seconds, reason=_reason)
    elif is_key_llm_error(exc):
        _pause_openai_account(OPENAI_SHORT_COOLDOWN_S,
                              reason=f"calls refused by the provider (configuration): {str(exc)[:200]}")
    elif is_configuration_llm_error(exc):
        _pause_openai_role(role, OPENAI_SHORT_COOLDOWN_S,
                           reason=f"calls refused by the provider (configuration): {str(exc)[:200]}")


def _job_is_active(job: dict | None, stale_after: float = 180.0) -> bool:
    """True only if a background job is genuinely still running. A "running"
    entry older than stale_after seconds (a thread killed by a restart or hung
    on a network call) is treated as STALE, so a crashed/killed job never locks
    out retries permanently with "already_running".

    A job that reports progress carries a `heartbeat`, and its age is measured from
    the last one: a long job that is still working is not stale, however long ago it
    started."""
    import time
    if not job or job.get("status") != "running":
        return False
    last = job.get("heartbeat") or job.get("started_at", 0)
    return (time.time() - last) < stale_after


#: Silence tolerated from a generation job (brief, spec, variables) before it reads as
#: stale: a single model answer can take five minutes, and the job beats between its
#: phases. The common 180 s, counted from the start, let a second generation start
#: beside a first one that was merely long (audit A5-05).
GENERATION_JOB_STALE_S = 900.0


def _job_beat(jobs: dict, key: str, **fields) -> None:
    """A sign of life from a running background job: its `heartbeat` is refreshed and
    `fields` (a phase, a count) are written on it. Only an entry still `running` is
    touched, so a job that finished or was replaced is never revived. The brief, spec and
    variables jobs carried no heartbeat: after 180 s of a single long model call they read
    as stale and a second generation could start beside the first (audit A5-05)."""
    import time
    job = jobs.get(key)
    if job is not None and job.get("status") == "running":
        job.update(fields)
        job["heartbeat"] = time.time()


# ─── Memory: what a long-lived process keeps (WP-19, audit A0-16) ─────────────
# The API grew from 0.8 GB to 2.4 GB resident over its life, measured and not explained.
# Three things here: every background job registry forgets its finished records after
# JOB_RECORD_TTL_S; the end of each search and of each pipeline step writes `rss_mb=` in
# the log, so that a growth is dated and placed; and the admin's tracemalloc route
# (api/admin.py) names the lines that hold what grew.

#: How long a finished job record stays in its registry. The registries kept every finished
#: record for the life of the process, a clustering's whole payload among them; the status
#: routes answer `not_started` once it is gone, as after a restart, and the screens poll
#: only while a job runs.
JOB_RECORD_TTL_S = float(_env_int("JOB_RECORD_TTL_S", 3600, minimum=60))
#: How often a request runs the sweep of the registries (a few microseconds).
JOB_SWEEP_EVERY_S = 300.0
_RUNNING_STATES = frozenset({"running", "starting", "pending", "queued"})
_JOB_REGISTRIES: list[tuple[str, dict, Any, Any]] = []
#: (registry, key) -> (fingerprint of the record, when it was first seen finished).
_job_finished_seen: dict[tuple[str, Any], tuple[tuple, float]] = {}
_job_sweep_lock = threading.Lock()
_job_sweep_at = [0.0]


def job_record_running(job: Any) -> bool:
    """Is this job record still running: `running` true, or a `status` or `overall_status`
    that is not an end. Anything but a dict counts as running, and is never pruned. Pure."""
    if not isinstance(job, dict):
        return True
    return (job.get("running") is True or job.get("status") in _RUNNING_STATES
            or job.get("overall_status") in _RUNNING_STATES)


def register_job_registry(name: str, registry: dict, running=None, lock=None) -> dict:
    """Have `prune_finished_jobs` forget the finished records of `registry` after
    JOB_RECORD_TTL_S. `running(job)` says which records are not finished
    (`job_record_running` by default); `lock`, the module's own lock over the registry,
    is taken (never waited for) while a record is checked and removed, so that a run
    starting under the same key at that moment is not the one removed. Returns the
    registry."""
    _JOB_REGISTRIES.append((name, registry, running or job_record_running, lock))
    return registry


def registered_job_registries() -> dict[str, int]:
    """The name of each registered registry, and how many records it holds now."""
    return {name: len(reg) for name, reg, _, _ in _JOB_REGISTRIES}


def _job_ended_at(job: dict) -> float | None:
    """When a finished record says it ended, as an epoch second, or None."""
    from datetime import datetime as _dt
    for key in ("finished_at", "ended_at", "finished_ts", "done_at"):
        v = job.get(key)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
        if isinstance(v, str) and v:
            try:
                d = _dt.fromisoformat(v.replace("Z", "+00:00"))
                return d.timestamp()
            except ValueError:
                continue
    return None


def _job_fingerprint(job: dict) -> tuple:
    """What tells two runs apart under the same key: the record itself, or its start when
    the record is updated in place."""
    return (id(job), job.get("started_at"), job.get("started_ts"), job.get("started"))


def prune_finished_jobs(now: float | None = None, ttl: float | None = None) -> int:
    """Forget every finished job record older than `ttl` seconds (JOB_RECORD_TTL_S) in the
    registered registries; returns how many were forgotten. A record is old from the end it
    states (`finished_at` and the like), else from the first sweep that saw it finished; a
    new run under the same key starts the count again. A running record is never touched."""
    now = time.time() if now is None else float(now)
    ttl = JOB_RECORD_TTL_S if ttl is None else float(ttl)
    removed = 0
    alive: set = set()
    for name, registry, running, lock in list(_JOB_REGISTRIES):
        for key, job in list(registry.items()):
            mark = (name, key)
            try:
                if running(job):
                    _job_finished_seen.pop(mark, None)
                    continue
            except Exception:                                # noqa: BLE001 - kept when unsure
                continue
            alive.add(mark)
            fp = _job_fingerprint(job) if isinstance(job, dict) else (id(job),)
            seen = _job_finished_seen.get(mark)
            if seen is None or seen[0] != fp:
                ended = _job_ended_at(job) if isinstance(job, dict) else None
                seen = (fp, min(now, ended) if ended is not None else now)
                _job_finished_seen[mark] = seen
            if now - seen[1] < ttl:
                continue
            if lock is not None and not lock.acquire(blocking=False):
                continue                                     # busy: the next sweep
            try:
                # Checked again under the lock: the same record, still finished.
                if registry.get(key) is job and not running(job):
                    registry.pop(key, None)
                    _job_finished_seen.pop(mark, None)
                    alive.discard(mark)
                    removed += 1
            finally:
                if lock is not None:
                    lock.release()
    for mark in [m for m in _job_finished_seen if m not in alive]:
        _job_finished_seen.pop(mark, None)
    if removed:
        logger.info(f"job records: {removed} finished record(s) older than {int(ttl)} s forgotten")
    return removed


def maybe_prune_finished_jobs() -> None:
    """The sweep, at most every JOB_SWEEP_EVERY_S, from the request path; never raises and
    never waits for another request's sweep."""
    now = time.monotonic()
    if now - _job_sweep_at[0] < JOB_SWEEP_EVERY_S or not _job_sweep_lock.acquire(blocking=False):
        return
    try:
        _job_sweep_at[0] = now
        prune_finished_jobs()
    except Exception as e:                                   # noqa: BLE001 - a sweep never fails a request
        logger.warning(f"job records sweep: {e}")
    finally:
        _job_sweep_lock.release()


def log_rss(event: str, scenario_id: str | None = None) -> float | None:
    """One line `rss_mb=<resident> peak_mb=<high water mark> after <event>` in the log: at the
    end of each search and of each pipeline step, so that a growth of the process is dated
    and placed (`journalctl -u literev-api | grep rss_mb=`). Returns the resident size, or
    None where /proc cannot be read. Never raises."""
    try:
        st = _process_stats()
        rss = st.get("rss_mb")
        if rss is not None:
            logger.info(f"rss_mb={rss} peak_mb={st.get('rss_peak_mb')} after {event}"
                        + (f" ({scenario_id})" if scenario_id else ""))
        return rss
    except Exception:                                        # noqa: BLE001
        return None


# ─── Localisation NON DESTRUCTIVE des Variables/Modèle (affichage FR/EN) ──────
# variables_json est FONCTIONNEL (machine_name, dtype, model_spec, data_template) :
# on ne le régénère pas au changement de langue. On traduit UNIQUEMENT les champs
# d'affichage (noms, définitions, libellés, justifications) et on met en cache la
# variante par langue dans variables_i18n. Les identifiants machine, types,
# provenances et le model_spec structurel restent intacts.

def _norm_lang(lang) -> str | None:
    """'en'/'fr' à partir d'une valeur de langue quelconque ; None si non exploitable."""
    if not isinstance(lang, str) or not lang.strip():
        return None
    return "en" if lang.strip().lower().startswith("en") else "fr"
