"""Pilote du calage : les sept étapes d'une campagne, appelables depuis le notebook.

Ce module ne calcule rien de nouveau : il enchaîne les outils existants (generer_plan,
orchestrateur, calculer_erreurs, critere, metamodele, ego) et présente leurs résultats en clair.

    c = pilote.Calage("calage1", periodes, projet_gitlab=..., etude_lisos=...)   # 1. régler
    c.preparer_lot("tirage", lot=1, n=20)   # 2. préparer un lot (tirage, resserrer, conseils ou saisir)
    c.verifier_lancement()              # 3. vérifier à blanc...
    c.lancer("LANCER LE LOT 1")         #    ... puis lancer, avec confirmation écrite
    c.suivre()                          # 4. où en sont les simulations
    c.comparer()                        # 5. écarts aux marégraphes
    c.analyser_simulations(); c.montrer_metamodele(); c.montrer_fiabilite()
    # 6. décider : nouveau lot (retour à 2, avec lot=2, 3...) ou arrêt du calage
    c.confirmer("lot2_c004", periode)   # 7. vérifier sur une autre période

Tout est rangé dans campagnes/<nom>/ : reglages.yaml et parametres.yaml (copies figées des
réglages), plan.csv, erreurs.csv, journaux, résultats. Les commandes de plan/ acceptent ces
fichiers (--reglages, --fiche) : on peut donc passer du notebook au terminal à tout moment.

Une campagne fictive (fictif=True) ne touche ni GitLab ni LISOS : ses erreurs viennent d'une formule.
Un nom de campagne = un dossier. Rien n'empêche d'y revenir avec d'autres réglages ; l'outil le signale.
Les résultats reçus de LISOS (dossier resultats/) ne sont jamais effacés d'ici.
"""
from __future__ import annotations

import contextlib
import copy
import datetime as dt
import io
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml
from IPython.display import display

RACINE = Path(__file__).resolve().parents[1]
for _d in ("plan", "notebooks"):
    if str(RACINE / _d) not in sys.path:
        sys.path.insert(0, str(RACINE / _d))

import affichage as af  # noqa: E402
import critere  # noqa: E402
import ego  # noqa: E402
import essai_campagne_fictive as fictive  # noqa: E402
import figures  # noqa: E402
import generer_plan as gp  # noqa: E402
import orchestrateur as orch  # noqa: E402
import reglages as rg  # noqa: E402

# Numéros des cellules de la feuille, cités dans les messages.
CELLULES = {"regler": "1.1", "preparer": "2.1", "verifier": "3.1", "lancer": "3.2", "suivre": "4.1", "comparer": "5.2",
            "detailler": "5.3"}
CELLULES_CONFIRMATION = {**CELLULES, "preparer": "7.1", "verifier": "7.1", "lancer": "7.2", "suivre": "7.3", "comparer": "7.4"}
AUCUNE = "aucune simulation n'est lancée par cette cellule."

MOIS = {m: i for i, noms in enumerate(
    [("jan",), ("feb", "fév", "fev"), ("mar",), ("apr", "avr"), ("may", "mai"), ("jun", "juin"),
     ("jul", "juil"), ("aug", "aoû", "aou"), ("sep",), ("oct",), ("nov",), ("dec", "déc")], 1) for m in noms}


class Arret(Exception):
    """Demande refusée : le message dit quoi corriger. Affiché sans trace d'erreur Python."""

    def _render_traceback_(self):
        return [f"À corriger : {self}"]


def date_forcage(fichier: Path) -> pd.Timestamp | None:
    """Date du temps zéro d'un fichier de forçage, lue dans sa première ligne (« du 30-Nov-2026 »)."""
    with open(fichier, encoding="utf-8", errors="replace") as f:
        ligne = f.readline().lower()
    m = re.search(r"(\d{1,2})[-/ ]([a-zéû]{3,9}|\d{1,2})\.?[-/ ](\d{4})", ligne)
    if not m:
        return None
    mois = int(m[2]) if m[2].isdigit() else next((i for d, i in MOIS.items() if m[2].startswith(d)), None)
    return pd.Timestamp(int(m[3]), mois, int(m[1])) if mois else None


def duree_forcage_h(fichier: Path) -> float:
    """Dernier instant du fichier de forçage, en heures."""
    dernier = 0.0
    for ligne in fichier.read_text(encoding="utf-8", errors="replace").splitlines():
        with contextlib.suppress(ValueError, IndexError):
            dernier = float(ligne.split()[0])
    return dernier / 3600


def _simplifier(phrase: str) -> str:
    """Phrase de lancement sans accents, en majuscules, espaces simples."""
    sans = unicodedata.normalize("NFD", phrase or "")
    return " ".join("".join(c for c in sans if unicodedata.category(c) != "Mn").upper().split())


def carte_zones() -> None:
    """Carte des 9 zones de frottement et des marégraphes."""
    with open(RACINE / "config" / "stations.yaml", encoding="utf-8") as f:
        figures.carte_zones(RACINE / "config" / "zones_egis.npz", yaml.safe_load(f)["stations"])
    plt.show()


class Calage:
    SCRIPT = "orchestrateur.py"      # programme lancé en arrière-plan ; la feuille de salinité a le sien

    # ------------------------------------------------------------------ 1. Régler
    def __init__(self, nom: str, periodes: list[dict], *, fictif: bool = False,
                 parametres: list[str] | None = None, projet_gitlab: str | int | None = None, branche: str | None = None,
                 feuille_download_forcing: str | None = None, etude_lisos: str | None = None, recommencer: bool = False,
                 reglages: Path = rg.REGLAGES_DEFAUT, fiche: Path = gp.FICHE_DEFAUT, confirmation_de: str | None = None):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", nom or ""):
            raise Arret("nom de campagne : lettres, chiffres, tirets et soulignés seulement, sans espace ni accent")
        self.nom, self.fictif, self.confirmation_de = nom, fictif, confirmation_de
        self.cel = CELLULES_CONFIRMATION if confirmation_de else CELLULES
        self.genre = "fictifs" if fictif else "resultats"
        self.dossier = RACINE / "campagnes" / nom
        self.f_reglages, self.f_fiche = self.dossier / "reglages.yaml", self.dossier / "parametres.yaml"
        self.remarques: list[str] = []
        self._cache = None

        r = rg.lire_reglages(reglages)
        r["campagne"].update(nom=nom, parametres_actifs=parametres or [], duree_simulee_h=None)
        r["episodes"] = [self._episode(p) for p in periodes]
        if not r["episodes"]:
            raise Arret("indiquez au moins une période à simuler")
        o = r["orchestrateur"]
        for cle, v in (("projet_gitlab", projet_gitlab), ("branche", branche), ("etude_lisos", etude_lisos),
                       ("feuille_download_forcing", feuille_download_forcing)):
            if v:
                o[cle] = str(v)
        try:
            import openturns  # noqa: F401
        except ImportError:
            r["krigeage"]["moteur"] = "sklearn"
        try:
            rg.verifier(r)
            gp.parametres_actifs(gp.lire_fiche(fiche), parametres)
        except (ValueError, KeyError, TypeError) as e:
            raise Arret(str(e)) from None

        self._changer_de_mode(recommencer)
        if self.f_reglages.exists() and self._lots_lances():
            ancien = rg.lire_reglages(self.f_reglages)
            change = [t for c, t in (("campagne", "les paramètres calés"), ("episodes", "les périodes"),
                                     ("sorties", "les sorties")) if ancien[c] != r[c]]
            if self.f_fiche.exists() and gp.lire_fiche(self.f_fiche) != gp.lire_fiche(fiche):
                change.append("les bornes ou la fiche des paramètres")
            if change:
                self.remarques.append(f"Ce dossier contient déjà des simulations lancées avec d'autres réglages ({', '.join(change)}). "
                                      "Vous pouvez continuer : les prochaines simulations s'y ajouteront, avec les réglages "
                                      "d'aujourd'hui. Leurs notes ne seront pas forcément comparables aux anciennes. Pour repartir "
                                      "proprement, donnez un autre nom à la campagne.")
        self.dossier.mkdir(parents=True, exist_ok=True)
        if fictif:
            (self.dossier / "CAMPAGNE_FICTIVE").write_text("Dernière utilisation en démonstration : les notes d'erreurs.csv sont "
                                                           "fictives.\n", encoding="utf-8")
        if Path(fiche).resolve() != self.f_fiche.resolve():
            shutil.copyfile(fiche, self.f_fiche)
        with open(self.f_reglages, "w", encoding="utf-8") as f:
            yaml.safe_dump(r, f, allow_unicode=True, sort_keys=False)
        self.r, self.fiche, self.crit = r, gp.lire_fiche(self.f_fiche), critere.lire_critere()
        self.params = gp.parametres_actifs(self.fiche, parametres)
        self.tous = gp.liste_parametres(self.fiche)

    def _changer_de_mode(self, recommencer: bool) -> None:
        """Retire du dossier ce qui vient d'une démonstration, avant une vraie campagne ou une nouvelle démonstration.

        Seuls partent les lots fictifs et les notes fictives. Les vraies simulations et leurs résultats restent.
        """
        marque = self.dossier / "CAMPAGNE_FICTIVE"
        if not marque.exists() or (self.fictif and not recommencer):
            return
        fictifs, vrais = [], []
        for f in self.dossier.glob("orchestrateur_vague_*.csv"):
            k = int(f.stem.rsplit("_", 1)[1])
            (fictifs if (pd.read_csv(f, dtype=str)["commit"] == "fictif").all() else vrais).append(k)
        plan = self._plan()
        if plan is not None:
            reste = plan[plan["vague"].isin(vrais)]
            for k in set(plan["vague"]) - set(vrais) | set(fictifs):
                for f in (self.dossier / f"orchestrateur_vague_{k}.csv", self.dossier / f"lot_{k + 1}.yaml"):
                    f.unlink(missing_ok=True)
            if reste.empty:
                (self.dossier / "plan.csv").unlink()
            else:
                reste.to_csv(self.dossier / "plan.csv", index=False, float_format="%.6g")
        (self.dossier / "erreurs.csv").unlink(missing_ok=True)      # recalculé depuis resultats/ à la comparaison
        marque.unlink()
        if not self.fictif:
            self.remarques.append("Ce dossier avait servi à une démonstration : ses résultats fictifs ont été retirés.")

    @staticmethod
    def _episode(p: dict) -> dict:
        inconnues = set(p) - {"nom", "debut", "duree_h", "poids", "forcages"}
        if inconnues or not {"nom", "debut", "duree_h"} <= set(p):
            raise Arret("chaque période s'écrit avec nom, debut et duree_h (et, au besoin, forcages et poids)")
        try:
            t = pd.Timestamp(p["debut"])
        except ValueError:
            raise Arret(f"période {p['nom']} : date de début illisible ({p['debut']!r}) ; exemple : 2026-12-01") from None
        if t != t.normalize():
            raise Arret(f"période {p['nom']} : le début doit être à 0 h UTC")
        if p.get("forcages") and not Path(p["forcages"]).expanduser().is_dir():
            raise Arret(f"période {p['nom']} : dossier de forçages introuvable ({p['forcages']}). Indiquez un dossier de "
                        "votre Jupyter, pas un nom de fichier, ou None si les fichiers sont déjà dans GitLab")
        return {"nom": str(p["nom"]), "debut": t.strftime("%Y-%m-%dT%H:%M"), "poids": float(p.get("poids", 1)),
                "duree_h": float(p["duree_h"]), "forcages": p.get("forcages"),
                "mots_cles": {"ORIGINAL DATE OF TIME": f"{t.year};{t.month};{t.day}"}}

    @property
    def episodes(self) -> list[dict]:
        return rg.episodes(self.r)

    def resume(self) -> None:
        """Réglages de la campagne."""
        d0, o = float(self.r["sorties"]["debut_sortie_h"] or 0), self.r["orchestrateur"]
        display(af.tableau(f"Campagne « {self.nom} »" + (" en DÉMONSTRATION" if self.fictif else ""), pd.DataFrame([{
            "Période": e["nom"], "Début (UTC)": pd.Timestamp(e["debut"]).strftime("%d/%m/%Y à %H h"),
            "Durée simulée": f"{e['duree_h']:g} h",
            "Partie comparée aux mesures": f"de {af.nombre(d0)} h à {e['duree_h']:g} h",
            "Fichiers de forçage": f"dossier {e['forcages']}" if e["forcages"] else "ceux qui sont dans GitLab",
            "Poids dans la note": f"{e['poids']:g}",
        } for e in self.episodes]), dessous=[
            af.Lien("Dossier de la campagne : " + af.lien(self.dossier, f"campagnes/{self.nom}")),
            f"Projet GitLab : {o['projet_gitlab']}, branche « {o['branche']} ». "
            f"Étude LISOS : {o['etude_lisos'] or 'pas encore indiquée'}."
            + (" En démonstration, l'outil ne contacte ni GitLab ni LISOS." if self.fictif else "")]))
        lots = self._lots_lances()
        fait = "Les réglages sont enregistrés."
        if lots:
            fait += f" Ce dossier contient déjà {len(lots)} lot(s) lancé(s) : vous pouvez reprendre où vous en étiez."
        display(af.message(" ".join([fait, *self.remarques]), AUCUNE,
                           f"reprenez à l'étape où vous étiez (avancement : cellule {self.cel['suivre']})." if lots else
                           "passez à la cellule 1.2."))

    def montrer_parametres(self) -> None:
        """Paramètres calés, zones fixes et carte."""
        display(af.tableau_parametres(self.params))
        display(af.tableau_zones_fixes(self.fiche))
        carte_zones()

    # ------------------------------------------------------------------ état de la campagne
    def _plan(self) -> pd.DataFrame | None:
        f = self.dossier / "plan.csv"
        return pd.read_csv(f) if f.exists() else None

    def _exiger_plan(self) -> pd.DataFrame:
        plan = self._plan()
        if plan is None:
            raise Arret(f"aucune simulation préparée : exécutez d'abord la cellule {self.cel['preparer']}")
        return plan

    def _simulations(self, plan: pd.DataFrame, k: int) -> list[str]:
        return [gp.nom_simulation(c, e["nom"]) for c in plan.loc[plan["vague"] == k, "cas"] for e in self.episodes]

    def _journal(self, k: int) -> pd.DataFrame | None:
        f = self.dossier / f"orchestrateur_vague_{k}.csv"
        return pd.read_csv(f, dtype=str) if f.exists() else None

    def _lance(self, k: int) -> bool:
        j = self._journal(k)
        return j is not None and bool(j["lance_le"].notna().any())

    def _lots_lances(self) -> list[int]:
        return [k for k in range(len(list(self.dossier.glob("orchestrateur_vague_*.csv"))) + 1) if self._lance(k)]

    def _en_cours(self) -> tuple[int, int] | None:
        """(numéro de processus, vague) du lancement en cours, ou None."""
        f = self.dossier / "lancement.pid"
        if not f.exists():
            return None
        pid, k = (int(v) for v in f.read_text().split())
        try:
            commande = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except OSError:
            return None
        return (pid, k) if self.SCRIPT in commande and self.nom in commande.split("\0") else None

    # ------------------------------------------------------------------ 2. Préparer un lot
    def _vague_a_preparer(self, lot: int | None) -> tuple[int, pd.DataFrame | None] | None:
        """(vague, plan des lots précédents) ; None si le lot demandé est déjà lancé."""
        plan = self._plan()
        k = 0 if plan is None else int(plan["vague"].max())
        if lot is not None and plan is not None:
            if lot - 1 <= k and (self._lance(lot - 1) or lot - 1 < k):
                return None
            if lot - 1 > k + 1:
                raise Arret(f"le lot {lot} ne peut pas être préparé : le dernier lot est le lot {k + 1}")
        if self._en_cours():
            raise Arret(f"l'outil est encore en train d'envoyer ou d'attendre les simulations du lot {self._en_cours()[1] + 1} : "
                        f"suivez-les avec la cellule {self.cel['suivre']}")
        if plan is None:
            if lot is not None and lot != 1:
                raise Arret(f"cette campagne n'a encore aucun lot : commencez par LOT = 1, et non {lot}")
            return 0, None
        if lot is not None and lot - 1 > k and not self._lance(k):
            raise Arret(f"le lot {k + 1} est préparé mais pas encore lancé : lancez-le (cellule {self.cel['lancer']}), ou écrivez "
                        f"LOT = {k + 1} pour le refaire")
        if self._lance(k):
            faits = self._erreurs()
            if faits is None or not faits["cas"].isin(plan.loc[plan["vague"] == k, "cas"]).any():
                raise Arret(f"le lot {k + 1} est lancé sur LISOS mais pas encore comparé aux mesures : exécutez les cellules "
                            f"{self.cel['suivre']} et {self.cel['comparer']} avant de préparer le lot suivant")
            return k + 1, plan
        return k, plan[plan["vague"] < k] if k else None       # lot pas encore lancé : on le remplace

    def _poser_lot(self, k: int, avant: pd.DataFrame | None, x: np.ndarray, origine: str, noms: list[str] | None = None,
                   **trace) -> pd.DataFrame:
        """Écrit le lot dans plan.csv, à la place du lot préparé mais non lancé s'il y en avait un."""
        lignes = gp.lignes_plan(x, self.fiche, self.r["campagne"]["parametres_actifs"], k, noms)
        for f in [*self.dossier.glob(f"cas/{gp.nom_cas(k, 1)[:-3]}*"), *self.dossier.glob(f"lot_{k + 1}.yaml"),
                  *self.dossier.glob(f"orchestrateur_vague_{k}.csv")]:
            shutil.rmtree(f) if f.is_dir() else f.unlink()
        plan = lignes if avant is None or avant.empty else pd.concat([avant, lignes], ignore_index=True)
        plan.to_csv(self.dossier / "plan.csv", index=False, float_format="%.6g")
        with open(self.dossier / f"lot_{k + 1}.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump({"lot": k + 1, "vague": k, "cree_le": dt.datetime.now().isoformat(timespec="seconds"),
                            "origine": origine, "simulations": len(lignes) * len(self.episodes),
                            "modele": self.fiche["modele"], **trace}, f, allow_unicode=True, sort_keys=False)
        self._cache = None
        return plan

    def _annoncer_lot(self, k: int, origine: str) -> None:
        n, e = len(self._simulations(self._plan(), k)), len(self.episodes)
        display(af.message(
            f"Le lot {k + 1} est préparé ({origine}) : {n // e} combinaison{'s' if n // e > 1 else ''}"
            + (f", simulées chacune sur {e} périodes, soit {n} simulations." if e > 1 else f", donc {n} simulation{'s' if n > 1 else ''} à lancer.")
            + " Tant qu'il n'est pas lancé, vous pouvez le refaire.",
            "aucune simulation n'est lancée. Ce ne sont que des hypothèses.",
            f"relisez les valeurs, puis passez à la cellule {self.cel['verifier']}.", "hypotheses"))

    def _liens_dossier(self) -> list:
        d = f"campagnes/{self.nom}"
        cas, res = self.dossier / "cas", self.dossier / "resultats"
        L = lambda c, t: af.lien(c, t) if c.exists() else t
        return [
            af.Lien(f"{L(self.dossier / 'plan.csv', d + '/plan.csv')} : la liste de ces combinaisons. Le fichier existe dès maintenant."),
            af.Lien(f"{L(cas, d + '/cas')} : les fichiers TELEMAC de chaque simulation, un dossier par simulation. Écrits à "
                    f"la cellule {self.cel['verifier']}."),
            af.Lien(f"{L(res, d + '/resultats')} : les résultats revenus de LISOS, un dossier par simulation. Rempli à partir de "
                    f"la cellule {self.cel['lancer']}.")]

    def _bornes_internes(self, bornes: dict | None) -> list[tuple[float, float]]:
        """Bornes du lot, données en unités affichées, converties et contrôlées."""
        bornes = dict(bornes or {})
        noms = [p["nom"] for p in self.params]
        inconnus = sorted(set(bornes) - set(noms))
        if inconnus:
            raise Arret(f"paramètre inconnu ou non calé : {', '.join(inconnus)} (possibles : {', '.join(noms)})")
        sortie = []
        for p in self.params:
            b0, b1 = map(float, p["bornes"])
            if p["nom"] in bornes:
                try:
                    bas, haut = map(float, bornes[p["nom"]])
                except (TypeError, ValueError):
                    raise Arret(f"{p['nom']} : il faut deux nombres, par exemple (0.5, 5)") from None
                if p["echelle"] == "log10" and bas <= 0:
                    raise Arret(f"{p['nom']} : la rugosité doit être positive")
                bas, haut = self._interne(p, bas), self._interne(p, haut)
                if not (b0 - 1e-4 <= bas < haut <= b1 + 1e-4):
                    raise Arret(f"{p['nom']} : les bornes du lot doivent être croissantes et rester entre "
                                f"{af.valeur(p, b0)} et {af.valeur(p, b1)} {p['unite']} (config/parametres.yaml)")
                b0, b1 = max(b0, bas), min(b1, haut)
            sortie.append((b0, b1))
        return sortie

    @staticmethod
    def _interne(p: dict, v: float) -> float:
        """Unité affichée (mm pour les rugosités) -> valeur interne (log10 de mètres)."""
        return float(np.log10(v / 1000.0)) if p["echelle"] == "log10" else float(v)

    def _montrer_lot_lance(self, lot: int) -> None:
        self.montrer_lot(lot)
        dernier = int(self._exiger_plan()["vague"].max()) + 1
        display(af.message(f"Le lot {lot} est déjà lancé : il n'est pas modifié, l'outil vous le montre seulement.", AUCUNE,
                           f"pour voir où il en est, exécutez la cellule {self.cel['suivre']}. Pour préparer un nouveau lot, écrivez "
                           f"LOT = {dernier + 1 if self._lance(dernier - 1) else dernier} dans cette cellule et relancez-la."))

    def preparer_lot(self, methode: str, lot: int, n: int = 20, bornes: dict | None = None,
                     combinaisons: list | None = None) -> None:
        """Prépare un lot, quel que soit son numéro, avec la méthode choisie à l'étape 2. Ne lance rien."""
        if methode not in ("tirage", "resserrer", "conseils", "saisir"):
            raise Arret(f"METHODE = {methode!r} : écrivez \"tirage\", \"resserrer\", \"conseils\" ou \"saisir\"")
        if isinstance(lot, bool) or not isinstance(lot, int) or lot < 1:
            raise Arret(f"LOT = {lot!r} : écrivez un numéro, 1 pour le premier lot, puis 2, 3…")
        if self._vague_a_preparer(lot) is None:
            self._montrer_lot_lance(lot)
            return
        if combinaisons and methode != "saisir":
            raise Arret("SAISIE est remplie, mais METHODE n'est pas \"saisir\" : écrivez METHODE = \"saisir\", ou remettez SAISIE = None")
        if bornes and methode in ("conseils", "saisir"):
            raise Arret(f"BORNES ne sert pas avec METHODE = \"{methode}\" : remettez BORNES = None, ou choisissez \"resserrer\"")
        if lot == 1 and methode in ("resserrer", "conseils"):
            raise Arret(f"METHODE = \"{methode}\" s'appuie sur des simulations déjà faites. Pour le lot 1, écrivez \"tirage\" ou \"saisir\"")
        if methode == "tirage":
            self.tirer_lot(n, bornes=bornes, lot=lot)
        elif methode == "resserrer":
            self.tirer_lot(n, bornes=bornes or self.bornes_conseillees(), lot=lot)
        elif methode == "conseils":
            self.lot_conseille(n)
        else:
            self.saisir_lot(combinaisons or [], lot=lot)

    def tirer_lot(self, n: int = 20, bornes: dict | None = None, lot: int | None = None, graine: int | None = None):
        """Tire n combinaisons par hypercube latin, entre les bornes de la campagne ou des bornes resserrées."""
        cible = self._vague_a_preparer(lot)
        if cible is None:
            self._montrer_lot_lance(lot)
            return
        if int(n) < 2:
            raise Arret("un tirage demande au moins 2 combinaisons ; pour une seule, utilisez la saisie à la main")
        k, avant = cible
        b = np.array(self._bornes_internes(bornes))
        x = b[:, 0] + gp.tirer_hypercube(len(self.params), int(n), graine if graine is not None else k + 1) * (b[:, 1] - b[:, 0])
        origine = "tirage entre des bornes resserrées" if bornes else "tirage entre les bornes de la campagne"
        self._poser_lot(k, avant, x, origine, bornes={p["nom"]: [float(v) for v in bb] for p, bb in zip(self.params, b)})
        self.montrer_lot(k + 1, bornes=b)
        self._annoncer_lot(k, origine)

    def saisir_lot(self, combinaisons: list, lot: int | None = None):
        """Lot choisi à la main : une ligne par simulation, une valeur par paramètre calé, en unités affichées.

        None garde le réglage d'origine EGIS.
        """
        cible = self._vague_a_preparer(lot)
        if cible is None:
            self._montrer_lot_lance(lot)
            return
        k, avant = cible
        x, soucis, vus = [], [], {}
        noms = [p["nom"] for p in self.params]
        if avant is not None:
            vus = {tuple(np.round(v, 4)): c for c, v in zip(avant["cas"], avant[noms].to_numpy())}
        for i, ligne in enumerate(combinaisons, 1):
            if len(ligne) != len(noms):
                soucis.append(f"ligne {i} : {len(ligne)} valeurs au lieu de {len(noms)} ({', '.join(noms)})")
                continue
            valeurs = []
            for p, v in zip(self.params, ligne):
                if v is None:
                    valeurs.append(float(p["reference"]))
                    continue
                if isinstance(v, (str, bool)) or not np.isfinite(v) or (p["echelle"] == "log10" and v <= 0):
                    soucis.append(f"ligne {i}, {p['nom']} : {v!r} n'est pas une valeur possible")
                    continue
                xi, (b0, b1) = self._interne(p, float(v)), p["bornes"]
                if not b0 - 1e-4 <= xi <= b1 + 1e-4:
                    soucis.append(f"ligne {i}, {p['nom']} : {af.nombre(v)} {p['unite']} est hors bornes "
                                  f"({af.valeur(p, b0)} à {af.valeur(p, b1)})")
                    continue
                valeurs.append(min(max(xi, b0), b1))
            if len(valeurs) == len(noms):
                cle = tuple(np.round(valeurs, 4))
                if cle in vus:
                    soucis.append(f"ligne {i} : même combinaison que {vus[cle]}")
                vus[cle] = f"la ligne {i}"
                x.append(valeurs)
        if not combinaisons:
            soucis.append("aucune combinaison saisie")
        if soucis:
            raise Arret("lot non enregistré.\n  - " + "\n  - ".join(soucis))
        self._poser_lot(k, avant, np.array(x), "saisi à la main")
        self.montrer_lot(k + 1)
        self._annoncer_lot(k, "saisi à la main")

    def montrer_lot(self, lot: int | None = None, n_max: int = 30, bornes: np.ndarray | None = None) -> None:
        """Tableau des combinaisons du lot, et place des simulations entre les bornes."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max()) if lot is None else lot - 1
        ici = plan[plan["vague"] == k]
        if bornes is not None:
            display(af.tableau(f"Bornes utilisées pour tirer le lot {k + 1}", pd.DataFrame([{
                "Paramètre": p["libelle"], "Unité": p["unite"],
                "Bornes de la campagne": f"{af.valeur(p, p['bornes'][0])} à {af.valeur(p, p['bornes'][1])}",
                "Bornes de ce lot": f"{af.valeur(p, b0)} à {af.valeur(p, b1)}",
                "Valeurs tirées": f"{af.valeur(p, ici[p['nom']].min())} à {af.valeur(p, ici[p['nom']].max())}",
            } for p, (b0, b1) in zip(self.params, bornes)]), "hypotheses"))
        display(af.tableau_simulations(
            ici, self.params, titre=f"Les {len(ici)} combinaisons du lot {k + 1}" if len(ici) > 1 else f"La combinaison du lot {k + 1}", n=n_max, dessous=self._liens_dossier(),
            dessus="Une ligne = une simulation à venir, avec les valeurs de paramètres qu'elle recevra. Rien n'est encore calculé : "
                   "ce tableau est à relire, il n'y a rien à y remplir." if not self._lance(k) else
                   "Une ligne = une simulation, avec les valeurs de paramètres qu'elle a reçues."))
        if len(ici) >= 5:
            U = gp.vers_unitaire(plan[[p["nom"] for p in self.params]].to_numpy(), self.params)
            figures.repartition(plan, self.params, U, k)
            plt.show()

    def _libelles(self, k: int) -> list[str] | None:
        f = self.dossier / f"lot_{k + 1}.yaml"
        return (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("libelles") if f.exists() else None

    # ------------------------------------------------------------------ 3. Lancer
    def _verifier_forcages(self, depot: Path) -> list[str]:
        """Les fichiers de forçage de chaque période couvrent-ils bien cette période ? Renvoie les remarques."""
        cas = (depot / self.fiche["modele"]["fichier_cas"]).read_text(encoding="latin-1")
        remarques = []
        for e in self.episodes:
            dossier = Path(e["forcages"]).expanduser() if e["forcages"] else depot
            for nom in gp.fichiers_forcage(cas):
                f = dossier / nom
                if not f.exists():
                    raise Arret(f"période {e['nom']} : le fichier de forçage {nom} manque dans {dossier}")
                debut, duree = date_forcage(f), duree_forcage_h(f)
                if debut is None:
                    remarques.append(f"{nom} : date de début illisible, vérifiez qu'il commence le {e['debut'][:10]}")
                elif debut != pd.Timestamp(e["debut"]):
                    raise Arret(f"période {e['nom']} : {nom} commence le {debut:%d/%m/%Y}, pas le "
                                f"{pd.Timestamp(e['debut']):%d/%m/%Y}. Les marées et les débits seraient faux. Changez la "
                                "date, relancez download forcing sur cette période, ou indiquez avec « forcages » le dossier "
                                "de ses fichiers.")
                if duree + 1e-6 < e["duree_h"]:
                    raise Arret(f"période {e['nom']} : {nom} s'arrête à {af.nombre(duree)} h, "
                                f"la simulation dure {e['duree_h']:g} h. Raccourcissez-la, ou relancez download forcing "
                                "sur une durée plus longue")
        return remarques

    def _contexte(self) -> orch.Contexte:
        o = self.r["orchestrateur"]
        if not o["projet_gitlab"]:
            raise Arret("indiquez PROJET_GITLAB à la cellule 1.1 : le numéro ou l'adresse du projet GitLab du modèle")
        if not o["etude_lisos"]:
            raise Arret("indiquez ETUDE_LISOS à la cellule 1.1 : l'identifiant de l'étude LISOS qui écoute ce projet GitLab")
        if not shutil.which(o["commande_lisos"]):
            raise Arret(f"la commande {o['commande_lisos']} est introuvable dans ce Jupyter : l'outil s'en sert pour parler à LISOS")
        return orch.Contexte.depuis_reglages(self.r, self.fiche, self.nom)

    def _phrase(self, k: int) -> str:
        return "LANCER LA VÉRIFICATION" if self.confirmation_de else f"LANCER LE LOT {k + 1}"

    def _quoi(self, k: int, n: int) -> str:
        return (f"les {n} simulations de confirmation" if self.confirmation_de else
                f"les {n} simulations du lot {k + 1}" if n > 1 else f"la simulation du lot {k + 1}")

    def verifier_lancement(self) -> None:
        """Vérification à blanc du dernier lot : tout est contrôlé, rien n'est envoyé."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims = self._simulations(plan, k)
        quoi, phrase, suite = self._quoi(k, len(sims)), self._phrase(k), f"la cellule {self.cel['lancer']}"
        if self.fictif:
            display(af.message(
                f"Démonstration : rien à contrôler pour {quoi}. Avec une vraie campagne, l'outil vérifierait ici l'accès à GitLab et "
                "à LISOS et les dates des fichiers de forçage, puis écrirait les fichiers de chaque simulation.", AUCUNE,
                f"passez à {suite}."))
            return
        if self._en_cours():
            display(af.message(f"L'outil est déjà en train d'envoyer ou d'attendre {quoi}.", "des simulations sont en cours.",
                               f"suivez-les avec la cellule {self.cel['suivre']}."))
            return
        ctx = self._contexte()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as sortie:
                orch.verifier_depot(ctx)
                remarques = self._verifier_forcages(ctx.modele)
                j = orch.orchestrer(ctx, k, lancer=False)
        except Arret:
            raise
        except (RuntimeError, ValueError, OSError) as e:
            details = [l for l in sortie.getvalue().splitlines() if "ATTENTION" in l or "LISOS" in l]
            raise Arret("\n".join([str(e), *details])) from None
        reste = j.loc[j["lance_le"].isna(), "cas"].tolist()
        if not reste:
            display(af.message(f"Toutes ces simulations sont déjà lancées ({quoi}).", AUCUNE,
                               f"suivez-les avec la cellule {self.cel['suivre']}."))
            return
        display(af.tableau("Vérification à blanc : tout est bon, aucun fichier n'a été envoyé dans GitLab", pd.DataFrame([
            {"Contrôle": "Projet GitLab où l'outil écrira", "Résultat": f"{ctx.depot.adresse}, branche « {ctx.branche} »"},
            {"Contrôle": "Droit d'écrire dans ce projet", "Résultat": f"oui, avec le jeton lu dans {ctx.depot.source_jeton}"},
            {"Contrôle": "Étude LISOS", "Résultat": f"{ctx.etude}, répond"},
            {"Contrôle": "Fichiers de forçage",
             "Résultat": " ; ".join(remarques) or "ils commencent à la bonne date et couvrent toute la période"},
            {"Contrôle": "Simulations à lancer", "Résultat": f"{len(reste)} sur {len(sims)}"},
            {"Contrôle": "Durée des envois", "Résultat": f"environ {max(1, round(len(reste) * ctx.t_lancement / 60))} min, une "
                                                         f"simulation toutes les {ctx.t_lancement:g} s"},
            {"Contrôle": "Fichiers préparés pour chaque simulation",
             "Résultat": af.lien(self.dossier / "cas", f"campagnes/{self.nom}/cas")},
        ])))
        display(af.message(f"Tout est contrôlé pour {quoi}.", "aucune simulation n'est lancée.",
                           f"pour les lancer, passez à {suite} et écrivez : PHRASE_DE_LANCEMENT = \"{phrase}\""))

    def lancer(self, phrase_de_lancement: str = "") -> None:
        """Lance le dernier lot en arrière-plan, si la phrase de lancement est la bonne. Relancer reprend."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims, phrase = self._simulations(plan, k), self._phrase(k)
        quoi, voir = self._quoi(k, len(sims)), f"passez à la cellule {self.cel['suivre']} pour voir où en sont les calculs."
        if self.fictif:
            if not self._lance(k):
                t = dt.datetime.now().isoformat(timespec="seconds")
                pd.DataFrame({"cas": sims, "fichier_attendu": "", "commit": "fictif", "lance_le": t, "recu_le": t,
                              "fichier": "fictif"}).to_csv(self.dossier / f"orchestrateur_vague_{k}.csv", index=False)
            display(af.message(f"Démonstration : une formule remplace {quoi}. Avec une vraie campagne, elles partiraient "
                               f"seulement si vous écrivez la phrase « {phrase} ».", "aucune simulation n'est lancée.",
                               f"passez à la cellule {self.cel['suivre']}."))
            return
        if self._en_cours():
            display(af.message(f"L'outil est déjà en train d'envoyer ou d'attendre {quoi}.", "des simulations sont en cours.", voir))
            return
        j = self._journal(k)
        if j is not None and set(sims) <= set(j.loc[j["recu_le"].notna(), "cas"]):
            display(af.message(f"C'est terminé : l'outil a reçu les résultats de toutes ces simulations ({quoi}).", AUCUNE,
                               f"passez à la cellule {self.cel['comparer']}."))
            return
        if _simplifier(phrase_de_lancement) != _simplifier(phrase):
            display(af.message("La phrase de lancement est vide." if not phrase_de_lancement.strip() else
                               f"La phrase « {phrase_de_lancement} » n'est pas la bonne.",
                               "aucune simulation n'est lancée.",
                               f"pour lancer {quoi}, écrivez PHRASE_DE_LANCEMENT = \"{phrase}\" et relancez cette cellule."))
            return
        ctx = self._contexte()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                orch.verifier_depot(ctx)
        except RuntimeError as e:
            raise Arret(str(e)) from None
        self._verifier_forcages(ctx.modele)
        journal = self.dossier / f"lancement_lot_{k + 1}.log"
        with open(journal, "a", encoding="utf-8") as sortie:
            p = subprocess.Popen([sys.executable, "-u", str(RACINE / "plan" / self.SCRIPT), "--campagne", self.nom,
                                  "--vague", str(k), "--reglages", str(self.f_reglages), "--fiche", str(self.f_fiche),
                                  "--oui"], stdout=sortie, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 cwd=RACINE, start_new_session=True)
        (self.dossier / "lancement.pid").write_text(f"{p.pid} {k}")
        reprise = j is not None and j["lance_le"].notna().any()
        display(af.message(
            ("L'outil reprend là où il s'était arrêté, sans renvoyer les simulations déjà parties. " if reprise else "")
            + f"L'outil envoie {quoi} dans GitLab, une toutes les {ctx.t_lancement:g} secondes, et récupère chaque résultat dès "
              "qu'il est prêt. Il travaille en arrière-plan : vous pouvez fermer la feuille.",
            "les simulations partent, chacune dès que son envoi arrive dans GitLab.", voir))

    def arreter(self) -> None:
        """Arrête les envois et la récupération. Les simulations déjà lancées continuent sur LISOS."""
        en_cours = self._en_cours()
        if not en_cours:
            display(af.message("L'outil n'est en train d'envoyer aucune simulation dans GitLab : il n'y a rien à arrêter."))
            return
        os.kill(en_cours[0], signal.SIGTERM)           # l'orchestrateur termine l'envoi en cours, puis s'arrête
        for _ in range(60):
            if not self._en_cours():
                break
            time.sleep(1)
        else:
            display(af.message("L'arrêt est demandé, mais un envoi vers GitLab n'est pas encore terminé.", "",
                               f"vérifiez avec la cellule {self.cel['suivre']}."))
            return
        display(af.message("L'outil n'envoie plus rien dans GitLab et ne récupère plus les résultats.",
                           "les simulations déjà lancées continuent.",
                           f"pour reprendre, relancez la cellule {self.cel['lancer']} avec la phrase de lancement."))

    # ------------------------------------------------------------------ 4. Récupérer
    def suivre(self) -> None:
        """État de chaque simulation du dernier lot. Ne lance rien."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims, j = self._simulations(plan, k), self._journal(k)
        if j is None or not j["lance_le"].notna().any():
            en_route = bool(self._en_cours())
            display(af.message(f"Rien n'est encore parti vers GitLab pour {self._quoi(k, len(sims))}.",
                               "aucune simulation n'est lancée pour l'instant.",
                               "l'outil prépare le premier envoi : relancez cette cellule dans une minute." if en_route else
                               f"lancez-les avec la cellule {self.cel['lancer']}."))
            return
        j = j.set_index("cas").reindex(sims)
        lance, recu = j["lance_le"].notna(), j["recu_le"].notna()
        heure = lambda s: "" if pd.isna(s) else pd.Timestamp(s).strftime("%d/%m à %H:%M")

        def etat(s):
            if recu[s]:
                return "résultat fictif" if self.fictif else "résultat reçu"
            if lance[s]:
                h = (pd.Timestamp.now() - pd.Timestamp(j.at[s, "lance_le"])).total_seconds() / 3600
                return "en calcul depuis " + (f"{60 * h:.0f} min" if h < 1 else f"{af.nombre(round(h, 1))} h")
            return "à lancer"

        def fichiers(s):
            d = self.dossier / "resultats" / s
            return af.lien(d, "ouvrir le dossier") if recu[s] and d.exists() else ""

        notes = ["À lancer : pas encore envoyée. En calcul : envoyée à LISOS, résultat pas encore reçu. Résultat reçu : le fichier est "
                 "dans le dossier ci-dessous.",
                 "« En calcul » peut cacher un échec : l'outil ne sait pas si une simulation a planté. Si cela dure bien plus "
                 "longtemps que pour les autres, regardez-la dans LISOS."]
        if not self.fictif:
            res = self.dossier / "resultats"
            notes.append(af.Lien("Tous les résultats sont rangés dans "
                                 + (af.lien(res, f"campagnes/{self.nom}/resultats") if res.exists() else f"campagnes/{self.nom}/resultats")
                                 + ", un dossier par simulation."))
        display(af.tableau(
            ("Démonstration : les simulations remplacées par une formule" if self.fictif else "Avancement des simulations sur LISOS")
            + f", le {dt.datetime.now():%d/%m à %H:%M}",
            pd.DataFrame([{"Simulation": s, "État": etat(s), **({} if self.fictif else {
                "Envoyée le": heure(j.at[s, "lance_le"]), "Résultat reçu le": heure(j.at[s, "recu_le"]), "Fichiers": fichiers(s)})}
                for s in sims]),
            "suivi", dessous=[] if self.fictif else notes,
            dessus=f"{recu.sum()} résultats {'fictifs' if self.fictif else 'reçus'}, {(lance & ~recu).sum()} simulations en calcul, "
                   f"{(~lance).sum()} à lancer."))
        if recu.all():
            display(af.message("Démonstration : les notes sont fictives, aucun fichier n'a été reçu." if self.fictif else
                               "Tous les résultats sont arrivés dans votre Jupyter.", "aucune simulation n'est en cours.",
                               f"passez à la cellule {self.cel['comparer']}."))
        elif self._en_cours():
            display(af.message("L'outil continue, en arrière-plan, d'envoyer les simulations et de récupérer les résultats.",
                               f"{(lance & ~recu).sum()} simulation(s) en calcul.",
                               "attendez, puis relancez cette cellule : le tableau ne s'actualise pas tout seul."))
        else:
            journal = self.dossier / f"lancement_lot_{k + 1}.log"
            fin = journal.read_text(encoding="utf-8").strip().splitlines()[-3:] if journal.exists() else []
            display(af.message("L'outil n'envoie plus rien et ne récupère plus les résultats : il s'est arrêté avant la fin (serveur Jupyter "
                               "arrêté, erreur, ou arrêt demandé).",
                               "les simulations déjà lancées continuent.",
                               f"relancez la cellule {self.cel['lancer']} avec la phrase de lancement : l'outil reprendra sans renvoyer "
                               "ce qui est déjà parti."))
            print("Dernières lignes du journal de l'outil :\n" + "\n".join("  " + l for l in fin))

    # ------------------------------------------------------------------ 5. Comparer
    def _erreurs(self) -> pd.DataFrame | None:
        f = self.dossier / "erreurs.csv"
        return pd.read_csv(f) if f.exists() else None

    def _calculer(self) -> list[str]:
        """Compare aux mesures les résultats reçus qui ne le sont pas encore. Renvoie les remarques."""
        plan = self._exiger_plan()
        if not self._lots_lances():
            raise Arret(f"aucune simulation lancée : exécutez d'abord la cellule {self.cel['lancer']}")
        self._cache = None
        if self.fictif:
            self._erreurs_fictives(plan)
            return []
        res = subprocess.run([sys.executable, str(RACINE / "plan" / "calculer_erreurs.py"), "--campagne", self.nom,
                              "--reglages", str(self.f_reglages), "--fiche", str(self.f_fiche)],
                             capture_output=True, text=True, cwd=RACINE)
        if res.returncode:
            raise Arret("la comparaison aux mesures a échoué :\n"
                        + "\n".join((res.stderr or res.stdout).strip().splitlines()[-4:]))
        return [l.strip() for l in res.stdout.splitlines() if "ATTENTION" in l]

    def _fichiers(self, cas: str) -> af.Lien:
        """Liens vers les fichiers d'une combinaison : résultat TELEMAC et comparaison aux mesures."""
        liens = []
        for e in self.episodes:
            d = self.dossier / "resultats" / gp.nom_simulation(cas, e["nom"])
            if any(d.glob("*.slf")):                         # Jupyter ne sait pas ouvrir un .slf : lien vers son dossier
                liens.append(af.lien(d, "dossier du .slf"))
            if (d / "comparaison.csv").exists():
                liens.append(af.lien(d / "comparaison.csv", "comparaison.csv"))
        return af.Lien("<br>".join(liens) or ("aucun (fictif)" if self.fictif else "aucun"))

    def comparer(self, n: int = 5) -> None:
        """Calcule les écarts aux marégraphes des résultats reçus, puis classe les simulations."""
        remarques = self._calculer()
        J, detail = self._notes()
        plan = self._exiger_plan().set_index("cas")
        ordre, lignes, groupes = J.sort_values(), [], {}
        for rang, cas in enumerate(ordre.index[:n], 1):
            res = {"Rang": rang, "Simulation": cas, "Note J": af.nombre(J[cas]),
                   **{f"Note {af.NOMS_TRONCONS.get(t, t)}": af.nombre(detail.at[cas, t]) for t in detail.columns},
                   "Fichiers": self._fichiers(cas)}
            hyp = {f'{p["abrege"]} ({p["unite"]})'.replace("\n", " "): af.valeur(p, plan.at[cas, p["nom"]]) for p in self.params}
            groupes = {**dict.fromkeys(res, self.genre), **dict.fromkeys(hyp, "hypotheses")}
            lignes.append({**res, **hyp})
        display(af.tableau(
            f"Les {len(lignes)} meilleures simulations de la campagne, sur {len(J)} notées", pd.DataFrame(lignes), self.genre,
            groupes=groupes, dessus="Note J la plus basse = simulation la plus proche des mesures. À droite, le rappel des valeurs de "
                                    "paramètres envoyées à cette simulation.",
            dessous=["Le nom de la simulation (deuxième colonne) est celui qu'on vous demandera à l'étape 7.",
                     "Une note à peu près égale entre l'aval (Embouchure – Pauillac) et l'amont (Pauillac – Bordeaux) signale un "
                     "réglage équilibré.",
                     *([] if self.fictif else ["Fichiers : le .slf est le résultat TELEMAC. Le lien ouvre son dossier à gauche de l'écran ; "
                                               "clic droit sur le fichier, puis Download, pour l'ouvrir dans vos outils. "
                                               f"comparaison.csv donne les niveaux simulés et mesurés. Dossier : campagnes/{self.nom}/resultats."])]))
        attente = self._en_attente(J)
        display(af.message(
            f"{len(J)} simulations sont comparées aux mesures. Meilleure note : {af.nombre(ordre.iloc[0])} ({ordre.index[0]}). "
            f"{int((J <= 1).sum())} simulation(s) avec une note J de 1 ou moins, donc en moyenne dans les seuils."
            + (f" {len(attente)} simulation(s) pas encore reçue(s), ou sans toutes leurs mesures : {', '.join(attente[:8])}"
               f"{'…' if len(attente) > 8 else ''}. Elles seront ajoutées quand vous relancerez cette cellule, une fois reçues."
               if attente else "") + "".join(f" {r}" for r in remarques),
            AUCUNE, f"passez à la cellule {self.cel['detailler']}."))

    def _en_attente(self, J: pd.Series) -> list[str]:
        plan = self._exiger_plan()
        return [c for k in self._lots_lances() for c in plan.loc[plan["vague"] == k, "cas"] if c not in J.index]

    def _erreurs_fictives(self, plan: pd.DataFrame) -> None:
        if len(self.tous) != len(fictive.OPTIMUM_FICTIF):
            raise Arret("la formule de démonstration est prévue pour les 6 paramètres d'origine")
        morceaux = []
        for k in self._lots_lances():
            for i, e in enumerate(self.episodes):
                rng = np.random.default_rng([k, i, len(self.nom)])
                df = fictive.erreurs_fictives(plan[plan["vague"] == k], self.crit, self.fiche, bruit=0.05, rng=rng)
                hasard = np.exp(0.1 * rng.standard_normal(len(df)))
                nash = df["indicateur"] == "nash"
                df["valeur"] = np.where(nash, 1 - (1 - df["valeur"]) * hasard, df["valeur"] * hasard)
                df = pd.concat([df, self._ecarts_fictifs(df, rng)], ignore_index=True)
                df.insert(1, "episode", e["nom"])
                morceaux.append(df)
        pd.concat(morceaux).to_csv(self.dossier / "erreurs.csv", index=False, float_format="%.6g")

    @staticmethod
    def _ecarts_fictifs(df: pd.DataFrame, rng) -> pd.DataFrame:
        """Écarts signés, pleines et basses mers à part, cohérents avec les erreurs fictives (affichage seulement)."""
        lignes = []
        for (cas, station), g in df.groupby(["cas", "station"], sort=False):
            v, moyennes = g.set_index("indicateur")["valeur"], []
            for q in ("hauteur", "heure"):
                e, f = v[f"err_{q}_pmbm"], rng.uniform(0.75, 1.2)
                for m, x in (("pm", e * f), ("bm", e * np.sqrt(2 - f * f))):
                    moyen = x * rng.uniform(0.55, 0.95) * rng.choice([-1, 1])
                    lignes += [(cas, station, f"err_{q}_{m}", x), (cas, station, f"ecart_{q}_{m}", moyen)]
                    moyennes.append(moyen)
            lignes.append((cas, station, "dephasage", float(np.mean(moyennes[2:]))))
        return pd.DataFrame(lignes, columns=["cas", "station", "indicateur", "valeur"])

    def _notes(self) -> tuple[pd.Series, pd.DataFrame]:
        """Note J par combinaison complète, et par tronçon, dans l'ordre du plan."""
        plan, err = self._exiger_plan(), self._erreurs()
        if err is None:
            raise Arret(f"aucune simulation comparée aux mesures : exécutez d'abord la cellule {self.cel['comparer']}")
        noms = [e["nom"] for e in self.episodes]
        err = err[err["episode"].isin(noms)]
        complets = ego.cas_complets(err, self.crit, noms) & set(plan["cas"])
        err = err[err["cas"].isin(complets)]
        if err.empty:
            raise Arret("aucune simulation n'a, pour l'instant, tous ses résultats aux 8 marégraphes : attendez que des résultats "
                        f"arrivent (cellule {self.cel['suivre']}), ou vérifiez que le SHOM a des mesures sur cette période")
        ordre = [c for c in plan["cas"] if c in complets]
        poids = {e["nom"]: e["poids"] for e in self.episodes}
        return (critere.critere_agrege(err, self.crit, poids).reindex(ordre),
                critere.detail_par_troncon(err, self.crit).reindex(ordre))

    def _notes_maregraphes(self, cas: str, episode: str) -> pd.Series:
        """Note J de chaque marégraphe pour une simulation."""
        err = self._erreurs()
        t = critere.termes_normalises(err[(err["cas"] == cas) & (err["episode"] == episode)], self.crit)
        return t.groupby("station").apply(lambda g: np.average(g["terme"], weights=g["poids_ind"]), include_groups=False)

    def detailler(self, combinaison: str | None = None) -> None:
        """Bilan par marégraphe d'une combinaison (par défaut la meilleure), et courbes si elles existent."""
        J, _ = self._notes()
        cas = combinaison or str(J.idxmin())
        if cas not in J.index:
            raise Arret(f"« {cas} » n'a pas de note ; simulations notées : {', '.join(J.index[:8])}{'…' if len(J) > 8 else ''}")
        self._detail(cas, f"Simulation {cas}" + ("" if combinaison else ", la meilleure note") + ", marégraphe par marégraphe")

    def _detail(self, cas: str, titre: str) -> None:
        err = self._erreurs()
        for e in self.episodes:
            g = err[(err["cas"] == cas) & (err["episode"] == e["nom"])]
            display(af.tableau_maregraphes(g, self.crit, f"{titre} (période {e['nom']})", self.genre))
            f = self.dossier / "resultats" / gp.nom_simulation(cas, e["nom"]) / "comparaison.csv"
            if f.exists():
                figures.niveaux(pd.read_csv(f), f"{cas}, période {e['nom']} : niveaux d'eau simulés et mesurés")
                plt.show()

    # ------------------------------------------------------------------ 6. Analyser et décider
    def analyser_simulations(self) -> None:
        """Ce que disent les simulations : progression des notes, équilibre aval / amont, bornes conseillées."""
        J, detail = self._notes()
        plan = self._exiger_plan().set_index("cas")
        figures.progression(J, plan.loc[J.index, "vague"], detail,
                            [af.NOMS_TRONCONS.get(t, t) for t in detail.columns], self.fictif)
        plt.show()
        b = self._bornes_internes(self.bornes_conseillees())
        cas = str(J.idxmin())
        meilleur, lignes = plan.loc[cas], []
        for p, (b0, b1) in zip(self.params, b):
            u = (float(meilleur[p["nom"]]) - p["bornes"][0]) / (p["bornes"][1] - p["bornes"][0])
            lignes.append({"Paramètre": f'{p["libelle"]} ({p["unite"]})',
                           "Réglage d'origine EGIS (modèle en service)": af.valeur(p, p["reference"]),
                           f"Valeur dans la meilleure simulation ({cas})": af.valeur(p, meilleur[p["nom"]]),
                           "Bornes conseillées pour un nouveau tirage": f"{af.valeur(p, b0)} à {af.valeur(p, b1)}",
                           "Remarque": "proche de la borne basse" if u < 0.05 else "proche de la borne haute" if u > 0.95 else ""})
        n = self._n_bons(len(J))
        display(af.tableau("Les bornes que suggèrent les meilleures simulations", pd.DataFrame(lignes), self.genre, dessous=[
            f"Règle des bornes conseillées : on garde le meilleur quart des simulations (5 au moins ; ici {n} sur {len(J)}). Pour chaque "
            "paramètre, on prend la plus petite et la plus grande valeur parmi elles, puis on élargit de 10 % de chaque côté.",
            *(["Un paramètre proche d'une borne peut signaler que la plage autorisée est trop étroite : vous pouvez l'élargir dans "
               "config/parametres.yaml."] if any(l["Remarque"] for l in lignes) else [])]))

    def _n_min(self) -> int:
        return max(10, 2 * len(self.params))

    def _metamodele(self):
        """(campagne, métamodèle, validation croisée), ou None s'il y a trop peu de simulations."""
        J, _ = self._notes()
        if len(J) < self._n_min():
            display(af.message(
                f"{len(J)} simulations notées : c'est trop peu pour le métamodèle. Il en faut au moins {self._n_min()} pour "
                f"{len(self.params)} paramètres (2 par paramètre, jamais moins de 10) ; une cinquantaine est conseillée.",
                "", f"continuez sans lui : revenez à la cellule {self.cel['preparer']} pour un nouveau lot, avec METHODE = \"resserrer\" ou \"saisir\".", "metamodele"))
            return None
        if self._cache is None:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    c = ego.lire_campagne(self.dossier, self.fiche, self.crit, self.r)
            except (RuntimeError, ValueError) as e:
                raise Arret(f"le métamodèle ne peut pas être construit : {e}") from None
            self._cache = (c, *ego.ajuster_krigeage(c, self.r))
        return self._cache

    def montrer_metamodele(self) -> None:
        """Une courbe par paramètre, puis les paramètres classés par leur effet sur la note devinée."""
        m = self._metamodele()
        if m is None:
            return
        c, km, _ = m
        i = int(np.argmin(c.y))
        cas = str(c.J.index[i])
        figures.courbes_metamodele(km, self.params, c.U[i], af.nom_en_clair(cas))
        plt.show()
        notes = [np.exp(m) for _, m, _ in figures.balayage(km, self.params, c.U[i])]
        display(af.tableau_effets([(float(m.min()), float(m.max())) for m in notes], self.params, cas))

    def montrer_fiabilite(self) -> None:
        """Chaque simulation prédite sans elle, comparée à sa vraie note."""
        m = self._metamodele()
        if m is None:
            return
        c, _, cv = m
        figures.fiabilite(c.J, cv)
        plt.show()
        q2, dedans = cv["q2"], int(round((1 - cv["part_residus_hors_2sigma"]) * len(c.J)))
        avis, suite = (("fiable", "vous pouvez suivre ses conseils") if q2 >= 0.9 else
                       ("utilisable avec prudence", "comparez ses conseils aux bornes de la cellule 6.1") if q2 >= 0.7 else
                       ("peu fiable", "ne suivez pas ses conseils, tirez plutôt un nouveau lot"))
        display(af.message(
            f"Le métamodèle est {avis}. Son score de fiabilité (Q²) est de {af.nombre(q2)}. 1 : il devine parfaitement ; au-dessus de "
            f"0,9 : fiable ; de 0,7 à 0,9 : prudence ; en dessous : à ne pas suivre. La barre d'erreur contient la vraie note pour "
            f"{dedans} simulations sur {len(c.J)} (on en attend environ 95 %).",
            "", f"{suite}. Décidez ensuite : un nouveau lot (cellule {self.cel['preparer']}) ou l'étape 7.", "metamodele"))

    @staticmethod
    def _n_bons(n: int, part: float = 0.25) -> int:
        return min(n, max(5, int(np.ceil(part * n))))

    def bornes_conseillees(self, marge: float = 0.1) -> dict:
        """Plage couverte par le meilleur quart des combinaisons (5 au moins), élargie d'un dixième de chaque côté."""
        J, _ = self._notes()
        plan = self._exiger_plan().set_index("cas")
        bons = J.sort_values().index[:self._n_bons(len(J))]
        U = gp.vers_unitaire(plan.loc[bons, [p["nom"] for p in self.params]].to_numpy(), self.params)
        bas, haut = np.clip(U.min(0) - marge, 0, 1), np.clip(U.max(0) + marge, 0, 1)
        return {p["nom"]: tuple(float(af.en_clair(p, p["bornes"][0] + u * (p["bornes"][1] - p["bornes"][0])))
                                for u in (a, b)) for p, a, b in zip(self.params, bas, haut)}

    def lot_conseille(self, n: int = 8) -> None:
        """Lot de n combinaisons proposées par le métamodèle (amélioration espérée, EGO)."""
        k, avant = self._vague_a_preparer(None)
        if avant is None:
            raise Arret("les conseils demandent un premier lot déjà comparé aux mesures")
        J, _ = self._notes()
        if len(J) < self._n_min():
            raise Arret(f"{len(J)} simulations notées : c'est trop peu pour les conseils du métamodèle, il en faut au moins {self._n_min()}. "
                        "Écrivez METHODE = \"resserrer\" pour tirer un nouveau lot")
        c, km, cv = self._metamodele()
        c = copy.copy(c)
        c.plan = avant
        v = ego.proposer_vague(c, km, int(n), copy.deepcopy(self.r))
        if len(v.u) == 0:
            display(af.message("Le métamodèle n'espère plus d'amélioration : le calage peut sans doute s'arrêter là. Aucun lot préparé.",
                               AUCUNE, "passez à l'étape 7 pour vérifier votre réglage sur une autre période.", "metamodele"))
            return
        meilleure = float(c.J.min())
        self._poser_lot(k, avant, gp.mettre_a_echelle(v.u, self.params), "conseils du métamodèle",
                        q2=float(cv["q2"]), amelioration_esperee_max=v.ei_max)
        self.montrer_lot(k + 1)
        noms = self._plan().query("vague == @k")["cas"]
        display(af.tableau("Notes devinées pour ces combinaisons", pd.DataFrame(
            [{"Simulation": s, "Note J devinée": af.nombre(x), "Entre": f"{af.nombre(b)} et {af.nombre(h)}"}
             for s, x, b, h in zip(noms, v.tableau["J prédit"], v.tableau["J bas (95 %)"], v.tableau["J haut (95 %)"])]), "metamodele",
            dessous=[f"À comparer à la meilleure note obtenue par une simulation : {af.nombre(meilleure)}. Seule la simulation donnera la vraie note."]))
        self._annoncer_lot(k, "conseils du métamodèle")

    # ------------------------------------------------------------------ 7. Confirmer
    def confirmer(self, combinaison: str | None, periode: dict) -> "Calage":
        """Prépare la vérification du réglage retenu, et du réglage d'origine EGIS, sur une autre période."""
        J, _ = self._notes()
        if combinaison is None:
            if not self.fictif:
                raise Arret(f"indiquez le réglage que vous retenez, par exemple COMBINAISON_RETENUE = \"{J.idxmin()}\" (la meilleure note)")
            combinaison = str(J.idxmin())
        if combinaison not in J.index:
            raise Arret(f"« {combinaison} » n'est pas une simulation notée : reprenez un nom du tableau de la cellule {self.cel['comparer']}")
        self._episode(periode)                               # contrôle de la période
        d, h = pd.Timestamp(periode["debut"]), float(periode["duree_h"])
        for e in self.episodes:
            d0 = pd.Timestamp(e["debut"])
            if d < d0 + pd.Timedelta(hours=e["duree_h"]) and d0 < d + pd.Timedelta(hours=h):
                raise Arret(f"la période de confirmation chevauche la période de calage « {e['nom']} » : "
                            "choisissez des dates qui n'ont pas servi au calage")
        o = self.r["orchestrateur"]
        conf = Calage(f"{self.nom}-confirmation-{periode['nom']}", [periode], fictif=self.fictif, recommencer=self.fictif,
                      parametres=self.r["campagne"]["parametres_actifs"] or None, projet_gitlab=o["projet_gitlab"],
                      branche=o["branche"], feuille_download_forcing=o["feuille_download_forcing"],
                      etude_lisos=o["etude_lisos"], fiche=self.f_fiche, confirmation_de=combinaison)
        ligne = self._exiger_plan().set_index("cas").loc[combinaison]
        x = np.array([[float(p["reference"]) for p in self.params], [float(ligne[p["nom"]]) for p in self.params]])
        if np.allclose(x[0], x[1], atol=1e-3):
            raise Arret("la combinaison retenue est le réglage d'origine EGIS : il n'y a rien à confirmer")
        libelles = ["réglage d'origine EGIS (avant calage)", f"réglage retenu ({combinaison})"]
        deja = conf._lance(0)
        if deja and conf._libelles(0) != libelles:
            raise Arret(f"la période « {periode['nom']} » a déjà servi à vérifier un autre {conf._libelles(0)[1]}. Pour vérifier {combinaison}, "
                        f"donnez un autre nom à la période, par exemple \"{periode['nom']}-2\" ; ses dates peuvent rester les mêmes")
        if not deja:
            if conf._en_cours():
                raise Arret(f"l'outil est en train d'envoyer ces simulations : suivez-les avec la cellule {conf.cel['suivre']}")
            conf._poser_lot(0, None, x, "confirmation", noms=["confirmation_origine", "confirmation_retenu"], libelles=libelles)
        display(af.tableau_simulations(
            conf._plan(), conf.params, "Les 2 simulations de confirmation : réglage d'origine EGIS et réglage retenu", libelles=libelles,
            dessus="Valeurs des paramètres que recevra chaque simulation. Ce tableau est à relire, il n'y a rien à y remplir. Les "
                   "résultats viendront à la cellule 7.4."))
        display(af.message(
            "Ces 2 simulations sont déjà lancées : elles ne sont pas modifiées." if deja else
            f"Confirmation prête : 2 simulations sur la période « {periode['nom']} », l'une avec le réglage d'origine EGIS (avant calage), l'autre avec "
            f"le réglage retenu ({combinaison}).",
            AUCUNE if deja else "aucune simulation n'est encore lancée.",
            f"suivez-les avec la cellule {conf.cel['suivre']}." if deja else
            f"relisez ces valeurs et la vérification ci-dessous. Si une valeur ne va pas, changez COMBINAISON_RETENUE et relancez cette "
            f"cellule. Sinon, passez à la cellule {conf.cel['lancer']}.", "suivi" if deja else "hypotheses"))
        if not deja:
            conf.verifier_lancement()
        return conf

    def bilan_confirmation(self) -> None:
        """Réglage d'origine EGIS et réglage retenu, côte à côte, sur la période de confirmation."""
        if not self._lance(0):
            raise Arret(f"les 2 simulations de confirmation ne sont pas lancées : exécutez d'abord la cellule {self.cel['lancer']}")
        self._calculer()
        J, detail = self._notes()
        cas = list(self._exiger_plan()["cas"])
        attente = [c for c in cas if c not in J.index]
        display(af.tableau("Confirmation : réglage d'origine EGIS et réglage retenu", pd.DataFrame([{
            "Réglage": n, "Simulation": c, "Note J": af.nombre(J[c]) if c in J.index else "pas encore de résultat",
            **{f"Note {af.NOMS_TRONCONS.get(t, t)}": af.nombre(detail.at[c, t]) if c in J.index else "" for t in detail.columns},
            "Fichiers": self._fichiers(c),
        } for n, c in zip(self._libelles(0), cas)]), self.genre,
            dessus="Sur une période qui n'a pas servi au calage. Note J la plus basse = réglage le plus proche des mesures.",
            dessous=[] if self.fictif else [
                f"Dossier des fichiers : campagnes/{self.nom}/resultats/, un dossier par simulation. Le .slf est le résultat TELEMAC : "
                "le lien ouvre son dossier à gauche de l'écran ; clic droit sur le fichier, puis Download. comparaison.csv donne les niveaux simulés et mesurés."]))
        if attente:
            display(af.message(f"Il manque le résultat de : {', '.join(attente)}. Le bilan demande les deux.", "",
                               f"regardez où en sont les calculs avec la cellule {self.cel['suivre']}, puis relancez celle-ci."))
            return
        a, b = J[cas[0]], J[cas[1]]
        mieux = b < a
        display(af.message(
            f"Votre réglage {'fait mieux' if mieux else 'ne fait pas mieux'} que le réglage d'origine EGIS sur cette période "
            f"(note {af.nombre(b)} contre {af.nombre(a)}). Ses erreurs sont, en moyenne, "
            f"{'dans les seuils visés' if b <= 1 else 'encore au-dessus des seuils visés'} (note J {'de 1 ou moins' if b <= 1 else 'supérieure à 1'}).",
            AUCUNE,
            ("lisez le détail ci-dessous. Si le réglage vous convient, passez à la cellule 7.5 pour le remettre dans GitLab. "
             "L'outil ne le fait pas tout seul." if mieux else
             "essayez une autre simulation bien notée (cellule 7.1, avec un autre nom de période), ou revenez à la cellule 2.1 pour préparer un "
             "nouveau lot."), self.genre))
        self._detail(cas[1], "Réglage retenu, marégraphe par marégraphe")
        err = self._erreurs()
        nom = self.episodes[0]["nom"]
        g = lambda c: err[(err["cas"] == c) & (err["episode"] == nom)]
        display(af.tableau_avant_apres(g(cas[0]), g(cas[1]), self._notes_maregraphes(cas[0], nom),
                                       self._notes_maregraphes(cas[1], nom), self.crit, self.genre))

    def remettre_reglage(self, combinaison: str | None) -> None:
        """Valeurs du réglage retenu à remettre dans GitLab, et les deux fichiers prêts à y déposer. N'envoie rien."""
        J, _ = self._notes()
        cas = combinaison or (str(J.idxmin()) if self.fictif else None)
        if cas is None:
            raise Arret("indiquez COMBINAISON_RETENUE à la cellule 7.1")
        ligne = self._exiger_plan().set_index("cas").loc[cas]
        m, ks = self.fiche["modele"], gp.valeurs_kf(ligne, self.fiche)
        lignes = [{"Fichier dans GitLab": m["sous_programme_frottement"], "Ligne à changer": z,
                   "Valeur à écrire": f"{ks[z]:.6E}".replace("E", "D"), "Ce que c'est": f"rugosité de {z.replace('KF', 'Z')}, en mètres"}
                  for g in self.fiche["groupes_frottement"] for z in g["zones"]]
        lignes += [{"Fichier dans GitLab": m["fichier_cas"], "Ligne à changer": p["mot_cle"],
                    "Valeur à écrire": f"{float(ligne[p['nom']]):.4f}", "Ce que c'est": p["libelle"]} for p in self.fiche["maree"]]
        origine, sortie, notes = self.dossier / "modele_origine", self.dossier / "reglage_retenu", []
        if (origine / m["fichier_cas"]).exists():
            fortran = gp.ecrire_fortran((origine / m["sous_programme_frottement"]).read_text(encoding="latin-1"), ks)
            texte = (origine / m["fichier_cas"]).read_text(encoding="latin-1")
            for p in self.fiche["maree"]:
                texte = gp.remplacer_mot_cle(texte, p["mot_cle"], f"{float(ligne[p['nom']]):.4f}")
            for nom, contenu in ((m["sous_programme_frottement"], fortran), (m["fichier_cas"], texte)):
                f = sortie / Path(nom).name
                f.parent.mkdir(exist_ok=True)
                f.write_text(contenu, encoding="latin-1")
            notes = [af.Lien("Les deux fichiers sont prêts dans " + af.lien(sortie, f"campagnes/{self.nom}/reglage_retenu")
                             + " : ce sont ceux qui étaient dans GitLab avant cette campagne, avec ces valeurs. Vous pouvez les déposer dans GitLab à la "
                               "place des fichiers du même nom.")]
        display(af.tableau(f"Réglage retenu ({cas}), à remettre dans GitLab", pd.DataFrame(lignes), "hypotheses", dessous=notes))
        display(af.message("L'outil n'a rien écrit dans GitLab. Le projet contient encore les valeurs de la dernière simulation lancée"
                           + (" (en démonstration, il n'a pas été touché)." if self.fictif else "."),
                           "aucune simulation n'est lancée ici. Mais déposer un fichier dans GitLab en déclenche une, comme tout envoi.",
                           "déposez ces deux fichiers dans GitLab, en une seule fois." if notes else
                           "écrivez ces valeurs dans les deux fichiers de GitLab."))
