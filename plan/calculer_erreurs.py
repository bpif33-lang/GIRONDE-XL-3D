#!/usr/bin/env python3
"""Calcule erreurs.csv : écarts entre niveaux simulés et observés (SHOM) aux marégraphes.

Pour chaque simulation reçue (journaux de l'orchestrateur) qui n'est pas encore dans erreurs.csv :
  1. lit la surface libre du .slf 2D aux 8 marégraphes (interpolation dans le triangle du maillage)
     et la ramène en m ZH (dzh de config/stations.yaml) ;
  2. date les enregistrements : date du .slf, sinon ORIGINAL DATE / HOUR OF TIME du .cas du cas ;
  3. télécharge les observations data.shom de la période (gardées en cache dans donnees/) ;
  4. compare sur la fenêtre après la mise en régime (sorties.debut_sortie_h des réglages) et
     calcule les indicateurs de config/critere.yaml :
       rmse_niveau, biais_niveau (m), nash (-) : sur les niveaux, observations ramenées aux
         instants simulés ;
       err_hauteur_pmbm (m), err_heure_pmbm (min), dephasage (min) : sur les pleines et basses
         mers appariées (simulé - observé ; dephasage > 0 : la simulation est en retard), chaque
         sommet étant ajusté par une parabole sur plus ou moins une heure ;
       ecart_hauteur_pm, err_hauteur_pm, ecart_heure_pm, err_heure_pm, et de même _bm : les mêmes
         écarts, pleines mers et basses mers à part (écart moyen signé, erreur quadratique) ;
  5. ajoute les lignes à erreurs.csv (cas, episode, station, indicateur, valeur) et écrit la
     comparaison détaillée dans resultats/<simulation>/comparaison.csv.
Un indicateur incalculable (observations insuffisantes, pas de pleine mer dans la fenêtre...) est
laissé vide : le cas est alors écarté du krigeage (voir echecs.traitement).

    python plan/calculer_erreurs.py --campagne essai1 --reglages config/calage_essai1.yaml
    python plan/calculer_erreurs.py --campagne essai1 --reglages ... --recalculer   # tout refaire
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd
import yaml
from scipy.signal import find_peaks

import choisir_episodes as ce
import generer_plan as gp
import reglages as rg
import selafin

RACINE = Path(__file__).resolve().parents[1]
CRITERE_DEFAUT = RACINE / "config" / "critere.yaml"
STATIONS_DEFAUT = RACINE / "config" / "stations.yaml"
INDICATEURS = ["rmse_niveau", "biais_niveau", "nash", "err_hauteur_pmbm", "err_heure_pmbm", "dephasage",
               # pleines mers (pm) et basses mers (bm) à part, pour l'affichage : écart moyen avec son signe, et erreur
               *[f"{q}_{g}_{m}" for g in ("hauteur", "heure") for m in ("pm", "bm") for q in ("ecart", "err")]]
COMPARAISON_DEFAUT = {"variable": "FREE SURFACE", "couverture_min": 0.8, "ecart_obs_max_min": 15,
                      "lissage_obs_min": 20, "appariement_max_h": 3, "demi_fenetre_extremum_min": 60}


# ---------------------------------------------------------------------------
# Simulations à traiter
# ---------------------------------------------------------------------------
def simulations_recues(dossier: Path) -> pd.DataFrame:
    """Simulations dont le résultat est arrivé, d'après les journaux de l'orchestrateur."""
    journaux = sorted(dossier.glob("orchestrateur_vague_*.csv"))
    if not journaux:
        raise SystemExit(f"aucun journal d'orchestrateur dans {dossier}")
    j = pd.concat([pd.read_csv(f, dtype=str) for f in journaux], ignore_index=True)
    j = j[j["fichier"].notna()].drop_duplicates("cas", keep="last")
    return j[["cas", "fichier"]].rename(columns={"cas": "simulation"}).reset_index(drop=True)


def decouper(simulation: str, episodes: list[str]) -> tuple[str, str | None]:
    """lot1_c001_VE-etiage -> (lot1_c001, VE-etiage) ; sans épisodes : (lot1_c001, None)."""
    for e in sorted(episodes, key=len, reverse=True):
        if simulation.endswith("_" + e):
            return simulation[: -len(e) - 1], e
    return simulation, None


def date_origine(slf: selafin.Selafin, fichier_cas: Path | None, debut_episode: str | None) -> pd.Timestamp:
    """Date-heure (UTC) du temps 0 de la simulation."""
    if slf.date and slf.date[0] > 1900:
        return pd.Timestamp(*slf.date)
    if fichier_cas is not None and fichier_cas.exists():
        cas = fichier_cas.read_text(encoding="latin-1")
        d = re.search(r"^ORIGINAL DATE OF TIME\s*[=:]\s*(\d+)\s*;\s*(\d+)\s*;\s*(\d+)", cas, re.MULTILINE)
        if d:
            h = re.search(r"^ORIGINAL HOUR OF TIME\s*[=:]\s*(\d+)\s*;\s*(\d+)\s*;\s*(\d+)", cas, re.MULTILINE)
            hms = [int(v) for v in h.groups()] if h else [0, 0, 0]
            return pd.Timestamp(*[int(v) for v in d.groups()], *hms)
    if debut_episode:
        return pd.Timestamp(debut_episode)
    raise ValueError("date d'origine introuvable (ni dans le .slf, ni dans le .cas, ni dans l'épisode)")


# ---------------------------------------------------------------------------
# Indicateurs
# ---------------------------------------------------------------------------
def extrema(t: pd.DatetimeIndex, z: np.ndarray, pas_s: float, demi_fenetre_min: float,
            detection: np.ndarray | None = None) -> pd.DataFrame:
    """Pleines (PM) et basses (BM) mers. Repérées sur « detection » (série lissée, défaut z), puis
    instant et hauteur donnés par une parabole ajustée aux moindres carrés sur z, à plus ou moins
    demi_fenetre_min autour du sommet : robuste au bruit des mesures et au pas d'enregistrement."""
    lignes = []
    det = z if detection is None else detection
    distance = max(1, int(4 * 3600 / pas_s))             # au moins 4 h entre deux PM (ou deux BM)
    ts = (t - t[0]).total_seconds().to_numpy() / 60.0    # minutes
    for type_, signe in (("PM", 1.0), ("BM", -1.0)):
        ok = np.isfinite(det)
        pics, _ = find_peaks(np.where(ok, signe * det, -np.inf), distance=distance, prominence=0.2)
        for i in pics:
            fen = (np.abs(ts - ts[i]) <= demi_fenetre_min) & np.isfinite(z)
            if ts[i] - ts[0] < demi_fenetre_min or ts[-1] - ts[i] < demi_fenetre_min or fen.sum() < 3:
                continue                                  # sommet trop près du bord : pas fiable
            a, b, c = np.polyfit(ts[fen] - ts[i], z[fen], 2)
            if signe * a >= 0:
                continue                                  # pas un sommet
            dt = float(np.clip(-b / (2 * a), -demi_fenetre_min, demi_fenetre_min))
            lignes.append({"type": type_, "t": t[i] + pd.Timedelta(minutes=dt), "z": a * dt * dt + b * dt + c})
    return pd.DataFrame(lignes, columns=["type", "t", "z"])


def apparier(sim: pd.DataFrame, obs: pd.DataFrame, max_h: float) -> pd.DataFrame:
    """Chaque extremum observé avec l'extremum simulé du même type le plus proche (<= max_h)."""
    paires = []
    for _, o in obs.iterrows():
        cand = sim[sim["type"] == o["type"]]
        if cand.empty:
            continue
        ecart = (cand["t"] - o["t"]).abs()
        k = ecart.idxmin()
        if ecart[k] <= pd.Timedelta(hours=max_h):
            paires.append({"type": o["type"], "dt_min": (cand.at[k, "t"] - o["t"]).total_seconds() / 60,
                           "dz_m": cand.at[k, "z"] - o["z"]})
    return pd.DataFrame(paires, columns=["type", "dt_min", "dz_m"])


def indicateurs(t: pd.DatetimeIndex, zs: np.ndarray, obs: pd.Series, cmp: dict) -> tuple[dict, pd.DataFrame]:
    """Indicateurs d'une station sur la fenêtre comparée ; série comparée pour contrôle."""
    vide = {k: np.nan for k in INDICATEURS}
    obs = obs.dropna().sort_index()
    if len(t) < 2 or obs.empty:
        return vide, pd.DataFrame()
    # observations aux instants simulés (interpolation linéaire, sauf dans les trous)
    tous = obs.index.union(t)
    zo = obs.reindex(tous).interpolate(method="time", limit_area="inside")
    proche = pd.Series(obs.index, index=obs.index).reindex(tous, method="nearest")
    ecart = np.abs((tous - pd.DatetimeIndex(proche.values)).total_seconds())
    zo[ecart > cmp["ecart_obs_max_min"] * 60] = np.nan
    zo = zo.reindex(t).to_numpy()
    serie = pd.DataFrame({"t": t, "simule_mZH": zs, "observe_mZH": zo})
    ok = np.isfinite(zo) & np.isfinite(zs)
    if ok.mean() < cmp["couverture_min"]:
        return vide, serie
    e = zs[ok] - zo[ok]
    res = dict(vide)
    res["rmse_niveau"] = float(np.sqrt(np.mean(e ** 2)))
    res["biais_niveau"] = float(np.mean(e))
    var = np.sum((zo[ok] - zo[ok].mean()) ** 2)
    res["nash"] = float(1 - np.sum(e ** 2) / var) if var > 0 else np.nan
    # pleines et basses mers : observations lissées, sur leur propre pas de temps
    fen = obs[t[0]:t[-1]]
    if len(fen) > 3:
        pas_o = float(np.median(np.diff(fen.index.values).astype("timedelta64[s]").astype(float)))
        liss = fen.rolling(f"{int(cmp['lissage_obs_min'])}min", center=True).mean()
        pas_s = float(np.median(np.diff(t.values).astype("timedelta64[s]").astype(float)))
        df = float(cmp["demi_fenetre_extremum_min"])
        p = apparier(extrema(t, zs, pas_s, df),
                     extrema(fen.index, fen.to_numpy(), pas_o, df, detection=liss.to_numpy()),
                     cmp["appariement_max_h"])
        if not p.empty:
            res["err_hauteur_pmbm"] = float(np.sqrt(np.mean(p["dz_m"] ** 2)))
            res["err_heure_pmbm"] = float(np.sqrt(np.mean(p["dt_min"] ** 2)))
            res["dephasage"] = float(np.mean(p["dt_min"]))
            for type_, m in (("PM", "pm"), ("BM", "bm")):
                q = p[p["type"] == type_]
                for g, colonne in (("hauteur", "dz_m"), ("heure", "dt_min")):
                    if len(q):
                        res[f"ecart_{g}_{m}"] = float(np.mean(q[colonne]))
                        res[f"err_{g}_{m}"] = float(np.sqrt(np.mean(q[colonne] ** 2)))
    return res, serie


# ---------------------------------------------------------------------------
# Programme
# ---------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--campagne", help="défaut : campagne.nom des réglages")
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT)
    ap.add_argument("--critere", type=Path, default=CRITERE_DEFAUT)
    ap.add_argument("--stations", type=Path, default=STATIONS_DEFAUT)
    ap.add_argument("--fiche", type=Path, default=gp.FICHE_DEFAUT)
    ap.add_argument("--recalculer", action="store_true", help="refait les simulations déjà dans erreurs.csv")
    args = ap.parse_args()

    r = rg.lire_reglages(args.reglages)
    campagne = args.campagne or r["campagne"]["nom"]
    if not campagne:
        ap.error("nom de campagne absent : --campagne ou campagne.nom dans les réglages")
    dossier = RACINE / "campagnes" / campagne
    crit = ce.lire_yaml(args.critere)
    cmp = {**COMPARAISON_DEFAUT, **(crit.get("comparaison") or {})}
    st = ce.lire_yaml(args.stations)
    stations = st["stations"]
    attendues = [s for t in crit["troncons"].values() for s in t["stations"]]
    manque = sorted(set(attendues) - set(stations))
    if manque:
        raise SystemExit(f"stations du critère absentes de {args.stations.name} : {manque}")
    episodes = rg.episodes(r)
    noms_ep = [e["nom"] for e in episodes]
    debut_ep = {e["nom"]: e["debut"] for e in episodes}
    debut_cmp_h = float(r["sorties"]["debut_sortie_h"] or 0)
    fichier_cas = Path(gp.lire_fiche(args.fiche)["modele"]["fichier_cas"]).name
    cache = RACINE / "donnees"

    chemin_err = dossier / "erreurs.csv"
    colonnes = ["cas", "episode", "station", "indicateur", "valeur"] if noms_ep else \
               ["cas", "station", "indicateur", "valeur"]
    erreurs = pd.read_csv(chemin_err) if chemin_err.exists() else pd.DataFrame(columns=colonnes)
    if noms_ep and "episode" not in erreurs.columns:
        erreurs.insert(1, "episode", pd.NA)
    faits = set(zip(erreurs["cas"], erreurs["episode"])) if "episode" in erreurs.columns \
        else set(zip(erreurs["cas"], [None] * len(erreurs)))

    sims = simulations_recues(dossier)
    a_faire = []
    for _, s in sims.iterrows():
        cas, ep = decouper(s["simulation"], noms_ep)
        if noms_ep and ep is None:
            print(f"  {s['simulation']} : épisode inconnu des réglages, ignoré")
            continue
        if (cas, ep) in faits and not args.recalculer:
            continue
        a_faire.append((s["simulation"], cas, ep, dossier / s["fichier"]))
    print(f"{campagne} : {len(sims)} simulations reçues, {len(a_faire)} à traiter "
          f"(fenêtre comparée : après {debut_cmp_h:g} h)")

    nouvelles = []
    for sim, cas, ep, chemin in a_faire:
        f = selafin.Selafin(chemin)
        t0 = date_origine(f, dossier / "cas" / sim / fichier_cas, debut_ep.get(ep))
        t = t0 + pd.to_timedelta(f.temps, unit="s")
        garde = f.temps >= debut_cmp_h * 3600 - 1e-6
        t = t[garde]
        if len(t) < 2:
            print(f"  {sim} : moins de deux enregistrements après {debut_cmp_h:g} h, rien à comparer")
        resume = []
        series = []
        for nom in attendues:
            s = stations[nom]
            try:
                noeuds, poids = f.localiser(float(s["x"]), float(s["y"]))
                zs = f.serie(cmp["variable"], noeuds, poids)[garde] + float(s["dzh"])
            except ValueError as e:
                print(f"  {sim} {nom} : {e}")
                zs = np.full(len(t), np.nan)
            obs = ce.niveaux_shom(int(s["id_shom"]), int(st.get("source_shom", 1)),
                                  t[0] - pd.Timedelta(hours=1) if len(t) else t0,
                                  (t[-1] if len(t) else t0) + pd.Timedelta(hours=1), cache)
            obs = obs[(t[0] - pd.Timedelta(hours=1) if len(t) else t0):
                      (t[-1] if len(t) else t0) + pd.Timedelta(hours=1)]
            res, serie = indicateurs(t, zs, obs, cmp)
            for ind, v in res.items():
                ligne = {"cas": cas, "station": nom, "indicateur": ind, "valeur": v}
                if noms_ep:
                    ligne["episode"] = ep
                nouvelles.append(ligne)
            if not serie.empty:
                series.append(serie.assign(station=nom))
            resume.append(f"{nom} " + ("–" if np.isnan(res["rmse_niveau"]) else f"{res['rmse_niveau']:.3f}"))
        if series:
            (chemin.parent / "comparaison.csv").parent.mkdir(parents=True, exist_ok=True)
            pd.concat(series).to_csv(chemin.parent / "comparaison.csv", index=False, float_format="%.4f")
        print(f"  {sim} (origine {t0:%Y-%m-%d %H:%M} UTC) rmse (m) : " + ", ".join(resume))

    if not nouvelles:
        print("Rien de nouveau.")
        return
    nouv = pd.DataFrame(nouvelles)[colonnes]
    if args.recalculer and not erreurs.empty:
        refaits = set(zip(nouv["cas"], nouv["episode"] if noms_ep else [None] * len(nouv)))
        cle = zip(erreurs["cas"], erreurs["episode"] if "episode" in erreurs.columns else [None] * len(erreurs))
        erreurs = erreurs[[k not in refaits for k in cle]]
    total = pd.concat([erreurs[colonnes] if not erreurs.empty else None, nouv], ignore_index=True)
    total.to_csv(chemin_err, index=False, float_format="%.6g")
    vides = nouv[nouv["indicateur"].isin(crit["indicateurs"]) & nouv["valeur"].isna()]
    print(f"\n{len(nouv)} lignes ajoutées à {chemin_err}")
    if not vides.empty:
        print(f"ATTENTION : {len(vides)} indicateurs du critère vides "
              f"({', '.join(sorted(set(vides['station'])))}) : ces cas seront écartés du krigeage.")


if __name__ == "__main__":
    main()
