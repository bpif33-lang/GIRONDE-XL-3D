#!/usr/bin/env python3
"""Propose des épisodes de calage qui croisent marnage et débit fluvial.

Pour chaque début possible (chaque jour à 0 h UTC de la période), l'épisode a la durée de
campagne.duree_simulee_h (calage.yaml) ; seule la partie comparée, après sorties.debut_sortie_h,
compte. Sur cette partie, le script calcule :
  - le débit moyen Garonne + Dordogne (Hub'Eau, débits moyens journaliers) ;
  - le marnage moyen au marégraphe de référence (data.shom), image du coefficient de marée ;
  - la part de données présentes à chacun des 8 marégraphes du critère.
Il classe ensuite les épisodes complets en 4 classes : VE-etiage, VE-crue, ME-etiage, ME-crue
(vives-eaux / mortes-eaux selon le marnage, étiage / crue selon le débit, seuils en quantiles)
et propose les plus marqués de chaque classe, sans recouvrement ni chevauchement des périodes
exclues.

Sorties (dans le dossier de cache) : episodes_candidats.csv (tous les débuts possibles),
episodes_proposes.csv, episodes_proposes.png, et à l'écran un extrait à recopier dans la section
episodes de calage.yaml (les mots-clés du .cas restent à compléter).

Réglages : config/choix_episodes.yaml ; marégraphes : config/stations.yaml.

    python plan/choisir_episodes.py
    python plan/choisir_episodes.py --reglages config/calage_essai2.yaml
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

import reglages as rg

RACINE = Path(__file__).resolve().parents[1]
CHOIX_DEFAUT = RACINE / "config" / "choix_episodes.yaml"
STATIONS_DEFAUT = RACINE / "config" / "stations.yaml"
URL_HUBEAU = "https://hubeau.eaufrance.fr/api/v2/hydrometrie/obs_elab"
URL_SHOM = "https://services.data.shom.fr/maregraphie/observation/json"
DEMI_MAREE = pd.Timedelta(minutes=745)          # 12 h 25 : une marée semi-diurne
CLASSES = ["VE-etiage", "VE-crue", "ME-etiage", "ME-crue"]


def lire_yaml(chemin: Path) -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f)


def lire_json(url: str, essais: int = 3) -> dict:
    for k in range(essais):
        try:
            with urllib.request.urlopen(url, timeout=120) as rep:
                return json.load(rep)
        except Exception as e:                    # réseau, service indisponible
            if k == essais - 1:
                raise RuntimeError(f"échec du téléchargement : {url}\n  {e}") from e
            time.sleep(5 * (k + 1))


# ---------------------------------------------------------------------------
# Téléchargements (gardés en cache)
# ---------------------------------------------------------------------------
def debits_journaliers(code_site: str, debut: str, fin: str, cache: Path) -> pd.Series:
    """Débits moyens journaliers (m3/s) d'une station Hub'Eau."""
    fichier = cache / "debits" / f"{code_site}_{debut}_{fin}.csv"
    if fichier.exists():
        s = pd.read_csv(fichier, index_col=0, parse_dates=True).iloc[:, 0]
        return s
    params = {"code_entite": code_site, "grandeur_hydro_elab": "QmnJ",
              "date_debut_obs_elab": debut, "date_fin_obs_elab": fin, "size": 20000}
    data = lire_json(f"{URL_HUBEAU}?{urllib.parse.urlencode(params)}").get("data", [])
    if not data:
        raise RuntimeError(f"Hub'Eau : aucun débit pour {code_site} entre {debut} et {fin}")
    # Hub'Eau peut renvoyer chaque jour deux fois (valeur de la station et du site) : une par date
    s = pd.Series({pd.Timestamp(d["date_obs_elab"]): d["resultat_obs_elab"] / 1000.0   # l/s -> m3/s
                   for d in sorted(data, key=lambda d: d.get("code_station") is not None)
                   if d.get("resultat_obs_elab") is not None}).sort_index()
    s.name = code_site
    fichier.parent.mkdir(parents=True, exist_ok=True)
    s.to_csv(fichier)
    return s


def niveaux_shom(id_shom: int, source: int, debut: pd.Timestamp, fin: pd.Timestamp,
                 cache: Path) -> pd.Series:
    """Hauteurs observées (m ZH) d'un marégraphe data.shom, téléchargées mois par mois."""
    morceaux = []
    mois = pd.Timestamp(debut.year, debut.month, 1)
    recent = pd.Timestamp.now(tz=None).normalize() - pd.Timedelta(days=7)
    while mois <= fin:
        suivant = mois + pd.offsets.MonthBegin(1)
        fichier = cache / "shom" / f"{id_shom}_s{source}_{mois:%Y-%m}.csv"
        if fichier.exists():
            s = pd.read_csv(fichier, index_col=0, parse_dates=True).iloc[:, 0]
        else:
            url = (f"{URL_SHOM}/{id_shom}/?sources={source}"
                   f"&dtStart={mois:%Y-%m-%dT%H:%M:%SZ}&dtEnd={suivant:%Y-%m-%dT%H:%M:%SZ}")
            data = lire_json(url).get("data", [])
            s = pd.Series({pd.Timestamp(dt.datetime.strptime(d["timestamp"], "%Y/%m/%d %H:%M:%S")): d["value"]
                           for d in data if d.get("value") is not None}, dtype=float).sort_index()
            s.name = str(id_shom)
            if suivant < recent:                     # mois complet : gardé en cache
                fichier.parent.mkdir(parents=True, exist_ok=True)
                s.to_csv(fichier)
        morceaux.append(s)
        mois = suivant
    s = pd.concat(morceaux)
    return s[~s.index.duplicated()].sort_index()


# ---------------------------------------------------------------------------
# Indicateurs par épisode
# ---------------------------------------------------------------------------
def marnage_glissant(niveaux: pd.Series) -> pd.Series:
    """Marnage sur une marée glissante (max - min sur 12 h 25), au pas de 10 min."""
    s = niveaux.resample("10min").mean()
    n = int(DEMI_MAREE / pd.Timedelta("10min"))
    return (s.rolling(n, center=True, min_periods=int(0.8 * n)).max()
            - s.rolling(n, center=True, min_periods=int(0.8 * n)).min())


def presence(niveaux: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """1 si au moins une donnée dans le pas de 10 min, 0 sinon, sur tout l'index."""
    return niveaux.resample("10min").count().reindex(index, fill_value=0).clip(upper=1)


def candidats(debit: pd.Series, marnage: pd.Series, presences: pd.DataFrame,
              debuts: pd.DatetimeIndex, debut_cmp_h: float, duree_h: float) -> pd.DataFrame:
    """Une ligne par début possible : débit, marnage, complétude de chaque marégraphe."""
    q = debit.resample("10min").ffill()
    lignes = []
    for t0 in debuts:
        a, b = t0 + pd.Timedelta(hours=debut_cmp_h), t0 + pd.Timedelta(hours=duree_h)
        ligne = {"debut": t0, "debit_m3s": q[a:b].mean(), "marnage_m": marnage[a:b].mean()}
        ligne.update({f"completude_{c}": presences[c][a:b].mean() for c in presences.columns})
        lignes.append(ligne)
    return pd.DataFrame(lignes)


def classer(df: pd.DataFrame, bas: float, haut: float, completude_min: float,
            exclusions: list[tuple[pd.Timestamp, pd.Timestamp]], duree_h: float) -> pd.DataFrame:
    """Ajoute seuils, classe et score ; marque les épisodes utilisables."""
    df = df.copy()
    cols = [c for c in df.columns if c.startswith("completude_")]
    df["completude_min"] = df[cols].min(axis=1)
    fin = df["debut"] + pd.Timedelta(hours=duree_h)
    df["exclu"] = False
    for a, b in exclusions:
        df["exclu"] |= (df["debut"] < b) & (fin > a)
    df["utilisable"] = (df["completude_min"] >= completude_min) & ~df["exclu"] \
        & df["debit_m3s"].notna() & df["marnage_m"].notna()
    m, q = df["marnage_m"], df["debit_m3s"]
    m_bas, m_haut, q_bas, q_haut = m.quantile(bas), m.quantile(haut), q.quantile(bas), q.quantile(haut)
    df.attrs.update(marnage_bas=m_bas, marnage_haut=m_haut, debit_bas=q_bas, debit_haut=q_haut)
    maree = np.where(m >= m_haut, "VE", np.where(m <= m_bas, "ME", ""))
    fleuve = np.where(q >= q_haut, "crue", np.where(q <= q_bas, "etiage", ""))
    df["classe"] = [f"{a}-{b}" if a and b else "" for a, b in zip(maree, fleuve)]
    # score : rangs (0 à 1) dans le sens de la classe ; plus il est élevé, plus l'épisode est marqué
    rm, rq = m.rank(pct=True), q.rank(pct=True)
    df["score"] = np.nan
    for c in CLASSES:
        sel = df["classe"] == c
        sm = rm[sel] if c.startswith("VE") else 1 - rm[sel]
        sq = rq[sel] if c.endswith("crue") else 1 - rq[sel]
        df.loc[sel, "score"] = sm + sq
    return df


def proposer(df: pd.DataFrame, n: int, duree_h: float) -> pd.DataFrame:
    """Les n épisodes les plus marqués de chaque classe, sans recouvrement entre eux."""
    retenus = []
    ecart = pd.Timedelta(hours=duree_h)
    for c in CLASSES:
        pris = []
        for _, l in df[(df["classe"] == c) & df["utilisable"]].sort_values("score", ascending=False).iterrows():
            if all(abs(l["debut"] - p["debut"]) >= ecart for p in retenus + pris):
                pris.append(l)
            if len(pris) == n:
                break
        retenus += pris
    return pd.DataFrame(retenus).reset_index(drop=True)


def figure(df: pd.DataFrame, props: pd.DataFrame, duree_h: float, chemin: Path, ref: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    couleurs = dict(zip(CLASSES, ["#1f77b4", "#d62728", "#2ca02c", "#9467bd"]))
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(14, 6), sharex=True)
    a1.plot(df["debut"], df["debit_m3s"], color="0.3", lw=1)
    a1.axhline(df.attrs["debit_bas"], color="0.6", ls="--", lw=0.8)
    a1.axhline(df.attrs["debit_haut"], color="0.6", ls="--", lw=0.8)
    a1.set_ylabel("Débit Garonne + Dordogne (m³/s)")
    a2.plot(df["debut"], df["marnage_m"], color="0.3", lw=1)
    a2.axhline(df.attrs["marnage_bas"], color="0.6", ls="--", lw=0.8)
    a2.axhline(df.attrs["marnage_haut"], color="0.6", ls="--", lw=0.8)
    a2.set_ylabel(f"Marnage moyen à {ref} (m)")
    for _, l in props.iterrows():
        for a in (a1, a2):
            a.axvspan(l["debut"], l["debut"] + pd.Timedelta(hours=duree_h),
                      color=couleurs[l["classe"]], alpha=0.35, lw=0)
    for c, col in couleurs.items():
        a1.plot([], [], color=col, lw=6, alpha=0.5, label=c)
    a1.legend(loc="upper right", ncol=4, fontsize=8)
    a1.set_title("Épisodes proposés (bandes) ; tirets : seuils des classes")
    fig.tight_layout()
    fig.savefig(chemin, dpi=110)
    plt.close(fig)


def extrait_yaml(props: pd.DataFrame) -> str:
    lignes = ["episodes:"]
    for c in CLASSES:
        sous = props[props["classe"] == c]
        for k, (_, l) in enumerate(sous.iterrows()):
            nom = c if k == 0 else f"{c}-{k + 1}"
            lignes += [f"  - nom: {nom}",
                       f"    debut: {l['debut']:%Y-%m-%dT%H:%M}   # débit {l['debit_m3s']:.0f} m3/s, "
                       f"marnage {l['marnage_m']:.2f} m",
                       "    poids: 1",
                       "    mots_cles: {}                    # à compléter : date d'origine, fichiers de forçage..."]
    return "\n".join(lignes)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--choix", type=Path, default=CHOIX_DEFAUT)
    ap.add_argument("--stations", type=Path, default=STATIONS_DEFAUT)
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT,
                    help="réglages de campagne : durée des épisodes et début de la partie comparée")
    args = ap.parse_args()

    ch, st, r = lire_yaml(args.choix), lire_yaml(args.stations), rg.lire_reglages(args.reglages)
    duree_h = float(r["campagne"]["duree_simulee_h"] or 0)
    if duree_h <= 0:
        raise SystemExit("campagne.duree_simulee_h absente des réglages : durée des épisodes inconnue")
    debut_cmp_h = float(r["sorties"]["debut_sortie_h"] or 0)
    cache = RACINE / ch["dossier_cache"]
    d0, d1 = pd.Timestamp(ch["periode"]["debut"]), pd.Timestamp(ch["periode"]["fin"])
    print(f"Période {d0:%Y-%m-%d} – {d1:%Y-%m-%d} ; épisodes de {duree_h:g} h, "
          f"comparés après {debut_cmp_h:g} h")

    print("Débits (Hub'Eau)...")
    debit = sum(debits_journaliers(code, f"{d0:%Y-%m-%d}", f"{d1:%Y-%m-%d}", cache)
                for code in ch["debits"].values()).dropna()
    print("Niveaux (data.shom), mois par mois...")
    niveaux = {}
    for nom, s in st["stations"].items():
        niveaux[nom] = niveaux_shom(int(s["id_shom"]), int(st.get("source_shom", 1)), d0,
                                    d1 + pd.Timedelta(days=2), cache)
        print(f"  {nom:<12} {len(niveaux[nom]):>8} valeurs")
    ref = ch["maregraphe_marnage"]
    marnage = marnage_glissant(niveaux[ref])
    index = pd.date_range(d0, d1 + pd.Timedelta(days=2), freq="10min")
    presences = pd.DataFrame({nom: presence(s, index) for nom, s in niveaux.items()})

    debuts = pd.date_range(d0, d1 - pd.Timedelta(hours=duree_h), freq="D")
    exclusions = [(pd.Timestamp(e["debut"]), pd.Timestamp(e["fin"])) for e in ch.get("exclure") or []]
    df = classer(candidats(debit, marnage, presences, debuts, debut_cmp_h, duree_h),
                 float(ch["classes"]["bas"]), float(ch["classes"]["haut"]),
                 float(ch["completude_min"]), exclusions, duree_h)
    props = proposer(df, int(ch["propositions_par_classe"]), duree_h)

    cache.mkdir(parents=True, exist_ok=True)
    df.to_csv(cache / "episodes_candidats.csv", index=False, float_format="%.3f")
    props.to_csv(cache / "episodes_proposes.csv", index=False, float_format="%.3f")
    figure(df, props, duree_h, cache / "episodes_proposes.png", ref)

    a = df.attrs
    print(f"\nSeuils : marnage ME <= {a['marnage_bas']:.2f} m, VE >= {a['marnage_haut']:.2f} m ; "
          f"débit étiage <= {a['debit_bas']:.0f} m3/s, crue >= {a['debit_haut']:.0f} m3/s")
    print(f"{int(df['utilisable'].sum())} débuts utilisables sur {len(df)} "
          f"(complétude >= {ch['completude_min']:.0%} aux 8 marégraphes, hors périodes exclues)")
    for c in CLASSES:
        n = int(((df["classe"] == c) & df["utilisable"]).sum())
        print(f"  {c:<10} {n:>4} débuts possibles" + ("  <- aucun : élargir les quantiles ou la période" if n == 0 else ""))
    if props.empty:
        print("\nAucun épisode proposé.")
        return
    print("\nÉpisodes proposés :")
    print(props[["classe", "debut", "debit_m3s", "marnage_m", "completude_min"]]
          .to_string(index=False, float_format=lambda v: f"{v:.2f}"))
    print(f"\nFichiers : {cache / 'episodes_proposes.csv'}, {cache / 'episodes_proposes.png'}")
    print("\nÀ recopier (après choix) dans la section episodes de calage.yaml :\n")
    print(extrait_yaml(props))


if __name__ == "__main__":
    main()
