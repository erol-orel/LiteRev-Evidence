#!/bin/bash
# ═══════════════════════════════════════════════════════════════════════
# Script de correction 502 - LiteRev API
# Exécuter sur app-01 avec : sudo bash fix_502.sh --yes
# ═══════════════════════════════════════════════════════════════════════
# Passe par le chemin normal, deploy.sh, et par lui seul : les dépendances aux versions de
# constraints.txt (jamais un `pip install` sans -c constraints.txt, qui tirait les dernières
# versions dans le venv de production), le frontend, les migrations, le redémarrage, /health
# attendu, et le retour à la version d'avant si l'API ne revient pas.
# Le redémarrage coupe les recherches et les pipelines en cours : sans --yes, le script dit
# ce qu'il ferait et s'arrête.
VENV="/opt/literev-api/.venv"
API_DIR="/opt/literev-api"

echo "═══════════════════════════════════════════════════════"
echo "  CORRECTION 502 - LiteRev API"
echo "═══════════════════════════════════════════════════════"

echo ""
echo "1. Test de démarrage de main.py (import seulement, venv de l'API) :"
cd "$API_DIR" || exit 1
"$VENV/bin/python3" - 2>&1 << 'PYEOF'
import sys
sys.path.insert(0, '.')
try:
    import main
    print("  ✓ main.py importé sans erreur")
except Exception as e:
    print(f"  ✗ ERREUR : {e}")
    import traceback
    traceback.print_exc()
PYEOF

echo ""
if [ "${1:-}" != "--yes" ]; then
  echo "2. Redéploiement par deploy.sh : NON lancé."
  echo "  Il réinstalle les dépendances aux versions de constraints.txt, reconstruit le"
  echo "  frontend, redémarre l'API (ce qui coupe les recherches et pipelines en cours),"
  echo "  attend /health et revient à la version d'avant si l'API ne revient pas."
  echo "  Pour le lancer : sudo bash $API_DIR/fix_502.sh --yes"
  echo "  Pour revenir à la version d'avant le dernier déploiement : bash $API_DIR/deploy.sh --rollback"
  exit 0
fi

echo "2. Redéploiement par le chemin normal (deploy.sh) :"
bash "$API_DIR/deploy.sh"
rc=$?

echo ""
echo "3. Logs récents du service :"
journalctl -u literev-api --no-pager -n 40 --since "3 minutes ago"

echo ""
echo "═══════════════════════════════════════════════════════"
echo "  TERMINÉ (deploy.sh : code $rc)"
echo "═══════════════════════════════════════════════════════"
exit "$rc"
