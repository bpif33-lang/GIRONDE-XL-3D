"""Calcul du critère agrégé de calage à partir du tableau des erreurs d'une campagne.

Format attendu de erreurs.csv (format long, une ligne par cas, station et indicateur) :

    cas,station,indicateur,valeur
    lot1_c001,Royan,rmse_niveau,0.084
    lot1_c001,Royan,err_heure_pmbm,7.5
    ...

- cas        : identifiant du cas, identique à la colonne « cas » de plan.csv ;
- station    : nom du marégraphe, tel qu'écrit dans config/critere.yaml ;
- indicateur : code défini dans config/critere.yaml (indicateurs ou indicateurs_suivis) ;
- valeur     : dans l'unité indiquée par critere.yaml (m, min, sans dimension pour Nash).

Avec plusieurs épisodes (section episodes de calage.yaml), une colonne « episode » s'ajoute
après « cas » : J est calculé par épisode, puis moyenné sur les épisodes avec leurs poids.
Sans colonne episode (ou vide), un seul épisode.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import yaml

RACINE = Path(__file__).resolve().parents[1]


def lire_critere(chemin: Path = RACINE / "config" / "critere.yaml") -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f)


def termes_normalises(erreurs: pd.DataFrame, crit: dict) -> pd.DataFrame:
    """Ajoute le tronçon et le terme (e / seuil)^2 de chaque ligne prise dans le critère."""
    station_troncon = {s: t for t, v in crit["troncons"].items() for s in v["stations"]}
    inconnues = set(erreurs["station"]) - set(station_troncon)
    if inconnues:
        raise ValueError(f"stations absentes de critere.yaml : {sorted(inconnues)}")
    df = erreurs[erreurs["indicateur"].isin(crit["indicateurs"])].copy()
    df["troncon"] = df["station"].map(station_troncon)

    def terme(ligne):
        ind = crit["indicateurs"][ligne["indicateur"]]
        e = ligne["valeur"]
        if ind.get("transformation") == "un_moins":
            e = 1.0 - e
        return (e / ind["seuil"][ligne["troncon"]]) ** 2

    df["terme"] = df.apply(terme, axis=1)
    df["poids_ind"] = df["indicateur"].map(lambda i: crit["indicateurs"][i]["poids"])
    return df


def a_episodes(erreurs: pd.DataFrame) -> bool:
    return "episode" in erreurs.columns and erreurs["episode"].notna().any()


def critere_agrege(erreurs: pd.DataFrame, crit: dict,
                   poids_episodes: dict[str, float] | None = None) -> pd.Series:
    """Critère J par cas (index = cas), moyenné sur les épisodes s'il y en a.

    poids_episodes : {nom d'épisode: poids} ; épisode absent du dictionnaire : poids 1.
    """
    if a_episodes(erreurs):
        par_ep = critere_un_episode(erreurs.assign(cas=erreurs["cas"] + "\t" + erreurs["episode"]), crit)
        cas_ep = par_ep.index.str.split("\t", n=1, expand=True)
        df = pd.DataFrame({"cas": cas_ep.get_level_values(0), "episode": cas_ep.get_level_values(1),
                           "J": par_ep.to_numpy()})
        df["poids"] = df["episode"].map(lambda e: float((poids_episodes or {}).get(e, 1.0)))
        return (df["J"] * df["poids"]).groupby(df["cas"]).sum() / df.groupby("cas")["poids"].sum()
    return critere_un_episode(erreurs, crit)


def critere_par_episode(erreurs: pd.DataFrame, crit: dict) -> pd.DataFrame:
    """J par cas (lignes) et par épisode (colonnes), pour voir quel épisode pèse."""
    if not a_episodes(erreurs):
        return critere_un_episode(erreurs, crit).to_frame("J")
    par_ep = critere_un_episode(erreurs.assign(cas=erreurs["cas"] + "\t" + erreurs["episode"]), crit)
    idx = par_ep.index.str.split("\t", n=1, expand=True)
    par_ep.index = pd.MultiIndex.from_arrays([idx.get_level_values(0), idx.get_level_values(1)],
                                             names=["cas", "episode"])
    return par_ep.unstack("episode")


def critere_un_episode(erreurs: pd.DataFrame, crit: dict) -> pd.Series:
    """Critère J par cas, pour un tableau d'erreurs d'un seul épisode."""
    df = termes_normalises(erreurs, crit)
    n_ind = len(crit["indicateurs"])
    par_station = df.groupby(["cas", "troncon", "station"]).apply(
        lambda g: np.average(g["terme"], weights=g["poids_ind"]), include_groups=False)
    compte = df.groupby(["cas", "station"])["indicateur"].nunique()
    if (compte < n_ind).any():
        manquants = compte[compte < n_ind].index.tolist()
        raise ValueError(f"indicateurs manquants pour (cas, station) : {manquants[:5]}")
    par_troncon = par_station.groupby(["cas", "troncon"]).mean().unstack("troncon")
    poids = pd.Series({t: v["poids"] for t, v in crit["troncons"].items()})
    return (par_troncon[poids.index] * poids).sum(axis=1) / poids.sum()


def detail_par_troncon(erreurs: pd.DataFrame, crit: dict) -> pd.DataFrame:
    """Critère par cas et par tronçon, pour voir les compromis aval / amont."""
    df = termes_normalises(erreurs, crit)
    par_station = df.groupby(["cas", "troncon", "station"]).apply(
        lambda g: np.average(g["terme"], weights=g["poids_ind"]), include_groups=False)
    return par_station.groupby(["cas", "troncon"]).mean().unstack("troncon")
