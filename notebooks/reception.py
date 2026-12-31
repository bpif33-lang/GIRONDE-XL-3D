"""Réception du modèle : lit une simulation déjà faite sur LISOS et la contrôle, sans rien lancer ni rien écrire dans GitLab.

Utilisé par 03_reception.ipynb. Une simulation est donnée (la dernière de l'étude LISOS de réception) ; tout le reste en est
déduit : période, durée, conditions d'entrée, fond, précision, salinité.

Les calculs d'indicateurs sont ceux du calage (plan/calculer_erreurs.py) : mêmes formules, mêmes mesures du SHOM.
"""
from __future__ import annotations

import copy
import re
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from IPython.display import display
from matplotlib.dates import DateFormatter

RACINE = Path(__file__).resolve().parents[1]
for d in (RACINE / "plan", RACINE / "notebooks"):
    if str(d) not in sys.path:
        sys.path.insert(0, str(d))

import affichage as af
import calculer_erreurs as ce_
import choisir_episodes as ce
import critere
import generer_plan as gp
import orchestrateur as orch
import reglages as rg
from gitlab_modele import DepotGitLab, ErreurGitLab, jetons_disponibles
from pilote import Arret, date_forcage, duree_forcage_h
from selafin import Selafin

OK, NON, VOIR, SANS = "✓ conforme", "✗ non conforme", "à regarder", "non contrôlé"
RIEN = "aucune simulation n'est lancée par cette feuille."
INDICATEURS = {     # code du calcul -> (nom dans ENGAGEMENTS, facteur vers l'unité affichée, unité, plus grand = mieux)
    "rmse_niveau": ("niveau_cm", 100, "cm", False),
    "err_hauteur_pmbm": ("hauteur_pm_bm_cm", 100, "cm", False),
    "err_heure_pmbm": ("heure_pm_bm_min", 1, "min", False),
    "nash": ("nash", 1, "", True),
}
SAUT_MAX_M = 0.5    # mesure écartée si elle s'éloigne de plus de 50 cm de ses voisines (médiane sur 30 min) : erreur de capteur
# Mots-clés du fichier de cas qui changent normalement d'une période à l'autre
MOTS_CLES_PERIODE = {"ORIGINAL DATE OF TIME", "ORIGINAL HOUR OF TIME", "NUMBER OF TIME STEPS", "DURATION",
                     "2D RESULT FILE", "3D RESULT FILE", "GRAPHIC PRINTOUT PERIOD", "LISTING PRINTOUT PERIOD",
                     "NUMBER OF FIRST TIME STEP FOR GRAPHIC PRINTOUTS", "VARIABLES FOR 2D GRAPHIC PRINTOUTS",
                     "VARIABLES FOR 3D GRAPHIC PRINTOUTS"}
# Fichiers que download forcing réécrit à chaque période
FICHIERS_PERIODE = {"lisos.json", "rapport_forcage.txt", "sources-forcages.json", "output.txt"}


# ---------------------------------------------------------------------------
# Fichier de cas
# ---------------------------------------------------------------------------
def _sans_commentaire(ligne: str) -> str:
    """Retire les commentaires TELEMAC (« / » jusqu'au « / » suivant ou à la fin), sauf entre apostrophes."""
    sortie, texte, commentaire = "", False, False
    for c in ligne:
        if c == "'" and not commentaire:
            texte = not texte
        if c == "/" and not texte:
            commentaire = not commentaire
            continue
        if not commentaire:
            sortie += c
    return sortie.strip()


def mots_cles(source: str) -> dict[str, str]:
    """Mots-clés du fichier de cas et leurs valeurs, commentaires retirés, valeurs sur plusieurs lignes comprises."""
    sortie, cle = {}, None
    for brute in source.splitlines():
        ligne = _sans_commentaire(brute)
        if not ligne or ligne.startswith("&"):
            continue
        m = re.match(r"([A-Z0-9][A-Z0-9 \-']*?)\s*[=:]\s*(.*)$", ligne)
        if m and not ligne.startswith("'"):
            cle = m[1].strip()
            sortie[cle] = m[2].strip()
        elif cle:
            sortie[cle] += ligne
    return {c: " ".join(v.split()) for c, v in sortie.items()}


def _nombre(v: str) -> float:
    return float(v.lower().replace("d", "e"))


def duree_cas_h(cles: dict[str, str]) -> float | None:
    if "DURATION" in cles:
        return _nombre(cles["DURATION"]) / 3600
    if {"NUMBER OF TIME STEPS", "TIME STEP"} <= set(cles):
        return _nombre(cles["NUMBER OF TIME STEPS"]) * _nombre(cles["TIME STEP"]) / 3600
    return None


def date_cas(cles: dict[str, str]) -> pd.Timestamp | None:
    if "ORIGINAL DATE OF TIME" not in cles:
        return None
    h = cles.get("ORIGINAL HOUR OF TIME", "0;0;0")
    return pd.Timestamp(*[int(float(v)) for v in (cles["ORIGINAL DATE OF TIME"] + ";" + h).split(";")])


# ---------------------------------------------------------------------------
# Fichiers de résultats
# ---------------------------------------------------------------------------
def champ(f: Selafin, nom: str, k: int) -> np.ndarray:
    """Valeurs d'une variable en tous les nœuds, à l'enregistrement k."""
    pos = f.debut_donnees + k * f.taille_pas + (8 + f.fs) + f.indice(nom) * (8 + f.npoin * f.fs) + 4
    with open(f.chemin, "rb") as fic:
        fic.seek(pos)
        return np.frombuffer(fic.read(f.npoin * f.fs), dtype=f.ft).astype(float)


def variable(f: Selafin, *noms: str) -> str | None:
    """Premier de ces noms (anglais ou français) présent dans le fichier."""
    return next((n for n in noms if any(v.upper().startswith(n) for v in f.noms)), None)


def profil(f: Selafin, x: float, y: float, nom: str) -> np.ndarray:
    """Série d'une variable 3D en (x, y), un plan par colonne, du fond à la surface."""
    plans = f.iparam[6]
    n2 = f.npoin // plans
    base = SimpleNamespace(ikle=f.ikle[: f.nelem // (plans - 1)], x=f.x, y=f.y, chemin=f.chemin)   # couche du fond
    noeuds, poids = Selafin.localiser(base, x, y)
    return np.column_stack([f.serie(nom, noeuds + p * n2, poids) for p in range(plans)])


def _adresse(s: str) -> str:
    return quote(str(s), safe="")


def _avec_trous(t: pd.DatetimeIndex, v: np.ndarray, pas_s: float) -> tuple[pd.DatetimeIndex, np.ndarray]:
    """Coupe la courbe là où aucun résultat n'est écrit, au lieu de relier les deux bords par un trait droit."""
    apres = np.flatnonzero(np.diff(t).astype("timedelta64[s]").astype(float) > 3 * pas_s) + 1
    trous = t[apres - 1] + pd.Timedelta(seconds=1)
    return pd.DatetimeIndex(np.insert(t.values, apres, trous.values)), np.insert(np.asarray(v, float), apres, np.nan)


def _duree(h: float) -> str:
    return f"{af.nombre(h)} h" + (f" ({af.nombre(h / 24)} jours)" if h >= 48 else "")


def _date(t: pd.Timestamp) -> str:
    return f"{t:%d/%m/%Y à %H h %M}"


# ---------------------------------------------------------------------------
# Réception
# ---------------------------------------------------------------------------
class Reception:
    def __init__(self, nom: str, *, etude_lisos: str | None, branche: str, projet_gitlab: str, engagements: dict,
                 version_livree: str | None = None, valeur_du_troncon: str = "pire", mise_en_regime_h: float = 12.5,
                 cote_debordement: float = 4.65, lire_3d: bool = True, demonstration: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", nom or ""):
            raise Arret("NOM : lettres, chiffres et tirets seulement, sans espace ni accent")
        if valeur_du_troncon not in ("moyenne", "pire"):
            raise Arret('VALEUR_DU_TRONCON : écrivez "moyenne" ou "pire"')
        if not demonstration and not etude_lisos:
            raise Arret("remplissez ETUDE_LISOS : l'identifiant de l'étude LISOS réservée à la réception")
        attendus = {v[0] for v in INDICATEURS.values()}
        if set(engagements) != attendus or any(len(v) != 2 for v in engagements.values()):
            raise Arret(f"ENGAGEMENTS : il faut les lignes {', '.join(sorted(attendus))}, avec deux valeurs chacune (aval, amont)")
        self.nom, self.demo, self.regle, self.version_livree = nom, demonstration, valeur_du_troncon, version_livree
        self.regime_h, self.cote, self.lire_3d = float(mise_en_regime_h), float(cote_debordement), lire_3d
        self.etude, self.branche, self.genre = etude_lisos, branche, "fictifs" if demonstration else "resultats"
        self.dossier = RACINE / "campagnes" / nom
        self.dossier.mkdir(parents=True, exist_ok=True)
        self.fiche = gp.lire_fiche(gp.FICHE_DEFAUT)
        with open(RACINE / "config" / "stations.yaml", encoding="utf-8") as f:
            st = yaml.safe_load(f)
        self.stations, self.source_shom = st["stations"], int(st.get("source_shom", 1))
        # critère du calage, avec les valeurs engagées à la place des seuils
        self.crit = copy.deepcopy(critere.lire_critere())
        self.troncons = list(self.crit["troncons"])
        for code, (cle, facteur, _, mieux) in INDICATEURS.items():
            for t, v in zip(self.troncons, engagements[cle]):
                self.crit["indicateurs"][code]["seuil"][t] = 1 - float(v) if mieux else float(v) / facteur
        self.cmp = {**ce_.COMPARAISON_DEFAUT, **(self.crit.get("comparaison") or {})}
        self.controles: dict[str, list[tuple[str, str, str]]] = {}      # partie -> (contrôle, constat, avis)
        self.a_la_main = False
        self.f2 = self.f3 = self.cles = self.erreurs = self.synthese = None
        if demonstration:
            import demo_reception
            self._demo = demo_reception.Demo(self.dossier, self.stations, RACINE / "config" / "zones_egis.npz")
            self.depot = self._demo.depot
        else:
            self.depot = DepotGitLab(projet_gitlab, branche)

    def resume(self) -> None:
        lignes = []
        for code, (_, facteur, unite, mieux) in INDICATEURS.items():
            s = self.crit["indicateurs"][code]["seuil"]
            lignes.append({"Indicateur": af.NOMS_INDICATEURS[code], **{
                af.NOMS_TRONCONS[t]: (f"au moins {af.nombre(1 - s[t])}" if mieux else f"au plus {af.nombre(s[t] * facteur)} {unite}")
                for t in self.troncons}})
        display(af.tableau("Les engagements à vérifier" + (" (DÉMONSTRATION)" if self.demo else ""), pd.DataFrame(lignes), dessous=[
            f"Partie comparée : après les {af.nombre(self.regime_h)} premières heures (phase de stabilisation du modèle), et avant le premier passage de "
            f"l'eau au-dessus de {af.nombre(self.cote)} m IGN69 à Bordeaux (début du débordement).",
            "Valeur d'un tronçon : " + ("moyenne de ses marégraphes." if self.regle == "moyenne" else "celle du moins bon de ses marégraphes."),
            f"Branche GitLab : {self.branche}. Étude LISOS : {self.etude or 'aucune (démonstration)'}."]))
        display(af.message("Les réglages sont prêts.", RIEN, "passez à la cellule 2.1."))

    # ------------------------------------------------------------------ 2. Récupérer
    def _lire_gitlab(self, fichier: str, ref: str | None = None) -> bytes:
        """Lecture seule. Le projet est public : le jeton de download forcing ne sert que si GitLab le demande."""
        try:
            return self.depot.lire(fichier, ref)
        except ErreurGitLab as e:
            if e.code not in (401, 403, 404) or self.depot._jeton:
                raise
            premier = e
        for jeton, _ in jetons_disponibles():
            self.depot._jeton = jeton
            try:
                return self.depot.lire(fichier, ref)
            except ErreurGitLab:
                self.depot._jeton = None
        raise premier

    def _lire_cas(self) -> None:
        nom = self.fiche["modele"]["fichier_cas"]
        try:
            self.cas = self._lire_gitlab(nom).decode("latin-1")
        except ErreurGitLab as e:
            raise Arret(f"le fichier de cas {nom} n'a pas pu être lu sur la branche « {self.branche} » : {e}") from None
        self.cles = mots_cles(self.cas)

    def recuperer(self, telecharger: bool = True, dossier: str | None = None) -> None:
        """Télécharge les résultats 2D et 3D de la dernière simulation, d'après les noms écrits dans le fichier de cas.

        dossier : dossier où les résultats ont été déposés à la main. LISOS et GitLab ne sont alors pas consultés.
        """
        self.controles, self.erreurs, self.synthese, self.f2, self.f3 = {}, None, None, None, None
        self.a_la_main = bool(dossier)
        if self.a_la_main:
            self._ouvrir_dossier(dossier)
            return
        self._lire_cas()
        lignes = []
        for dim in ("2D", "3D"):
            if dim == "3D" and not self.lire_3d:
                continue
            nom = self.cles.get(f"{dim} RESULT FILE", "").strip("'")
            if not nom:
                raise Arret(f"le fichier de cas ne donne pas de nom au résultat {dim} (mot-clé {dim} RESULT FILE)")
            rangement = self.dossier / "resultats" / dim
            if self.demo:
                chemin = self._demo.resultat(dim)
            elif telecharger:
                chemin = self._telecharger(nom, dim, rangement)
            else:
                trouves = sorted(rangement.glob(f"*{nom}"), key=lambda p: p.stat().st_mtime)
                if not trouves:
                    raise Arret(f"{nom} n'est pas encore dans le Jupyter : relancez cette cellule avec TELECHARGER = True")
                chemin = trouves[-1]
            try:
                f = Selafin(chemin)
            except Exception as e:                                       # fichier tronqué ou d'un autre format
                raise Arret(f"le résultat {dim} est illisible ({e}). Le calcul s'est-il terminé ?") from None
            if f.npas == 0:
                raise Arret(f"le résultat {dim} ne contient aucun instant : le calcul n'est pas allé au bout")
            setattr(self, "f2" if dim == "2D" else "f3", f)
            lignes.append({"Résultat": dim, "Fichier": af.lien(chemin, chemin.name), "Taille": f"{chemin.stat().st_size / 1e6:.0f} Mo",
                           "Variables": ", ".join(f.noms)})
        display(af.tableau("Les fichiers de la simulation", pd.DataFrame(lignes), "suivi", dessous=[
            f"Noms lus dans le fichier de cas de la branche « {self.branche} »."]))
        display(af.message("La simulation est récupérée et lisible.", RIEN, "passez à la cellule 3.1."))

    def _ouvrir_dossier(self, dossier: str) -> None:
        """Résultats déposés à la main : la feuille reconnaît elle-même le 2D et le 3D, quel que soit leur nom."""
        d = Path(dossier).expanduser()
        d = d if d.is_absolute() else RACINE / d
        if not d.is_dir():
            raise Arret(f"le dossier {d} n'existe pas")
        trouves = {"2D": [], "3D": []}
        for chemin in sorted(p for p in d.iterdir() if p.is_file() and not p.name.startswith(".")):
            try:
                f = Selafin(chemin)
                assert f.npas > 0
            except Exception:                                             # autre type de fichier, ou dépôt pas terminé
                if chemin.suffix.lower() == ".slf":
                    raise Arret(f"{chemin.name} est illisible. Son dépôt dans le dossier est-il terminé ?") from None
                continue
            trouves["3D" if f.iparam[6] > 1 else "2D"].append((chemin, f))
        for dim, l in trouves.items():
            if len(l) > 1:
                raise Arret(f"le dossier contient {len(l)} résultats {dim} ({', '.join(c.name for c, _ in l)}). N'en gardez qu'un")
        if not trouves["2D"]:
            raise Arret(f"aucun résultat 2D dans {d}. La feuille en a besoin : elle y lit la période, les niveaux et le fond")
        self.cas, self.cles, lignes = "", {}, []
        for dim, l in trouves.items():
            if not l:
                continue
            chemin, f = l[0]
            setattr(self, "f2" if dim == "2D" else "f3", f)
            lignes.append({"Résultat": dim, "Fichier": af.lien(chemin, chemin.name), "Taille": f"{chemin.stat().st_size / 1e6:.0f} Mo",
                           "Variables": ", ".join(f.noms)})
        display(af.tableau("Les fichiers trouvés dans le dossier", pd.DataFrame(lignes), "suivi", dessous=[
            f"Dossier : {d}. Les réglages de la cellule 1.1 (étude LISOS, branche) ne servent pas pour cet essai.",
            "La feuille ne sait pas avec quelles entrées cette simulation a été faite : les contrôles liés à GitLab seront « non contrôlés »."]))
        display(af.message("Les fichiers sont lisibles.", RIEN, "passez à la cellule 3.1."))

    def _telecharger(self, nom: str, dim: str, rangement: Path) -> Path:
        o = rg.lire_reglages()["orchestrateur"]
        ctx = SimpleNamespace(commande=str(o["commande_lisos"]), etude=str(self.etude), dossier=self.dossier,
                              telechargement=Path(o["dossier_telechargement"]).expanduser())
        try:
            liste = orch.lister_lisos(ctx, nom)
        except FileNotFoundError:
            raise Arret(f"la commande {ctx.commande} est absente de ce Jupyter") from None
        if liste is None:
            raise Arret("LISOS a renvoyé une erreur (message ci-dessus). Si l'étude est toute neuve, elle est peut-être encore vide ; "
                        "sinon, vérifiez ETUDE_LISOS et votre accès (lisos-login)")
        if not orch.present(nom, liste):
            raise Arret(f"l'étude LISOS ne contient pas {nom}, le résultat {dim} attendu d'après la branche « {self.branche} ». "
                        "La simulation est-elle terminée ? L'étude écoute-t-elle bien cette branche ?")
        # une seule ligne, complétée quand le fichier est là
        print(f"Téléchargement du résultat {dim}" + (" (fichier lourd, cela peut être long)" if dim == "3D" else "") + "… ", end="", flush=True)
        shutil.rmtree(rangement, ignore_errors=True)                      # on ne garde que la dernière simulation
        try:
            chemin = orch.telecharger(ctx, nom, dim)
        except RuntimeError as e:
            print("échec.")
            raise Arret(str(e)) from None
        print(f"effectué avec succès ({chemin.stat().st_size / 1e6:.0f} Mo).")
        return chemin

    # ------------------------------------------------------------------ 3. Ce qui a été simulé
    def _exiger(self, attribut: str, cellule: str) -> None:
        if getattr(self, attribut) is None:
            raise Arret(f"exécutez d'abord la cellule {cellule}")

    def _montrer_controles(self, partie: str, titre: str, lignes: list[tuple[str, str, str]], notes: list[str], suite: str) -> None:
        self.controles[partie] = lignes
        display(af.tableau(titre, pd.DataFrame(lignes, columns=["Contrôle", "Constat", "Avis"]), self.genre, dessous=notes))
        display(af.message(self._compte(lignes), "", suite))

    @staticmethod
    def _compte(lignes: list[tuple[str, str, str]]) -> str:
        n = {a: sum(l[2] == a for l in lignes) for a in (OK, NON, VOIR, SANS)}
        return ", ".join(f"{n[a]} {t}" for a, t in ((OK, "conforme(s)"), (NON, "non conforme(s)"), (VOIR, "à regarder"),
                                                   (SANS, "non contrôlé(s)")) if n[a]) + "."

    @property
    def t0(self) -> pd.Timestamp:
        t = date_cas(self.cles)
        if self.f2.date and self.f2.date[0] > 1900:
            return pd.Timestamp(*self.f2.date)
        if t is None:
            raise Arret("date de départ introuvable, ni dans le résultat ni dans le fichier de cas")
        return t

    @property
    def pas_s(self) -> float:
        return float(np.median(np.diff(self.f2.temps))) if self.f2.npas > 1 else float("nan")

    def identite(self) -> None:
        """Période, durée, cadence : ce que dit le résultat, comparé à ce que demandait le fichier de cas."""
        self._exiger("f2", "2.1")
        f, c = self.f2, self.cles
        fin_h, voulue, d = f.temps[-1] / 3600, duree_cas_h(c), date_cas(c)
        l = [("Début de la simulation (UTC)", _date(self.t0) + ("" if d in (None, self.t0) else f" ; le fichier de cas dit {_date(d)}"),
              SANS if d is None else OK if d == self.t0 else NON),
             ("Fin de la simulation (UTC)", _date(self.t0 + pd.Timedelta(hours=fin_h)), "pour information"),
             ("Le calcul est-il allé au bout ?", f"{_duree(fin_h)} calculées" + (f", {_duree(voulue)} demandées" if voulue else ""),
              SANS if voulue is None else OK if abs(fin_h - voulue) * 3600 <= max(self.pas_s, 1) else NON)]
        utile = fin_h - self.regime_h
        l.append(("Durée comparable aux mesures", f"{_duree(max(utile, 0))}, après {af.nombre(self.regime_h)} h de stabilisation",
                  OK if utile >= 24 else VOIR if utile > 0 else NON))
        l.append(("Cadence des résultats", f"un instant toutes les {af.nombre(self.pas_s / 60)} min", OK if self.pas_s <= 600 else NON))
        if self.f3 is not None:
            meme = self.f3.date == f.date and abs(self.f3.temps[-1] - f.temps[-1]) < 1
            l.append(("Le 2D et le 3D viennent-ils de la même simulation ?", "même date, même durée" if meme else "dates ou durées différentes", OK if meme else NON))
        self._montrer_controles("Simulation", "Ce qui a été simulé", l, [
            "Durée comparable : en dessous de 24 h, il y a trop peu de marées pour juger la précision.",
            "Cadence : il faut un instant toutes les 10 min au plus. Avec un instant par heure, l'heure des pleines mers est trop "
            "incertaine pour vérifier un engagement de 10 ou 15 min. Elle se règle dans le fichier de cas (GRAPHIC PRINTOUT PERIOD)."],
            "passez à la cellule 3.2.")

    def conditions_entree(self) -> None:
        """Version du modèle, paramètres et forçages, lus dans GitLab."""
        self._exiger("f2", "2.1")
        if self.a_la_main:
            self._montrer_controles("Conditions d'entrée", "Les conditions d'entrée", [
                ("Quelles sont les entrées de cette simulation ?", "on ne peut pas le savoir : les fichiers ont été déposés à la main", SANS)], [
                "Pour ce contrôle, la simulation doit venir de la branche GitLab et de l'étude LISOS de réception."], "passez à la cellule 3.3.")
            return
        l, fin_h = [], self.f2.temps[-1] / 3600
        try:
            c = self.depot.tete()
            l.append(("Version du modèle", f"commit {c['id'][:8]} du {c['created_at'][:10]}, « {c['title']} »", "pour information"))
        except ErreurGitLab as e:
            l.append(("Version du modèle", str(e), SANS))
        for nom in gp.fichiers_forcage(self.cas):
            try:
                with tempfile.TemporaryDirectory() as d:
                    p = Path(d) / "forcage"
                    p.write_bytes(self._lire_gitlab(nom))
                    debut, duree = date_forcage(p), duree_forcage_h(p)
            except ErreurGitLab as e:
                l.append((f"Forçage {nom}", str(e), NON))
                continue
            bon = debut == self.t0.normalize() and duree >= fin_h - 1e-6
            l.append((f"Forçage {nom}", (f"commence le {debut:%d/%m/%Y}" if debut is not None else "date illisible") + f", couvre {_duree(duree)}",
                      OK if bon else VOIR if debut is None else NON))
        for p in self.fiche["maree"]:
            l.append((p["libelle"], self.cles.get(p["mot_cle"], "absent du fichier de cas"), "pour information"))
        l += self._comparer_version()
        self._montrer_controles("Conditions d'entrée", f"Les conditions d'entrée, lues sur la branche « {self.branche} »", l, [
            "Forçages : ils doivent commencer le même jour que la simulation et durer au moins aussi longtemps.",
            "La feuille lit la branche telle qu'elle est aujourd'hui. Ne la modifiez pas entre le calcul et la réception."],
            "passez à la cellule 3.3.")

    def _comparer_version(self) -> list[tuple[str, str, str]]:
        titre = "Le modèle est-il bien celui qui a été livré ?"
        if not self.version_livree:
            return [(titre, "VERSION_LIVREE n'est pas remplie à la cellule 1.1", SANS)]
        try:
            r = self.depot._json(f"/repository/compare?from={_adresse(self.version_livree)}&to={_adresse(self.branche)}&straight=true")
            fichiers = {d[k] for d in r["diffs"] for k in ("old_path", "new_path")}
            nom = self.fiche["modele"]["fichier_cas"]
            avant = mots_cles(self._lire_gitlab(nom, self.version_livree).decode("latin-1"))
        except ErreurGitLab as e:
            return [(titre, f"comparaison avec « {self.version_livree} » impossible : {e}", SANS)]
        autres = sorted(fichiers - FICHIERS_PERIODE - set(gp.fichiers_forcage(self.cas)) - {nom})
        cles = sorted(k for k in set(avant) | set(self.cles) if avant.get(k) != self.cles.get(k) and k not in MOTS_CLES_PERIODE)
        return [("Les fichiers du modèle sont-ils ceux de la version livrée ?",
                 "aucune différence" if not autres else "différents : " + ", ".join(autres), OK if not autres else NON),
                ("Les réglages du fichier de cas sont-ils ceux de la version livrée ?", "aucune différence, hormis la période et les sorties" if not cles else
                 " ; ".join(f"{k} : {avant.get(k, 'absent')} → {self.cles.get(k, 'absent')}" for k in cles), OK if not cles else NON)]

    def fond(self, tolerance_m: float = 0.001) -> None:
        """Le fond est-il resté fixe, et égal à la bathymétrie livrée ?"""
        self._exiger("f2", "2.1")
        f, l = self.f2, []
        nom = variable(f, "BOTTOM", "FOND")
        if nom is None:
            l.append(("Le fond est-il resté fixe pendant le calcul ?", "on ne peut pas le savoir : le fichier 2D ne contient pas la cote du fond. Ajoutez B à VARIABLES FOR 2D GRAPHIC PRINTOUTS", SANS))
        else:
            z0, ecart = champ(f, nom, 0), 0.0
            for k in range(1, f.npas):
                ecart = max(ecart, float(np.abs(champ(f, nom, k) - z0).max()))
            l.append(("Le fond est-il resté fixe pendant le calcul ?", f"variation la plus forte : {af.nombre(ecart * 100)} cm" if ecart else "aucune variation",
                      SANS if f.npas < 2 else OK if ecart <= tolerance_m else NON))
            geo = self.cles.get("GEOMETRY FILE", "").strip("'")
            try:
                if self.a_la_main:
                    raise ValueError("fichiers déposés à la main, sans lien avec GitLab")
                with tempfile.TemporaryDirectory() as d:
                    p = Path(d) / "geometrie.slf"
                    p.write_bytes(self._lire_gitlab(geo))
                    g = Selafin(p)
                    zg = champ(g, variable(g, "BOTTOM", "FOND") or "BOTTOM", 0)
                if len(zg) != len(z0):
                    l.append(("Le fond de départ est-il la bathymétrie livrée ?", f"maillages différents : {len(z0)} nœuds dans le résultat, {len(zg)} dans {geo}", NON))
                else:
                    e = np.abs(z0 - zg)
                    l.append(("Le fond de départ est-il la bathymétrie livrée ?", f"écart le plus fort avec {geo} : {af.nombre(e.max() * 100) if e.max() else '0'} cm, "
                              f"{int((e > tolerance_m).sum())} nœud(s) différent(s) sur {len(e)}", OK if e.max() <= tolerance_m else NON))
            except (ErreurGitLab, KeyError, ValueError) as err:
                l.append(("Le fond de départ est-il la bathymétrie livrée ?", "on ne peut pas le savoir : " + (str(err) if self.a_la_main else f"bathymétrie {geo or 'non citée'} illisible, {err}"), SANS))
        self._montrer_controles("Fond", "La cote du fond", l, [
            f"Tolérance : {af.nombre(tolerance_m * 1000)} mm, en tous les nœuds du maillage et à tous les instants écrits.",
            "Les engagements se mesurent avec l'évolution du fond neutralisée (CCP, article II.4.3 ; méthode en annexe A.7)."],
            "passez à la cellule 4.1.")

    # ------------------------------------------------------------------ 4. Précision
    def precision(self) -> None:
        """Écarts aux mesures du SHOM, marégraphe par marégraphe."""
        self._exiger("f2", "2.1")
        f = self.f2
        surface = variable(f, "FREE SURFACE", "SURFACE LIBRE")
        if surface is None:
            raise Arret("le fichier 2D ne contient pas le niveau de l'eau (surface libre)")
        t = self.t0 + pd.to_timedelta(f.temps, unit="s")
        debut = self.t0 + pd.Timedelta(hours=self.regime_h)
        noms = [s for tr in self.crit["troncons"].values() for s in tr["stations"]]
        sim, obs, remarques, self.ecartees = {}, {}, [], {}
        for nom in noms:
            s = self.stations[nom]
            try:
                n, p = f.localiser(float(s["x"]), float(s["y"]))
                sim[nom] = f.serie(surface, n, p)                           # m IGN69
            except ValueError:
                sim[nom] = np.full(len(t), np.nan)
                remarques.append(f"{nom} est hors du maillage.")
            a, b = t[0] - pd.Timedelta(hours=1), t[-1] + pd.Timedelta(hours=1)
            try:
                o = self._demo.mesures(nom, a, b) if self.demo else ce.niveaux_shom(int(s["id_shom"]), self.source_shom, a, b, RACINE / "donnees")
            except Exception as e:                                            # réseau, service indisponible
                raise Arret(f"les mesures de {nom} n'ont pas pu être téléchargées depuis data.shom.fr : {e}") from None
            o = o[a:b].dropna() - float(s["dzh"])                             # m ZH -> m IGN69
            faux = (o - o.rolling("30min", center=True).median()).abs() > SAUT_MAX_M
            obs[nom] = o[~faux]
            if faux.any():
                self.ecartees[nom] = o[faux]
        # début du débordement : premier dépassement de la cote à Bordeaux, valable pour tous les marégraphes
        repere = obs["Bordeaux"].dropna()
        source = "mesuré"
        if repere.empty:
            repere, source = pd.Series(sim["Bordeaux"], index=t), "simulé, faute de mesure"
            remarques.append("Aucune mesure à Bordeaux : le débordement est cherché dans le niveau simulé.")
        repere = repere.rolling("30min", center=True).median()            # une mesure isolée aberrante ne compte pas
        haut = repere[debut:][lambda v: v > self.cote]
        self.debordement = haut.index[0] if len(haut) else None
        fin = self.debordement or t[-1] + pd.Timedelta(seconds=1)
        garde = np.asarray((t >= debut) & (t < fin))
        self.fenetre, self.t, self.sim, self.obs = (debut, min(fin, t[-1])), t, sim, obs
        if garde.sum() < 2:
            raise Arret("rien à comparer aux mesures : la simulation est trop courte, ou le débordement commence avant la fin de la phase de stabilisation")
        lignes, series = [], []
        for nom in noms:
            res, serie = ce_.indicateurs(t[garde], sim[nom][garde], obs[nom], self.cmp)
            lignes += [{"cas": self.nom, "station": nom, "indicateur": i, "valeur": v} for i, v in res.items()]
            if not serie.empty:
                series.append(serie.rename(columns={"simule_mZH": "simule_mIGN69", "observe_mZH": "observe_mIGN69"}).assign(station=nom))
        self.erreurs = pd.DataFrame(lignes)
        self.erreurs.drop(columns="cas").to_csv(self.dossier / "indicateurs.csv", index=False, float_format="%.6g")
        if series:
            pd.concat(series).to_csv(self.dossier / "comparaison.csv", index=False, float_format="%.4f")
        display(af.tableau_maregraphes(self.erreurs, self.crit, "Précision, marégraphe par marégraphe", self.genre))
        manque = [s for s in noms if np.isnan(self._valeur(s, "rmse_niveau"))]
        if manque:
            remarques.append(f"Pas de comparaison possible à : {', '.join(manque)} (mesures absentes ou trop incomplètes).")
        self.fin_mesures = max((o.index[-1] for o in map(pd.Series.dropna, obs.values()) if len(o)), default=None)
        if self.fin_mesures is not None and t[-1] - self.fin_mesures > pd.Timedelta(hours=1):
            remarques.insert(0, f"Les mesures du SHOM s'arrêtent le {_date(self.fin_mesures)}, alors que la simulation va jusqu'au {_date(t[-1])}. "
                             + ("La fin de la simulation est dans le futur : choisissez une période entièrement passée." if t[-1] > pd.Timestamp.now(tz="UTC").tz_localize(None)
                                else "Il manque des mesures pour la suite."))
        else:
            self.fin_mesures = None
        if self.ecartees:
            remarques.append("Mesures aberrantes écartées (sauts isolés de plus de " + af.nombre(100 * SAUT_MAX_M) + " cm, marqués d'une croix sur les courbes) : "
                             + ", ".join(f"{len(v)} à {k}" for k, v in self.ecartees.items()) + ".")
        if self.pas_s > 600:
            remarques.append("La cadence des résultats est trop lâche : les hauteurs et heures des pleines et basses mers sont peu fiables.")
        remarques.append(f"Débordement : le niveau {source} à Bordeaux dépasse {af.nombre(self.cote)} m IGN69 le {_date(self.debordement)} ; la comparaison s'arrête là."
                         if self.debordement is not None else f"Pas de débordement : le niveau {source} à Bordeaux reste sous {af.nombre(self.cote)} m IGN69.")
        comparees = (self.fenetre[1] - self.fenetre[0]).total_seconds() / 3600
        self.controles["Période comparée"] = [("Y a-t-il assez de marées comparées aux mesures ?", f"{_duree(comparees)} comparées", OK if comparees >= 24 else VOIR)]
        if comparees < 24:
            remarques.append(f"Attention : seulement {af.nombre(comparees)} h comparées, c'est trop peu de marées pour juger les engagements.")
        display(af.message(f"Comparaison faite du {_date(self.fenetre[0])} au {_date(self.fenetre[1])} (UTC). " + " ".join(remarques), "",
                           "passez à la cellule 4.2 pour voir les courbes."))

    def _valeur(self, station: str, code: str) -> float:
        e = self.erreurs
        return float(e.loc[(e["station"] == station) & (e["indicateur"] == code), "valeur"].iloc[0])

    def _zone_grise(self, ax, debut: pd.Timestamp, fin: pd.Timestamp, texte: str) -> None:
        """Partie non comparée aux mesures, avec son nom (écrit en travers si la zone est étroite)."""
        ax.axvspan(debut, fin, color="#ddd", lw=0)
        etroite = (fin - debut) / (self.t[-1] - self.t[0]) < 0.15
        ax.text(debut + (fin - debut) / 2, 0.96, texte.replace("\n", " ") if etroite else texte, transform=ax.get_xaxis_transform(), ha="center",
                va="top", fontsize=6.5 if etroite else 8, rotation=90 if etroite else 0, color="#444", style="italic")

    def courbes(self) -> None:
        """Niveaux simulés et mesurés, en m IGN69. Zones grises : ce qui n'est pas comparé."""
        self._exiger("erreurs", "4.1")
        fig, axes = plt.subplots(int(np.ceil(len(self.sim) / 2)), 2, figsize=(12, 2.3 * np.ceil(len(self.sim) / 2)), sharex=True, squeeze=False)
        for ax, nom in zip(axes.flat, self.sim):
            ax.plot(self.obs[nom].index, self.obs[nom], color="black", lw=1.2, label="mesuré")
            ax.plot(*_avec_trous(self.t, self.sim[nom], self.pas_s), color="#1F5FA8", lw=1.2, label="simulé")
            if nom == "Bordeaux":
                ax.axhline(self.cote, color="#C62828", lw=1, ls="--", label="début du débordement")
            haut = ax.get_ylim()
            if nom in self.ecartees:
                e = self.ecartees[nom]
                ax.plot(e.index, e.clip(*haut), "x", color="#C62828", ms=5, label="mesure écartée")
            ax.set_ylim(haut[0], haut[1] + 0.3 * (haut[1] - haut[0]))       # place pour le nom des zones grises
            self._zone_grise(ax, self.t[0], self.fenetre[0], "phase de\nstabilisation")
            if self.debordement is not None:
                self._zone_grise(ax, self.debordement, self.t[-1], "après le début\ndu débordement")
            if self.fin_mesures is not None:
                ax.axvline(self.fin_mesures, color="#444", lw=1, ls=":")
                ax.text(self.fin_mesures, 0.96, " fin des mesures", transform=ax.get_xaxis_transform(), va="top", fontsize=8, color="#444", style="italic")
            if nom == "Bordeaux":
                ax.legend(fontsize=7, loc="lower right")
            ax.set_title(nom, fontsize=10)
            ax.set_ylabel("m IGN69", fontsize=8)
            ax.set_xlim(self.t[0], self.t[-1])
            ax.tick_params(labelsize=8)
        for ax in list(axes.flat)[len(self.sim):]:
            ax.axis("off")
        axes[0, 0].legend(fontsize=8, loc="lower right")
        axes[0, 0].xaxis.set_major_formatter(DateFormatter("%d/%m %H h"))
        fig.autofmt_xdate()
        fig.suptitle(("RÉSULTATS FICTIFS" if self.demo else "RÉSULTATS") + " – Niveaux d'eau simulés et mesurés (zones grises : non comparées)",
                     color="#1F5FA8", fontweight="bold")
        fig.tight_layout()
        fig.savefig(self.dossier / "niveaux.png", dpi=130)
        plt.show()

    def engagements(self) -> None:
        """Chaque engagement, par tronçon : tenu ou non."""
        self._exiger("erreurs", "4.1")
        lignes = []
        for code, (_, facteur, unite, mieux) in INDICATEURS.items():
            for t in self.troncons:
                v = pd.Series({s: self._valeur(s, code) for s in self.crit["troncons"][t]["stations"]}).dropna()
                s = self.crit["indicateurs"][code]["seuil"][t]
                limite = 1 - s if mieux else s
                ecrit = lambda x: (f"{x * facteur:.3f}" if mieux else f"{x * facteur:.1f} {unite}").replace(".", ",")
                l = {"Indicateur": af.NOMS_INDICATEURS[code], "Tronçon": af.NOMS_TRONCONS[t],
                     "Engagement": ("au moins " if mieux else "au plus ") + (af.nombre(limite * facteur) + " " + unite).strip()}
                if v.empty:
                    lignes.append({**l, "Moyenne du tronçon": "–", "Moins bon marégraphe": "–", "Résultat": "non calculable"})
                    continue
                pire = v.idxmin() if mieux else v.idxmax()
                retenu = v.mean() if self.regle == "moyenne" else v[pire]
                tenu = retenu >= limite if mieux else retenu <= limite
                lignes.append({**l, "Moyenne du tronçon": ecrit(v.mean()), "Moins bon marégraphe": f"{ecrit(v[pire])} ({pire})",
                               "Résultat": "✓ tenu" if tenu else "✗ non tenu"})
        self.synthese = pd.DataFrame(lignes)
        self.synthese.to_csv(self.dossier / "engagements.csv", index=False)
        biais = []
        for t in self.troncons:
            v = {s: self._valeur(s, "biais_niveau") for s in self.crit["troncons"][t]["stations"]}
            biais.append(f"{af.NOMS_TRONCONS[t]} : " + ", ".join(f"{s} {af.signe(100 * x)} cm" for s, x in v.items() if not np.isnan(x)))
        display(af.tableau("Les engagements, tronçon par tronçon", self.synthese, self.genre, dessous=[
            "Le résultat porte sur la " + ("colonne « Moyenne du tronçon »" if self.regle == "moyenne" else "colonne « Moins bon marégraphe »") +
            ". Ce choix se fait à la cellule 1.1 (VALEUR_DU_TRONCON).",
            "Biais (écart moyen entre niveau simulé et niveau mesuré), sans engagement. " + " ; ".join(biais) + "."]))
        display(af.message(self._compte_engagements(), "", "passez à la cellule 5.1." if self.lire_3d else "passez à la cellule 6.1."))

    def _compte_engagements(self) -> str:
        r = self.synthese["Résultat"]
        n = int((r == "non calculable").sum())
        return f"{int((r == '✓ tenu').sum())} engagement(s) tenu(s) sur {len(r)}" + (f", {n} non calculable(s)" if n else "") + "."

    # ------------------------------------------------------------------ 5. Salinité
    def salinite(self) -> None:
        """Salinité simulée au fond et en surface, aux marégraphes."""
        self._exiger("f2", "2.1")
        if self.f3 is None:
            self.controles["Salinité"] = [("Salinité", "aucun résultat 3D récupéré", SANS)]
            raise Arret("aucun résultat 3D : " + ("déposez-le dans le dossier, puis relancez la cellule 2.1" if self.a_la_main else "écrivez LIRE_3D = True à la cellule 1.1, puis relancez 1.1 et 2.1"))
        f, nom = self.f3, variable(self.f3, "SALINIT")
        if nom is None:
            self.controles["Salinité"] = [("Salinité", "absente du fichier 3D", SANS)]
            raise Arret(f"le fichier 3D ne contient pas la salinité (variables : {', '.join(f.noms)}). Il faut ajouter le traceur 1 à "
                        "VARIABLES FOR 3D GRAPHIC PRINTOUTS dans le fichier de cas (TA1), puis refaire la simulation")
        t = self.t0 + pd.to_timedelta(f.temps, unit="s")
        garde = np.asarray(t >= self.t0 + pd.Timedelta(hours=self.regime_h))
        if not garde.any():
            raise Arret("simulation trop courte : aucun instant après la phase de stabilisation")
        lignes, series = [], {}
        for s, st in self.stations.items():
            try:
                p = profil(f, float(st["x"]), float(st["y"]), nom)
            except ValueError:
                continue
            series[s] = p
            g = p[garde]
            u = lambda v: f"{v:.1f}".replace(".", ",")
            lignes.append({"Marégraphe": s, "Au fond, moyenne (g/L)": u(g[:, 0].mean()), "En surface, moyenne (g/L)": u(g[:, -1].mean()),
                           "Écart fond − surface": u((g[:, 0] - g[:, -1]).mean()), "Minimum en surface": u(g[:, -1].min()), "Maximum au fond": u(g[:, 0].max())})
        pd.concat([pd.DataFrame({"t": t, "station": s, "fond_g_L": p[:, 0], "surface_g_L": p[:, -1]}) for s, p in series.items()]).to_csv(
            self.dossier / "salinite.csv", index=False, float_format="%.3f")
        fig, axes = plt.subplots(int(np.ceil(len(series) / 2)), 2, figsize=(12, 2.1 * np.ceil(len(series) / 2)), sharex=True, squeeze=False)
        for ax, (s, p) in zip(axes.flat, series.items()):
            ax.plot(t, p[:, 0], color="#0B3C6F", lw=1.2, label="au fond")
            ax.plot(t, p[:, -1], color="#6FA8DC", lw=1.2, label="en surface")
            ax.set_title(s, fontsize=10)
            ax.set_ylabel("g/L", fontsize=8)
            ax.tick_params(labelsize=8)
        for ax in list(axes.flat)[len(series):]:
            ax.axis("off")
        axes[0, 0].legend(fontsize=8)
        axes[0, 0].xaxis.set_major_formatter(DateFormatter("%d/%m %H h"))
        fig.autofmt_xdate()
        fig.suptitle(("RÉSULTATS FICTIFS" if self.demo else "RÉSULTATS") + " – Salinité simulée", color="#1F5FA8", fontweight="bold")
        fig.tight_layout()
        display(af.tableau("Salinité simulée aux marégraphes", pd.DataFrame(lignes), self.genre, dessous=[
            "Ces valeurs viennent du modèle seul : elles ne sont pas encore comparées à des mesures.",
            "Le CCP demande des écarts aux mesures pas plus grands que ceux du modèle actuel sur la même période. Il manque pour cela "
            "les mesures de salinité et une simulation du modèle actuel."]))
        plt.show()
        self.controles["Salinité"] = [("La salinité est-elle au moins aussi bonne qu'avec le modèle actuel ?", "salinité lue, mais pas encore comparée à des mesures", SANS)]
        display(af.message("La salinité est lue dans le fichier 3D.", "", "passez à la cellule 6.1."))

    # ------------------------------------------------------------------ 6. Bilan
    def bilan(self) -> None:
        self._exiger("f2", "2.1")
        lignes = [{"Partie": p, "Contrôle": a, "Constat": b, "Avis": c} for p, l in self.controles.items() for a, b, c in l if c != "pour information"]
        if self.synthese is not None:
            for r in self.synthese.to_dict("records"):
                lignes.append({"Partie": "Précision", "Contrôle": f"{r['Indicateur']}, {r['Tronçon']}", "Constat": (
                    r["Moyenne du tronçon"] if self.regle == "moyenne" else r["Moins bon marégraphe"]) + f" (engagement : {r['Engagement']})", "Avis": r["Résultat"]})
        faits = set(self.controles) | ({"Précision"} if self.synthese is not None else set())
        cellules = {"Simulation": "3.1", "Conditions d'entrée": "3.2", "Fond": "3.3", "Précision": "4.1 et 4.3", "Salinité": "5.1"}
        manque = [f"{p} (cellule {c})" for p, c in cellules.items() if p not in faits]
        if not lignes:
            raise Arret("aucun contrôle n'est encore fait : exécutez les cellules dans l'ordre")
        df = pd.DataFrame(lignes)
        df.to_csv(self.dossier / "recapitulatif.csv", index=False)
        display(af.tableau("Récapitulatif des contrôles", df, self.genre, dessous=[
            af.Lien("Fichiers enregistrés : " + ", ".join(af.lien(self.dossier / n, n) for n in
                    ("recapitulatif.csv", "engagements.csv", "indicateurs.csv", "comparaison.csv", "salinite.csv", "niveaux.png") if (self.dossier / n).exists()))]))
        n = lambda *a: int(df["Avis"].isin(a).sum())
        ennuis = n(NON, "✗ non tenu")
        texte = (f"{n(OK, '✓ tenu')} point(s) conforme(s), {ennuis} non conforme(s), {n(VOIR)} à regarder, {n(SANS, 'non calculable')} non contrôlé(s). ")
        if manque:
            texte += "Parties pas encore exécutées : " + ", ".join(manque) + ". "
        display(af.message(texte + "Même si tous les engagements sont tenus, cela ne vaut pas réception : c'est le GPMB, acheteur, qui décide au vu de l'ensemble des éléments. Le titulaire reste responsable du modèle qu'il livre.", "", ""))

