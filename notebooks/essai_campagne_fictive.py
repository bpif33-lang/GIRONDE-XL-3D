#!/usr/bin/env python3
"""Essai du krigeage sur une campagne fictive, sans TELEMAC.

Une fonction analytique remplace TELEMAC : son optimum est connu, et un paramètre
sur six n'a presque aucun effet. On vérifie que le krigeage :
  - prédit bien (Q² de validation croisée proche de 1) ;
  - donne une incertitude fiable (environ 5 % des résidus normalisés au-delà de 2) ;
  - repère les paramètres sans effet (grandes portées).

    python notebooks/essai_campagne_fictive.py --moteur openturns
    python notebooks/essai_campagne_fictive.py --moteur sklearn

Avec --boucle, déroule toute la boucle EGO sur cette fonction (réglages de
config/calage.yaml), dans le dossier campagnes/essai_fictif/ (non versionné) :

    python notebooks/essai_campagne_fictive.py --boucle --moteur sklearn
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE / "plan"))
sys.path.insert(0, str(RACINE / "notebooks"))
import generer_plan as gp  # noqa: E402
import metamodele as mm  # noqa: E402
import reglages as rg  # noqa: E402

DOSSIER_ESSAI = RACINE / "campagnes" / "essai_fictif"

# Dans l'ordre de la fiche : Z2, Z3, Z4, Z5-Z7-Z8, niveau moyen, marnage
OPTIMUM_FICTIF = np.array([0.35, 0.60, 0.50, 0.70, 0.55, 0.45])
POIDS_FICTIFS = np.array([6.0, 4.0, 3.0, 5.0, 8.0, 0.05])  # 6e : quasi sans effet


def critere_fictif(U: np.ndarray, bruit: float, rng) -> np.ndarray:
    J = 0.4 + (POIDS_FICTIFS * (U - OPTIMUM_FICTIF) ** 2).sum(axis=1) * 3
    return J * np.exp(bruit * rng.standard_normal(len(U)))


def unitaire_complet(plan: pd.DataFrame, fiche: dict) -> np.ndarray:
    """Les 6 paramètres du plan dans [0, 1] (la fonction fictive en a besoin de tous)."""
    params = gp.liste_parametres(fiche)
    return gp.vers_unitaire(plan[[p["nom"] for p in params]].to_numpy(), params)


def erreurs_fictives(plan: pd.DataFrame, crit: dict, fiche: dict, bruit: float = 0.0,
                     taux_echec: float = 0.0, rng=None) -> pd.DataFrame:
    """erreurs.csv fictif, au bon format, dont le critère J vaut exactement la fonction fictive.

    Chaque erreur vaut seuil × √J : chaque terme (e / seuil)² vaut J, donc leur moyenne aussi.
    taux_echec : part des cas sans aucune erreur, pour imiter des calculs plantés.
    """
    rng = rng or np.random.default_rng(0)
    J = critere_fictif(unitaire_complet(plan, fiche), bruit, rng)
    lignes = []
    for cas, j in zip(plan["cas"], J):
        if rng.random() < taux_echec:
            continue
        for t, tr in crit["troncons"].items():
            for s in tr["stations"]:
                for i, ind in crit["indicateurs"].items():
                    e = ind["seuil"][t] * np.sqrt(j)
                    lignes.append((cas, s, i, 1.0 - e if ind.get("transformation") == "un_moins" else e))
    return pd.DataFrame(lignes, columns=["cas", "station", "indicateur", "valeur"])


def optimum_fictif(fiche: dict, actifs: list[str] | None) -> tuple[float, pd.Series]:
    """Vrai optimum de la fonction fictive quand seuls les paramètres actifs varient."""
    params = gp.liste_parametres(fiche)
    ref = gp.vers_unitaire([float(p["reference"]) for p in params], params)
    idx = [k for k, p in enumerate(params) if not actifs or p["nom"] in actifs]

    def f(ua):
        u = ref.copy()
        u[idx] = ua
        return critere_fictif(u[None, :], 0.0, np.random.default_rng(0))[0]

    res = minimize(f, OPTIMUM_FICTIF[idx], bounds=[(0, 1)] * len(idx))
    act = [params[k] for k in idx]
    return float(res.fun), pd.Series(gp.mettre_a_echelle(res.x[None, :], act)[0],
                                     index=[p["nom"] for p in act])


def derouler_boucle_fictive(r: dict, fiche: dict, crit: dict, dossier: Path = DOSSIER_ESSAI,
                            bruit: float = 0.0, taux_echec: float = 0.0,
                            afficher=print) -> pd.DataFrame:
    """Plan initial puis vagues EGO, la fonction fictive jouant TELEMAC et l'évaluation des erreurs.

    La boucle s'arrête au budget, ou quand « J ne baisse plus » ou « plus rien à espérer »
    est atteint. Retourne une ligne par vague (meilleur J, Q², amélioration espérée).
    """
    import critere  # noqa: F401  (même chaîne que pour une vraie campagne)
    import ego

    dossier.mkdir(parents=True, exist_ok=True)
    for f in [*dossier.glob("vague_*.yaml"), dossier / "plan.csv", dossier / "erreurs.csv"]:
        f.unlink(missing_ok=True)
    rng = np.random.default_rng(int(r["boucle_ego"]["graine"]))
    actifs = r["campagne"]["parametres_actifs"]
    plan = gp.construire_plan(fiche, int(r["plan_initial"]["n"]), int(r["plan_initial"]["graine"]),
                              actifs=actifs)
    plan.to_csv(dossier / "plan.csv", index=False, float_format="%.6g")
    erreurs_fictives(plan, crit, fiche, bruit, taux_echec, rng).to_csv(dossier / "erreurs.csv", index=False)

    historique = []
    while True:
        c = ego.lire_campagne(dossier, fiche, crit, r)
        km, cv = ego.ajuster_krigeage(c, r)
        suivi = ego.suivi_vagues(c)
        q = ego.taille_prochaine_vague(c, r)
        v = ego.proposer_vague(c, km, max(q, 1), r)
        arret = ego.criteres_arret(c, suivi, v.ei_max, r)
        k = int(c.plan["vague"].max())
        historique.append({"vague": k, "simulations": len(c.plan), "utilisables": len(c.J),
                           "meilleur J": float(c.J.min()), "Q²": cv["q2"],
                           "amélioration espérée max": v.ei_max})
        afficher(f"vague {k} : {len(c.plan)} simulations, meilleur J = {c.J.min():.3f}, "
                 f"Q² = {cv['q2']:.3f}, amélioration espérée max = {v.ei_max:.4f}")
        arrets = [n for n in ("budget atteint", "J ne baisse plus", "plus rien à espérer")
                  if arret.loc[n, "atteint"]]
        if q == 0 or arrets or len(v.u) == 0:
            afficher(f"arrêt : {', '.join(arrets) or 'budget atteint'}")
            break
        nouvelles = ego.ajouter_vague(c, v, fiche, r, km, cv)
        err = erreurs_fictives(nouvelles, crit, fiche, bruit, taux_echec, rng)
        err.to_csv(dossier / "erreurs.csv", mode="a", header=False, index=False)
    return pd.DataFrame(historique)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--moteur", default="openturns", choices=["openturns", "sklearn"])
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--bruit", type=float, default=0.0, help="bruit relatif sur J (0 = aucun)")
    ap.add_argument("--boucle", action="store_true", help="déroule la boucle EGO complète")
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT)
    ap.add_argument("--echecs", type=float, default=0.0, help="part de cas « plantés » (boucle)")
    args = ap.parse_args()

    if args.boucle:
        import critere
        r = rg.lire_reglages(args.reglages)
        r["krigeage"]["moteur"] = args.moteur
        fiche, crit = gp.lire_fiche(gp.FICHE_DEFAUT), critere.lire_critere()
        actifs = r["campagne"]["parametres_actifs"]
        j_opt, x_opt = optimum_fictif(fiche, actifs)
        print(f"Boucle EGO fictive, moteur {args.moteur}, paramètres actifs : {actifs or 'tous'}")
        print(f"Vrai optimum dans ce sous-espace : J = {j_opt:.3f}")
        derouler_boucle_fictive(r, fiche, crit, bruit=args.bruit, taux_echec=args.echecs)
        c_final = pd.read_csv(DOSSIER_ESSAI / "plan.csv")
        import ego
        c = ego.lire_campagne(DOSSIER_ESSAI, fiche, crit, r)
        meilleur = c_final.set_index("cas").loc[c.J.idxmin(), list(x_opt.index)]
        print(pd.DataFrame({"meilleur cas simulé": meilleur, "vrai optimum": x_opt}).round(3))
        return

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
