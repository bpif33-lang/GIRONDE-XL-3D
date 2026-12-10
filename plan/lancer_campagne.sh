#!/usr/bin/env bash
# Lance l'orchestrateur en arrière-plan et affiche son journal jusqu'à la fin.
#
# Les arguments sont ceux de plan/orchestrateur.py, transmis tels quels.
#   bash plan/lancer_campagne.sh --campagne essai1 --vague 0 --reglages config/calage_essai1.yaml --oui
#
# Avec --oui : l'orchestrateur tourne en arrière-plan (nohup), son journal est écrit dans
#   campagnes/<campagne>/orchestrateur_vague_<k>.log et affiché en direct.
#   L'affichage s'arrête tout seul quand l'orchestrateur a fini et rend la main.
#   Ctrl+C arrête seulement l'affichage : le calcul continue, on peut fermer le terminal.
# Sans --oui (à blanc) ou avec --bilan : l'orchestrateur tourne directement, rien en arrière-plan.

set -uo pipefail

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RACINE"
if [ -x "$RACINE/.venv/bin/python" ]; then PY="$RACINE/.venv/bin/python"; else PY="${PYTHON:-python3}"; fi

# Lecture des arguments utiles ici (les autres passent à l'orchestrateur sans être lus).
CAMPAGNE=""; REGLAGES=""; VAGUE=""; LANCER=0; BILAN=0
args=("$@")
for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[i]}" in
        --campagne) CAMPAGNE="${args[i+1]:-}" ;;
        --reglages) REGLAGES="${args[i+1]:-}" ;;
        --vague)    VAGUE="${args[i+1]:-}" ;;
        --oui)      LANCER=1 ;;
        --bilan)    BILAN=1 ;;
    esac
done

if [ "$LANCER" -eq 0 ] || [ "$BILAN" -eq 1 ]; then
    exec "$PY" plan/orchestrateur.py "$@"
fi

[ -n "$VAGUE" ] || { echo "ERREUR : --vague manquant." >&2; exit 1; }

# Nom de campagne : --campagne, sinon campagne.nom des réglages.
if [ -z "$CAMPAGNE" ]; then
    CAMPAGNE=$("$PY" -c 'import sys; sys.path.insert(0, "plan"); import reglages as rg
r = rg.lire_reglages(sys.argv[1] or rg.REGLAGES_DEFAUT); print(r["campagne"]["nom"] or "")' "$REGLAGES") \
        || { echo "ERREUR : réglages illisibles." >&2; exit 1; }
    [ -n "$CAMPAGNE" ] || { echo "ERREUR : nom de campagne absent (--campagne ou campagne.nom)." >&2; exit 1; }
fi

mkdir -p "campagnes/$CAMPAGNE"
LOG="campagnes/$CAMPAGNE/orchestrateur_vague_${VAGUE}.log"

nohup "$PY" plan/orchestrateur.py "$@" > "$LOG" 2>&1 &
PID=$!

echo "Orchestrateur lancé en arrière-plan (PID $PID)."
echo "Journal : $RACINE/$LOG"
echo "L'affichage s'arrête tout seul à la fin. Ctrl+C l'arrête plus tôt sans arrêter le calcul."
echo "Pour arrêter le calcul lui-même : kill $PID"
echo "------------------------------------------------------------------------"

trap 'echo; echo "Affichage arrêté. L’orchestrateur continue (PID $PID)."
      echo "Reprendre le suivi : tail -f --pid=$PID $RACINE/$LOG"; exit 0' INT

tail -n +1 -f --pid="$PID" "$LOG"
wait "$PID"; CODE=$?

echo "------------------------------------------------------------------------"
if [ "$CODE" -eq 0 ]; then
    echo "Orchestrateur terminé."
else
    echo "Orchestrateur arrêté sur une erreur (code $CODE) : voir le journal ci-dessus."
fi
exit "$CODE"
