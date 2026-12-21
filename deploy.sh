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
#   - le commit installé est celui que CI a testé (DEPLOY_SHA), sinon la tête de main
#   - un build frontend qui échoue ABORTE le déploiement (le site live reste intact, et le
#     code sur le disque revient à celui qui tourne)
#   - bascule atomique du frontend (aucune fenêtre où le site est vide)
#   - dépendances backend aux versions de constraints.txt + migrations alembic après le build
#   - health check bloquant : une API qui tombe, ou se tait 10 min, fait revenir la version
#     d'avant (code, dépendances, frontend) et échouer le déploiement
#
# Usage : bash /opt/literev-api/deploy.sh             (DEPLOY_SHA=<commit> pour un commit précis)
#         bash /opt/literev-api/deploy.sh --rollback  (revenir à la version d'avant le dernier)
# =============================================================
set -euo pipefail

REPO_DIR="/opt/literev-api"
FRONTEND_DIR="$REPO_DIR/frontend"
NGINX_ROOT="/var/www/literev-frontend"
VENV_PY="$REPO_DIR/.venv/bin/python3"
VENV_PIP="$REPO_DIR/.venv/bin/pip"
[ -x "$VENV_PY" ] || VENV_PY="python3"
[ -x "$VENV_PIP" ] || VENV_PIP="pip3"
PREVIOUS="${NGINX_ROOT}.prev"               # le frontend d'avant la bascule (étape 6)
FAILED_FRONTEND="${NGINX_ROOT}.failed"      # celui d'un déploiement rendu à l'ancien
PREV_FILE="$REPO_DIR/.git/literev-deploy-prev"   # le commit que ce déploiement remplace

# >>> deploy_rollback : rendre le code et le frontend d'avant quand le déploiement échoue
# Avant le redémarrage, un échec (dépendances, build) laissait sur le disque un code que le
# processus ne fait pas tourner, et que le redémarrage suivant aurait lancé sans l'avoir
# essayé. Après lui, une API qui ne revenait pas laissait le site en panne jusqu'à une
# intervention à la main. restore_previous rend le commit d'avant ($PREV_FILE, écrit à
# l'étape 1), ses dépendances et, quand ce déploiement l'avait basculé, le frontend d'avant ;
# puis, si on le lui demande, redémarre l'API et attend sa réponse. Le schéma reste : les
# migrations et les DDL de démarrage ajoutent, et le code d'avant ignore ce qu'il ne lit pas.

# Le compte de l'attente suit l'horloge : deux secondes par essai, ou le temps réellement
# passé quand il est plus long. Un curl attend jusqu'à 5 s une API qui accepte la connexion
# sans répondre : compté deux secondes par essai, « 10 min » en duraient 35, plus 17 pour
# attendre la version d'avant, et le délai du job (45 min) coupait le retour arrière en route.
start_health_clock() { HEALTH_WAITED=0; HEALTH_T0=$(date +%s); HEALTH_NEXT_REPORT=10; }

# Attend /health jusqu'à $1 s comptées depuis le redémarrage (start_health_clock), et rend la
# main plus tôt quand le processus tombe ($2 : NRestarts lu juste après le redémarrage).
wait_for_health() {
  local real
  HEALTH=""
  while [ "${HEALTH_WAITED:-0}" -lt "$1" ]; do
    sleep 2
    HEALTH_WAITED=$(( ${HEALTH_WAITED:-0} + 2 ))
    HEALTH=$(curl -fsS --max-time 5 http://localhost:8000/health 2>/dev/null || true)
    [ -n "$HEALTH" ] && return 0
    real=$(( $(date +%s) - ${HEALTH_T0:-$(date +%s)} ))
    if [ "$real" -gt "$HEALTH_WAITED" ]; then HEALTH_WAITED=$real; fi
    if [ "$HEALTH_WAITED" -ge "${HEALTH_NEXT_REPORT:-10}" ]; then
      HEALTH_NEXT_REPORT=$(( HEALTH_WAITED + 10 ))
      echo "  ... en attente de /health ($HEALTH_WAITED s, service $(systemctl is-active literev-api 2>/dev/null || true))"
      if [ -n "${2:-}" ] && api_fell "$2"; then return 1; fi
    fi
  done
  return 1
}

api_restarts() { systemctl show literev-api -p NRestarts --value 2>/dev/null || true; }

# Vrai quand le processus est tombé depuis le redémarrage : arrêté, en échec, ou relancé par
# systemd (NRestarts a monté). Un processus qui tourne sans être retombé démarre lentement.
api_fell() {
  local state now
  state=$(systemctl is-active literev-api 2>/dev/null || true)
  case "$state" in failed|inactive) return 0 ;; esac
  now=$(api_restarts)
  [ -n "$now" ] && [ -n "$1" ] && [ "$now" -gt "$1" ] 2>/dev/null
}

restore_previous() {   # $1 : la raison ; $2 = restart : redémarrer l'API et l'attendre
  local prev head changed=0
  prev=$(cat "$PREV_FILE" 2>/dev/null || true)
  head=$(git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || true)
  if [ -z "$prev" ]; then
    echo "  RETOUR ARRIÈRE impossible ($1) : aucun commit d'avant noté dans $PREV_FILE"
    return 1
  fi
  if [ "$prev" != "$head" ]; then
    echo "  RETOUR ARRIÈRE ($1) : le code rendu à $(git -C "$REPO_DIR" log --oneline -1 "$prev")"
    git -C "$REPO_DIR" reset -q --hard "$prev" || { echo "  ÉCHEC - git reset vers $prev"; return 1; }
    if [ -f "$REPO_DIR/constraints.txt" ]; then
      "$VENV_PIP" install -q -r "$REPO_DIR/requirements.txt" -c "$REPO_DIR/constraints.txt" \
        || echo "  AVERTISSEMENT - les dépendances d'avant ne se sont pas réinstallées"
    else
      "$VENV_PIP" install -q -r "$REPO_DIR/requirements.txt" \
        || echo "  AVERTISSEMENT - les dépendances d'avant ne se sont pas réinstallées"
    fi
    changed=1
  fi
  if [ "${FRONTEND_SWAPPED:-0}" = 1 ] && [ -d "$PREVIOUS" ]; then
    rm -rf "$FAILED_FRONTEND"
    if mv "$NGINX_ROOT" "$FAILED_FRONTEND" && mv "$PREVIOUS" "$NGINX_ROOT"; then
      echo "  RETOUR ARRIÈRE ($1) : le frontend d'avant est servi (celui du déploiement en échec : $FAILED_FRONTEND)"
    else
      echo "  AVERTISSEMENT - le frontend d'avant n'a pas pu être remis en place"
    fi
    FRONTEND_SWAPPED=0
    changed=1
  fi
  if [ "$changed" = 0 ]; then
    echo "  RETOUR ARRIÈRE ($1) : rien à rendre, le code et le frontend sont déjà ceux d'avant"
    return 0
  fi
  if [ "${2:-}" = restart ]; then
    systemctl restart literev-api
    start_health_clock
    if wait_for_health 300; then
      echo "  OK - la version d'avant répond : $(git -C "$REPO_DIR" log --oneline -1)"
    else
      echo "  ÉCHEC - la version d'avant ne répond pas non plus : lire le journal du service"
      return 1
    fi
  fi
  return 0
}
# <<< deploy_rollback

# Le smoke test du workflow a échoué après un déploiement qui s'est dit réussi : la version
# d'avant revient, code, dépendances et frontend, et l'API redémarre sur elle.
if [ "${1:-}" = "--rollback" ]; then
  echo "[rollback] Retour à la version d'avant le dernier déploiement..."
  FRONTEND_SWAPPED=1
  if restore_previous "le smoke test a échoué" restart; then exit 0; else exit 1; fi
fi

echo ""
echo "========================================"
echo "  LiteRev Deploy - $(date '+%Y-%m-%d %H:%M:%S')"
echo "========================================"

# ── 1. Git : le commit testé ──────────────────────────────────
echo "[1/8] Git : le commit à déployer..."
cd "$REPO_DIR"
# >>> deploy_commit : le commit que CI a testé, et celui qu'il remplace
# Le job de déploiement passe DEPLOY_SHA, le commit de sa run (github.sha) : celui que CI a
# testé. `git pull` prenait la tête de main de la minute, qui pouvait être un commit fusionné
# depuis et pas encore testé. Sans DEPLOY_SHA (la commande manuelle `deploy`, un lancement à
# la main), c'est la tête de main. Un commit qui n'est pas sur main est refusé. Le commit
# remplacé est noté dans $PREV_FILE (git clean ne touche pas .git), pour le retour arrière.
# GitHub refuses a valid key now and then: on 4 November 2026 `ssh -T git@github.com` was
# refused ("Permission denied (publickey)") and `git ls-remote` accepted a second later, and two
# deploys stopped at their fetch. The fetch is tried DEPLOY_FETCH_TRIES times (4), waiting
# DEPLOY_FETCH_WAIT seconds (10) then twice as long each time: 70 s at most.
fetch_main() {
  local tries=${DEPLOY_FETCH_TRIES:-4} wait=${DEPLOY_FETCH_WAIT:-10} i
  for ((i = 1; i <= tries; i++)); do
    if git fetch -q origin main; then
      return 0
    fi
    if [ "$i" -lt "$tries" ]; then
      echo "  NOTE - git fetch refusé (essai $i sur $tries) : nouvel essai dans ${wait} s"
      sleep "$wait"
      wait=$((wait * 2))
    fi
  done
  echo "  ÉCHEC - git fetch refusé $tries fois : rien n'est déployé"
  return 1
}
checkout_deploy_target() {
  local target=origin/main
  if [ -z "${DEPLOY_PREV_SHA:-}" ]; then
    if [ -n "${DEPLOY_REEXEC:-}" ]; then
      # Relancé par un deploy.sh d'avant ce bloc, qui a déjà tiré main : ORIG_HEAD est le
      # commit que son `git pull` a remplacé.
      DEPLOY_PREV_SHA=$(git rev-parse -q --verify ORIG_HEAD || git rev-parse HEAD)
    else
      DEPLOY_PREV_SHA=$(git rev-parse HEAD)
    fi
    export DEPLOY_PREV_SHA
  fi
  git reset -q --hard HEAD       # discard any server-side manual edits
  git clean -fdq                 # remove untracked files
  fetch_main || return 1
  if [ -n "${DEPLOY_SHA:-}" ]; then
    if ! printf '%s' "$DEPLOY_SHA" | grep -Eqx '[0-9a-f]{40}'; then
      echo "  ÉCHEC - DEPLOY_SHA n'est pas un identifiant de commit complet : rien n'est déployé"
      return 1
    fi
    if ! git merge-base --is-ancestor "$DEPLOY_SHA" origin/main 2>/dev/null; then
      echo "  ÉCHEC - $DEPLOY_SHA n'est pas un commit de main : rien n'est déployé"
      return 1
    fi
    # Re-running an older run of "CI / Deploy" passes that run's commit: one main has gone past
    # since, and that a deploy installed already. Installing it would take production back
    # without a word (the run green). Refused, unless DEPLOY_ALLOW_OLDER=1 asks for it by name;
    # the supported way back is `deploy.sh --rollback`.
    if [ "$DEPLOY_SHA" != "$DEPLOY_PREV_SHA" ] \
        && git merge-base --is-ancestor "$DEPLOY_SHA" "$DEPLOY_PREV_SHA" 2>/dev/null; then
      if [ "${DEPLOY_ALLOW_OLDER:-}" != 1 ]; then
        echo "  ÉCHEC - $(git rev-parse --short "$DEPLOY_SHA") est plus ancien que le commit en service,"
        echo "  $(git rev-parse --short "$DEPLOY_PREV_SHA") : rien n'est déployé (une ancienne run relancée ?). Pour revenir"
        echo "  en arrière : deploy.sh --rollback, ou DEPLOY_ALLOW_OLDER=1 avec ce DEPLOY_SHA"
        return 1
      fi
      echo "  NOTE - DEPLOY_ALLOW_OLDER=1 : retour demandé à $(git rev-parse --short "$DEPLOY_SHA"),"
      echo "  plus ancien que le commit en service, $(git rev-parse --short "$DEPLOY_PREV_SHA")"
    fi
    target=$DEPLOY_SHA
  fi
  git reset -q --hard "$target"
  printf '%s\n' "$DEPLOY_PREV_SHA" > "$PREV_FILE"
  if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
    echo "  NOTE - main est déjà à $(git rev-parse --short origin/main) : ce déploiement installe le"
    echo "  commit testé, $(git rev-parse --short HEAD) ; le déploiement suivant installera le sien"
  fi
}
# <<< deploy_commit
checkout_deploy_target
echo "  OK - $(git log --oneline -1) (remplace $(git rev-parse --short "$DEPLOY_PREV_SHA"))"

# Re-exec pour utiliser le deploy.sh fraichement tiré
if [ -z "${DEPLOY_REEXEC:-}" ]; then
  export DEPLOY_REEXEC=1
  exec bash "$REPO_DIR/deploy.sh"
fi

# Un échec avant le redémarrage (étapes 2 à 7) : le processus fait encore tourner le code
# d'avant ; le disque et le frontend y reviennent avec lui.
BEFORE_RESTART=1
FRONTEND_SWAPPED=0
on_deploy_exit() {
  local rc=$?
  if [ "$rc" -ne 0 ] && [ "${BEFORE_RESTART:-0}" = 1 ]; then
    restore_previous "échec avant le redémarrage, code $rc" || true
  fi
}
trap on_deploy_exit EXIT

# ── 2. Vérification syntaxe Python (tous les modules importés) ─
echo "[2/8] Vérification syntaxe Python..."
"$VENV_PY" -m compileall -q "$REPO_DIR"/*.py "$REPO_DIR"/api/*.py "$REPO_DIR"/scripts/*.py "$REPO_DIR"/tools/*.py
echo "  OK - $(cat $REPO_DIR/main.py $REPO_DIR/api/*.py | md5sum | cut -d' ' -f1)"

# ── 3. Dépendances backend ────────────────────────────────────
echo "[3/8] Installation dépendances backend..."
# The versions are those of constraints.txt, frozen from this venv: pip moves a package only
# when its pin changes there, and CI has tested that same set.
"$VENV_PIP" install -q -r "$REPO_DIR/requirements.txt" -c "$REPO_DIR/constraints.txt"
echo "  OK"

# ── 4. Build frontend (dans un répertoire temporaire) ─────────
echo "[4/8] Build frontend..."
# >>> frontend_build : le frontend que CI a construit, sinon un build ici
# Le job de déploiement copie le dist/ que CI a construit et testé pour ce commit (le fichier
# .literev-build-sha porte le commit) dans $PREBUILT_FRONTEND : quand ce commit est celui que le
# disque porte maintenant, le serveur le prend tel quel, sans npm (WP-34, A10-16). Sinon (la
# commande manuelle `deploy`, une copie absente, un autre commit), il construit ici comme avant.
# Le fichier du commit ne part pas vers nginx : la copie de l'étape 6 prend `dist/*`, sans les
# fichiers cachés.
PREBUILT="${PREBUILT_FRONTEND:-}"
HEAD_SHA=$(git -C "$REPO_DIR" rev-parse HEAD)
cd "$FRONTEND_DIR"
if [ -n "$PREBUILT" ] && [ -f "$PREBUILT/index.html" ] \
   && [ "$(tr -d '[:space:]' < "$PREBUILT/.literev-build-sha" 2>/dev/null)" = "$HEAD_SHA" ]; then
  rm -rf "$FRONTEND_DIR/dist"
  cp -r "$PREBUILT" "$FRONTEND_DIR/dist"
  echo "  OK - le frontend construit par CI pour ${HEAD_SHA:0:7}, sans npm sur le serveur"
else
  [ -n "$PREBUILT" ] && echo "  NOTE - pas de frontend construit par CI pour ${HEAD_SHA:0:7} ($PREBUILT) : build ici"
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
fi
# <<< frontend_build
TITLE=$(grep -o '<title>.*</title>' "$FRONTEND_DIR/dist/index.html")
# `| head -1` closes the pipe early; with multiple JS chunks (code-splitting)
# that sends SIGPIPE to xargs, which under `set -o pipefail` aborted the whole
# deploy before the restart step. BUNDLE is only for the log line below → make
# it non-fatal.
BUNDLE=$(ls "$FRONTEND_DIR/dist/assets/"*.js 2>/dev/null | xargs -n1 basename | head -1 || true)
echo "  OK - $TITLE | $BUNDLE"

# ── 5. Migrations base de données ─────────────────────────────
# Non bloquant : le schéma est aussi garanti au démarrage par les fonctions
# _ensure_*() des modules api/. Un échec alembic est journalisé mais n'interrompt
# pas le déploiement (l'app applique ses DDL idempotentes au boot). Après le build :
# un build qui casse laisse la base telle que le code d'avant la connaît.
echo "[5/8] Migrations alembic (non bloquant)..."
if [ -f "$REPO_DIR/alembic.ini" ]; then
  if ( cd "$REPO_DIR" && "$VENV_PY" -m alembic upgrade head ); then
    echo "  OK"
  else
    echo "  AVERTISSEMENT : alembic upgrade a échoué - on continue (DDL au boot)."
  fi
else
  echo "  (pas d'alembic.ini, étape ignorée)"
fi

# ── 6. Déploiement atomique vers nginx ────────────────────────
echo "[6/8] Bascule atomique vers $NGINX_ROOT..."
STAGING="${NGINX_ROOT}.new"
rm -rf "$STAGING"
mkdir -p "$STAGING"
cp -r "$FRONTEND_DIR/dist/"* "$STAGING/"
# La vidéo de démo filmée sur le site après le déploiement d'avant (workflow « Demo video »,
# scripts/demo_publish.sh) remplace celle de docs/demo/ que le build a copiée : sans cela,
# chaque déploiement remettrait la vidéo committée, plus ancienne. Absente : celle du build.
DEMO_PUBLISHED="${DEMO_PUBLISHED:-/var/lib/literev-demo}"
if ls "$DEMO_PUBLISHED"/literev-demo-*.mp4 >/dev/null 2>&1; then
  mkdir -p "$STAGING/demo"
  cp "$DEMO_PUBLISHED"/literev-demo-* "$STAGING/demo/"
  echo "  vidéo de démo : celle filmée sur le site ($DEMO_PUBLISHED)"
fi
# Conserver la version précédente pour rollback, puis basculer
rm -rf "$PREVIOUS"
[ -d "$NGINX_ROOT" ] && mv "$NGINX_ROOT" "$PREVIOUS"
mv "$STAGING" "$NGINX_ROOT"
FRONTEND_SWAPPED=1
echo "  OK - $(grep -o '<title>.*</title>' $NGINX_ROOT/index.html)"
echo "  Rollback dispo : $PREVIOUS"

# ── 7. nginx : taille des envois, compression, en-têtes ───────
# Étape NON BLOQUANTE, sûre à chaque déploiement : un fichier (un extrait, ou le fichier du
# site en b) n'est écrit que s'il a changé, `nginx -t` le valide AVANT tout rechargement,
# et sur un refus le fichier précédent est remis en place (un extrait qui n'existait pas
# est retiré) sans recharger.
# nginx n'est jamais redémarré : un `reload` garde les anciens processus tant que la
# nouvelle configuration n'est pas chargée. Le détail : docs/INFRASTRUCTURE.md.
echo "[7/8] nginx : taille des envois, compression, en-têtes..."

# install_nginx_files LIBELLÉ CHEMIN CONTENU [CHEMIN CONTENU ...]
# Les fichiers d'un même appel sont posés ensemble et validés par un seul `nginx -t` :
# l'un peut nommer une variable que l'autre définit. Sur un refus, tous reprennent leur
# état d'avant. Renvoie 0 quand tout est en place, 1 sinon ; à appeler avec `|| true`.
install_nginx_files() {
  local label="$1"; shift
  local -a paths=() contents=() touched=()
  local i changed=0 ok=1 workdir why
  while [ $# -ge 2 ]; do paths+=("$1"); contents+=("$2"); shift 2; done
  if ! command -v nginx >/dev/null 2>&1; then
    echo "  AVERTISSEMENT : $label : nginx introuvable, rien d'écrit."
    return 1
  fi
  for i in "${!paths[@]}"; do
    [ "$(cat "${paths[$i]}" 2>/dev/null || true)" = "${contents[$i]}" ] || changed=1
  done
  if [ "$changed" = 0 ]; then
    echo "  OK - $label : déjà en place"
    return 0
  fi
  workdir=$(mktemp -d) || { echo "  AVERTISSEMENT : $label : mktemp en échec, rien d'écrit."; return 1; }
  for i in "${!paths[@]}"; do
    if [ -e "${paths[$i]}" ]; then cp -p "${paths[$i]}" "$workdir/$i" || ok=0; fi
  done
  # Une copie de sauvegarde manquée : on n'écrit rien (et on ne remet donc rien en état).
  if [ "$ok" = 1 ]; then
    for i in "${!paths[@]}"; do
      touched+=("$i")
      { mkdir -p "$(dirname "${paths[$i]}")" && printf '%s\n' "${contents[$i]}" > "${paths[$i]}"; } 2>/dev/null || { ok=0; break; }
    done
  fi
  if [ "$ok" = 1 ] && nginx -t >/dev/null 2>&1; then
    rm -rf "$workdir"
    if systemctl reload nginx; then
      echo "  OK - $label"
    else
      echo "  AVERTISSEMENT : $label écrit et validé, reload nginx en échec : pas encore actif."
    fi
    return 0
  fi
  # La raison du refus (une ligne de nginx -t : un nom de directive et un chemin, aucun
  # secret), lue AVANT la remise en état.
  why=$(nginx -t 2>&1 | grep -m1 -E '\[(emerg|alert|crit)\]' || true)
  # Seuls les fichiers que cet appel a touchés reprennent leur état d'avant.
  for i in ${touched[@]+"${touched[@]}"}; do
    if [ -e "$workdir/$i" ]; then cp -p "$workdir/$i" "${paths[$i]}"; else rm -f "${paths[$i]}"; fi
  done
  rm -rf "$workdir"
  echo "  AVERTISSEMENT : $label non écrit, ou refusé par nginx -t : version précédente remise, nginx non rechargé."
  if [ -n "$why" ]; then echo "    $why"; fi
  return 1
}

# nginx_http_line NOM VALEUR... : la directive de niveau http, sauf si nginx.conf ou un
# autre fichier de conf.d la pose déjà (Ubuntu y écrit `gzip on;`) : posée deux fois au
# même niveau, nginx -t refuserait l'extrait entier. Elle est alors laissée telle quelle.
NGINX_HTTP_LEVEL_FILES="${NGINX_HTTP_LEVEL_FILES:-/etc/nginx/nginx.conf /etc/nginx/conf.d/*.conf}"
nginx_http_line() {
  local name="$1" f
  for f in $NGINX_HTTP_LEVEL_FILES; do
    [ -f "$f" ] || continue
    case "$f" in */literev-headers.conf) continue ;; esac
    if grep -Eq "^[[:space:]]*${name}[[:space:]]" "$f"; then
      echo "# $name : déjà posé par $f, laissé tel quel"
      return 0
    fi
  done
  echo "$*;"
}

# a) La compression et les en-têtes (audit A0-07, A0-08). En premier : si le site inclut
# l'extrait des en-têtes et qu'il a disparu, nginx -t refuse tout, et c'est cette écriture
# qui le remet. nginx compressait le seul HTML (gzip_types par défaut) : le bundle de
# 862 ko partait tel quel. Les en-têtes sont ceux que l'API pose elle-même (api/core.py,
# SECURITY_HEADERS), plus `frame-ancestors 'self'` : une politique réduite à cette
# directive ne touche à aucun script (l'unique script en ligne de la page est celui du
# thème, frontend/index.html). Chaque valeur passe par une `map` sur l'en-tête de l'API :
# vide quand l'API l'a déjà posé, et un add_header vide n'est pas envoyé, d'où un seul
# exemplaire de chaque en-tête sur les réponses de /api.
# Un bloc location qui pose ses propres add_header n'hérite d'AUCUN add_header du niveau
# http (règle de nginx) : c'est le cas de `/`, de `/assets/` et des images. L'étape b)
# inclut l'extrait dans ces blocs.
NGINX_HEADERS_SNIPPET="/etc/nginx/snippets/literev-headers.conf"
NGINX_HTTP_CONF="/etc/nginx/conf.d/literev-headers.conf"
NGINX_HEADERS=$(cat <<'NGINX'
# Écrit par deploy.sh à chaque déploiement : une modification faite ici est remplacée.
# Inclus par deploy.sh dans chaque bloc du site qui pose ses propres add_header (docs/INFRASTRUCTURE.md).
add_header Strict-Transport-Security $literev_hsts always;
add_header X-Content-Type-Options $literev_nosniff always;
add_header X-Frame-Options $literev_frame_options always;
add_header Referrer-Policy $literev_referrer_policy always;
add_header Content-Security-Policy $literev_csp always;
NGINX
)
NGINX_HTTP=$(
  echo "# Écrit par deploy.sh à chaque déploiement : une modification faite ici est remplacée."
  nginx_http_line server_tokens off
  nginx_http_line gzip on
  nginx_http_line gzip_vary on
  nginx_http_line gzip_proxied any
  nginx_http_line gzip_comp_level 5
  nginx_http_line gzip_min_length 1024
  nginx_http_line gzip_types text/css text/javascript application/javascript application/json image/svg+xml
  cat <<'NGINX'
map $upstream_http_strict_transport_security $literev_hsts { "" "max-age=31536000"; default ""; }
map $upstream_http_x_content_type_options $literev_nosniff { "" "nosniff"; default ""; }
map $upstream_http_x_frame_options $literev_frame_options { "" "SAMEORIGIN"; default ""; }
map $upstream_http_referrer_policy $literev_referrer_policy { "" "strict-origin-when-cross-origin"; default ""; }
map $upstream_http_content_security_policy $literev_csp { "" "frame-ancestors 'self'"; default ""; }
include /etc/nginx/snippets/literev-headers.conf;
NGINX
)
install_nginx_files "compression et en-têtes" \
  "$NGINX_HEADERS_SNIPPET" "$NGINX_HEADERS" "$NGINX_HTTP_CONF" "$NGINX_HTTP" || true

# b) L'extrait dans les blocs du site qui posent leurs propres add_header (revue de WP-15 :
# sans lui, `/` et le bundle partaient sans les en-têtes). scripts/nginx_site_headers.py
# lit chaque fichier de sites-enabled comme nginx le lit et ajoute
# `include .../literev-headers.conf;` avant le premier add_header de chaque bloc server,
# location ou if qui en pose un et ne l'inclut pas encore ; il n'écrit rien lui-même. Les
# fichiers passent par install_nginx_files : copie de sauvegarde hors de sites-enabled,
# nginx -t avant le reload, fichier d'avant remis sans recharger sur un refus. Un bloc
# sans add_header propre n'est jamais touché (il hérite déjà du niveau http), un bloc qui
# envoie lui-même l'un des cinq en-têtes non plus (il partirait deux fois) : la NOTE le
# nomme. Rien à ajouter : rien d'écrit, rien de rechargé.
NGINX_SITE_TOOL="$REPO_DIR/scripts/nginx_site_headers.py"
nginx_site_files=()
for f in /etc/nginx/sites-enabled/*; do
  if [ -f "$f" ]; then nginx_site_files+=("$f"); fi
done
# Une ligne par bloc qui attend encore l'extrait ; rien quand tous l'ont.
nginx_site_pending() {
  "$VENV_PY" -I "$NGINX_SITE_TOOL" missing --conf-dir /etc/nginx \
    --snippet "$NGINX_HEADERS_SNIPPET" "${nginx_site_files[@]}" \
    || echo "(liste impossible : $NGINX_SITE_TOOL en échec)"
}
if [ ${#nginx_site_files[@]} -eq 0 ]; then
  echo "  NOTE : aucun fichier dans /etc/nginx/sites-enabled : en-têtes des blocs du site non vérifiés."
elif [ ! -f "$NGINX_HEADERS_SNIPPET" ] || [ ! -f "$NGINX_HTTP_CONF" ]; then
  echo "  AVERTISSEMENT : $NGINX_HEADERS_SNIPPET absent : les blocs du site qui posent leurs"
  echo "  propres add_header restent sans les en-têtes."
else
  nginx_pending=$(nginx_site_pending)
  if [ -z "$nginx_pending" ]; then
    echo "  OK - en-têtes dans les blocs du site : déjà en place"
  else
    while IFS= read -r line; do echo "    bloc sans les en-têtes : $line"; done <<< "$nginx_pending"
    nginx_site_args=()
    for f in "${nginx_site_files[@]}"; do
      if nginx_edited=$("$VENV_PY" -I "$NGINX_SITE_TOOL" add --conf-dir /etc/nginx \
          --snippet "$NGINX_HEADERS_SNIPPET" "$f"); then
        nginx_site_args+=("$f" "$nginx_edited")
      else
        echo "  AVERTISSEMENT : $f illisible, laissé tel quel."
      fi
    done
    if [ ${#nginx_site_args[@]} -gt 0 ]; then
      install_nginx_files "en-têtes dans les blocs du site" "${nginx_site_args[@]}" || true
    fi
    nginx_pending=$(nginx_site_pending)
    if [ -n "$nginx_pending" ]; then
      echo "  NOTE : ces blocs du site posent leurs propres add_header et n'ont toujours pas les"
      echo "  en-têtes (docs/INFRASTRUCTURE.md, « nginx, le proxy de l'API et les en-têtes ») :"
      while IFS= read -r line; do echo "    $line"; done <<< "$nginx_pending"
    fi
  fi
fi

# c) La taille d'un envoi. Sans directive, nginx refuse tout corps de requête au-delà d'1 Mo
# (sa valeur par défaut) : un 413 renvoyé par le proxy, que l'API ne voit jamais et dont
# elle ne peut donc rien dire. L'export de criblage d'une équipe (1 524 notices, 4,2 Mo) et
# un PDF ordinaire étaient refusés avant d'arriver. C'est l'application qui doit poser la
# limite, avec son message : on laisse donc passer un peu plus que son propre plafond
# (api/additions.py, MAX_FILE_BYTES), pinné par tests/test_the_upload_limit_is_the_app_s.py.
NGINX_SNIPPET="/etc/nginx/conf.d/literev-uploads.conf"
NGINX_BODY_LIMIT="client_max_body_size 32m;"
install_nginx_files "taille d'un envoi ($NGINX_BODY_LIMIT)" "$NGINX_SNIPPET" "$NGINX_BODY_LIMIT" || true

# d) La vidéo de démo (/demo/, scripts/demo_publish.sh). Le bloc `/` du site pose
# `Cache-Control: no-cache, no-store` : chaque ouverture de la vidéo retéléchargeait ses
# 17 à 19 Mo, et nginx servait ses sous-titres .vtt en application/octet-stream (son
# mime.types n'a pas vtt), qu'un navigateur strict refuse comme piste. Les fichiers sont
# remplacés par un rename : `no-cache` (revalidé par l'ETag, 304 quand rien n'a changé)
# suffit pour que la nouvelle vidéo soit jouée à l'ouverture suivante. La location est un
# fichier écrit ici, inclus dans le bloc server du site qui sert $NGINX_ROOT
# (scripts/nginx_site_headers.py demo) ; un bloc qui a déjà sa propre location /demo/ est
# laissé tel quel et nommé. `^~` : les locations regex des images ne la prennent pas.
# Même filet : nginx -t avant le reload, fichiers d'avant remis sur un refus.
NGINX_DEMO_LOCATION="/etc/nginx/snippets/literev-demo.conf"
NGINX_DEMO=$(cat <<NGINX
# Écrit par deploy.sh à chaque déploiement : une modification faite ici est remplacée.
# Inclus par deploy.sh dans le bloc server du site (docs/INFRASTRUCTURE.md).
location ^~ /demo/ {
    include $NGINX_HEADERS_SNIPPET;
    types { video/mp4 mp4; text/vtt vtt; image/jpeg jpg jpeg; }
    add_header Cache-Control "no-cache";
}
NGINX
)
if [ ${#nginx_site_files[@]} -gt 0 ] && [ -f "$NGINX_HEADERS_SNIPPET" ]; then
  nginx_demo_args=()
  for f in "${nginx_site_files[@]}"; do
    if nginx_edited=$("$VENV_PY" -I "$NGINX_SITE_TOOL" demo --conf-dir /etc/nginx \
        --snippet "$NGINX_DEMO_LOCATION" --root "$NGINX_ROOT" "$f" 2> >(sed 's/^/  NOTE : /')); then
      [ "$nginx_edited" = "$(cat "$f")" ] || nginx_demo_args+=("$f" "$nginx_edited")
    else
      echo "  AVERTISSEMENT : $f illisible, location /demo/ non ajoutée."
    fi
  done
  install_nginx_files "vidéo de démo (cache revalidé, sous-titres text/vtt)" \
    "$NGINX_DEMO_LOCATION" "$NGINX_DEMO" ${nginx_demo_args[@]+"${nginx_demo_args[@]}"} || true
  if ! grep -qsF "$NGINX_DEMO_LOCATION" "${nginx_site_files[@]}"; then
    echo "  NOTE : aucun bloc server du site n'inclut $NGINX_DEMO_LOCATION (aucun ne pose"
    echo "  root $NGINX_ROOT ?) : /demo/ reste servi par le bloc / du site."
  fi
fi

# ── 8. Redémarrage API + health check bloquant ────────────────
echo "[8/8] Redémarrage API..."

# >>> api_unit_forwarded : la confiance d'uvicorn dans X-Forwarded-*, posée avant le redémarrage
# Le plan de WP-15 demande `--forwarded-allow-ips 127.0.0.1` dans l'unité. uvicorn (comme
# gunicorn) lit la même valeur dans la variable FORWARDED_ALLOW_IPS quand l'option manque :
# un extrait de l'unité la pose, sans lire ni réécrire sa ligne ExecStart, ni rien afficher
# de l'unité ou de son environnement (son override.conf porte des secrets). L'extrait n'est
# écrit que s'il diffère, suivi d'un `systemctl daemon-reload`, qui ne redémarre rien : le
# redémarrage juste en dessous l'applique. Sur un échec (écriture ou daemon-reload),
# l'extrait d'avant est remis, ou retiré s'il n'existait pas. Étape non bloquante, sans
# effet sur un serveur sain : 127.0.0.1 est déjà la valeur par défaut, l'extrait la fige
# contre un Environment= d'un autre extrait (« zz- » : lu le dernier, il l'emporte). Une
# ligne FORWARDED_ALLOW_IPS du fichier d'environnement de l'unité (/etc/literev-api.env)
# l'emporterait encore : proxy_report, plus bas, le dit sans en afficher la valeur.
API_UNIT_DROPIN="/etc/systemd/system/literev-api.service.d/zz-literev-forwarded.conf"
API_UNIT_DROPIN_TEXT=$(cat <<'UNIT'
# Écrit par deploy.sh à chaque déploiement : une modification faite ici est remplacée.
# uvicorn ne croit X-Forwarded-* que de nginx (docs/INFRASTRUCTURE.md, « Le proxy que l'API croit »).
[Service]
Environment=FORWARDED_ALLOW_IPS=127.0.0.1
UNIT
)
# install_api_unit_dropin CHEMIN CONTENU : 0 quand l'extrait est en place, 1 sinon ; à
# appeler avec `|| true`.
install_api_unit_dropin() {
  local path="$1" content="$2" backup="" had=0
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "  AVERTISSEMENT : unité : systemctl introuvable, FORWARDED_ALLOW_IPS non posé."
    return 1
  fi
  if [ "$(cat "$path" 2>/dev/null || true)" = "$content" ]; then
    echo "  OK - unité : FORWARDED_ALLOW_IPS=127.0.0.1 déjà en place ($path)"
    return 0
  fi
  if [ -e "$path" ]; then
    had=1
    if ! { backup=$(mktemp) && cp -p "$path" "$backup"; }; then
      [ -n "$backup" ] && rm -f "$backup"
      echo "  AVERTISSEMENT : unité : copie de sauvegarde de $path impossible, rien d'écrit."
      return 1
    fi
  fi
  # Écrit à côté puis renommé : systemd ne lit que les fichiers en .conf d'un dossier .d,
  # et ne voit donc jamais un extrait à moitié écrit.
  if { mkdir -p "$(dirname "$path")" && printf '%s\n' "$content" > "$path.new" \
         && mv -f "$path.new" "$path"; } 2>/dev/null \
     && systemctl daemon-reload >/dev/null 2>&1; then
    [ -n "$backup" ] && rm -f "$backup"
    echo "  OK - unité : FORWARDED_ALLOW_IPS=127.0.0.1 posé ($path), daemon-reload fait"
    return 0
  fi
  rm -f "$path.new"
  if [ "$had" = 1 ]; then cp -p "$backup" "$path"; rm -f "$backup"; else rm -f "$path"; fi
  systemctl daemon-reload >/dev/null 2>&1 || true
  echo "  AVERTISSEMENT : unité : FORWARDED_ALLOW_IPS non posé (écriture ou daemon-reload en"
  echo "  échec) : extrait d'avant remis ; uvicorn garde la confiance d'avant (127.0.0.1 sans"
  echo "  autre réglage)."
  return 1
}
install_api_unit_dropin "$API_UNIT_DROPIN" "$API_UNIT_DROPIN_TEXT" || true
# <<< api_unit_forwarded

# >>> api_unit_host : uvicorn n'écoute que sur la boucle locale, posé avant le redémarrage
# Le 31 octobre 2026, le relevé du proxy (proxy_report, plus bas) a lu `--host 0.0.0.0` dans
# l'unité, avec ufw inactif et le pare-feu en ACCEPT : l'API répondait sur le port 8000 de
# l'adresse publique, en HTTP clair, sans nginx (ni TLS, ni ses en-têtes, ni sa limite
# d'envoi), et le client y écrivait lui-même le dernier rang de X-Forwarded-For, celui que
# client_ip lit pour la limite de débit. nginx atteint l'API par 127.0.0.1:8000 (chaque
# proxy_pass du site), le déploiement et les scripts du serveur par localhost : rien n'a
# besoin d'une autre adresse. L'option --host d'ExecStart l'emporte sur toute variable :
# c'est elle qu'on change, et elle seule. Dans les fichiers de l'unité que systemd nomme (le
# fichier principal et ses extraits), le mot `0.0.0.0` qui suit `--host` devient 127.0.0.1,
# par `sed -i` avec une copie à côté (même dossier, mêmes droits : override.conf porte des
# secrets, sa copie ne quitte pas le dossier). Rien n'est affiché de ces fichiers que leur
# chemin. Puis `systemctl daemon-reload`, qui ne redémarre rien, et une relecture de
# l'ExecStart en vigueur : s'il ne dit pas `--host 127.0.0.1`, les fichiers d'avant sont
# remis. Étape non bloquante ; une autre adresse que 0.0.0.0 est laissée telle quelle, et dite.
API_LISTEN_HOST="127.0.0.1"
# api_unit_host : les seules options --host de l'ExecStart en vigueur (grep -o, comme
# proxy_report), sur une ligne ; vide sans --host.
api_unit_host() {
  local host
  host=$(systemctl show literev-api -p ExecStart --value 2>/dev/null \
    | grep -o -- '--host[= ][^ ;]*' | tr '\n' ' ' || true)
  echo "${host% }"
}
# bind_api_to_loopback : 0 quand l'unité n'écoute que sur la boucle locale, 1 sinon ; à
# appeler avec `|| true`.
bind_api_to_loopback() {
  local f files="" host="" failed=0
  local -a changed=()
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "  AVERTISSEMENT : unité : systemctl introuvable, adresse d'écoute non vérifiée."
    return 1
  fi
  files=$(systemctl show literev-api -p FragmentPath -p DropInPaths --value 2>/dev/null || true)
  for f in $files; do
    { [ -f "$f" ] && grep -qE -- '--host[= ]0\.0\.0\.0([^0-9.]|$)' "$f" 2>/dev/null; } || continue
    if sed -i.literev-host -E \
         's/--host([= ])0\.0\.0\.0([^0-9.]|$)/--host\1'"$API_LISTEN_HOST"'\2/g' "$f" 2>/dev/null \
       && [ -e "$f.literev-host" ]; then
      changed+=("$f")
    else
      [ -e "$f.literev-host" ] && mv -f "$f.literev-host" "$f"
      failed=1
      break
    fi
  done
  if [ "$failed" = 0 ] && [ ${#changed[@]} -eq 0 ]; then
    host=$(api_unit_host)
    case "$host" in
      ""|"--host $API_LISTEN_HOST"|"--host=$API_LISTEN_HOST")
        echo "  OK - unité : uvicorn n'écoute que sur $API_LISTEN_HOST (${host:-sans --host, sa valeur par défaut}), déjà en place"
        return 0 ;;
      "--host 0.0.0.0"|"--host=0.0.0.0")
        echo "  ATTENTION - unité : $host en vigueur, mais aucun fichier de l'unité ne le porte tel"
        echo "  quel : adresse d'écoute non changée (docs/INFRASTRUCTURE.md, « Le proxy que l'API croit »)"
        return 1 ;;
      *)
        echo "  NOTE - unité : $host laissé tel quel : seul --host 0.0.0.0 est ramené à $API_LISTEN_HOST"
        return 0 ;;
    esac
  fi
  if [ "$failed" = 0 ] && systemctl daemon-reload >/dev/null 2>&1; then
    host=$(api_unit_host)
    if [ "$host" = "--host $API_LISTEN_HOST" ] || [ "$host" = "--host=$API_LISTEN_HOST" ]; then
      for f in "${changed[@]}"; do rm -f "$f.literev-host"; done
      echo "  OK - unité : --host 0.0.0.0 devenu --host $API_LISTEN_HOST (${changed[*]}), daemon-reload fait"
      return 0
    fi
  fi
  for f in ${changed[@]+"${changed[@]}"}; do mv -f "$f.literev-host" "$f"; done
  systemctl daemon-reload >/dev/null 2>&1 || true
  echo "  AVERTISSEMENT : unité : adresse d'écoute non changée (écriture ou daemon-reload en échec,"
  echo "  ou l'ExecStart en vigueur ne dit pas --host $API_LISTEN_HOST) : fichiers d'avant remis ;"
  echo "  uvicorn garde son adresse d'avant."
  return 1
}
bind_api_to_loopback || true
# <<< api_unit_host

BEFORE_RESTART=0
systemctl restart literev-api
RESTARTS_AT_START=$(api_restarts)
start_health_clock
# L'API met de dix à soixante secondes à répondre après un redémarrage (imports, DDL de
# démarrage, contrôle du schéma). Six essais de deux secondes l'ont déclarée morte à 12 s
# pendant qu'elle démarrait (déploiement de 9950b81). Le 28 octobre 2026 (ffb6d26), le
# démarrage a attendu cinq minutes et demie : les DDL de démarrage attendaient un verrou tenu
# par les instructions de l'ancien processus, que la base distante finissait d'exécuter.
# D'où deux temps : 180 s, puis, tant que le processus tourne sans être retombé (un démarrage
# lent, pas une panne), jusqu'à 10 min. Un processus tombé (arrêté, en échec, relancé par
# systemd) n'est pas attendu davantage : la version d'avant revient (restore_previous), code,
# dépendances et frontend, et le déploiement se dit en échec.
if ! wait_for_health 180 && ! api_fell "$RESTARTS_AT_START"; then
  echo "  /health se tait depuis 180 s, mais le processus tourne sans être retombé : un démarrage"
  echo "  lent (le 28 octobre 2026, cinq minutes et demie derrière un verrou). Attente jusqu'à 10 min."
  wait_for_health 600 "$RESTARTS_AT_START" || true
fi
if [ -z "$HEALTH" ]; then
  echo "  ÉCHEC - /health ne répond pas après $HEALTH_WAITED s (service $(systemctl is-active literev-api || true))."
  restore_previous "l'API ne répond pas" restart || true
  exit 1
fi
echo "  Service : $(systemctl is-active literev-api)"
echo "  Health  : $HEALTH"

# >>> proxy_report : le proxy que l'API croit (revue de WP-15), en lecture seule
# client_ip (api/core.py) lit l'adresse du visiteur au dernier rang de X-Forwarded-For. Il
# faut que nginx l'y pose ($proxy_add_x_forwarded_for) et que personne n'atteigne l'API sans
# passer par nginx (écoute sur la boucle locale seule) ; sinon chaque visiteur choisit son
# adresse, ou tous partagent celle de nginx et une seule limite de débit. Chaque déploiement
# lit ce que le serveur dit de ces deux points et des options d'uvicorn, et l'écrit dans son
# journal, sans rien changer. Ce journal est public : il ne reçoit que les lignes proxy_pass
# et X-Forwarded-* de nginx, l'adresse d'écoute, les options --host et
# --forwarded-allow-ips de l'unité, et la PRÉSENCE de FORWARDED_ALLOW_IPS dans
# l'environnement du service, avec un oui ou un non à « vaut-il 127.0.0.1, la valeur que
# l'extrait de l'unité pose (api_unit_forwarded, plus haut) ? », jamais une valeur de cet
# environnement.
proxy_report() {
  local nginx_proxy="" listen="" addr bad="" flags="" pid="" fwd="?" fwd_local=0 line
  local -a addrs=()
  echo "  Proxy (lecture seule ; docs/INFRASTRUCTURE.md, « Le proxy que l'API croit ») :"
  # a) nginx : ce qu'il envoie à l'API, depuis nginx.conf, inclusions (proxy_params) et
  # héritage des proxy_set_header compris.
  if [ -f /etc/nginx/nginx.conf ]; then
    nginx_proxy=$("$VENV_PY" -I "$NGINX_SITE_TOOL" proxy --conf-dir /etc/nginx --port 8000 \
      /etc/nginx/nginx.conf 2>/dev/null) || true
    [ -n "$nginx_proxy" ] || nginx_proxy="NOTE - lecture de la configuration en échec : X-Forwarded-For non vérifié"
  else
    nginx_proxy="NOTE - /etc/nginx/nginx.conf absent : X-Forwarded-For non vérifié"
  fi
  while IFS= read -r line; do echo "    nginx : $line"; done <<< "$nginx_proxy"
  # b) L'adresse d'écoute de l'API.
  if command -v ss >/dev/null 2>&1; then
    listen=$(ss -ltnH 'sport = :8000' 2>/dev/null | awk '{print $4}' | sort -u | tr '\n' ' ' || true)
  else
    echo "    uvicorn : NOTE - ss introuvable : adresse d'écoute non lue"
  fi
  read -ra addrs <<< "$listen" || true        # sans glob : « [::1]:8000 » en est un
  for addr in ${addrs[@]+"${addrs[@]}"}; do
    case "$addr" in
      127.*:8000|"[::1]:8000"|localhost:8000) ;;
      *) bad="$bad $addr" ;;
    esac
  done
  if [ -n "$bad" ]; then
    echo "    uvicorn : ATTENTION - écoute sur$bad : joignable sans nginx si le pare-feu laisse"
    echo "    passer le port 8000, et le client y écrit lui-même le dernier rang de X-Forwarded-For"
  elif [ -n "$listen" ]; then
    echo "    uvicorn : OK - écoute sur ${listen% } seulement : nginx seul l'atteint"
  elif command -v ss >/dev/null 2>&1; then
    echo "    uvicorn : NOTE - rien en écoute sur le port 8000 d'après ss : adresse d'écoute non lue"
  fi
  # c) Les options de l'unité (deux seulement, par grep -o : le reste de la ligne n'est pas
  # affiché) et FORWARDED_ALLOW_IPS dans l'environnement du processus : présent ou non, et
  # s'il vaut exactement 127.0.0.1 (grep -c : un compte, jamais la ligne).
  flags=$(systemctl show literev-api -p ExecStart --value 2>/dev/null \
    | grep -o -- '--host[= ][^ ;]*\|--forwarded-allow-ips[= ][^ ;]*' | tr '\n' ' ' || true)
  flags=${flags% }
  pid=$(systemctl show literev-api -p MainPID --value 2>/dev/null || true)
  if [ -n "$pid" ] && [ "$pid" != 0 ] && [ -r "/proc/$pid/environ" ]; then
    fwd=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null | grep -c '^FORWARDED_ALLOW_IPS=' || true)
    fwd_local=$(tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null \
      | grep -cx 'FORWARDED_ALLOW_IPS=127\.0\.0\.1' || true)
  fi
  echo "    uvicorn : options de l'unité : ${flags:-ni --host ni --forwarded-allow-ips}"
  case "$flags" in
    *--forwarded-allow-ips*) ;;
    *)
      case "$fwd" in
        0) echo "    uvicorn : OK - FORWARDED_ALLOW_IPS absent : il ne croit X-Forwarded-* que de la boucle locale (sa valeur par défaut)" ;;
        "?"|"") echo "    uvicorn : NOTE - environnement du service non lu : FORWARDED_ALLOW_IPS non vérifié" ;;
        *)
          if [ "${fwd_local:-0}" -gt 0 ] 2>/dev/null; then
            echo "    uvicorn : OK - FORWARDED_ALLOW_IPS=127.0.0.1 : il ne croit X-Forwarded-* que de nginx"
          else
            echo "    uvicorn : NOTE - FORWARDED_ALLOW_IPS de l'environnement du service ne vaut pas 127.0.0.1"
            echo "    (valeur non affichée) : un réglage de l'unité l'emporte sur l'extrait de deploy.sh, le"
            echo "    plus souvent une ligne du fichier d'environnement (/etc/literev-api.env) : la retirer"
            echo "    ramène sa confiance à nginx"
          fi
          ;;
      esac
      ;;
  esac
}
# <<< proxy_report
proxy_report || true

echo ""
echo "========================================"
echo "  DEPLOY OK - $(date '+%Y-%m-%d %H:%M:%S')"
echo "  Commit : $(git -C $REPO_DIR log --oneline -1)"
echo "========================================"
echo ""
