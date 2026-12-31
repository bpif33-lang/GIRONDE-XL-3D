#!/usr/bin/env python3
"""Générateur de plan d'expériences (hypercube latin) pour le calage de Gironde XL.

Lit la fiche des paramètres (config/parametres.yaml) et les réglages de la campagne
(config/calage.yaml), tire un hypercube latin optimisé dans l'espace des paramètres actifs
(les autres restent à leur valeur de référence), et écrit :
  - campagnes/<campagne>/plan.csv      : un jeu de paramètres par simulation (vague 0) ;
  - campagnes/<campagne>/campagne.yaml : référence du modèle, graine, fiche et réglages utilisés ;
  - optionnellement (--modele), un dossier par cas dans campagnes/<campagne>/cas/<id>/ :
      * strche_EGIS_3.f avec les 9 valeurs KF du cas ;
      * le fichier .cas avec les 2 coefficients de marée, des noms de résultat propres au
        cas (gir2d_<campagne>_<cas>.slf, gir3d_...) et la durée simulée (campagne.duree_simulee_h).
Ces cas ne sont pas versionnés ici : ils sont déposés dans le dépôt GitLab du modèle, dont
les commits lancent les simulations (à la main pour l'instant).

Le nom de la campagne, le nombre de cas et la graine viennent de config/calage.yaml ; les
options de la ligne de commande, si on les donne, l'emportent.

Exemples :
  # plan initial (vague 0) et dossiers de cas
  python plan/generer_plan.py --modele /chemin/vers/GIRONDE-XL-3D
  # dossiers de cas d'une vague EGO déjà ajoutée à plan.csv par le notebook interne/boucle_ego
  python plan/generer_plan.py --vague 1 --modele /chemin/vers/GIRONDE-XL-3D
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from scipy.stats import qmc

import reglages as rg

RACINE = Path(__file__).resolve().parents[1]
FICHE_DEFAUT = RACINE / "config" / "parametres.yaml"


# ---------------------------------------------------------------------------
# Fiche des paramètres
# ---------------------------------------------------------------------------
def lire_fiche(chemin: Path) -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f)


def liste_parametres(fiche: dict) -> list[dict]:
    """Paramètres calés, dans l'ordre : groupes de frottement puis marée."""
    return list(fiche["groupes_frottement"]) + list(fiche["maree"])


def parametres_actifs(fiche: dict, actifs: list[str] | None = None) -> list[dict]:
    """Paramètres que l'on fait varier, dans l'ordre de la fiche.

    actifs=None ou [] : tous. Sinon, liste de noms de parametres.yaml.
    """
    params = liste_parametres(fiche)
    if not actifs:
        return params
    connus = [p["nom"] for p in params]
    inconnus = [a for a in actifs if a not in connus]
    if inconnus:
        raise ValueError(f"paramètres actifs inconnus : {inconnus} (possibles : {connus})")
    return [p for p in params if p["nom"] in actifs]


def vers_unitaire(valeurs: np.ndarray, params: list[dict]) -> np.ndarray:
    """Valeurs des paramètres -> [0, 1] (0 = borne basse, 1 = borne haute)."""
    bas = np.array([p["bornes"][0] for p in params], dtype=float)
    haut = np.array([p["bornes"][1] for p in params], dtype=float)
    return (np.asarray(valeurs, dtype=float) - bas) / (haut - bas)


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------
def tirer_hypercube(d: int, n: int, graine: int) -> np.ndarray:
    """Hypercube latin dans [0, 1]^d, optimisé pour la discrépance (random-cd)."""
    lhs = qmc.LatinHypercube(d=d, optimization="random-cd", seed=graine)
    return lhs.random(n)


def mettre_a_echelle(u: np.ndarray, params: list[dict]) -> np.ndarray:
    bas = np.array([p["bornes"][0] for p in params], dtype=float)
    haut = np.array([p["bornes"][1] for p in params], dtype=float)
    return bas + u * (haut - bas)


def valeurs_kf(ligne: pd.Series, fiche: dict) -> dict[str, float]:
    """Rugosités ks (m) des 9 zones du Fortran pour un jeu de paramètres."""
    ks = {z: float(v["ks_actuel"]) for z, v in fiche["zones_fortran"].items()}
    for g in fiche["groupes_frottement"]:
        x = float(ligne[g["nom"]])
        for z in g["zones"]:
            if g["type"] == "valeur":
                ks[z] = 10.0 ** x
            elif g["type"] == "multiplicateur":
                ks[z] = float(fiche["zones_fortran"][z]["ks_actuel"]) * 10.0 ** x
            else:
                raise ValueError(f"type de groupe inconnu : {g['type']}")
    return ks


def nom_cas(vague: int, i: int) -> str:
    """Nom de la i-ième combinaison d'un lot. La vague 0 est le lot 1 : lot1_c001, lot1_c002..."""
    return f"lot{vague + 1}_c{i:03d}"


def lignes_plan(x_actifs: np.ndarray, fiche: dict, actifs: list[str] | None,
                vague: int, noms: list[str] | None = None) -> pd.DataFrame:
    """Lignes de plan.csv pour des valeurs des paramètres actifs (une ligne par cas).

    Les paramètres inactifs prennent leur valeur de référence ; les 9 valeurs KF sont
    calculées ; les cas sont nommés lot1_c001, lot1_c002... (voir nom_cas), ou selon noms.
    """
    params = liste_parametres(fiche)
    act = parametres_actifs(fiche, actifs)
    x_actifs = np.atleast_2d(np.asarray(x_actifs, dtype=float))
    plan = pd.DataFrame({p["nom"]: np.full(len(x_actifs), float(p["reference"])) for p in params})
    for j, p in enumerate(act):
        plan[p["nom"]] = x_actifs[:, j]
    kf = pd.DataFrame([valeurs_kf(r, fiche) for _, r in plan.iterrows()])
    plan = pd.concat([plan, kf], axis=1)
    plan.insert(0, "vague", vague)
    plan.insert(0, "cas", noms or [nom_cas(vague, i + 1) for i in range(len(plan))])
    return plan


def construire_plan(fiche: dict, n: int, graine: int, vague: int = 0,
                    actifs: list[str] | None = None) -> pd.DataFrame:
    """Plan initial : hypercube latin sur les paramètres actifs (tous par défaut)."""
    act = parametres_actifs(fiche, actifs)
    x = mettre_a_echelle(tirer_hypercube(len(act), n, graine), act)
    return lignes_plan(x, fiche, actifs, vague)


def controler_plan(plan: pd.DataFrame, fiche: dict, actifs: list[str] | None = None) -> str:
    """Contrôles simples : bornes, une valeur par strate, distance minimale.

    Les paramètres inactifs doivent rester à leur valeur de référence.
    """
    params = parametres_actifs(fiche, actifs)
    noms = [p["nom"] for p in params]
    fixes = [p for p in liste_parametres(fiche) if p["nom"] not in noms]
    for p in fixes:
        assert np.allclose(plan[p["nom"]], float(p["reference"])), f"{p['nom']} devrait rester fixé"
    n = len(plan)
    lignes = []
    for p in params:
        v = plan[p["nom"]].to_numpy()
        b0, b1 = p["bornes"]
        assert v.min() >= b0 and v.max() <= b1, f"{p['nom']} hors bornes"
        strates = np.floor((v - b0) / (b1 - b0) * n).clip(0, n - 1)
        assert len(np.unique(strates)) == n, f"{p['nom']} : strates non couvertes"
        lignes.append(f"  {p['nom']:<26} [{v.min():8.3f} ; {v.max():8.3f}]  bornes [{b0} ; {b1}]")
    u = np.column_stack([(plan[p["nom"]] - p["bornes"][0]) / (p["bornes"][1] - p["bornes"][0])
                         for p in params])
    dist = np.sqrt(((u[:, None, :] - u[None, :, :]) ** 2).sum(-1))
    dmin = dist[np.triu_indices(n, 1)].min()
    disc = qmc.discrepancy(u, method="CD")
    entete = (f"{n} cas, {len(noms)} paramètres actifs ; une valeur par strate pour chaque paramètre ; "
              f"distance minimale normalisée {dmin:.3f} ; discrépance centrée {disc:.4f}")
    lignes += [f"  {p['nom']:<26} fixé à la référence {p['reference']}" for p in fixes]
    return "\n".join([entete] + lignes)


# ---------------------------------------------------------------------------
# Écriture des cas TELEMAC
# ---------------------------------------------------------------------------
def ecrire_fortran(source: str, ks: dict[str, float]) -> str:
    """Remplace les affectations KFi=... du Fortran par les valeurs du cas."""
    sortie = source
    for z, v in ks.items():
        motif = re.compile(rf"^(\s*{z}\s*=\s*)[^\s!]+", re.MULTILINE)
        valeur = f"{v:.6E}".replace("E", "D")  # constante double précision
        sortie, nb = motif.subn(lambda m: m.group(1) + valeur, sortie)
        if nb != 1:
            raise ValueError(f"{z} : {nb} affectations trouvées au lieu d'une")
    return sortie


def ecrire_duree(source: str, duree_h: float) -> str:
    """Fixe la durée simulée du .cas : NUMBER OF TIME STEPS = durée / TIME STEP.

    Si le .cas utilise le mot-clé DURATION, c'est lui qui est modifié (en secondes).
    """
    secondes = float(duree_h) * 3600.0
    motif_duree = re.compile(r"^(DURATION\s*[=:]\s*)\S+", re.MULTILINE)
    if motif_duree.search(source):
        return motif_duree.sub(lambda m: m.group(1) + f"{secondes:.1f}", source, count=1)
    pas = re.search(r"^TIME STEP\s*[=:]\s*([0-9.eEdD+-]+)", source, re.MULTILINE)
    if not pas:
        raise ValueError("TIME STEP introuvable dans le .cas : impossible de fixer la durée")
    dt_s = float(pas.group(1).lower().replace("d", "e"))
    n_pas = round(secondes / dt_s)
    if abs(n_pas * dt_s - secondes) > 1e-6 * secondes:
        print(f"ATTENTION : {duree_h} h n'est pas un multiple du pas de temps ({dt_s} s) ; "
              f"durée réelle {n_pas * dt_s / 3600:.4g} h")
    motif = re.compile(r"^(NUMBER OF TIME STEPS\s*[=:]\s*)\S+", re.MULTILINE)
    sortie, nb = motif.subn(lambda m: m.group(1) + str(n_pas), source)
    if nb != 1:
        raise ValueError(f"NUMBER OF TIME STEPS : {nb} occurrences au lieu d'une")
    return sortie


def pas_de_temps(source: str) -> float:
    """TIME STEP du .cas, en secondes."""
    pas = re.search(r"^TIME STEP\s*[=:]\s*([0-9.eEdD+-]+)", source, re.MULTILINE)
    if not pas:
        raise ValueError("TIME STEP introuvable dans le .cas")
    return float(pas.group(1).lower().replace("d", "e"))


def remplacer_mot_cle(source: str, mot_cle: str, valeur: str) -> str:
    """Remplace la valeur d'un mot-clé du .cas (commentaire de fin de ligne compris).

    La valeur peut être sur la même ligne que le mot-clé ou sur la ligne suivante.
    """
    motif = re.compile(rf"^({re.escape(mot_cle)}[ \t]*[=:]\s*)[^\n]*$", re.MULTILINE)
    sortie, nb = motif.subn(lambda m: m.group(1) + valeur, source)
    if nb != 1:
        raise ValueError(f"{mot_cle} : {nb} occurrences au lieu d'une dans le .cas")
    return sortie


def ecrire_sorties(source: str, sorties: dict | None) -> str:
    """Période d'écriture des résultats et variables des fichiers 2D et 3D (section sorties
    des réglages). Une valeur absente ou null laisse le .cas tel quel.

    Avec TELEMAC-3D, GRAPHIC PRINTOUT PERIOD et NUMBER OF FIRST TIME STEP FOR GRAPHIC PRINTOUTS
    (en nombre de pas) valent pour les deux fichiers.
    """
    sorties = sorties or {}
    sortie = source
    if sorties.get("periode_s") is not None:
        dt_s = pas_de_temps(source)
        n = round(float(sorties["periode_s"]) / dt_s)
        if n < 1 or abs(n * dt_s - float(sorties["periode_s"])) > 1e-6 * dt_s:
            raise ValueError(f"sorties.periode_s ({sorties['periode_s']} s) doit être un multiple "
                             f"du pas de temps du .cas ({dt_s:g} s)")
        sortie = remplacer_mot_cle(sortie, "GRAPHIC PRINTOUT PERIOD", str(n))
    if sorties.get("debut_sortie_h") is not None:
        n0 = round(float(sorties["debut_sortie_h"]) * 3600.0 / pas_de_temps(source))
        cle = "NUMBER OF FIRST TIME STEP FOR GRAPHIC PRINTOUTS"
        if re.search(rf"^{cle}\s*[=:]", sortie, re.MULTILINE):
            sortie = remplacer_mot_cle(sortie, cle, str(n0))
        else:                       # absent du .cas : ajouté juste après GRAPHIC PRINTOUT PERIOD
            motif = re.compile(r"^(GRAPHIC PRINTOUT PERIOD\s*[=:].*)$", re.MULTILINE)
            sortie, nb = motif.subn(lambda m: f"{m.group(1)}\n{cle} = {n0}", sortie)
            if nb != 1:
                raise ValueError("GRAPHIC PRINTOUT PERIOD introuvable : impossible d'ajouter "
                                 "le premier pas d'écriture")
    for dim in ("2d", "3d"):
        v = sorties.get(f"variables_{dim}")
        if v is not None:
            v = ",".join(v) if isinstance(v, (list, tuple)) else str(v).replace(" ", "")
            sortie = remplacer_mot_cle(sortie, f"VARIABLES FOR {dim.upper()} GRAPHIC PRINTOUTS", v)
    return sortie


def nom_simulation(cas: str, episode: str | None = None) -> str:
    """Identifiant d'une simulation : le cas (jeu de paramètres), suivi de l'épisode s'il y en a."""
    return f"{cas}_{episode}" if episode else str(cas)


def ecrire_mots_cles(source: str, mots_cles: dict | None) -> str:
    """Valeurs propres à un épisode (dates, fichiers de forçage, état initial...).

    Les valeurs sont écrites telles quelles : un nom de fichier garde ses apostrophes, ex.
    "'debits_2026-03.liq'". Le mot-clé doit exister une fois dans le .cas.
    """
    sortie = source
    for cle, valeur in (mots_cles or {}).items():
        if isinstance(valeur, (list, tuple)):
            valeur = ";".join(str(v) for v in valeur)
        sortie = remplacer_mot_cle(sortie, cle, str(valeur))
    return sortie


def etiquette_cas(cas: str, campagne: str | None = None) -> str:
    """Identifiant d'un cas dans les noms de fichiers : <campagne>_<cas>, ou <cas> seul.

    Le nom de la campagne évite de confondre, dans l'étude LISOS qui garde tous les jobs,
    le cas lot1_c001 d'une campagne avec celui d'une autre.
    """
    return f"{campagne}_{cas}" if campagne else str(cas)


def nom_resultat(cas: str, campagne: str | None = None, dim: str = "2D") -> str:
    """Nom du fichier résultat TELEMAC d'un cas, tel qu'écrit dans le .cas."""
    return f"gir{dim.lower()}_{etiquette_cas(cas, campagne)}.slf"


def ecrire_cas(source: str, ligne: pd.Series, fiche: dict, duree_h: float | None = None,
               campagne: str | None = None, sorties: dict | None = None,
               mots_cles: dict | None = None) -> str:
    """Met à jour les coefficients de marée, les noms des fichiers de résultats
    (gir2d_<campagne>_<cas>.slf, gir3d_...), si duree_h est donnée la durée simulée et,
    si sorties est donné, la période et les variables écrites (voir ecrire_sorties)."""
    sortie = source if duree_h is None else ecrire_duree(source, duree_h)
    sortie = ecrire_sorties(sortie, sorties)
    sortie = ecrire_mots_cles(sortie, mots_cles)
    for p in fiche["maree"]:
        motif = re.compile(rf"^({re.escape(p['mot_cle'])}\s*[=:]\s*)\S+.*$", re.MULTILINE)
        sortie, nb = motif.subn(lambda m: m.group(1) + f"{float(ligne[p['nom']]):.4f}", sortie)
        if nb != 1:
            raise ValueError(f"{p['mot_cle']} : {nb} occurrences au lieu d'une")
    for dim in ("3D", "2D"):
        motif = re.compile(rf"^({dim} RESULT FILE\s*[=:]\s*)'[^']*'", re.MULTILINE)
        nom = nom_resultat(ligne["cas"], campagne, dim)
        sortie, nb = motif.subn(lambda m: m.group(1) + f"'{nom}'", sortie)
        if nb != 1:
            raise ValueError(f"{dim} RESULT FILE : {nb} occurrences au lieu d'une")
    return sortie


def ecrire_dossiers_cas(plan: pd.DataFrame, fiche: dict, modele: Path, dossier: Path,
                        duree_h: float | None = None, campagne: str | None = None,
                        sorties: dict | None = None, episodes: list[dict] | None = None) -> list[str]:
    """Écrit un dossier par simulation (jeu de paramètres × épisode) ; renvoie leurs noms."""
    cas_src = (modele / fiche["modele"]["fichier_cas"]).read_text(encoding="latin-1")
    f_src = (modele / fiche["modele"]["sous_programme_frottement"]).read_text(encoding="latin-1")
    zones = list(fiche["zones_fortran"])
    simulations = []
    for _, ligne in plan.iterrows():
        ks = {z: float(ligne[z]) for z in zones}
        fortran = ecrire_fortran(f_src, ks)
        for ep in episodes or [None]:
            nom = nom_simulation(ligne["cas"], ep["nom"] if ep else None)
            d = dossier / nom
            d.mkdir(parents=True, exist_ok=True)
            (d / Path(fiche["modele"]["sous_programme_frottement"]).name).write_text(fortran, encoding="latin-1")
            duree = ep["duree_h"] if ep and ep["duree_h"] is not None else duree_h
            l_sim = ligne.copy()
            l_sim["cas"] = nom                       # nom des fichiers résultats propre à la simulation
            (d / fiche["modele"]["fichier_cas"]).write_text(
                ecrire_cas(cas_src, l_sim, fiche, duree, campagne, sorties, ep["mots_cles"] if ep else None),
                encoding="latin-1")
            if ep and ep.get("forcages"):            # forçages propres à la période, envoyés avec le cas
                for f in fichiers_forcage(cas_src):
                    shutil.copyfile(Path(ep["forcages"]).expanduser() / f, d / f)
            simulations.append(nom)
    return simulations


def fichiers_forcage(source_cas: str) -> list[str]:
    """Noms des fichiers de forçage cités par le .cas : frontières liquides et atmosphère."""
    noms = []
    for cle in ("LIQUID BOUNDARIES FILE", "ASCII ATMOSPHERIC DATA FILE"):
        m = re.search(rf"^{cle}\s*[=:]\s*'([^']+)'", source_cas, re.MULTILINE)
        if m:
            noms.append(m.group(1).strip())
    return noms


def commit_modele(modele: Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(modele), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT,
                    help="fichier de réglages (défaut config/calage.yaml)")
    ap.add_argument("--campagne", help="nom du dossier (défaut : campagne.nom des réglages)")
    ap.add_argument("--n", type=int, help="nombre de cas du plan initial (défaut : plan_initial.n)")
    ap.add_argument("--graine", type=int, help="graine aléatoire (défaut : plan_initial.graine)")
    ap.add_argument("--vague", type=int,
                    help="écrit seulement les dossiers de cas de cette vague, lue dans plan.csv")
    ap.add_argument("--ecraser", action="store_true",
                    help="autorise à remplacer un plan.csv qui contient déjà des vagues EGO")
    ap.add_argument("--fiche", type=Path, default=FICHE_DEFAUT)
    ap.add_argument("--modele", type=Path, help="copie locale du dépôt du modèle (écrit les cas)")
    args = ap.parse_args()

    r = rg.lire_reglages(args.reglages)
    campagne = args.campagne or r["campagne"]["nom"]
    if not campagne:
        ap.error("nom de campagne absent : --campagne ou campagne.nom dans les réglages")
    n = args.n if args.n is not None else int(r["plan_initial"]["n"])
    graine = args.graine if args.graine is not None else int(r["plan_initial"]["graine"])
    r["campagne"]["nom"], r["plan_initial"]["n"], r["plan_initial"]["graine"] = campagne, n, graine
    actifs = r["campagne"]["parametres_actifs"]
    duree_h = r["campagne"]["duree_simulee_h"]
    fiche = lire_fiche(args.fiche)
    dossier = RACINE / "campagnes" / campagne

    if args.vague is not None:                       # dossiers de cas d'une vague existante
        if not args.modele:
            ap.error("--vague demande --modele (copie locale du dépôt du modèle)")
        plan = pd.read_csv(dossier / "plan.csv")
        vague = plan[plan["vague"] == args.vague]
        if vague.empty:
            ap.error(f"aucun cas de la vague {args.vague} dans {dossier / 'plan.csv'}")
        ecrire_dossiers_cas(vague, fiche, args.modele, dossier / "cas", duree_h, campagne,
                            r["sorties"], rg.episodes(r))
        print(f"{len(vague)} jeux de paramètres (vague {args.vague}) écrits dans {dossier / 'cas'}")
        return

    if (dossier / "plan.csv").exists() and not args.ecraser:
        ancien = pd.read_csv(dossier / "plan.csv")
        if (ancien["vague"] > 0).any():
            ap.error(f"{dossier / 'plan.csv'} contient déjà des vagues EGO : "
                     "--ecraser pour le remplacer quand même")

    plan = construire_plan(fiche, n, graine, actifs=actifs)
    print(controler_plan(plan, fiche, actifs))

    dossier.mkdir(parents=True, exist_ok=True)
    plan.to_csv(dossier / "plan.csv", index=False, float_format="%.6g")

    commit = commit_modele(args.modele) if args.modele else None
    if commit and commit != fiche["modele"]["commit"]:
        print(f"ATTENTION : le modèle local est au commit {commit}, "
              f"la fiche a été établie sur {fiche['modele']['commit']}.")
    meta = {
        "campagne": campagne,
        "cree_le": dt.date.today().isoformat(),
        "modele": {**fiche["modele"], "commit_utilise": commit or "non renseigné"},
        "fiche": str(args.fiche.relative_to(RACINE)) if args.fiche.is_relative_to(RACINE) else str(args.fiche),
        "plan": {"methode": "hypercube latin optimisé (scipy qmc, random-cd)",
                 "n": n, "graine": graine},
        "reglages": r,
    }
    with open(dossier / "campagne.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(meta, f, allow_unicode=True, sort_keys=False)

    if args.modele:
        sims = ecrire_dossiers_cas(plan, fiche, args.modele, dossier / "cas", duree_h, campagne,
                            r["sorties"], rg.episodes(r))
        print(f"{len(sims)} dossiers de simulation écrits dans {dossier / 'cas'} "
              f"({n} jeux de paramètres × {max(1, len(rg.episodes(r)))} épisode(s))")
    print(f"Plan écrit dans {dossier / 'plan.csv'}")


if __name__ == "__main__":
    main()
