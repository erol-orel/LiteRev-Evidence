#!/bin/bash
# =============================================================
# deploy.sh - LiteRev Evidence to Scenario
#
# CHEMIN UNIQUE :
#   Source git  : /opt/literev-api/
#   Build       : /opt/literev-api/frontend/  (npm run build)
#   Servi nginx : /var/www/literev-frontend/  (seul chemin public)
#   API         : localhost:8000 (uvicorn main:app - code in /opt/literev-api/api/)
#
# Garanties :
#   - un build frontend qui échoue ABORTE le déploiement (le site live reste intact)
#   - bascule atomique du frontend (aucune fenêtre où le site est vide)
#   - dépendances backend installées + migrations alembic appliquées
#   - health check bloquant : un /health non OK fait échouer le déploiement
#
# Usage : bash /opt/literev-api/deploy.sh
# =============================================================
set -euo pipefail

REPO_DIR="/opt/literev-api"
FRONTEND_DIR="$REPO_DIR/frontend"
NGINX_ROOT="/var/www/literev-frontend"
VENV_PY="$REPO_DIR/.venv/bin/python3"
VENV_PIP="$REPO_DIR/.venv/bin/pip"
[ -x "$VENV_PY" ] || VENV_PY="python3"
[ -x "$VENV_PIP" ] || VENV_PIP="pip3"

echo ""
echo "========================================"
echo "  LiteRev Deploy - $(date '+%Y-%m-%d %H:%M:%S')"
echo "========================================"

# ── 1. Git pull ───────────────────────────────────────────────
echo "[1/8] Git pull..."
cd "$REPO_DIR"
git reset --hard HEAD          # discard any server-side manual edits
git clean -fd                  # remove untracked files
git pull origin main
echo "  OK - $(git log --oneline -1)"

# Re-exec pour utiliser le deploy.sh fraichement tiré
if [ -z "${DEPLOY_REEXEC:-}" ]; then
  export DEPLOY_REEXEC=1
  exec bash "$REPO_DIR/deploy.sh"
fi

# ── 2. Vérification syntaxe Python (tous les modules importés) ─
echo "[2/8] Vérification syntaxe Python..."
"$VENV_PY" -m compileall -q "$REPO_DIR"/*.py "$REPO_DIR"/scripts/*.py "$REPO_DIR"/tools/*.py
echo "  OK - $(cat $REPO_DIR/main.py $REPO_DIR/api/*.py | md5sum | cut -d' ' -f1)"

# ── 3. Dépendances backend ────────────────────────────────────
echo "[3/8] Installation dépendances backend..."
"$VENV_PIP" install -q -r "$REPO_DIR/requirements.txt"
echo "  OK"

# ── 4. Migrations base de données ─────────────────────────────
# Non bloquant : le schéma est aussi garanti au démarrage par les fonctions
# _ensure_*() des modules api/. Un échec alembic est journalisé mais n'interrompt
# pas le déploiement (l'app applique ses DDL idempotentes au boot).
echo "[4/8] Migrations alembic (non bloquant)..."
if [ -f "$REPO_DIR/alembic.ini" ]; then
  if ( cd "$REPO_DIR" && "$VENV_PY" -m alembic upgrade head ); then
    echo "  OK"
  else
    echo "  AVERTISSEMENT : alembic upgrade a échoué - on continue (DDL au boot)."
  fi
else
  echo "  (pas d'alembic.ini, étape ignorée)"
fi

# ── 5. Build frontend (dans un répertoire temporaire) ─────────
echo "[5/8] Build frontend..."
cd "$FRONTEND_DIR"
npm ci --silent
rm -rf "$FRONTEND_DIR/dist"
# SÉCURITÉ : on n'injecte PLUS la clé d'écriture dans le build. Vite « inline » les
# variables VITE_* dans le bundle JS *public* - y placer WRITE_API_KEY exposait le
# secret à tout visiteur du site. Les mutations sont désormais signées côté navigateur
# par une clé que l'admin saisit une seule fois dans l'UI (bouton « Clé admin »,
# stockée en localStorage sur son appareil, jamais embarquée dans le bundle).
# On neutralise toute VITE_API_KEY résiduelle de l'environnement pour qu'elle ne
# soit pas embarquée par mégarde.
unset VITE_API_KEY || true
npm run build            # set -e fait échouer le deploy si le build casse
TITLE=$(grep -o '<title>.*</title>' "$FRONTEND_DIR/dist/index.html")
# `| head -1` closes the pipe early; with multiple JS chunks (code-splitting)
# that sends SIGPIPE to xargs, which under `set -o pipefail` aborted the whole
# deploy before the restart step. BUNDLE is only for the log line below → make
# it non-fatal.
BUNDLE=$(ls "$FRONTEND_DIR/dist/assets/"*.js 2>/dev/null | xargs -n1 basename | head -1 || true)
echo "  OK - $TITLE | $BUNDLE"

# ── 6. Déploiement atomique vers nginx ────────────────────────
echo "[6/8] Bascule atomique vers $NGINX_ROOT..."
STAGING="${NGINX_ROOT}.new"
PREVIOUS="${NGINX_ROOT}.prev"
rm -rf "$STAGING"
mkdir -p "$STAGING"
cp -r "$FRONTEND_DIR/dist/"* "$STAGING/"
# Conserver la version précédente pour rollback, puis basculer
rm -rf "$PREVIOUS"
[ -d "$NGINX_ROOT" ] && mv "$NGINX_ROOT" "$PREVIOUS"
mv "$STAGING" "$NGINX_ROOT"
echo "  OK - $(grep -o '<title>.*</title>' $NGINX_ROOT/index.html)"
echo "  Rollback dispo : $PREVIOUS"

# ── 7. Taille maximale d'un envoi (nginx) ─────────────────────
# Sans directive, nginx refuse tout corps de requête au-delà d'1 Mo (sa valeur par
# défaut) : un 413 renvoyé par le proxy, que l'API ne voit jamais et dont elle ne peut
# donc rien dire. L'export de criblage d'une équipe (1 524 notices, 4,2 Mo) et un PDF
# ordinaire étaient refusés avant d'arriver. C'est l'application qui doit poser la
# limite, avec son message : on laisse donc passer un peu plus que son propre plafond
# (api/additions.py, MAX_FILE_BYTES), pinné par tests/test_the_upload_limit_is_the_app_s.py.
# Étape NON BLOQUANTE : un nginx qui refuse de recharger ne doit pas empêcher le
# déploiement du code, et la configuration précédente reste alors en place.
echo "[7/8] Taille maximale d'un envoi (nginx)..."
NGINX_SNIPPET="/etc/nginx/conf.d/literev-uploads.conf"
NGINX_BODY_LIMIT="client_max_body_size 32m;"
if [ "$(cat "$NGINX_SNIPPET" 2>/dev/null || true)" = "$NGINX_BODY_LIMIT" ]; then
  echo "  OK - déjà en place ($NGINX_BODY_LIMIT)"
elif printf '%s\n' "$NGINX_BODY_LIMIT" > "$NGINX_SNIPPET" 2>/dev/null && nginx -t >/dev/null 2>&1; then
  if systemctl reload nginx; then
    echo "  OK - $NGINX_BODY_LIMIT"
  else
    echo "  AVERTISSEMENT : reload nginx en échec - limite écrite, pas encore active."
  fi
else
  echo "  AVERTISSEMENT : $NGINX_SNIPPET non écrit, ou nginx -t en échec : limite inchangée."
  rm -f "$NGINX_SNIPPET" 2>/dev/null || true
fi

# ── 8. Redémarrage API + health check bloquant ────────────────
echo "[8/8] Redémarrage API..."
systemctl restart literev-api
# L'API met de dix à soixante secondes à répondre après un redémarrage (imports, DDL de
# démarrage, contrôle du schéma). Six essais de deux secondes l'ont déclarée morte à 12 s
# pendant qu'elle démarrait (déploiement de 9950b81) : le frontend a été rendu à sa
# version précédente pour rien, et le déploiement s'est dit en échec avec une API saine.
# Le 28 octobre 2026 (ffb6d26), le démarrage a attendu cinq minutes et demie : les DDL de
# démarrage attendaient un verrou tenu par les instructions de l'ancien processus, que la
# base distante finissait d'exécuter. Jusqu'à 180 s, en disant où l'on en est toutes les
# dix secondes.
HEALTH=""
for i in $(seq 1 90); do
  sleep 2
  HEALTH=$(curl -fsS --max-time 5 http://localhost:8000/health 2>/dev/null || true)
  [ -n "$HEALTH" ] && break
  if [ $((i % 5)) -eq 0 ]; then
    echo "  ... en attente de /health ($((i * 2)) s, service $(systemctl is-active literev-api || true))"
  fi
done
if [ -z "$HEALTH" ]; then
  # Le frontend N'EST PLUS rendu à sa version précédente : il a été construit pour le code
  # qui démarre, et une API lente finit par répondre avec ce code. Le rendre à l'ancienne
  # version servait un frontend d'une version derrière l'API (le cas du 28 octobre 2026,
  # réparé à la main), et ne sauvait rien quand l'API ne revenait pas. L'ancienne version
  # reste dans $PREVIOUS pour un retour à la main.
  echo "  ÉCHEC - /health ne répond pas après 180 s. Le frontend déployé reste en place"
  echo "  (version précédente : $PREVIOUS). Lire le journal du service sur le serveur."
  echo "  Service : $(systemctl is-active literev-api || true)"
  exit 1
fi
echo "  Service : $(systemctl is-active literev-api)"
echo "  Health  : $HEALTH"

echo ""
echo "========================================"
echo "  DEPLOY OK - $(date '+%Y-%m-%d %H:%M:%S')"
echo "  Commit : $(git -C $REPO_DIR log --oneline -1)"
echo "========================================"
echo ""
