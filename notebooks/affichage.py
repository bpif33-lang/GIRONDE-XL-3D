"""Affichage des paramètres de calage en clair : libellés, unités usuelles, tableaux titrés.

Les outils de calage travaillent sur les valeurs de config/parametres.yaml : les rugosités y
sont en log10 de mètres. Ce module ne sert qu'à les montrer dans des unités lisibles
(millimètres pour les rugosités) ; il ne change aucun calcul.
"""
from __future__ import annotations

from html import escape

import numpy as np
import pandas as pd
from IPython.display import HTML


def en_clair(p: dict, x):
    """Valeur interne d'un paramètre -> unité affichée (rugosité : log10 de mètres -> mm)."""
    return 10.0 ** np.asarray(x, dtype=float) * 1000.0 if p["echelle"] == "log10" else np.asarray(x, dtype=float)


def nombre(v: float) -> str:
    """Nombre court avec une virgule décimale : trois chiffres significatifs."""
    return np.format_float_positional(float(v), precision=3, fractional=False, trim="-").replace(".", ",")


def valeur(p: dict, x: float) -> str:
    """Valeur interne d'un paramètre -> texte dans l'unité affichée, sans l'unité."""
    if p["echelle"] == "log10":
        return nombre(en_clair(p, x))
    return np.format_float_positional(round(float(x), 3), trim="-").replace(".", ",")


def tableau(titre: str, df: pd.DataFrame) -> HTML:
    """Tableau avec un titre au-dessus et sans numéro de ligne."""
    cellule = "padding:6px 12px;text-align:left;vertical-align:top;white-space:normal"
    tete = "".join(f'<th style="{cellule};border-bottom:2px solid #888">{escape(str(c))}</th>' for c in df.columns)
    corps = "".join("<tr>" + "".join(f'<td style="{cellule}">{escape(str(v))}</td>' for v in ligne) + "</tr>"
                    for ligne in df.itertuples(index=False))
    return HTML(f'<p style="font-weight:bold;margin:8px 0 4px">{escape(titre)}</p>'
                f'<table style="border-collapse:collapse"><thead><tr>{tete}</tr></thead><tbody>{corps}</tbody></table>')


def tableau_parametres(params: list[dict]) -> HTML:
    """Ce que règle chaque paramètre, sa valeur actuelle et ses bornes."""
    return tableau(f"Les {len(params)} paramètres de calage", pd.DataFrame([{
        "Paramètre": p["libelle"],
        "Nom dans les fichiers": p["nom"],
        "Unité": p["unite"],
        "Valeur actuelle": valeur(p, p["reference"]),
        "Borne basse": valeur(p, p["bornes"][0]),
        "Borne haute": valeur(p, p["bornes"][1]),
        "Marégraphes dans la zone": ", ".join(p.get("maregraphes", [])) or "tous concernés",
        "Origine des bornes": p["origine_bornes"],
    } for p in params]))


def tableau_zones_fixes(fiche: dict) -> HTML:
    """Zones de frottement qui ne sont pas calées."""
    calees = {z for g in fiche["groupes_frottement"] for z in g["zones"]}
    return tableau("Les zones de frottement qui ne sont pas calées", pd.DataFrame([{
        "Zone": z.replace("KF", "Z"), "Secteur": v["secteur"],
        "Rugosité, inchangée (mm)": nombre(v["ks_actuel"] * 1000), "Pourquoi elle reste fixe": v["raison_fixe"],
    } for z, v in fiche["zones_fortran"].items() if z not in calees]))


def tableau_simulations(plan: pd.DataFrame, params: list[dict], titre: str, n: int = 30,
                        libelles: list[str] | None = None) -> HTML:
    """Réglages des simulations : une ligne par combinaison, en unités affichées."""
    df = pd.DataFrame({"Combinaison": plan["cas"].head(n)})
    if libelles:
        df["Réglage"] = libelles[:len(df)]
    for p in params:
        df[f'{p["libelle"]} ({p["unite"]})'] = [valeur(p, x) for x in plan[p["nom"]].head(n)]
    return tableau(titre + (f" (les {n} premières sur {len(plan)})" if len(plan) > n else ""), df)


NOMS_INDICATEURS = {
    "rmse_niveau": "Erreur quadratique moyenne sur les niveaux",
    "err_hauteur_pmbm": "Erreur sur la hauteur des pleines et basses mers",
    "err_heure_pmbm": "Erreur sur l'heure des pleines et basses mers",
    "nash": "Critère de Nash",
}
NOMS_TRONCONS = {"embouchure_pauillac": "Embouchure – Pauillac", "pauillac_bordeaux": "Pauillac – Bordeaux"}


def tableau_seuils(crit: dict) -> HTML:
    """Indicateurs du critère J et seuils visés par tronçon."""
    lignes = []
    for code, ind in crit["indicateurs"].items():
        un_moins = ind.get("transformation") == "un_moins"
        ligne = {"Indicateur": NOMS_INDICATEURS.get(code, code), "Nom dans erreurs.csv": code}
        for t, tr in crit["troncons"].items():
            s = 1 - ind["seuil"][t] if un_moins else ind["seuil"][t]
            ligne[f'{NOMS_TRONCONS.get(t, t)} ({", ".join(tr["stations"])})'] = (
                f"au moins {nombre(s)}" if un_moins else f'au plus {nombre(s)} {ind["unite"]}')
        lignes.append(ligne)
    return tableau("Les indicateurs du critère J et leurs seuils", pd.DataFrame(lignes))


def tableau_maregraphes(erreurs: pd.DataFrame, crit: dict, titre: str) -> HTML:
    """Une ligne par marégraphe : chaque indicateur, avec son seuil quand il est dépassé."""
    v = erreurs.pivot_table(index="station", columns="indicateur", values="valeur", dropna=False)
    lignes = []
    for t, tr in crit["troncons"].items():
        for s in tr["stations"]:
            ligne = {"Marégraphe": s}
            for code, ind in crit["indicateurs"].items():
                x = v.at[s, code] if s in v.index and code in v.columns else np.nan
                un_moins = ind.get("transformation") == "un_moins"
                seuil = 1 - ind["seuil"][t] if un_moins else ind["seuil"][t]
                unite = "" if ind["unite"] == "-" else " " + ind["unite"]
                if np.isnan(x):
                    ligne[NOMS_INDICATEURS.get(code, code)] = "pas de mesure"
                else:
                    bon = x >= seuil if un_moins else x <= seuil
                    ligne[NOMS_INDICATEURS.get(code, code)] = f"{nombre(x)}{unite} " + (
                        "✓" if bon else f"✗ (seuil {nombre(seuil)})")
            if "biais_niveau" in v.columns and s in v.index and not np.isnan(v.at[s, "biais_niveau"]):
                ligne["Niveau simulé, en moyenne"] = (f'{nombre(abs(v.at[s, "biais_niveau"]))} m '
                                                      + ("trop haut" if v.at[s, "biais_niveau"] > 0 else "trop bas"))
            if "dephasage" in v.columns and s in v.index and not np.isnan(v.at[s, "dephasage"]):
                ligne["Marée simulée, en moyenne"] = (f'{nombre(abs(v.at[s, "dephasage"]))} min '
                                                      + ("de retard" if v.at[s, "dephasage"] > 0 else "d'avance"))
            lignes.append(ligne)
    return tableau(titre, pd.DataFrame(lignes).fillna(""))


def tableau_portees(portees, params: list[dict], portee_max: float) -> HTML:
    """Paramètres classés du plus influent au moins influent."""
    ordre = np.argsort(portees)
    return tableau("Les paramètres, du plus influent au moins influent", pd.DataFrame([{
        "Rang": r, "Paramètre": params[i]["libelle"], "Portée": nombre(portees[i]),
        "Lecture": "presque sans effet sur J" if portees[i] >= 0.99 * portee_max else "agit sur J",
    } for r, i in enumerate(ordre, 1)]))

