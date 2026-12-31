"""Affichage du notebook : libellés en clair, unités usuelles, tableaux et messages en couleur.

Une couleur par nature d'information, la même dans les textes, les tableaux et les figures :
    vert    Hypothèses : valeurs des paramètres envoyées aux simulations
    bleu    Résultats  : ce qui revient des simulations, comparé aux mesures
    orange  Métamodèle : ce qui est deviné par le métamodèle, sans simulation
    gris    Réglages et suivi des calculs

Les outils de calage travaillent sur les valeurs de config/parametres.yaml : les rugosités y
sont en log10 de mètres. Ce module ne sert qu'à les montrer dans des unités lisibles
(millimètres pour les rugosités) ; il ne change aucun calcul.
"""
from __future__ import annotations

import re
import os
from html import escape
from pathlib import Path
from urllib.parse import quote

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


GENRES = {                                  # nom affiché, couleur du bandeau
    "hypotheses": ("HYPOTHÈSES", "#2E7D32"),
    "resultats": ("RÉSULTATS", "#1F5FA8"),
    "fictifs": ("RÉSULTATS FICTIFS", "#1F5FA8"),
    "metamodele": ("MÉTAMODÈLE", "#C2570C"),
    "suivi": ("SUIVI", "#5F6368"),
    "reglages": ("RÉGLAGES", "#5F6368"),
}


class Lien(str):
    """Texte HTML déjà prêt, à ne pas échapper dans un tableau."""


def lien(chemin: Path, texte: str) -> Lien:
    """Lien vers un fichier ou un dossier, relatif à la feuille ouverte."""
    relatif = quote(os.path.relpath(chemin, Path.cwd()).replace(os.sep, "/"))
    return Lien(f'<a href="{relatif}" target="_blank">{escape(texte)}</a>')


def _html(v) -> str:
    return str(v) if isinstance(v, Lien) else escape(str(v))


def tableau(titre: str, df: pd.DataFrame, genre: str = "reglages", dessus: str = "", dessous: list[str] = (),
            groupes: dict[str, str] | None = None, grise: bool = False) -> HTML:
    """Tableau avec un bandeau de couleur qui dit de quoi il s'agit, et ses explications.

    dessus : phrase d'introduction ; dessous : explications, une par ligne ;
    groupes : {colonne: genre}, pour un tableau qui mêle des résultats et des hypothèses.
    """
    nom, couleur = GENRES[genre]
    cellule = "padding:6px 12px;text-align:left;vertical-align:top;white-space:normal"
    gris = ";color:#777;font-style:italic" if grise else ""
    genre_de = [(groupes or {}).get(c, genre) for c in df.columns]
    bandeau = ""
    if groupes:
        i = 0
        while i < len(genre_de):
            j = i
            while j < len(genre_de) and genre_de[j] == genre_de[i]:
                j += 1
            n, c = GENRES[genre_de[i]]
            bandeau += (f'<th colspan="{j - i}" style="{cellule};background:{c};color:white;'
                        f'border-right:3px solid white">{n}</th>')
            i = j
        bandeau = f"<tr>{bandeau}</tr>"
    tete = "".join(f'<th style="{cellule};border-bottom:3px solid {GENRES[g][1]}">{escape(str(c))}</th>'
                   for c, g in zip(df.columns, genre_de))
    corps = "".join("<tr>" + "".join(f'<td style="{cellule};border-bottom:1px solid #ddd{gris}">{_html(v)}</td>'
                                     for v in ligne) + "</tr>" for ligne in df.itertuples(index=False))
    notes = "".join(f"<li>{_html(l)}</li>" for l in dessous)
    return HTML(
        f'<div style="margin:14px 0 18px;border-left:5px solid {couleur}">'
        f'<div style="background:{couleur};color:white;padding:6px 12px;font-size:115%">'
        f"<b>{nom}</b> – {escape(titre)}</div>"
        + (f'<p style="margin:8px 12px">{_html(dessus)}</p>' if dessus else "")
        + f'<div style="overflow-x:auto"><table style="border-collapse:collapse;margin:4px 0">'
          f"<thead>{bandeau}<tr>{tete}</tr></thead><tbody>{corps}</tbody></table></div>"
        + (f'<ul style="margin:8px 12px">{notes}</ul>' if notes else "") + "</div>")


def message(fait: str, lisos: str = "", suite: str = "", genre: str = "suivi") -> HTML:
    """Message sous une cellule : ce qui vient d'être fait, ce qui tourne ou non sur LISOS, quoi faire ensuite."""
    lignes = [("", fait), ("Sur LISOS", lisos), ("À faire maintenant", suite)]
    corps = "".join(f'<p style="margin:4px 0">{f"<b>{t} :</b> " if t else ""}{_html(v)}</p>' for t, v in lignes if v)
    return HTML(f'<div style="border:1px solid {GENRES[genre][1]};border-left-width:5px;padding:6px 12px;'
                f'margin:10px 0">{corps}</div>')


def tableau_parametres(params: list[dict]) -> HTML:
    """Ce que règle chaque paramètre, sa valeur d'origine et ses bornes."""
    return tableau(f"Les {len(params)} paramètres que l'on cale", pd.DataFrame([{
        "Paramètre": p["libelle"],
        "Nom à écrire dans la feuille": p["nom"],
        "Unité": p["unite"],
        "Réglage d'origine EGIS (modèle en service)": valeur(p, p["reference"]),
        "Borne basse": valeur(p, p["bornes"][0]),
        "Borne haute": valeur(p, p["bornes"][1]),
        "Marégraphes dans la zone": ", ".join(p.get("maregraphes", [])) or "tous concernés",
        "Origine des bornes": p["origine_bornes"],
    } for p in params]), dessous=[
        "Rugosité : taille des aspérités du fond, en millimètres (loi de Nikuradse). Plus elle est grande, plus le fond "
        "freine l'eau et amortit la marée.",
        "Niveau moyen : hauteur ajoutée à la marée à l'entrée du modèle, en mètres. Exemple : 0,35 relève la mer de 35 cm.",
        "Amplitude de la marée : facteur qui multiplie la marée à l'entrée du modèle. Exemple : 0,95 la réduit de 5 %.",
        "Bornes : l'outil ne les dépasse jamais. Elles se modifient dans config/parametres.yaml."])


def tableau_zones_fixes(fiche: dict) -> HTML:
    """Zones de frottement qui ne sont pas calées, en grisé."""
    calees = {z for g in fiche["groupes_frottement"] for z in g["zones"]}
    return tableau("Les zones fixes : leur rugosité ne change dans aucune simulation", pd.DataFrame([{
        "Zone": z.replace("KF", "Z") + " (fixe)", "Secteur": v["secteur"],
        "Rugosité (mm)": nombre(v["ks_actuel"] * 1000), "Pourquoi elle est fixe": v["raison_fixe"],
    } for z, v in fiche["zones_fortran"].items() if z not in calees]), grise=True)


def tableau_simulations(plan: pd.DataFrame, params: list[dict], titre: str, n: int = 30,
                        libelles: list[str] | None = None, dessus: str = "", dessous: list[str] = ()) -> HTML:
    """Hypothèses des simulations : une ligne par combinaison, en unités affichées."""
    df = pd.DataFrame({"Simulation": plan["cas"].head(n)})
    if libelles:
        df["Réglage"] = libelles[:len(df)]
    for p in params:
        df[f'{p["libelle"]} ({p["unite"]})'] = [valeur(p, x) for x in plan[p["nom"]].head(n)]
    return tableau(titre + (f" (les {n} premières sur {len(plan)})" if len(plan) > n else ""), df,
                   "hypotheses", dessus=dessus, dessous=dessous)


NOMS_INDICATEURS = {
    "rmse_niveau": "Erreur sur le niveau d'eau",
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
        ligne = {"Indicateur": NOMS_INDICATEURS.get(code, code)}
        for t, tr in crit["troncons"].items():
            s = 1 - ind["seuil"][t] if un_moins else ind["seuil"][t]
            ligne[f'Seuil {NOMS_TRONCONS.get(t, t)} ({", ".join(tr["stations"])})'] = (
                f"au moins {nombre(s)}" if un_moins else f'au plus {nombre(s)} {ind["unite"]}')
        ligne["Nom dans erreurs.csv"] = code
        lignes.append(ligne)
    return tableau("Les 4 indicateurs de la note J et leurs seuils", pd.DataFrame(lignes),
                   dessous=["Les seuils se modifient dans config/critere.yaml."])


def signe(v: float, chiffres: int = 0) -> str:
    return f"{v:+.{chiffres}f}".replace(".", ",").replace("-", "−")


def _ecart(moyen: float, erreur: float, seuil: float, facteur: float, unite: str, plus: str, moins: str, quoi: str) -> str:
    """« +8 cm, simulation trop haute (erreur 10 cm, seuil respecté) »."""
    if np.isnan(moyen) or np.isnan(erreur):
        return f"aucune {quoi} comparée"
    sens = f"simulation {plus if moyen > 0 else moins}" if abs(moyen * facteur) >= 0.5 else "pas d'écart moyen"
    return (f"{signe(moyen * facteur) if abs(moyen * facteur) >= 0.5 else '0'} {unite}, {sens} (erreur {erreur * facteur:.0f} {unite}, "
            + ("seuil respecté ✓)" if erreur <= seuil else f"seuil de {seuil * facteur:.0f} {unite} dépassé ✗)"))


SOURCE_SHOM = ("Niveaux mesurés : SHOM (data.shom.fr), téléchargés automatiquement par l'outil. "
               "Écart = simulation moins mesure.")


def notes_maregraphes(crit: dict) -> list[str]:
    ind, (t1, t2) = crit["indicateurs"], list(crit["troncons"])
    cm = lambda t: f"{100 * ind['rmse_niveau']['seuil'][t]:.0f} cm"
    return [
        f"Erreur sur le niveau d'eau : à chaque minute, écart entre le niveau simulé et le niveau mesuré. Les écarts sont mis "
        f"au carré, on en fait la moyenne, puis on prend la racine (erreur quadratique moyenne). Exemple : 8 cm veut dire que "
        f"le modèle se trompe d'environ 8 cm sur la période. Seuils : {cm(t1)} de Royan à Pauillac, {cm(t2)} de Fort-Médoc à Bordeaux.",
        "Hauteur des pleines mers et des basses mers : + simulation trop haute, − simulation trop basse.",
        "Heure des pleines mers et des basses mers : + simulation en retard sur la réalité, − simulation en avance.",
        "Le premier chiffre est l'écart moyen, avec son signe. L'erreur entre parenthèses ne tient pas compte du signe : +10 cm à "
        "une marée et −10 cm à la suivante donnent un écart moyen nul, mais une erreur de 10 cm. C'est elle qu'on compare au seuil.",
        "Déphasage moyen : avance ou retard de la marée simulée, pleines et basses mers ensemble.",
        f"Critère de Nash : dit si la courbe simulée suit bien la courbe mesurée. 1 : parfait ; 0 : pas mieux que la moyenne des "
        f"mesures ; négatif : moins bien. Seuil visé : {nombre(1 - ind['nash']['seuil'][t1])}.",
    ]


def valeurs_maregraphes(erreurs: pd.DataFrame) -> pd.DataFrame:
    return erreurs.pivot_table(index="station", columns="indicateur", values="valeur", dropna=False)


def tableau_maregraphes(erreurs: pd.DataFrame, crit: dict, titre: str, genre: str = "resultats") -> HTML:
    """Une ligne par marégraphe : écarts signés, erreurs et seuils, avec l'explication de chaque colonne."""
    v = valeurs_maregraphes(erreurs)
    x = lambda s, c: float(v.at[s, c]) if s in v.index and c in v.columns else np.nan
    lignes = []
    for t, tr in crit["troncons"].items():
        seuil = {c: i["seuil"][t] for c, i in crit["indicateurs"].items()}
        for s in tr["stations"]:
            ligne, e = {"Marégraphe": s}, x(s, "rmse_niveau")
            ligne["Erreur sur le niveau d'eau"] = "pas de mesure" if np.isnan(e) else f"{100 * e:.0f} cm, " + (
                "seuil respecté ✓" if e <= seuil["rmse_niveau"] else f"seuil de {100 * seuil['rmse_niveau']:.0f} cm dépassé ✗")
            for g, nom, f, u, plus, moins in (("hauteur", "Hauteur", 100, "cm", "trop haute", "trop basse"),
                                              ("heure", "Heure", 1, "min", "en retard", "en avance")):
                for m, mer in (("pm", "pleine mer"), ("bm", "basse mer")):
                    ligne[f"{nom}, {mer}"] = _ecart(x(s, f"ecart_{g}_{m}"), x(s, f"err_{g}_{m}"),
                                                    seuil[f"err_{g}_pmbm"], f, u, plus, moins, mer)
            d = x(s, "dephasage")
            ligne["Déphasage moyen"] = "" if np.isnan(d) else (
                "0 min" if abs(d) < 0.5 else f"{signe(d)} min, simulation " + ("en retard" if d > 0 else "en avance"))
            n = x(s, "nash")
            ligne["Critère de Nash"] = "pas de mesure" if np.isnan(n) else f"{n:.3f}".replace(".", ",") + (
                " ✓" if n >= 1 - seuil["nash"] else f" ✗ (seuil {nombre(1 - seuil['nash'])})")
            lignes.append(ligne)
    return tableau(titre, pd.DataFrame(lignes), genre, dessus=SOURCE_SHOM, dessous=notes_maregraphes(crit))


def tableau_avant_apres(origine: pd.DataFrame, retenu: pd.DataFrame, J_origine: pd.Series, J_retenu: pd.Series, crit: dict,
                        genre: str = "resultats") -> HTML:
    """Réglage d'origine EGIS et réglage retenu côte à côte : où le calage améliore, où il dégrade."""
    a, b = valeurs_maregraphes(origine), valeurs_maregraphes(retenu)
    x = lambda v, s, c: float(v.at[s, c]) if s in v.index and c in v.columns else np.nan
    lignes = []
    for tr in crit["troncons"].values():
        for s in tr["stations"]:
            ja, jb = J_origine.get(s, np.nan), J_retenu.get(s, np.nan)
            avis = "" if np.isnan(ja + jb) else "le calage améliore" if jb < 0.95 * ja else (
                "le calage dégrade" if jb > 1.05 * ja else "à peu près pareil")
            lignes.append({
                "Marégraphe": s, "Effet du calage": avis,
                "Note J du marégraphe": f"{nombre(ja)} → {nombre(jb)}",
                "Erreur sur le niveau d'eau": f"{100 * x(a, s, 'rmse_niveau'):.0f} → {100 * x(b, s, 'rmse_niveau'):.0f} cm",
                "Erreur sur la hauteur des pleines et basses mers":
                    f"{100 * x(a, s, 'err_hauteur_pmbm'):.0f} → {100 * x(b, s, 'err_hauteur_pmbm'):.0f} cm",
                "Erreur sur l'heure des pleines et basses mers":
                    f"{x(a, s, 'err_heure_pmbm'):.0f} → {x(b, s, 'err_heure_pmbm'):.0f} min"})
    return tableau("Où le calage améliore le modèle, où il le dégrade", pd.DataFrame(lignes), genre,
                   dessus="Dans chaque case : réglage d'origine EGIS → réglage retenu.",
                   dessous=["« À peu près pareil » : la note du marégraphe change de moins de 5 %."])


def nom_en_clair(cas: str) -> str:
    """lot1_c007 -> lot 1, n° 7"""
    m = re.fullmatch(r"lot(\d+)_c(\d+)", str(cas))
    return f"lot {int(m[1])}, n° {int(m[2])}" if m else str(cas)


def tableau_effets(plages: list[tuple[float, float]], params: list[dict], cas: str) -> HTML:
    """Paramètres classés par leur effet : note J devinée la plus basse et la plus haute, d'une borne à l'autre."""
    ordre = sorted(range(len(params)), key=lambda i: plages[i][0] / plages[i][1])
    lecture = lambda r: ("agit fortement" if r >= 2 else "agit" if r >= 1.3 else "agit peu" if r >= 1.1 else "presque sans effet")
    return tableau("Les paramètres, du plus influent au moins influent", pd.DataFrame([{
        "Rang": r, "Paramètre": params[i]["libelle"], "Note J devinée la plus basse": nombre(plages[i][0]),
        "Note J devinée la plus haute": nombre(plages[i][1]), "Lecture": lecture(plages[i][1] / plages[i][0]),
    } for r, i in enumerate(ordre, 1)]), "metamodele", dessous=[
        f"Chaque ligne : ce paramètre va d'une borne à l'autre, les autres gardent leur valeur dans la meilleure simulation ({nom_en_clair(cas)}). "
        "Le tableau donne la note la plus basse et la plus haute de sa courbe.",
        "Grand écart entre les deux notes : le paramètre compte. Notes presque égales : il ne change presque rien.",
        "Lecture : agit fortement si la note haute vaut au moins 2 fois la basse ; agit, au moins 1,3 fois ; agit peu, au moins 1,1 fois.",
        "Ces notes sont devinées par le métamodèle, pas obtenues par des simulations."])
