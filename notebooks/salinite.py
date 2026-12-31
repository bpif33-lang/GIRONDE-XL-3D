"""Calage de la salinité : quelques essais choisis à la main, comparés aux mesures.

Utilisé par 02_calage_salinite.ipynb. L'envoi dans GitLab, le suivi et la récupération sont ceux du calage hydraulique (pilote.py et
plan/orchestrateur.py) ; l'écriture des trois réglages est dans plan/essais_salinite.py. Pas de métamodèle : le sel met longtemps à
s'établir, les simulations sont longues, donc peu nombreuses.

Tout est rangé dans campagnes/<nom>/ : essais.yaml, cas/, resultats/ (3D), series/ (salinité lue aux points de mesure).
"""
from __future__ import annotations

import re
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from IPython.display import display
from matplotlib.dates import DateFormatter

import pilote                                   # ajoute plan/ au chemin de recherche
from pilote import RACINE, Arret
import affichage as af
import essais_salinite as es
import generer_plan as gp
import orchestrateur as orch
import reglages as rg
from selafin import Selafin

ORIGINE = "origine"
ACTUEL = "modele_actuel"
OCTETS_PAR_INSTANT = 58251 * 9 * 2 * 4          # maillage de Gironde XL, 9 plans, deux variables 3D (altitude et salinité)
SEUIL_ECART = 0.05                              # moins de 5 % d'écart sur l'erreur : « pareil »
TOLERANCE = pd.Timedelta(minutes=30)            # écart de temps accepté entre un instant du modèle et la mesure
CELLULES = {"regler": "1.1", "preparer": "2.1", "verifier": "3.1", "lancer": "3.2", "suivre": "3.3", "comparer": "4.1", "detailler": "4.2"}


def gl(v: float, signe: bool = False) -> str:
    return "–" if v is None or not np.isfinite(v) else (f"{v:+.1f}" if signe else f"{v:.1f}").replace("-0.0", "0.0").replace("+0.0", "0.0").replace(".", ",")


def lire_mesures(fichier: Path) -> pd.Series:
    """Salinité mesurée (heures UTC), à partir d'un CSV avec une colonne de date et une colonne de salinité."""
    if not fichier.exists():
        raise Arret(f"le fichier de mesures {fichier} n'existe pas")
    try:
        df = pd.read_csv(fichier, sep=None, engine="python", dtype=str, encoding="utf-8-sig", comment="#")
    except Exception as e:
        raise Arret(f"{fichier.name} est illisible ({e})") from None
    trouver = lambda *debuts: next((c for c in df.columns if str(c).strip().lower().startswith(debuts)), None)
    c_t, c_s = trouver("date", "time", "temps"), trouver("salin", "psal", "sal")
    if c_t is None or c_s is None:
        raise Arret(f"{fichier.name} : il faut une colonne « date » et une colonne « salinite ». Colonnes trouvées : {', '.join(map(str, df.columns))}")
    francais = df[c_t].str.contains("/", na=False).any()
    t = pd.to_datetime(df[c_t], utc=True, errors="coerce", dayfirst=francais, format="mixed").dt.tz_localize(None)
    s = pd.Series(pd.to_numeric(df[c_s].str.strip().str.replace(",", "."), errors="coerce").values, index=pd.DatetimeIndex(t))
    s = s[s.index.notna() & s.between(0, 45).values].sort_index()
    if s.empty:
        raise Arret(f"{fichier.name} : aucune mesure lisible (date en UTC, salinité entre 0 et 45)")
    return s[~s.index.duplicated()]


def lire_series(chemin: Path, points: dict[str, dict], debut: pd.Timestamp) -> pd.DataFrame:
    """Salinité simulée à chaque point de mesure, à sa profondeur sous la surface."""
    f = Selafin(chemin)
    plans = f.iparam[6]
    if plans < 2 or f.npas == 0:
        raise Arret(f"{chemin.name} n'est pas un résultat 3D complet")
    n2, sortie = f.npoin // plans, {}
    v_sel = next((n for n in f.noms if n.upper().startswith("SALINIT")), None)
    v_z = next((n for n in f.noms if n.upper().startswith(("ELEVATION Z", "COTE Z"))), None)
    if v_sel is None or v_z is None:
        raise Arret(f"{chemin.name} ne contient pas l'altitude et la salinité (variables : {', '.join(f.noms)})")
    base = type("Couche", (), {"ikle": f.ikle[: f.nelem // (plans - 1)], "x": f.x, "y": f.y, "chemin": f.chemin})
    for nom, p in points.items():
        try:
            noeuds, poids = Selafin.localiser(base, p["x"], p["y"])
        except ValueError:
            raise Arret(f"point de mesure {nom} : position ({p['x']:.0f}, {p['y']:.0f}) hors du maillage") from None
        z, s = (np.column_stack([f.serie(v, noeuds + k * n2, poids) for k in range(plans)]) for v in (v_z, v_sel))
        sortie[nom] = [np.interp(zi[-1] - p["profondeur_m"], zi, si) for zi, si in zip(z, s)]
    t0 = pd.Timestamp(*f.date) if f.date and f.date[0] > 1900 else debut
    return pd.DataFrame(sortie, index=pd.DatetimeIndex(t0 + pd.to_timedelta(f.temps, unit="s"), name="date"))


class CalageSalinite(pilote.Calage):
    SCRIPT = "essais_salinite.py"

    # ------------------------------------------------------------------ 1. Régler
    def __init__(self, nom: str, *, debut: str, duree_jours: float, stabilisation_jours: float, mesures: list[dict],
                 pas_sortie_min: float = 60, projet_gitlab=None, branche=None, etude_lisos=None, feuille_download_forcing=None,
                 demonstration: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", nom or ""):
            raise Arret("CAMPAGNE : lettres, chiffres et tirets seulement, sans espace ni accent")
        if not 0 <= stabilisation_jours < duree_jours:
            raise Arret("STABILISATION_JOURS doit être plus petit que DUREE_JOURS")
        self.nom, self.fictif = (f"demonstration-{nom}" if demonstration else nom), demonstration
        self.genre, self.cel, self.confirmation_de = "fictifs" if demonstration else "resultats", CELLULES, None
        self.dossier = RACINE / "campagnes" / self.nom
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.f_reglages, self.f_fiche = self.dossier / "reglages.yaml", self.dossier / "parametres.yaml"
        self.r = rg.lire_reglages()
        self.r["campagne"].update(nom=self.nom, parametres_actifs=[], duree_simulee_h=None)
        self.r["episodes"] = [self._episode({"nom": "salinite", "debut": debut, "duree_h": 24 * float(duree_jours)})]
        for cle, v in (("projet_gitlab", projet_gitlab), ("branche", branche), ("etude_lisos", etude_lisos),
                       ("feuille_download_forcing", feuille_download_forcing)):
            if v:
                self.r["orchestrateur"][cle] = str(v)
        self.r["orchestrateur"]["resultat_attendu"] = "3D"
        with open(self.f_reglages, "w", encoding="utf-8") as f:
            yaml.safe_dump(self.r, f, allow_unicode=True, sort_keys=False)
        self.f_fiche.write_bytes(Path(gp.FICHE_DEFAUT).read_bytes())
        self.fiche = gp.lire_fiche(self.f_fiche)
        self.debut, self.duree_j, self.stab_j = pd.Timestamp(debut), float(duree_jours), float(stabilisation_jours)
        self.fin = self.debut + pd.Timedelta(days=self.duree_j)
        self.utile = self.debut + pd.Timedelta(days=self.stab_j)
        self.pas_s = float(pas_sortie_min) * 60
        with open(RACINE / "config" / "stations.yaml", encoding="utf-8") as f:
            stations = yaml.safe_load(f)["stations"]
        self.points = {}
        for m in mesures:
            if not {"nom", "fichier"} <= set(m) or set(m) - {"nom", "fichier", "x", "y", "profondeur_m"}:
                raise Arret("chaque ligne de MESURES s'écrit avec nom et fichier (et, au besoin, x, y et profondeur_m)")
            if ("x" in m) != ("y" in m) or ("x" not in m and m["nom"] not in stations):
                raise Arret(f"point de mesure {m['nom']} : donnez sa position x et y (Lambert-93), ou un nom de marégraphe ({', '.join(stations)})")
            p = m if "x" in m else stations[m["nom"]]
            self.points[m["nom"]] = {"x": float(p["x"]), "y": float(p["y"]), "profondeur_m": float(m.get("profondeur_m", 1)), "fichier": m["fichier"]}
        if not self.points:
            raise Arret("indiquez au moins un point de mesure dans MESURES")
        self._series: dict[str, pd.DataFrame] = {}
        if demonstration:
            import demo_salinite
            self._demo = demo_salinite.Demo(self)
        self._charger_mesures()

    def _charger_mesures(self) -> None:
        self.mesures = {}
        for nom, p in self.points.items():
            f = self._demo.fichier_mesures(nom) if self.fictif else Path(p["fichier"]).expanduser()
            s = lire_mesures(f if f.is_absolute() else RACINE / f)
            s = s[(s.index >= self.debut) & (s.index <= self.fin)]
            if s[s.index >= self.utile].empty:
                raise Arret(f"point de mesure {nom} : aucune mesure entre le {self.utile:%d/%m/%Y} et le {self.fin:%d/%m/%Y}")
            self.mesures[nom] = s

    def resume(self) -> None:
        go = self.duree_j * 86400 / self.pas_s * OCTETS_PAR_INSTANT / 1e9
        display(af.tableau("Ce qui sera simulé" + (" (DÉMONSTRATION)" if self.fictif else ""), pd.DataFrame([
            {"Réglage": "Période", "Valeur": f"du {self.debut:%d/%m/%Y} au {self.fin:%d/%m/%Y} à 0 h UTC, soit {af.nombre(self.duree_j)} jours"},
            {"Réglage": "Partie comparée aux mesures", "Valeur": f"à partir du {self.utile:%d/%m/%Y} : les {af.nombre(self.stab_j)} premiers jours laissent le sel s'établir"},
            {"Réglage": "Résultat 3D", "Valeur": f"un instant toutes les {af.nombre(self.pas_s / 60)} min, environ {af.nombre(go)} Go par simulation"},
            {"Réglage": "Volume de calcul", "Valeur": f"{af.nombre(self.duree_j)} jours simulés par essai"}])))
        display(af.tableau("Les mesures de salinité", pd.DataFrame([{
            "Point": n, "Mesures sur la période": len(s), "Minimum (g/L)": gl(s.min()), "Moyenne (g/L)": gl(s.mean()), "Maximum (g/L)": gl(s.max()),
            "Profondeur sous la surface": f"{af.nombre(self.points[n]['profondeur_m'])} m"} for n, s in self.mesures.items()]),
            self.genre, dessous=["Les salinités mesurées, souvent données sans unité (PSU), sont comparées telles quelles aux g/L du modèle : la différence est faible."]))
        display(af.message("Les réglages sont prêts.", pilote.AUCUNE, f"passez à la cellule {self.cel['preparer']}."))

    # ------------------------------------------------------------------ 2. Choisir les essais
    @property
    def _f_essais(self) -> Path:
        return self.dossier / es.F_ESSAIS

    def _essais(self) -> dict[str, dict]:
        if not self._f_essais.exists():
            raise Arret(f"aucun essai n'est préparé : exécutez la cellule {self.cel['preparer']}")
        return yaml.safe_load(self._f_essais.read_text(encoding="utf-8"))["essais"]

    def preparer(self, essais: list[dict]) -> None:
        """La simulation « origine » (modèle tel qu'il est dans GitLab) est toujours faite ; chaque ligne d'ESSAIS s'y ajoute."""
        tous = {ORIGINE: {}}
        for i, e in enumerate(essais, 1):
            inconnus = set(e) - set(es.REGLAGES)
            if inconnus:
                raise Arret(f"essai {i} : réglage inconnu ({', '.join(inconnus)}). Réglages possibles : {', '.join(es.REGLAGES)}")
            propre = {}
            for cle, v in e.items():
                if v is None:
                    continue
                lib, unite, mini, maxi = es.REGLAGES[cle]
                if not isinstance(v, (int, float)) or not mini <= v <= maxi:
                    raise Arret(f"essai {i}, {cle} : {v!r} n'est pas un nombre entre {mini:g} et {maxi:g}")
                propre[cle] = float(v)
            if not propre:
                raise Arret(f"essai {i} : aucun réglage n'est changé, il serait identique à la simulation « origine »")
            if propre in tous.values():
                raise Arret(f"essai {i} : identique à un autre essai")
            tous[f"essai{i}"] = propre
        periode = {"debut": f"{self.debut:%Y-%m-%d}", "duree_h": 24 * self.duree_j, "pas_sortie_s": self.pas_s}
        j = self._journal(0)
        partis = set() if j is None else set(j.loc[j["lance_le"].notna(), "cas"])
        if partis and self._f_essais.exists() and not self.fictif:
            avant = yaml.safe_load(self._f_essais.read_text(encoding="utf-8"))
            change = [n for n in partis if avant["essais"].get(n) != tous.get(n)]
            if change or avant["periode"] != periode:
                raise Arret(("la période a changé" if avant["periode"] != periode else f"{', '.join(sorted(change))} : déjà lancé, avec d'autres valeurs")
                            + ". Ajoutez de nouveaux essais à la fin de la liste, ou donnez un autre nom à la campagne")
        if self.fictif and j is not None:
            (self.dossier / "orchestrateur_vague_0.csv").unlink()
        with open(self._f_essais, "w", encoding="utf-8") as f:
            yaml.safe_dump({"essais": tous, "periode": periode}, f, allow_unicode=True, sort_keys=False)
        self._series = {}
        texte = lambda c, e: "comme dans GitLab" if c not in e else (f"{gl(e[c], True)} g/L" if c == "salinite_mer" else f"{af.nombre(e[c])} {es.REGLAGES[c][1]}".strip())
        display(af.tableau(f"Les {len(tous)} simulations à faire", pd.DataFrame([
            {"Simulation": n, **{es.REGLAGES[c][0]: texte(c, e) for c in es.REGLAGES}} for n, e in tous.items()]), "hypotheses", dessous=[
            "« origine » : le modèle tel qu'il est dans GitLab, sans rien changer. Elle sert de point de comparaison.",
            f"Volume de calcul : {len(tous)} × {af.nombre(self.duree_j)} = {af.nombre(len(tous) * self.duree_j)} jours simulés."]))
        display(af.message("Les essais sont enregistrés.", pilote.AUCUNE, f"passez à la cellule {self.cel['verifier']}."))

    # ------------------------------------------------------------------ 3. Lancer (méthodes du calage hydraulique)
    def _exiger_plan(self) -> pd.DataFrame:
        return pd.DataFrame({"cas": list(self._essais()), "vague": 0})

    def _simulations(self, plan: pd.DataFrame, k: int) -> list[str]:
        return plan["cas"].tolist()

    def _phrase(self, k: int) -> str:
        return "LANCER LES ESSAIS"

    def _quoi(self, k: int, n: int) -> str:
        return f"les {n} simulations de salinité" if n > 1 else "la simulation de salinité"

    def _contexte(self) -> orch.Contexte:
        ctx = super()._contexte()
        ctx.outils, ctx.dim = es.Outils.depuis_dossier(self.dossier), "3D"
        return ctx

    # ------------------------------------------------------------------ 4. Comparer
    def _serie(self, essai: str, chemin: Path) -> pd.DataFrame:
        """Salinité simulée aux points de mesure, gardée dans series/ : le 3D, très lourd, n'est lu qu'une fois."""
        if essai in self._series:
            return self._series[essai]
        cache = self.dossier / "series" / f"{essai}.csv"
        signature = f"# {chemin.name} {chemin.stat().st_size} {chemin.stat().st_mtime_ns} {self.points_signature}"
        if cache.exists() and cache.open(encoding="utf-8").readline().strip() == signature:
            df = pd.read_csv(cache, comment="#", index_col="date", parse_dates=True)
        else:
            df = lire_series(chemin, self.points, self.debut)
            cache.parent.mkdir(exist_ok=True)
            cache.write_text(signature + "\n" + df.to_csv(float_format="%.4f"), encoding="utf-8")
        self._series[essai] = df
        return df

    @property
    def points_signature(self) -> str:
        return ";".join(f"{n}@{p['x']:.1f},{p['y']:.1f},{p['profondeur_m']:g}" for n, p in self.points.items())

    def _recus(self, modele_actuel: str | None = None) -> dict[str, pd.DataFrame]:
        j, sortie = self._journal(0), {}
        recus = {} if j is None else j[j["recu_le"].notna()].set_index("cas")["fichier"].to_dict()
        for n in self._essais():
            if n in recus:
                sortie[n] = self._serie(n, self._demo.resultat(n) if self.fictif else self.dossier / recus[n])
        if modele_actuel:
            f = Path(modele_actuel).expanduser()
            f = f if f.is_absolute() else RACINE / f
            if not f.exists():
                raise Arret(f"MODELE_ACTUEL : {f} n'existe pas")
            sortie[ACTUEL] = self._serie(ACTUEL, f)
        elif self.fictif:
            sortie[ACTUEL] = self._serie(ACTUEL, self._demo.resultat(ACTUEL))
        if not sortie:
            raise Arret(f"aucun résultat n'est encore reçu : suivez les simulations avec la cellule {self.cel['suivre']}")
        return sortie

    def _paire(self, df: pd.DataFrame, point: str) -> pd.DataFrame:
        """Simulé et mesuré aux mêmes instants, après la stabilisation."""
        sim = df[point][(df.index >= self.utile) & (df.index <= self.fin)].rename("simule").rename_axis("date").reset_index()
        mes = self.mesures[point].rename("mesure").rename_axis("date").reset_index()
        for d in (sim, mes):
            d["date"] = d["date"].astype("datetime64[ns]")
        return pd.merge_asof(sim, mes, on="date", direction="nearest", tolerance=TOLERANCE).dropna()

    def _scores(self, series: dict[str, pd.DataFrame]) -> pd.DataFrame:
        lignes = []
        for n, df in series.items():
            for p in self.points:
                c = self._paire(df, p)
                if len(c) < 10:
                    raise Arret(f"{n}, {p} : moins de 10 instants communs entre la simulation et les mesures. Vérifiez la période et les heures (UTC)")
                e = c["simule"] - c["mesure"]
                lignes.append({"essai": n, "point": p, "n": len(c), "biais": e.mean(), "eqm": float(np.sqrt((e ** 2).mean())),
                               "min_s": c["simule"].min(), "max_s": c["simule"].max(), "min_m": c["mesure"].min(), "max_m": c["mesure"].max()})
        return pd.DataFrame(lignes)

    @staticmethod
    def _clair(n: str) -> str:
        return "modèle actuel (avant actualisation)" if n == ACTUEL else n

    def comparer(self, modele_actuel: str | None = None) -> None:
        self.modele_actuel = modele_actuel
        s = self._scores(self._recus(modele_actuel))
        s.to_csv(self.dossier / "ecarts_salinite.csv", index=False, float_format="%.3f")
        for p in self.points:
            d = s[s["point"] == p].sort_values("eqm")
            display(af.tableau(f"Salinité à {p} : écarts entre simulation et mesures", pd.DataFrame([{
                "Simulation": self._clair(l.essai), "Erreur (g/L)": gl(l.eqm), "Écart moyen (g/L)": gl(l.biais, True),
                "Minimum simulé": gl(l.min_s), "Maximum simulé": gl(l.max_s)} for l in d.itertuples()]), self.genre,
                dessus=f"Mesures : de {gl(d['min_m'].iloc[0])} à {gl(d['max_m'].iloc[0])} g/L. La simulation la plus proche des mesures est en tête.",
                dessous=["Erreur : erreur quadratique moyenne. Plus elle est petite, mieux c'est.",
                         "Écart moyen = simulation moins mesure. Positif : le modèle est trop salé ; négatif : il ne l'est pas assez.",
                         f"Seule la période après la stabilisation est comparée, à partir du {self.utile:%d/%m/%Y}."]))
        attente = [n for n in self._essais() if n not in set(s["essai"])]
        display(af.message("Pas encore reçues : " + ", ".join(attente) + ". Relancez cette cellule plus tard." if attente else "Toutes les simulations sont comparées.",
                           pilote.AUCUNE, f"passez à la cellule {self.cel['detailler']}."))

    def courbes(self, essais: list[str] | None = None) -> None:
        series = self._recus(getattr(self, "modele_actuel", None))
        choix = essais or list(series)
        absents = [n for n in choix if n not in series]
        if absents:
            raise Arret(f"pas de résultat pour {', '.join(absents)} ; disponibles : {', '.join(series)}")
        fig, axes = plt.subplots(len(self.points), 1, figsize=(12, 3.6 * len(self.points)), sharex=True, squeeze=False)
        couleurs = dict(zip([n for n in series if n not in (ORIGINE, ACTUEL)], ["#1F5FA8", "#C2570C", "#2E7D32", "#7B3FA0", "#0097A7", "#AD1457"] * 5))
        couleurs |= {ORIGINE: "#5F6368", ACTUEL: "#B0A080"}
        for ax, p in zip(axes[:, 0], self.points):
            m = self.mesures[p]
            ax.plot(m.index, m.values, ".", color="black", ms=2.5, label="mesures")
            for n in choix:
                ax.plot(series[n].index, series[n][p], color=couleurs[n], lw=1.2, ls="--" if n in (ORIGINE, ACTUEL) else "-", label=self._clair(n))
            ax.axvspan(self.debut, self.utile, color="#eeeeee", zorder=0)
            ax.text(self.debut, 0.97, " stabilisation, non comparée", transform=ax.get_xaxis_transform(), va="top", fontsize=8, style="italic", color="#444")
            ax.set_xlim(self.debut, self.fin)
            ax.set_ylabel("salinité (g/L)")
            ax.set_title(p, fontsize=11)
        axes[0, 0].legend(fontsize=8, ncol=3, loc="lower right")
        axes[-1, 0].xaxis.set_major_formatter(DateFormatter("%d/%m"))
        fig.suptitle(("RÉSULTATS FICTIFS" if self.fictif else "RÉSULTATS") + " – Salinité simulée et mesurée", color="#1F5FA8", fontweight="bold")
        fig.tight_layout()
        plt.show()
        display(af.message("Regardez si les courbes montent ou descendent encore après la zone grise. Si oui, le sel n'est pas établi : allongez "
                           "la stabilisation dans une nouvelle campagne.", "", "passez à la cellule 5.1."))

    # ------------------------------------------------------------------ 5. Conclure
    def conclure(self, essai: str | None) -> None:
        essais, series = self._essais(), self._recus(getattr(self, "modele_actuel", None))
        if essai not in essais or essai not in series:
            raise Arret(f"ESSAI_RETENU : écrivez le nom d'une simulation reçue ({', '.join(n for n in series if n != ACTUEL)})")
        s = self._scores(series).set_index(["essai", "point"])["eqm"]

        def avis(reference: str, p: str) -> str:
            r = s[essai, p] / s[reference, p] - 1 if s[reference, p] else 0.0
            return "pareil" if abs(r) <= SEUIL_ECART else "mieux" if r < 0 else "moins bien"
        lignes, refs = [], [r for r in (ORIGINE, ACTUEL) if r in series and r != essai]
        for p in self.points:
            lignes.append({"Point": p, f"Erreur de {essai} (g/L)": gl(s[essai, p]), **{
                f"Par rapport à : {self._clair(r)}": f"{avis(r, p)} (erreur {gl(s[r, p])})" for r in refs}})
        notes = [f"« Pareil » : moins de {100 * SEUIL_ECART:.0f} % d'écart sur l'erreur."]
        if ACTUEL not in series:
            notes.append("Le CCP demande de ne pas faire moins bien que le modèle actuel, sur la même période. Pour le vérifier, donnez le résultat "
                         f"3D de ce modèle à la cellule {self.cel['comparer']} (MODELE_ACTUEL).")
        display(af.tableau(f"Bilan de {essai}", pd.DataFrame(lignes), self.genre, dessous=notes))
        e = essais[essai]
        if not e:
            display(af.message("Vous gardez le modèle d'origine : aucun réglage de salinité à changer. GitLab contient encore les valeurs du dernier "
                               "essai envoyé.", pilote.AUCUNE, "remettez dans GitLab les fichiers d'origine, gardés dans modele_origine."))
            if self.fictif:
                return
        ou = {"diffusion_horizontale": (self.fiche["modele"]["fichier_cas"], es.MOT_CLE_DIFFUSION), "melange_vertical": (es.F_MELANGE, "A, sous « DAMPING FUNCTION FOR TRACERS »"),
              "salinite_mer": ("fichier de forçage", "colonne TR(1,1)")}
        if e:
            display(af.tableau(f"Réglage retenu ({essai}), à remettre dans GitLab", pd.DataFrame([{
                "Réglage": es.REGLAGES[c][0], "Fichier": ou[c][0], "Où": ou[c][1], "Valeur": f"{gl(v, True)} g/L à ajouter" if c == "salinite_mer" else af.nombre(v)}
                for c, v in e.items()]), "hypotheses", dessous=[
                "L'écart sur la salinité en mer n'est pas dans le modèle mais dans le forçage : il faut le refaire à chaque nouvelle période."] if "salinite_mer" in e else []))
        if self.fictif:
            display(af.message("Démonstration terminée : aucun fichier n'a été préparé.", pilote.AUCUNE))
            return
        ctx, sortie = self._contexte(), self.dossier / "reglage_retenu"
        for f, octets in ctx.outils.contenu(ctx, e).items():
            (sortie / f).parent.mkdir(parents=True, exist_ok=True)
            (sortie / f).write_bytes(octets)
        display(af.message(af.Lien(f"Les fichiers à déposer sont prêts dans campagnes/{self.nom}/reglage_retenu : ce sont ceux qui étaient dans GitLab avant "
                                   "les essais, avec ce réglage. L'outil n'a rien écrit dans GitLab, qui contient encore les valeurs du dernier essai envoyé."),
                           "aucune simulation n'est lancée ici. Mais déposer un fichier dans GitLab peut en lancer une.",
                           "déposez ces fichiers dans GitLab, en une seule fois, puis relancez download forcing pour retrouver le forçage d'origine."))
