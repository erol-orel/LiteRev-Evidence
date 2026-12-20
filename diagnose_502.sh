#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
# Script de diagnostic 502 - LiteRev API
# Exécuter sur app-01 (62.238.39.50) avec : sudo bash diagnose_502.sh
# ═══════════════════════════════════════════════════════════════════════
# Pas de `set -e` : un diagnostic doit continuer même quand une commande
# échoue (c'est précisément le cas qu'on diagnostique - API down, port
# fermé, grep sans correspondance qui renvoie un code non nul).
#
# LITEREV_DIAG_PUBLIC=1 : la sortie part dans un journal GitHub Actions PUBLIC (workflow
# « Server command », dépôt public). Le journal du service (adresses des clients, texte des
# erreurs) et les lignes de commande des processus n'y sont pas affichés : seuls l'état de
# l'unité et des comptes. Par SSH, sans la variable, le script affiche tout.
PUBLIC="${LITEREV_DIAG_PUBLIC:-}"
echo "═══════════════════════════════════════════════════════"
echo "  DIAGNOSTIC 502 - LiteRev API"
echo "═══════════════════════════════════════════════════════"

echo ""
echo "1. État du service literev-api :"
if [ -n "$PUBLIC" ]; then
  systemctl show literev-api --no-pager -p ActiveState -p SubState -p NRestarts -p ExecMainStartTimestamp 2>&1
else
  systemctl status literev-api --no-pager -l 2>&1 | tail -30
fi

echo ""
echo "2. Dernières lignes de log du service :"
if [ -n "$PUBLIC" ]; then
  n_err=$(journalctl -u literev-api --no-pager -p err --since "10 min ago" 2>/dev/null | grep -c . || true)
  echo "  (non affichées : sortie publique ; lignes de niveau erreur des 10 dernières minutes : ${n_err:-0})"
else
  journalctl -u literev-api --no-pager -n 50 2>&1
fi

echo ""
echo "3. Processus Python actifs :"
if [ -n "$PUBLIC" ]; then
  n_proc=$(pgrep -fc "python|uvicorn|gunicorn" 2>/dev/null || true)
  echo "  ${n_proc:-0} processus python/uvicorn/gunicorn"
else
  ps aux | grep -E "python|uvicorn|gunicorn" | grep -v grep || echo "  (aucun processus python/uvicorn/gunicorn - l'API est probablement arrêtée)"
fi

echo ""
echo "4. Ports en écoute :"
ss -tlnp | grep -E "8000|8001|8080|8765|5000" || echo "  (aucun port applicatif en écoute - l'API n'écoute pas)"

echo ""
echo "5. Version du code sur le serveur :"
cd /opt/literev-api && git log --oneline -5

# Les étapes 6 à 9 passent par le Python de l'API (son venv), jamais par le python3 du
# système, qui n'a aucun de ses paquets (docs/ops-runbook.md, section 25) : il annonçait
# fastapi manquant quel que fût l'état réel. La base est lue dans le fichier canonique
# (/etc/literev-api.env), comme l'API la lit (env_files.load_env) : le shell de la commande
# du serveur n'a pas DB_URL.
API_DIR="/opt/literev-api"
VENV_PY="$API_DIR/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  echo ""
  echo "  ✗ $VENV_PY introuvable : le venv de l'API manque (le déploiement le recrée)."
fi

echo ""
echo "6. Vérification syntaxe main.py :"
"$VENV_PY" -m py_compile "$API_DIR/main.py" && echo "  ✓ Syntaxe OK" || echo "  ✗ ERREUR DE SYNTAXE"

echo ""
echo "7. Vérification syntaxe du paquet api/ :"
"$VENV_PY" -m compileall -q "$API_DIR/api" > /dev/null && echo "  ✓ Syntaxe OK" || echo "  ✗ ERREUR DE SYNTAXE"

echo ""
echo "8. Test import des dépendances critiques (venv de l'API) :"
for mod in fastapi sqlalchemy psycopg openai sklearn umap hdbscan; do
  if "$VENV_PY" -c "import $mod" >/dev/null 2>&1; then
    echo "  ✓ $mod OK"
  else
    echo "  ✗ $mod ne s'importe pas dans le venv"
  fi
done

echo ""
echo "9. Connexion à la base de données :"
( cd "$API_DIR" && LITEREV_DIAG_PUBLIC="$PUBLIC" "$VENV_PY" - <<'PYEOF'
import os
import env_files
env_files.load_env()
db_url = os.environ.get('DB_URL') or os.environ.get('DATABASE_URL')
if not db_url:
    print(f'  ✗ DB_URL absent de {env_files.CANONICAL} (ou fichier illisible pour cet utilisateur)')
    raise SystemExit(0)
try:
    from sqlalchemy import create_engine, text
    engine = create_engine(db_url, connect_args={'connect_timeout': 10})
    with engine.connect() as conn:
        result = conn.execute(text('SELECT COUNT(*) FROM literature_document'))
        print(f'  ✓ DB OK - {result.scalar()} documents')
except Exception as e:
    # Sortie publique : le type de l'erreur seul (son texte peut nommer l'hôte ou le rôle).
    detail = type(e).__name__ if os.environ.get('LITEREV_DIAG_PUBLIC') else e
    print(f'  ✗ ERREUR DB : {detail}')
PYEOF
) 2>&1

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  RÉSOLUTION : les chemins pris en charge"
echo "═══════════════════════════════════════════════════════"
echo ""
echo "  Rien n'est changé à la main sur le serveur (ni paquet, ni main tirée) : le déploiement"
echo "  installe le commit testé, aux versions de constraints.txt, construit le frontend,"
echo "  passe les migrations et vérifie /health (docs/ops-runbook.md, sections 6 et 24)."
echo ""
echo "  # 1. Relancer le déploiement : Actions > CI / Deploy (la dernière run de main),"
echo "  #    ou Server command > deploy, ou sur le serveur :"
echo "  bash /opt/literev-api/deploy.sh"
echo ""
echo "  # 2. Revenir à la version d'avant le dernier déploiement :"
echo "  bash /opt/literev-api/deploy.sh --rollback"
echo ""
echo "  # 3. Vérifier que le service est bien démarré"
echo "  systemctl status literev-api"
echo "  curl -s http://localhost:8000/health | head -100"
