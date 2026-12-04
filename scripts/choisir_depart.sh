#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# choisir_depart.sh : met en place l'etat de depart du calcul TELEMAC-3D.
#
# Le .cas lit toujours le meme fichier (PREVIOUS COMPUTATION FILE = 'etat_depart.slf').
# Ce script copie derriere ce nom :
#   - la reprise de la veille si elle est valide (depart a chaud, double precision) ;
#   - sinon init_gironde.slf (depart de secours, simple precision, ~6 h de mise en route).
# Il ajuste aussi la ligne PREVIOUS COMPUTATION FILE FORMAT du .cas.
#
# Usage (dans le dossier du modele, avant telemac3d.py) :
#   scripts/choisir_depart.sh [reprise]
#     reprise : chemin local ou gs://... (defaut : reprise_veille.slf)
#
# Variables modifiables : CAS, DEPART, SECOURS
# Code retour : 0 = depart a chaud, 2 = depart de secours, 1 = erreur
# ---------------------------------------------------------------------------
set -euo pipefail

CAS="${CAS:-t3d_hydro_R45_waqtel2-gaia_T6_26012023.dat}"
DEPART="${DEPART:-etat_depart.slf}"
SECOURS="${SECOURS:-init_gironde.slf}"
REPRISE="${1:-reprise_veille.slf}"
ICI="$(cd "$(dirname "$0")" && pwd)"

log() { echo "[choisir_depart] $*"; }

[ -f "$CAS" ] || { log "ERREUR : $CAS introuvable"; exit 1; }
[ -f "$SECOURS" ] || { log "ERREUR : fichier de secours $SECOURS introuvable"; exit 1; }

# 1. recuperer la reprise si elle est sur GCP
if [[ "$REPRISE" == gs://* ]]; then
  LOCAL="reprise_veille.slf"
  if gcloud storage cp "$REPRISE" "$LOCAL" >/dev/null 2>&1; then
    REPRISE="$LOCAL"
  else
    log "reprise absente sur GCP : $REPRISE"
    REPRISE=""
  fi
fi

# 2. la reprise est-elle utilisable ?
CHAUD=0
if [ -n "$REPRISE" ] && [ -s "$REPRISE" ]; then
  if command -v python3 >/dev/null 2>&1 && [ -f "$ICI/reprise_chaud.py" ]; then
    # date = ORIGINAL DATE OF TIME du .cas, double precision, pas de NaN, valeurs plausibles
    if python3 "$ICI/reprise_chaud.py" controler --cas "$CAS" --reprise "$REPRISE"; then
      CHAUD=1
    fi
  else
    log "python3 indisponible : controle reduit (fichier present et non vide)"
    CHAUD=1
  fi
else
  log "pas de reprise utilisable (${REPRISE:-aucune})"
fi

# 3. mettre le bon fichier derriere le nom fixe et ajuster le format
if [ "$CHAUD" -eq 1 ]; then
  cp -f "$REPRISE" "$DEPART"
  FORMAT="'SERAFIND'"
  log "DEPART A CHAUD depuis $REPRISE"
  CODE=0
else
  cp -f "$SECOURS" "$DEPART"
  FORMAT="'SERAFIN '"
  log "DEPART DE SECOURS depuis $SECOURS (mise en route d'environ 6 h)"
  CODE=2
fi

if grep -q "^PREVIOUS COMPUTATION FILE FORMAT" "$CAS"; then
  sed -i "s/^PREVIOUS COMPUTATION FILE FORMAT.*/PREVIOUS COMPUTATION FILE FORMAT = ${FORMAT}/" "$CAS"
else
  # ajout juste apres le nom du fichier de depart
  awk -v f="PREVIOUS COMPUTATION FILE FORMAT = ${FORMAT}" -v d="'${DEPART}'" '
    { print }
    !fait && index($0, d) && (index($0, "PREVIOUS COMPUTATION FILE") || prev ~ /^PREVIOUS COMPUTATION FILE *=/) { print f; fait = 1 }
    { prev = $0 }
    END { if (!fait) exit 3 }' "$CAS" > "$CAS.tmp" \
    || { rm -f "$CAS.tmp"; log "ERREUR : '$DEPART' absent de PREVIOUS COMPUTATION FILE dans $CAS"; exit 1; }
  mv "$CAS.tmp" "$CAS"
fi
log "$CAS : PREVIOUS COMPUTATION FILE FORMAT = ${FORMAT}"
exit "$CODE"
