"""Lecture des réglages d'une campagne de calage (config/calage.yaml).

Toutes les clés ont une valeur par défaut (DEFAUTS ci-dessous) : une clé absente du
fichier prend cette valeur. Une clé inconnue est refusée, pour qu'une faute de frappe ne
passe pas inaperçue.

    import reglages
    r = reglages.lire_reglages()                 # config/calage.yaml
    r["boucle_ego"]["taille_vague"]              # 8
    print(reglages.resume(r))                    # tableau lisible des réglages
"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import yaml

RACINE = Path(__file__).resolve().parents[1]
REGLAGES_DEFAUT = RACINE / "config" / "calage.yaml"

DEFAUTS: dict = {
    "campagne": {
        "nom": None,                 # dossier campagnes/<nom>/
        "parametres_actifs": None,   # None ou [] : tous les paramètres de parametres.yaml
        "duree_simulee_h": None,     # None : le .cas garde sa durée d'origine
    },
    "sorties": {                     # écrits dans le .cas de chaque cas ; None : valeur du .cas gardée
        "periode_s": None,           # période d'écriture des résultats (s), multiple de TIME STEP
        "debut_sortie_h": None,      # heure simulée de la première écriture (mise en régime non écrite)
        "variables_2d": None,        # VARIABLES FOR 2D GRAPHIC PRINTOUTS, ex. "S"
        "variables_3d": None,        # VARIABLES FOR 3D GRAPHIC PRINTOUTS, ex. "Z"
    },
    # Épisodes simulés pour chaque jeu de paramètres (liste ; None ou [] : un seul épisode,
    # celui du .cas). Chaque épisode : nom, debut, poids, duree_h, mots_cles (voir calage.yaml).
    "episodes": None,
    "plan_initial": {"n": 50, "graine": 1},
    "boucle_ego": {
        "taille_vague": 8,
        "budget_total": 100,
        "graine": 1,
        "methode_vague": "krigeage_credule",
        "n_points_recherche": 16384,
        "distance_min": 0.01,
    },
    "arret": {
        "baisse_min_pct": 2.0,
        "vagues_sans_baisse": 2,
        "ei_min_log": 0.01,
        "j_objectif": 1.0,
    },
    "krigeage": {
        "moteur": "openturns",
        "portee_min": 0.02,
        "portee_max": 20.0,
        "n_departs": 20,
    },
    "echecs": {"traitement": "ecarter"},
    "orchestrateur": {
        "projet_gitlab": None,             # projet GitLab du modèle : numéro ou adresse complète
        "feuille_download_forcing": None,  # feuille où lire le jeton GitLab (None : cherchée toute seule)
        "branche": "main",                 # branche surveillée par le webhook LISOS
        "etude_lisos": None,               # identifiant de l'étude LISOS du modèle
        "commande_lisos": "lisos-download",
        "dossier_telechargement": "~/lisos_downloads",
        "resultat_attendu": "2D",          # fichier qui signale la fin d'un cas : 2D ou 3D
        "intervalle_lancement_s": 60,
        "intervalle_scrutation_s": 10,
        "delai_max_h": 24,
    },
}

CLES_EPISODE = {"nom", "debut", "poids", "duree_h", "mots_cles", "forcages"}

METHODES_VAGUE = ("krigeage_credule",)
MOTEURS = ("openturns", "sklearn")
TRAITEMENTS_ECHECS = ("ecarter", "bloquer")


def fusionner(defauts: dict, lus: dict, chemin: str = "") -> dict:
    """Valeurs lues par-dessus les valeurs par défaut ; refuse les clés inconnues."""
    sortie = copy.deepcopy(defauts)
    for cle, valeur in (lus or {}).items():
        nom = f"{chemin}{cle}"
        if cle not in defauts:
            raise KeyError(f"réglage inconnu : « {nom} ». Réglages possibles ici : "
                           f"{', '.join(chemin + k for k in defauts)}")
        if isinstance(defauts[cle], dict):
            if not isinstance(valeur, dict):
                raise TypeError(f"« {nom} » doit être une section (clés en retrait dessous)")
            sortie[cle] = fusionner(defauts[cle], valeur, nom + ".")
        else:
            sortie[cle] = valeur
    return sortie


def verifier(r: dict) -> None:
    """Contrôles simples de cohérence ; message clair en cas d'erreur."""
    ego, plan, arret, kr = r["boucle_ego"], r["plan_initial"], r["arret"], r["krigeage"]
    if int(plan["n"]) < 2:
        raise ValueError("plan_initial.n doit valoir au moins 2")
    if int(ego["taille_vague"]) < 1:
        raise ValueError("boucle_ego.taille_vague doit valoir au moins 1")
    if not 0 <= float(ego["distance_min"]) < 1:
        raise ValueError("boucle_ego.distance_min doit être entre 0 et 1")
    if int(ego["budget_total"]) < int(plan["n"]):
        raise ValueError(f"boucle_ego.budget_total ({ego['budget_total']}) est inférieur au "
                         f"plan initial ({plan['n']})")
    if ego["methode_vague"] not in METHODES_VAGUE:
        raise ValueError(f"boucle_ego.methode_vague : {ego['methode_vague']!r} inconnue "
                         f"(possibles : {', '.join(METHODES_VAGUE)})")
    if kr["moteur"] not in MOTEURS:
        raise ValueError(f"krigeage.moteur : {kr['moteur']!r} inconnu (possibles : {', '.join(MOTEURS)})")
    if not 0 < float(kr["portee_min"]) < float(kr["portee_max"]):
        raise ValueError("krigeage : il faut 0 < portee_min < portee_max")
    if r["echecs"]["traitement"] not in TRAITEMENTS_ECHECS:
        raise ValueError(f"echecs.traitement : {r['echecs']['traitement']!r} inconnu "
                         f"(possibles : {', '.join(TRAITEMENTS_ECHECS)})")
    o = r["orchestrateur"]
    if str(o["resultat_attendu"]).upper() not in ("2D", "3D"):
        raise ValueError("orchestrateur.resultat_attendu : 2D ou 3D")
    if float(o["intervalle_scrutation_s"]) <= 0 or float(o["intervalle_lancement_s"]) < 0:
        raise ValueError("orchestrateur : intervalles positifs attendus")
    if float(o["delai_max_h"]) <= 0:
        raise ValueError("orchestrateur.delai_max_h doit être positif")
    duree = r["campagne"]["duree_simulee_h"]
    if duree is not None and float(duree) <= 0:
        raise ValueError("campagne.duree_simulee_h doit être positive (ou null)")
    periode = r["sorties"]["periode_s"]
    if periode is not None and float(periode) <= 0:
        raise ValueError("sorties.periode_s doit être positive (ou null)")
    debut = r["sorties"]["debut_sortie_h"]
    episodes(r)                                  # contrôle de la liste des épisodes
    if debut is not None:
        if float(debut) < 0:
            raise ValueError("sorties.debut_sortie_h doit être positive ou nulle (ou null)")
        if duree is not None and float(debut) >= float(duree) and not episodes(r):
            raise ValueError(f"sorties.debut_sortie_h ({debut} h) doit être inférieure à "
                             f"campagne.duree_simulee_h ({duree} h) : rien ne serait écrit")
    for ep in episodes(r):
        duree_ep = ep["duree_h"] if ep["duree_h"] is not None else duree
        if debut is not None and duree_ep is not None and float(debut) >= float(duree_ep):
            raise ValueError(f"épisode {ep['nom']} : sorties.debut_sortie_h ({debut} h) doit être "
                             f"inférieure à sa durée ({duree_ep} h)")
    if int(arret["vagues_sans_baisse"]) < 1:
        raise ValueError("arret.vagues_sans_baisse doit valoir au moins 1")


def episodes(r: dict) -> list[dict]:
    """Épisodes de la campagne, complétés et contrôlés ([] : un seul épisode, celui du .cas).

    Chaque élément : nom, debut (date-heure du début simulé, texte ISO, ex. 2026-03-30T00:00),
    poids (défaut 1), duree_h (défaut : campagne.duree_simulee_h), mots_cles (défaut {}),
    forcages (dossier des fichiers de forçage de la période ; défaut : ceux du dépôt du modèle).
    """
    liste = r.get("episodes") or []
    if not isinstance(liste, list):
        raise TypeError("episodes doit être une liste (lignes commençant par « - »)")
    sortie, noms = [], set()
    for i, ep in enumerate(liste, 1):
        if not isinstance(ep, dict):
            raise TypeError(f"episodes, élément {i} : section attendue (nom, debut, ...)")
        inconnues = set(ep) - CLES_EPISODE
        if inconnues:
            raise KeyError(f"episodes, élément {i} : clé(s) inconnue(s) {sorted(inconnues)} ; "
                           f"possibles : {', '.join(sorted(CLES_EPISODE))}")
        nom = str(ep.get("nom") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]+", nom):
            raise ValueError(f"episodes, élément {i} : nom {nom!r} invalide (lettres, chiffres, tirets ; "
                             "pas d'espace ni de « _ », il entre dans le nom des fichiers)")
        if nom in noms:
            raise ValueError(f"episodes : nom {nom!r} en double")
        noms.add(nom)
        poids = float(ep.get("poids", 1.0) if ep.get("poids") is not None else 1.0)
        if poids <= 0:
            raise ValueError(f"épisode {nom} : poids positif attendu")
        duree = ep.get("duree_h")
        if duree is not None and float(duree) <= 0:
            raise ValueError(f"épisode {nom} : duree_h positive attendue")
        mots = ep.get("mots_cles") or {}
        if not isinstance(mots, dict):
            raise TypeError(f"épisode {nom} : mots_cles doit être une section « MOT-CLÉ: valeur »")
        sortie.append({"nom": nom, "debut": None if ep.get("debut") is None else str(ep["debut"]),
                       "poids": poids, "duree_h": duree, "mots_cles": {str(k): v for k, v in mots.items()},
                       "forcages": None if ep.get("forcages") is None else str(ep["forcages"])})
    return sortie


def lire_reglages(chemin: Path | str | None = REGLAGES_DEFAUT) -> dict:
    """Réglages complets : fichier lu par-dessus les valeurs par défaut.

    chemin=None (ou fichier absent) : valeurs par défaut seules.
    """
    lus = {}
    if chemin is not None and Path(chemin).exists():
        with open(chemin, encoding="utf-8") as f:
            lus = yaml.safe_load(f) or {}
    r = fusionner(DEFAUTS, lus)
    verifier(r)
    return r


def resume(r: dict) -> str:
    """Réglages sous forme de lignes « section.clé : valeur », pour affichage."""
    lignes = []
    for section, valeurs in r.items():
        if not isinstance(valeurs, dict):                 # episodes : une ligne par épisode
            for ep in episodes(r) if section == "episodes" else []:
                lignes.append(f"  {'episodes.' + ep['nom']:<32} début {ep['debut']}, poids {ep['poids']:g}, "
                              f"durée {ep['duree_h'] if ep['duree_h'] is not None else '(campagne)'} h, "
                              f"{len(ep['mots_cles'])} mot(s)-clé(s)")
            continue
        for cle, v in valeurs.items():
            marque = "" if v == DEFAUTS[section][cle] else "   (≠ valeur par défaut)"
            lignes.append(f"  {section + '.' + cle:<32} {v}{marque}")
    return "\n".join(lignes)
