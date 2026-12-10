#!/usr/bin/env python3
"""Générateur de plan d'expériences (hypercube latin) pour le calage de Gironde XL.

Lit la fiche des paramètres (config/parametres.yaml), tire un hypercube latin optimisé
dans l'espace des paramètres, et écrit :
  - campagnes/<campagne>/plan.csv      : un jeu de paramètres par simulation ;
  - campagnes/<campagne>/campagne.yaml : référence du modèle, graine, fiche utilisée ;
  - optionnellement (--modele), un dossier par cas dans campagnes/<campagne>/cas/<id>/ :
      * strche_EGIS_3.f avec les 9 valeurs KF du cas ;
      * le fichier .cas avec les 2 coefficients de marée et des noms de résultat propres.
Ces cas ne sont pas versionnés ici : le script de séquencement les place dans le dépôt
GitLab du modèle et fait les commits qui lancent les simulations.

Exemple :
  python plan/generer_plan.py --campagne 2027-01-15_frottement-5g --n 50 --graine 1 \\
      --modele /chemin/vers/GIRONDE-XL-3D
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from scipy.stats import qmc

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


def construire_plan(fiche: dict, n: int, graine: int, vague: int = 0) -> pd.DataFrame:
    params = liste_parametres(fiche)
    x = mettre_a_echelle(tirer_hypercube(len(params), n, graine), params)
    plan = pd.DataFrame(x, columns=[p["nom"] for p in params])
    kf = pd.DataFrame([valeurs_kf(r, fiche) for _, r in plan.iterrows()])
    plan = pd.concat([plan, kf], axis=1)
    plan.insert(0, "vague", vague)
    plan.insert(0, "cas", [f"v{vague}_c{i + 1:03d}" for i in range(n)])
    return plan


def controler_plan(plan: pd.DataFrame, fiche: dict) -> str:
    """Contrôles simples : bornes, une valeur par strate, distance minimale."""
    params = liste_parametres(fiche)
    noms = [p["nom"] for p in params]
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
    entete = (f"{n} cas, {len(noms)} paramètres ; une valeur par strate pour chaque paramètre ; "
              f"distance minimale normalisée {dmin:.3f} ; discrépance centrée {disc:.4f}")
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


def ecrire_cas(source: str, ligne: pd.Series, fiche: dict) -> str:
    """Met à jour les coefficients de marée et les noms des fichiers de résultats."""
    sortie = source
    for p in fiche["maree"]:
        motif = re.compile(rf"^({re.escape(p['mot_cle'])}\s*[=:]\s*)\S+.*$", re.MULTILINE)
        sortie, nb = motif.subn(lambda m: m.group(1) + f"{float(ligne[p['nom']]):.4f}", sortie)
        if nb != 1:
            raise ValueError(f"{p['mot_cle']} : {nb} occurrences au lieu d'une")
    for dim in ("3D", "2D"):
        motif = re.compile(rf"^({dim} RESULT FILE\s*[=:]\s*)'[^']*'", re.MULTILINE)
        nom = f"gir{dim.lower()}_{ligne['cas']}.slf"
        sortie, nb = motif.subn(lambda m: m.group(1) + f"'{nom}'", sortie)
        if nb != 1:
            raise ValueError(f"{dim} RESULT FILE : {nb} occurrences au lieu d'une")
    return sortie


def ecrire_dossiers_cas(plan: pd.DataFrame, fiche: dict, modele: Path, dossier: Path) -> None:
    cas_src = (modele / fiche["modele"]["fichier_cas"]).read_text(encoding="latin-1")
    f_src = (modele / fiche["modele"]["sous_programme_frottement"]).read_text(encoding="latin-1")
    zones = list(fiche["zones_fortran"])
    for _, ligne in plan.iterrows():
        d = dossier / ligne["cas"]
        d.mkdir(parents=True, exist_ok=True)
        ks = {z: float(ligne[z]) for z in zones}
        (d / Path(fiche["modele"]["sous_programme_frottement"]).name).write_text(
            ecrire_fortran(f_src, ks), encoding="latin-1")
        (d / fiche["modele"]["fichier_cas"]).write_text(
            ecrire_cas(cas_src, ligne, fiche), encoding="latin-1")


def commit_modele(modele: Path) -> str | None:
    try:
        return subprocess.run(["git", "-C", str(modele), "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--campagne", required=True, help="nom du dossier, ex. 2027-01-15_frottement-5g")
    ap.add_argument("--n", type=int, default=50, help="nombre de simulations (défaut 50)")
    ap.add_argument("--graine", type=int, default=1, help="graine aléatoire (reproductibilité)")
    ap.add_argument("--fiche", type=Path, default=FICHE_DEFAUT)
    ap.add_argument("--modele", type=Path, help="copie locale du dépôt du modèle (écrit les cas)")
    args = ap.parse_args()

    fiche = lire_fiche(args.fiche)
    plan = construire_plan(fiche, args.n, args.graine)
    print(controler_plan(plan, fiche))

    dossier = RACINE / "campagnes" / args.campagne
    dossier.mkdir(parents=True, exist_ok=True)
    plan.to_csv(dossier / "plan.csv", index=False, float_format="%.6g")

    commit = commit_modele(args.modele) if args.modele else None
    if commit and commit != fiche["modele"]["commit"]:
        print(f"ATTENTION : le modèle local est au commit {commit}, "
              f"la fiche a été établie sur {fiche['modele']['commit']}.")
    meta = {
        "campagne": args.campagne,
        "cree_le": dt.date.today().isoformat(),
        "modele": {**fiche["modele"], "commit_utilise": commit or "non renseigné"},
        "fiche": str(args.fiche.relative_to(RACINE)) if args.fiche.is_relative_to(RACINE) else str(args.fiche),
        "plan": {"methode": "hypercube latin optimisé (scipy qmc, random-cd)",
                 "n": args.n, "graine": args.graine},
    }
    with open(dossier / "campagne.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(meta, f, allow_unicode=True, sort_keys=False)

    if args.modele:
        ecrire_dossiers_cas(plan, fiche, args.modele, dossier / "cas")
        print(f"{args.n} dossiers de cas écrits dans {dossier / 'cas'}")
    print(f"Plan écrit dans {dossier / 'plan.csv'}")


if __name__ == "__main__":
    main()
