"""Configuration, database engine, FastAPI app, middleware, auth and shared helpers.

Extracted from main.py (LiteRev API); `main` re-exports everything for the scripts,
tools and tests.
"""
from __future__ import annotations

import logging
import os
import re
import secrets as _secrets
import time
import time as _time_mod
from collections import defaultdict
from contextlib import asynccontextmanager as _asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi import Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import PlainTextResponse
from sqlalchemy import create_engine


def _msg(lang, fr: str, en: str) -> str:
    """Texte utilisateur dans la langue demandée (français par défaut) : pour les
    messages d'état renvoyés par l'API et affichés tels quels par l'interface."""
    return en if (isinstance(lang, str) and lang.strip().lower().startswith("en")) else fr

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
_OTHER_KEY_SETTINGS = ("WRITE_API_KEY", "OPENAI_API_KEY", "COHERE_API_KEY")
_URL_KEY_PARAM_RE = re.compile(r"(?i)\b(api[_-]?key=)[^&\s'\"<>]+")
#: Le champ `api-key` (ou `api_key`, `apiKey`) d'un corps JSON : NCBI répond à un dépassement
#: de quota par `{"error": "API rate limit exceeded", "api-key": "<valeur>", ...}`.
_KEY_FIELD_RE = re.compile(r"(?i)(\"api[_-]?key\"\s*:\s*\")[^\"]*(\")")


def redact_keys(text: object) -> str:
    """`text` sans aucune valeur de clé : le paramètre `api_key` d'une URL, le champ
    `api-key` d'un corps JSON, et la valeur de chaque réglage de URL_KEY_SETTINGS et
    _OTHER_KEY_SETTINGS où qu'elle apparaisse, brute ou encodée pour une URL. À appliquer
    AVANT de tronquer : une clé coupée en deux ne se reconnaît plus."""
    from urllib.parse import quote, quote_plus
    out = _URL_KEY_PARAM_RE.sub(r"\1<redacted>", "" if text is None else str(text))
    out = _KEY_FIELD_RE.sub(r"\1<redacted>\2", out)
    for name in URL_KEY_SETTINGS + _OTHER_KEY_SETTINGS:
        value = (os.getenv(name) or "").strip()
        if len(value) >= 8:
            for form in {value, quote(value, safe=""), quote_plus(value)}:
                out = out.replace(form, f"<{name}>")
    return out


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

# ReliefWeb : appname OBLIGATOIRE et PRÉ-APPROUVÉ depuis le 1er novembre 2025
# (« From 1 November 2025, API users will require a pre-approved appname », apidoc.reliefweb.int).
# Vide = flux ReliefWeb désactivé ; l'ingestion répond alors 503 en l'expliquant.
RELIEFWEB_APPNAME = os.getenv("RELIEFWEB_APPNAME") or ""
WRITE_API_KEY = os.getenv("WRITE_API_KEY")
if not WRITE_API_KEY:
    raise RuntimeError("La variable d'environnement WRITE_API_KEY est requise et n'est pas configurée.")

# Configurer le pool DB de manière optimale pour éviter la saturation (M-3)
engine = create_engine(
    DB_URL,
    pool_pre_ping=True,
    pool_size=10,         # Taille de base du pool de connexions (M-3)
    max_overflow=20,      # Nombre max de connexions temporaires supplémentaires (M-3)
    pool_timeout=30,      # Timeout d'attente d'une connexion du pool (M-3)
    pool_recycle=1800,    # Recycle les connexions toutes les 30 minutes pour éviter les coupures (M-3)
)
# ── Observabilité optionnelle : Sentry ────────────────────────────────────────
# Activé UNIQUEMENT si SENTRY_DSN est défini dans l'environnement. Sans DSN c'est
# un no-op ; si le paquet sentry-sdk n'est pas installé on dégrade proprement
# (les erreurs restent visibles via le middleware de logs + journalctl).
_SENTRY_DSN = os.getenv("SENTRY_DSN")
if _SENTRY_DSN:
    try:
        import sentry_sdk
        sentry_sdk.init(
            dsn=_SENTRY_DSN,
            environment=os.getenv("SENTRY_ENVIRONMENT", "production"),
            traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0),
        )
        logger.info("Sentry activé (capture des erreurs backend).")
    except Exception as _se:
        logger.warning(f"Sentry non initialisé ({_se}) ; erreurs via journalctl uniquement.")

@_asynccontextmanager
async def lifespan(_app):
    """What the API does once it starts, before it serves its first request: the startup of
    `schema_boot` (the redaction of keys in every log handler, the database check, the
    background workers, the relaunch of what a restart cut). It ran from
    `@app.on_event("startup")`, the hook FastAPI deprecates in favour of this one (audit
    A4-08). The tables, columns and indexes a request reads are not created here but when
    `main` imports the `api` modules, before the server even binds, so a request never
    creates one (WP-17). Read lazily: `schema_boot` is loaded after this module."""
    from .schema_boot import startup_event  # lazy: schema_boot is loaded after this module
    startup_event()
    yield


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
try:
    _SLOW_REQUEST_MS = max(0, int(os.getenv("SLOW_REQUEST_MS", "2000")))
except ValueError:
    _SLOW_REQUEST_MS = 2000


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
try:
    _TRUSTED_PROXY_HOPS = max(1, int(os.getenv("TRUSTED_PROXY_HOPS", "1")))
except (TypeError, ValueError):
    _TRUSTED_PROXY_HOPS = 1

# Endpoints coûteux à protéger : RAG (`/ask*` et les deux `/rag`) et le lancement du
# pipeline complet. `/search` N'EST PAS dans cette liste : il reste sur la limite
# générale, parce que la page de recherche en émet plusieurs par frappe.
# ATTENTION : un segment {param} ne doit matcher QU'UN seul segment de chemin.
# Sinon `/user-scenarios/{id}/rag` capturerait tout `/user-scenarios/*` (corpus,
# prisma, clustering, evidence-brief, ...) et tout le détail scénario serait
# soumis à la limite "coûteuse" (30/min) → faux 429 sur de très nombreuses pages.
EXPENSIVE_PATHS = {
    "/ask",  # couvre /ask, /ask/stream, /ask/stream/filtered (sous-chemins)
    "/user-scenarios/{scenario_id}/rag",
    "/gesica/scenarios/{scenario_id}/rag",
    "/scenarios/{scenario_id}/full-pipeline",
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
    "/gesica/scenarios/{scenario_id}/articles/export",
    "/user-scenarios/{scenario_id}/subset/export",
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
    # _compile_expensive_patterns) : seules les routes RAG / full-pipeline /
    # search / ask sont throttlées agressivement, pas tout /user-scenarios/*.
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
            content={"detail": "Too many requests. Please try again later."},
            headers={"Retry-After": str(limiter.window_seconds)},
        )

    # Le plafond du processus sur les routes coûteuses : une adresse qui change ne le remet
    # pas à zéro. La clé d'écriture en dispense (le travail de l'exploitant n'attend pas
    # derrière le trafic anonyme).
    if is_expensive and not key_is_valid(request.headers.get("x-api-key")) \
            and not global_expensive_limiter.is_allowed("*"):
        logger.warning(f"Global ceiling on expensive routes reached: {path} (ip {client_ip_value})")
        from starlette.responses import JSONResponse as _JSONResponse
        return _JSONResponse(
            status_code=429,
            content={"detail": "The server's ceiling on expensive requests is reached for this "
                               "minute. Please try again later."},
            headers={"Retry-After": str(global_expensive_limiter.window_seconds)},
        )

    # Observabilité : loguer toute exception NON gérée avec son contexte
    # (méthode + chemin + IP) pour qu'elle soit repérable dans journalctl, puis
    # la relancer telle quelle (Starlette renvoie son 500 habituel - aucun
    # changement de comportement). Les HTTPException sont déjà converties en
    # réponses en amont et ne remontent donc pas ici.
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


# Added last, so outermost: the answers the middlewares added before it produce themselves
# (a 429 of the limiter, a refused CORS preflight) carry the headers too.
app.add_middleware(SecurityHeadersMiddleware)

# ─────────────────────────────────────────────────────────────────────────────
# Auth
# ─────────────────────────────────────────────────────────────────────────────
def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if not WRITE_API_KEY:
        raise HTTPException(status_code=503, detail="Server not configured for authenticated writes")
    # Comparaison en octets (`key_is_valid`) : `compare_digest` lève TypeError sur une
    # chaîne qui porte un caractère non ASCII, et un en-tête `X-API-Key` mal formé
    # répondait 500 avec sa trace au lieu de 401 (audit A11-16).
    if not key_is_valid(x_api_key):
        raise HTTPException(status_code=401, detail="Invalid API key")


def require_api_key_if_forced(force_refresh: bool = False,
                              x_api_key: str | None = Header(default=None)) -> None:
    """La clé seulement quand la requête DEMANDE un recalcul.

    Une route de lecture qui accepte `?force_refresh=true` n'est plus une lecture : le
    rafraîchissement forcé du clustering recalculait UMAP/HDBSCAN et payait les résumés,
    sans clé et sans borne. Le GET simple reste ouvert, le recalcul demande la clé."""
    if force_refresh:
        require_api_key(x_api_key)


def require_api_key_if_refresh(refresh: bool = False,
                               x_api_key: str | None = Header(default=None)) -> None:
    """La clé seulement quand la requête demande `?refresh=true`.

    Même règle que ci-dessus pour la carte des concepts : le rafraîchissement recalcule la
    carte sur toute la base et ÉCRASE le cache servi à tout le monde, ce qui n'est plus une
    lecture. Le GET simple reste ouvert."""
    if refresh:
        require_api_key(x_api_key)


def key_is_valid(x_api_key: str | None) -> bool:
    """Vrai quand la requête porte la clé d'écriture.

    Pour une route de LECTURE qui peut faire un travail de plus pour un administrateur
    (régénérer une stratégie dégradée) : sans clé, ou avec une mauvaise clé, la lecture
    reste une lecture, elle ne devient pas un 401. Comparaison en octets : `compare_digest`
    refuse une chaîne qui porte un caractère non ASCII."""
    if not WRITE_API_KEY or not isinstance(x_api_key, str) or not x_api_key:
        return False
    return _secrets.compare_digest(x_api_key.encode("utf-8"), WRITE_API_KEY.encode("utf-8"))


# Seuil minimal de similarité (cosinus) pour qu'un chunk soit jugé pertinent par
# le RAG question→passage. Volontairement bas : text-embedding-3-small produit des
# similarités Q→passage modestes, donc un seuil élevé écarterait de bons
# appariements. Ce plancher ne sert qu'à filtrer le bruit manifeste. Réglable via
# la variable d'environnement RAG_MIN_SIMILARITY.
try:
    RAG_MIN_SIMILARITY = float(os.getenv("RAG_MIN_SIMILARITY", "0.18"))
except (TypeError, ValueError):
    RAG_MIN_SIMILARITY = 0.18

# Budget temps (s) de la fédération des sources lors du populate. Borne le temps
# d'attente quand une source est lente/bloquée (PubMed efetch timeout=90). Les sources
# non terminées continuent en arrière-plan ; le corpus est reconstruit avec ce qui est
# déjà ingéré. Réglable via l'env POPULATE_FEDERATION_BUDGET. Défaut 600 s (180 avant) :
# 180 s coupaient les sources lentes en pleine pagination (arXiv, trois secondes par
# page ; Semantic Scholar sans clé), et les pages réessayées après une erreur passagère
# ont besoin de place. Le populate tourne dans un THREAD de fond, donc un budget plus
# large ne bloque pas la requête - il retarde juste le passage à « done ».
# On NE le met pas à l'infini : une source réellement bloquée maintiendrait le job en vie.
try:
    POPULATE_FEDERATION_BUDGET = float(os.getenv("POPULATE_FEDERATION_BUDGET", "600"))
except (TypeError, ValueError):
    POPULATE_FEDERATION_BUDGET = 600.0

# Le budget d'une recherche EXHAUSTIVE : chaque base renvoie tout ce qu'elle apparie,
# soit des dizaines de pages là où le mode standard en lit deux. Le budget standard
# couperait Europe PMC à mi-chemin (13 810 notices sur la question HPAI) ; 45 minutes
# laissent finir une question de revue, et bornent encore une source réellement bloquée.
try:
    EXHAUSTIVE_FEDERATION_BUDGET = float(os.getenv("EXHAUSTIVE_FEDERATION_BUDGET", "2700"))
except (TypeError, ValueError):
    EXHAUSTIVE_FEDERATION_BUDGET = 2700.0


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
#: La pause courte d'UN rôle de modèle (`llm_usage.model_for`) : rôle → (échéance, raison).
#: Un 403 ou un 404 tient souvent à un seul modèle (un EMBEDDING_MODEL mal écrit, un projet
#: sans accès à ce modèle) : il ne pause que les appels de ce rôle, et un embedding refusé
#: n'arrête plus le PICO, la métadonnée ni l'extraction, dont le modèle répond.
_OPENAI_ROLE_PAUSE: dict = {}


def _is_openai_quota_error(exc: object) -> bool:
    s = str(exc).lower()
    return "insufficient_quota" in s or "exceeded your current quota" in s


def _openai_in_cooldown() -> bool:
    return time.time() < _OPENAI_QUOTA_COOLDOWN_UNTIL[0]


#: La pause courte après un refus qui n'est pas un quota mais se répéterait à chaque appel
#: (la configuration, un appel refusé ici, `_pause_after_llm_error`) : les appels déjà
#: soumis la lisent au lieu d'essuyer le même refus les uns après les autres. Commune, ou
#: d'un seul rôle de modèle (`_OPENAI_ROLE_PAUSE`).
OPENAI_SHORT_COOLDOWN_S = 60


def _trip_openai_cooldown(seconds: int = 300, reason: str | None = None) -> None:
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
    dit laquelle, et une clé refusée ne se lit plus « quota épuisé »."""
    if _openai_in_cooldown():
        until, why = _OPENAI_COOLDOWN_REASON[0]
        return why if (why and until == _OPENAI_QUOTA_COOLDOWN_UNTIL[0]) else "the quota circuit breaker is open"
    until, why = _OPENAI_ROLE_PAUSE.get(role, (0.0, None))
    return why if time.time() < until else None


def _pause_openai_role(role: str, seconds: int, reason: str) -> None:
    """Suspend les appels d'arrière-plan d'un seul rôle de modèle ; comme la pause commune, une
    pause en cours ne se raccourcit jamais."""
    until = time.time() + seconds
    if until <= _OPENAI_ROLE_PAUSE.get(role, (0.0, None))[0]:
        return
    _OPENAI_ROLE_PAUSE[role] = (until, reason)
    logger.warning(f"OpenAI : {reason} → pause des appels « {role} » d'arrière-plan pendant {seconds}s.")


def _pause_after_llm_error(exc: BaseException, role: str = "bulk") -> None:
    """La pause qu'un appel refusé pose sur les appels OpenAI d'arrière-plan de ce processus ;
    `role` est celui du modèle appelé (`llm_usage.model_for`).

    Longue et commune pour un quota épuisé ; courte (`OPENAI_SHORT_COOLDOWN_S`) pour un refus
    que l'appel suivant essuierait de même. Commune quand ce refus vaut pour TOUS les modèles :
    la clé refusée (401) ou un appel refusé ici (l'interrupteur, le budget du jour). Du seul
    rôle `role` pour un 403 ou un 404, qui tient souvent à un modèle (un nom mal écrit, un
    projet sans accès) : un EMBEDDING_MODEL faux, rencontré à chaque cycle du worker, tenait
    la pause commune les deux tiers du temps, et chaque passe payante du processus s'arrêtait
    pour de bon sur un refus qui n'était pas celui de son modèle. Aucune pause pour un appel
    resté sans réponse (délai, connexion, 5xx, 429 de débit) : un seul délai dépassé arrêtait
    toutes les passes. Ces échecs-là, c'est le `ProviderWatch` de chaque job qui les compte, et
    qui s'arrête après plusieurs d'affilée.

    La raison est écrite comme celle du `ProviderWatch`, puisque c'est elle que liront les
    autres jobs arrêtés par la pause.

    Le plafond quotidien de dépense (`LLMCostCeilingReached`) pose la pause jusqu'à sa
    remise à zéro, minuit à Genève, et non une minute : chaque appel serait refusé jusque-là.
    Elle est COMMUNE, quel que soit `role` : le plafond compte les appels de tous les modèles,
    et chacun serait refusé de même. Avec une pause d'une minute, le worker de fond retentait
    un appel (refusé avant tout envoi, donc gratuit) et l'écrivait au journal chaque minute
    pendant des heures ; il s'arrête maintenant une fois, avec la raison, et reprend seul à
    minuit.

    Jamais au-delà du PROCHAIN minuit vu d'ici : une pause qui dépassait la remise à zéro
    tenait le worker de fond, chaque étape gardée par un `ProviderWatch` et la relance du
    lendemain arrêtés toute une journée sans rien dépenser. Arrondie à la seconde
    SUPÉRIEURE : tronquée, elle finissait juste avant minuit, et le premier appel, encore
    refusé pour la journée finie, reposait une pause."""
    import math
    import llm_usage as _lu
    from llm_usage import LLMCallBlocked, is_configuration_llm_error, is_key_llm_error
    if _is_openai_quota_error(exc):
        _trip_openai_cooldown()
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
        _trip_openai_cooldown(_seconds, reason=f"calls refused: {str(exc)[:200]}")
    elif is_key_llm_error(exc):
        _trip_openai_cooldown(OPENAI_SHORT_COOLDOWN_S,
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
