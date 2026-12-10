#!/usr/bin/env bash
# Installe les outils de calage de Gironde XL (branche « calage » de GIRONDE-XL-3D)
# sur un serveur Jupyter, et les rend disponibles dans un noyau Jupyter dédié.
#
# Ce que fait le script :
#   1. récupère la branche calage (clone la première fois, mise à jour ensuite) ;
#   2. crée un environnement Python isolé (.venv) dans le dossier du dépôt ;
#   3. installe les bibliothèques (numpy, pandas, pyyaml, scipy, scikit-learn, openturns) ;
#   4. rend les modules generer_plan, reglages, metamodele, critere et ego importables directement ;
#   5. ajoute le noyau Jupyter « Calage Gironde XL » ;
#   6. lance l'essai sur la campagne fictive (sans TELEMAC) : krigeage, puis boucle EGO.
#
# Utilisation :
#   bash installer_calage.sh                      # installe dans ~/calage-gironde
#   bash installer_calage.sh /chemin/du/dossier   # installe ailleurs
# Relancer le script met à jour le code et les bibliothèques ; rien n'est effacé.

set -euo pipefail

DEPOT="https://github.com/bpif33-lang/GIRONDE-XL-3D.git"
BRANCHE="calage"
DOSSIER="${1:-$HOME/calage-gironde}"
PYTHON="${PYTHON:-python3}"
NOM_NOYAU="calage-gironde"
TITRE_NOYAU="Calage Gironde XL"

etape() { printf '\n==> %s\n' "$*"; }
echec() { printf '\nERREUR : %s\n' "$*" >&2; exit 1; }

command -v git >/dev/null || echec "git n'est pas installé sur ce serveur."
command -v "$PYTHON" >/dev/null || echec "$PYTHON introuvable (choisis-en un autre : PYTHON=python3.11 bash $0)."

# 1. Code -------------------------------------------------------------------
if [ -d "$DOSSIER/.git" ]; then
    etape "Mise à jour de la branche $BRANCHE dans $DOSSIER"
    git -C "$DOSSIER" fetch origin "$BRANCHE"
    git -C "$DOSSIER" checkout "$BRANCHE"
    git -C "$DOSSIER" pull --ff-only origin "$BRANCHE"
elif [ -e "$DOSSIER" ] && [ -n "$(ls -A "$DOSSIER" 2>/dev/null)" ]; then
    echec "$DOSSIER existe déjà et n'est pas un dépôt git. Choisis un autre dossier."
else
    etape "Récupération de la branche $BRANCHE dans $DOSSIER"
    git clone -b "$BRANCHE" "$DEPOT" "$DOSSIER"
fi
cd "$DOSSIER"
echo "Version : $(git log -1 --format='%h %s')"

# 2. Environnement Python ---------------------------------------------------
VENV="$DOSSIER/.venv"
if [ ! -x "$VENV/bin/python" ]; then
    etape "Création de l'environnement Python dans $VENV"
    "$PYTHON" -m venv "$VENV" || echec "impossible de créer l'environnement (paquet python3-venv manquant ?)."
fi
PY="$VENV/bin/python"
"$PY" -m pip install --quiet --upgrade pip

# 3. Bibliothèques ----------------------------------------------------------
etape "Installation des bibliothèques"
"$PY" -m pip install --quiet numpy pandas pyyaml scipy scikit-learn matplotlib ipykernel

MOTEUR="openturns"
if ! "$PY" -m pip install --quiet openturns; then
    MOTEUR="sklearn"
    echo "ATTENTION : OpenTURNS n'a pas pu être installé avec pip."
    echo "            Le moteur de secours « sklearn » reste utilisable."
    echo "            Avec conda : conda install -c conda-forge openturns"
fi

# 4. Modules importables sans toucher sys.path --------------------------------
etape "Ajout des dossiers plan/ et notebooks/ au chemin de Python"
SITE=$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')
printf '%s\n%s\n' "$DOSSIER/plan" "$DOSSIER/notebooks" > "$SITE/calage_gironde.pth"
"$PY" -c 'import generer_plan, reglages, metamodele, critere, ego' || echec "les modules de calage ne s'importent pas."

# 5. Noyau Jupyter ------------------------------------------------------------
etape "Ajout du noyau Jupyter « $TITRE_NOYAU »"
"$PY" -m ipykernel install --user --name "$NOM_NOYAU" --display-name "$TITRE_NOYAU"

# 6. Essai --------------------------------------------------------------------
etape "Essai sur la campagne fictive (moteur $MOTEUR, sans TELEMAC)"
"$PY" -W ignore notebooks/essai_campagne_fictive.py --moteur "$MOTEUR"
etape "Essai de la boucle EGO sur la campagne fictive (réglages de config/calage.yaml)"
"$PY" -W ignore notebooks/essai_campagne_fictive.py --boucle --moteur "$MOTEUR"

echo
echo "Installation terminée."
echo "  - Code          : $DOSSIER (branche $BRANCHE)"
echo "  - Moteur        : $MOTEUR"
echo "  - Dans Jupyter  : choisis le noyau « $TITRE_NOYAU » (recharge la page si besoin), puis :"
echo "        import generer_plan as gp, metamodele as mm, critere"
echo "  - Mise à jour   : relance ce script."
