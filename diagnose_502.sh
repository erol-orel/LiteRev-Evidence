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

echo ""
echo "6. Vérification syntaxe main.py :"
python3 -m py_compile /opt/literev-api/main.py && echo "  ✓ Syntaxe OK" || echo "  ✗ ERREUR DE SYNTAXE"

echo ""
echo "7. Vérification syntaxe gesica_scenario_enriched_metadata.py :"
python3 -m py_compile /opt/literev-api/gesica_scenario_enriched_metadata.py && echo "  ✓ Syntaxe OK" || echo "  ✗ ERREUR DE SYNTAXE"

echo ""
echo "8. Test import des dépendances critiques :"
python3 -c "import fastapi; print('  ✓ fastapi OK')" 2>&1
python3 -c "import sqlalchemy; print('  ✓ sqlalchemy OK')" 2>&1
python3 -c "import openai; print('  ✓ openai OK')" 2>&1
python3 -c "import sklearn; print('  ✓ sklearn OK')" 2>&1
python3 -c "import umap; print('  ✓ umap-learn OK')" 2>&1 || echo "  ✗ umap-learn manquant - installer avec: pip3 install umap-learn"
python3 -c "import hdbscan; print('  ✓ hdbscan OK')" 2>&1 || echo "  ✗ hdbscan manquant - installer avec: pip3 install hdbscan"

echo ""
echo "9. Connexion à la base de données :"
python3 -c "
from sqlalchemy import create_engine, text
try:
    import os
    db_url = os.environ.get('DB_URL') or os.environ.get('DATABASE_URL')
    if not db_url:
        raise RuntimeError('DB_URL non défini')
    engine = create_engine(db_url)
    with engine.connect() as conn:
        result = conn.execute(text('SELECT COUNT(*) FROM literature_document'))
        print(f'  ✓ DB OK - {result.scalar()} documents')
except Exception as e:
    print(f'  ✗ ERREUR DB : {e}')
" 2>&1

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  RÉSOLUTION : Exécuter les commandes suivantes :"
echo "═══════════════════════════════════════════════════════"
echo ""
echo "  # 1. Installer les dépendances (source de vérité : requirements.txt)"
echo "  pip3 install -r /opt/literev-api/requirements.txt"
echo ""
echo "  # 2. Mettre à jour le code"
echo "  cd /opt/literev-api && git pull origin main"
echo ""
echo "  # 3. Redémarrer le service"
echo "  systemctl restart literev-api"
echo ""
echo "  # 4. Vérifier que le service est bien démarré"
echo "  systemctl status literev-api"
echo "  curl -s http://localhost:8000/gesica/scenarios | head -100"
