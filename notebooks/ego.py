"""Boucle EGO : proposer, vague après vague, les simulations qui ont le plus de chances
de faire baisser le critère J.

Chaque étape est une fonction courte, qu'on peut remplacer sans toucher aux autres :

    c = lire_campagne(dossier, fiche, crit, r)    # plan.csv + erreurs.csv -> J, log(J)
    km, cv = ajuster_krigeage(c, r)               # krigeage de log(J), validation croisée
    suivi = suivi_vagues(c)                       # meilleur J après chaque vague
    v = proposer_vague(c, km, q, r)               # q cas par amélioration espérée
    arret = criteres_arret(c, suivi, v.ei_max, r) # critères d'arrêt (décision humaine)
    ajouter_vague(c, v, fiche, r, km, cv)         # écrit la vague dans plan.csv

r = réglages lus dans config/calage.yaml (plan/reglages.py). Le krigeage et l'amélioration
espérée portent sur log(J) et sur les paramètres actifs ramenés dans [0, 1].
Méthode : Jones et al. (1998) pour l'amélioration espérée ; « krigeage crédule »
(kriging believer, Ginsbourger et al. 2010) pour proposer plusieurs cas par vague.
"""
from __future__ import annotations

import datetime as dt
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from scipy.optimize import minimize
from scipy.stats import norm, qmc

import critere
import generer_plan as gp
import metamodele as mm


# ---------------------------------------------------------------------------
# 1. Lecture de la campagne
# ---------------------------------------------------------------------------
@dataclass
class Campagne:
    dossier: Path
    plan: pd.DataFrame        # tous les cas planifiés (plan.csv)
    erreurs: pd.DataFrame     # erreurs.csv tel que lu
    params: list[dict]        # paramètres actifs (fiche des paramètres)
    J: pd.Series              # critère des cas utilisables (index = cas)
    sans_erreurs: list[str]   # cas planifiés sans erreurs complètes (plantés, non aboutis, en attente)
    U: np.ndarray             # cas utilisables dans [0, 1]^d (même ordre que J)
    y: np.ndarray             # log(J)

    @property
    def noms(self) -> list[str]:
        return [p["nom"] for p in self.params]


def cas_complets(erreurs: pd.DataFrame, crit: dict, episodes: list[str] | None = None) -> set[str]:
    """Cas qui ont une valeur pour chaque station et chaque indicateur du critère,
    et, s'il y a des épisodes, pour chacun des épisodes listés."""
    stations = [s for t in crit["troncons"].values() for s in t["stations"]]
    attendu = len(stations) * len(crit["indicateurs"])
    df = erreurs[erreurs["station"].isin(stations)
                 & erreurs["indicateur"].isin(crit["indicateurs"])].dropna(subset=["valeur"])
    if episodes:
        if "episode" not in df.columns:
            return set()
        df = df[df["episode"].isin(episodes)]
        compte = df.drop_duplicates(["cas", "episode", "station", "indicateur"]).groupby("cas").size()
        return set(compte[compte == attendu * len(episodes)].index)
    compte = df.drop_duplicates(["cas", "station", "indicateur"]).groupby("cas").size()
    return set(compte[compte == attendu].index)


def lire_campagne(dossier: Path, fiche: dict, crit: dict, r: dict) -> Campagne:
    """Lit plan.csv et erreurs.csv, calcule J pour les cas qui ont toutes leurs erreurs.

    Les cas sans erreurs complètes sont listés dans sans_erreurs. Avec
    echecs.traitement = bloquer, leur présence arrête la lecture.
    """
    dossier = Path(dossier)
    plan = pd.read_csv(dossier / "plan.csv")
    chemin = dossier / "erreurs.csv"
    erreurs = (pd.read_csv(chemin) if chemin.exists()
               else pd.DataFrame(columns=["cas", "station", "indicateur", "valeur"]))
    actifs = r["campagne"]["parametres_actifs"]
    params = gp.parametres_actifs(fiche, actifs)
    noms = [p["nom"] for p in params]
    for p in gp.liste_parametres(fiche):
        if p["nom"] not in noms and not np.allclose(plan[p["nom"]], float(p["reference"])):
            raise ValueError(f"{p['nom']} varie dans plan.csv mais n'est pas actif dans les "
                             "réglages : ajoute-le à campagne.parametres_actifs")
    inconnus = sorted(set(erreurs["cas"]) - set(plan["cas"]))
    if inconnus:
        print(f"ATTENTION : erreurs.csv contient des cas absents de plan.csv : {inconnus[:5]}")

    eps = r.get("episodes") or []
    noms_ep = [str(e["nom"]) for e in eps]
    poids_ep = {str(e["nom"]): float(e.get("poids") or 1.0) for e in eps}
    if noms_ep and "episode" in erreurs.columns:
        erreurs = erreurs[erreurs["episode"].isin(noms_ep)]   # épisodes retirés des réglages : ignorés
    complets = cas_complets(erreurs, crit, noms_ep)
    utiles = plan[plan["cas"].isin(complets)]
    sans = plan.loc[~plan["cas"].isin(complets), "cas"].tolist()
    if sans and r["echecs"]["traitement"] == "bloquer":
        raise RuntimeError(f"{len(sans)} cas sans erreurs complètes ({sans[:5]}...) ; "
                           "echecs.traitement = bloquer")
    if len(utiles) < 2:
        raise RuntimeError("moins de deux cas ont leurs erreurs : rien à kriger")
    J = critere.critere_agrege(erreurs[erreurs["cas"].isin(complets)], crit,
                               poids_ep).reindex(utiles["cas"])
    U = gp.vers_unitaire(utiles[noms].to_numpy(), params)
    return Campagne(dossier, plan, erreurs, params, J, sans, U, np.log(J.to_numpy()))


# ---------------------------------------------------------------------------
# 2. Krigeage
# ---------------------------------------------------------------------------
def options_krigeage(r: dict) -> dict:
    k = r["krigeage"]
    return {"portee_min": float(k["portee_min"]), "portee_max": float(k["portee_max"]),
            "n_departs": int(k["n_departs"])}


def ajuster_krigeage(c: Campagne, r: dict):
    """Krigeage de log(J) sur tous les cas utilisables, et validation croisée."""
    cv = mm.validation_croisee(c.U, c.y, r["krigeage"]["moteur"], **options_krigeage(r))
    return cv["krigeage"], cv


# ---------------------------------------------------------------------------
# 3. Amélioration espérée et choix des cas d'une vague
# ---------------------------------------------------------------------------
def amelioration_esperee(km, U: np.ndarray, y_min: float) -> np.ndarray:
    """EI(x) = (y_min - ŷ) Φ(z) + σ φ(z), z = (y_min - ŷ) / σ, sur log(J)."""
    m, s = km.predire(np.atleast_2d(U))
    s = np.maximum(s, 1e-12)
    gain = y_min - m
    z = gain / s
    return np.maximum(gain * norm.cdf(z) + s * norm.pdf(z), 0.0)


def chercher_maximum(km, y_min: float, U_connus: np.ndarray, n_points: int, graine: int,
                     distance_min: float, n_affinages: int = 5) -> tuple[np.ndarray | None, float]:
    """Point de [0, 1]^d où l'amélioration espérée est la plus forte.

    On l'évalue sur n_points répartis (suite de Sobol), puis on affine autour des
    n_affinages meilleurs (Nelder-Mead borné). Les points à moins de distance_min d'un
    point connu (simulé ou déjà proposé) sont exclus. Retourne (None, 0) si aucun point
    ne laisse espérer d'amélioration.
    """
    d = U_connus.shape[1]

    def ei_admissible(U):
        U = np.atleast_2d(U)
        proche = np.sqrt(((U[:, None, :] - U_connus[None, :, :]) ** 2).sum(-1)).min(1) < distance_min
        return np.where(proche, 0.0, amelioration_esperee(km, U, y_min))

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")            # Sobol préfère une puissance de 2
        candidats = qmc.Sobol(d, seed=graine).random(n_points)
    ei = ei_admissible(candidats)
    meilleur_u, meilleur_ei = candidats[np.argmax(ei)], float(ei.max())
    if meilleur_ei <= 1e-12:
        return None, 0.0
    for u0 in candidats[np.argsort(ei)[-n_affinages:]]:
        res = minimize(lambda u: -ei_admissible(u)[0], u0,
                       method="Nelder-Mead", bounds=[(0.0, 1.0)] * d,
                       options={"xatol": 1e-4, "fatol": meilleur_ei * 1e-4, "maxfev": 300 * d})
        if -res.fun > meilleur_ei:
            meilleur_u, meilleur_ei = np.clip(res.x, 0.0, 1.0), float(-res.fun)
    return meilleur_u, meilleur_ei


@dataclass
class Vague:
    u: np.ndarray             # cas proposés dans [0, 1]^d
    tableau: pd.DataFrame     # valeurs des paramètres, J prédit, incertitude, EI
    ei_max: float             # amélioration espérée maximale avant la vague (critère d'arrêt)


def proposer_vague(c: Campagne, km, q: int, r: dict) -> Vague:
    """q cas par krigeage crédule.

    1. on prend le point d'amélioration espérée maximale ;
    2. on fait comme si la simulation y avait donné la valeur prédite, et on ajoute ce
       point au krigeage, sans réajuster ses portées ;
    3. on recommence jusqu'à avoir q points. Les valeurs provisoires ne servent qu'ici.

    Si plus aucun point, à distance_min des points connus, ne laisse espérer d'amélioration,
    la vague s'arrête avant q points (message affiché).
    """
    ego = r["boucle_ego"]
    U_aug, y_aug, km_k = c.U.copy(), c.y.copy(), km
    choisis, lignes, ei_max = [], [], 0.0
    for j in range(q):
        u, ei = chercher_maximum(km_k, float(y_aug.min()), U_aug, int(ego["n_points_recherche"]),
                                 int(ego["graine"]), float(ego["distance_min"]))
        if j == 0:
            ei_max = ei
        if u is None:
            print(f"Vague réduite à {j} cas : plus aucun point ne laisse espérer d'amélioration.")
            break
        m, s = km.predire(u[None, :])                       # krigeage réel, pour affichage
        dist = np.sqrt(((U_aug - u) ** 2).sum(axis=1)).min()
        choisis.append(u)
        lignes.append({**dict(zip(c.noms, gp.mettre_a_echelle(u[None, :], c.params)[0])),
                       "J prédit": float(np.exp(m[0])),
                       "J bas (95 %)": float(np.exp(m[0] - 2 * s[0])),
                       "J haut (95 %)": float(np.exp(m[0] + 2 * s[0])),
                       "amélioration espérée": ei,
                       "distance au plus proche": float(dist)})
        y_crédule = km_k.predire(u[None, :])[0][0]
        U_aug, y_aug = np.vstack([U_aug, u]), np.append(y_aug, y_crédule)
        km_k = mm.ajuster(U_aug, y_aug, r["krigeage"]["moteur"], portees_fixees=km.portees,
                          sigma_fixe=km.ecart_type_processus, **options_krigeage(r))
    return Vague(np.array(choisis).reshape(-1, c.U.shape[1]), pd.DataFrame(lignes), float(ei_max))


# ---------------------------------------------------------------------------
# 4. Suivi des vagues et critères d'arrêt
# ---------------------------------------------------------------------------
def suivi_vagues(c: Campagne) -> pd.DataFrame:
    """Une ligne par vague : simulations planifiées et utilisables, meilleur J, baisse."""
    lignes = []
    for k in sorted(c.plan["vague"].unique()):
        cas_k = c.plan.loc[c.plan["vague"] <= k, "cas"]
        J_k = c.J[c.J.index.isin(cas_k)]
        lignes.append({"vague": int(k), "simulations planifiées": len(cas_k),
                       "simulations utilisables": len(J_k),
                       "meilleur J": float(J_k.min()) if len(J_k) else np.nan})
    suivi = pd.DataFrame(lignes)
    suivi["baisse (%)"] = -100 * suivi["meilleur J"].pct_change()
    return suivi


def criteres_arret(c: Campagne, suivi: pd.DataFrame, ei_max: float, r: dict) -> pd.DataFrame:
    """Les quatre critères d'arrêt, avec leur valeur et leur seuil. La décision reste humaine."""
    a, budget = r["arret"], int(r["boucle_ego"]["budget_total"])
    n_plan = len(c.plan)
    n = int(a["vagues_sans_baisse"])
    baisses = suivi["baisse (%)"].iloc[1:]                  # vagues EGO seulement
    plateau = len(baisses) >= n and bool((baisses.iloc[-n:] < a["baisse_min_pct"]).all())
    meilleur = float(c.J.min())
    return pd.DataFrame([
        {"critère": "budget atteint", "valeur": f"{n_plan} simulations",
         "seuil": f"{budget}", "atteint": n_plan >= budget},
        {"critère": "J ne baisse plus",
         "valeur": ", ".join(f"{b:.1f} %" for b in baisses.iloc[-n:]) or "pas encore de vague EGO",
         "seuil": f"< {a['baisse_min_pct']} % sur {n} vagues", "atteint": plateau},
        {"critère": "plus rien à espérer", "valeur": f"{ei_max:.4f} sur log(J)",
         "seuil": f"< {a['ei_min_log']}", "atteint": ei_max < float(a["ei_min_log"])},
        {"critère": "objectif atteint", "valeur": f"meilleur J = {meilleur:.3f}",
         "seuil": f"<= {a['j_objectif']}", "atteint": meilleur <= float(a["j_objectif"])},
    ]).set_index("critère")


def taille_prochaine_vague(c: Campagne, r: dict) -> int:
    """q, ou moins si le budget restant est plus petit (0 = budget épuisé)."""
    reste = int(r["boucle_ego"]["budget_total"]) - len(c.plan)
    return max(0, min(int(r["boucle_ego"]["taille_vague"]), reste))


def derniere_vague_sans_resultat(c: Campagne) -> int | None:
    """Numéro de la dernière vague si aucun de ses cas n'a encore d'erreurs, sinon None.

    Évite de proposer une vague alors que la précédente n'a pas encore tourné.
    """
    k = int(c.plan["vague"].max())
    cas_k = c.plan.loc[c.plan["vague"] == k, "cas"]
    return k if not c.J.index.isin(cas_k).any() else None


# ---------------------------------------------------------------------------
# 5. Écriture de la vague
# ---------------------------------------------------------------------------
def ajouter_vague(c: Campagne, v: Vague, fiche: dict, r: dict, km=None, cv=None) -> pd.DataFrame:
    """Ajoute la vague à plan.csv et garde une trace des réglages dans vague_<k>.yaml."""
    if len(v.u) == 0:
        raise ValueError("vague vide : rien à écrire")
    k = int(c.plan["vague"].max()) + 1
    x = gp.mettre_a_echelle(v.u, c.params)
    lignes = gp.lignes_plan(x, fiche, r["campagne"]["parametres_actifs"], k)
    plan = pd.concat([c.plan, lignes], ignore_index=True)
    plan.to_csv(c.dossier / "plan.csv", index=False, float_format="%.6g")
    trace = {
        "vague": k,
        "cree_le": dt.datetime.now().isoformat(timespec="seconds"),
        "cas_utilisables": len(c.J),
        "cas_sans_erreurs_ecartes": c.sans_erreurs,
        "meilleur_J": float(c.J.min()),
        "meilleur_cas": str(c.J.idxmin()),
        "amelioration_esperee_max": v.ei_max,
        "krigeage": None if km is None else {
            "moteur": km.moteur,
            "portees": dict(zip(c.noms, map(float, km.portees))),
            "q2": None if cv is None else float(cv["q2"])},
        "cas_proposes": [{"cas": cas, **{kk: float(vv) for kk, vv in ligne.items()}}
                         for cas, (_, ligne) in zip(lignes["cas"], v.tableau.iterrows())],
        "reglages": r,
    }
    with open(c.dossier / f"vague_{k}.yaml", "w", encoding="utf-8") as f:
        yaml.safe_dump(trace, f, allow_unicode=True, sort_keys=False)
    return lignes
