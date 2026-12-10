#!/usr/bin/env python3
"""Essai du krigeage sur une campagne fictive, sans TELEMAC.

Une fonction analytique remplace TELEMAC : son optimum est connu, et deux paramètres
sur sept n'ont presque aucun effet. On vérifie que le krigeage :
  - prédit bien (Q² de validation croisée proche de 1) ;
  - donne une incertitude fiable (environ 5 % des résidus normalisés au-delà de 2) ;
  - repère les paramètres sans effet (grandes portées).

    python notebooks/essai_campagne_fictive.py --moteur openturns
    python notebooks/essai_campagne_fictive.py --moteur sklearn
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "plan"))
sys.path.insert(0, str(RACINE / "notebooks"))
import generer_plan as gp  # noqa: E402
import metamodele as mm  # noqa: E402

OPTIMUM_FICTIF = np.array([0.60, 0.35, 0.50, 0.70, 0.40, 0.55, 0.45])
POIDS_FICTIFS = np.array([4.0, 6.0, 3.0, 5.0, 0.05, 8.0, 0.05])  # 5e et 7e : quasi sans effet


def critere_fictif(U: np.ndarray, bruit: float, rng) -> np.ndarray:
    J = 0.4 + (POIDS_FICTIFS * (U - OPTIMUM_FICTIF) ** 2).sum(axis=1) * 3
    return J * np.exp(bruit * rng.standard_normal(len(U)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--moteur", default="openturns", choices=["openturns", "sklearn"])
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--bruit", type=float, default=0.0, help="bruit relatif sur J (0 = aucun)")
    args = ap.parse_args()

    fiche = gp.lire_fiche(gp.FICHE_DEFAUT)
    params = gp.liste_parametres(fiche)
    plan = gp.construire_plan(fiche, args.n, graine=1)
    bas = np.array([p["bornes"][0] for p in params])
    haut = np.array([p["bornes"][1] for p in params])
    U = (plan[[p["nom"] for p in params]].to_numpy() - bas) / (haut - bas)

    rng = np.random.default_rng(0)
    y = np.log(critere_fictif(U, args.bruit, rng))

    cv = mm.validation_croisee(U, y, args.moteur)
    km = cv["krigeage"]
    print(f"Moteur : {km.moteur} ; {args.n} cas")
    print(f"Q² (validation croisée) : {cv['q2']:.3f}")
    print(f"Résidus normalisés au-delà de 2 : {100 * cv['part_residus_hors_2sigma']:.0f} % "
          f"(attendu : environ 5 %)")
    print("Portées estimées (grande portée = paramètre peu influent) :")
    for p, l, w in zip(params, km.portees, POIDS_FICTIFS):
        repere = "  <- sans effet dans la fonction fictive" if w < 0.1 else ""
        print(f"  {p['nom']:<26} {l:7.2f}{repere}")


if __name__ == "__main__":
    main()
