"""Pilote du calage : les sept étapes d'une campagne, appelables depuis le notebook.

Ce module ne calcule rien de nouveau : il enchaîne les outils existants (generer_plan,
orchestrateur, calculer_erreurs, critere, metamodele, ego) et présente leurs résultats en clair.

    c = pilote.Calage("2027-01-15_calage", periodes, depot_modele=..., etude_lisos=...)   # 1. régler
    c.tirer_lot(20, lot=1)              # 2. préparer un lot (ou c.saisir_lot([...]))
    c.verifier_lancement()              # 3. vérifier à blanc...
    c.lancer("LANCER LE LOT 1")         #    ... puis lancer, avec confirmation écrite
    c.suivre()                          # 4. où en sont les simulations
    c.comparer()                        # 5. écarts aux marégraphes
    c.analyser(); c.tirer_lot(20, bornes=c.bornes_conseillees())   # 6. décider du lot suivant
    c.confirmer("v1_c004", periode)     # 7. vérifier sur une autre période

Tout est rangé dans campagnes/<nom>/ : reglages.yaml et parametres.yaml (copies figées des
réglages), plan.csv, erreurs.csv, journaux, résultats. Les commandes de plan/ acceptent ces
fichiers (--reglages, --fiche) : on peut donc passer du notebook au terminal à tout moment.

Une campagne fictive (fictif=True) ne touche ni GitLab ni LISOS : ses erreurs viennent d'une formule.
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
import metamodele as mm  # noqa: E402
import orchestrateur as orch  # noqa: E402
import reglages as rg  # noqa: E402

os.environ.setdefault("GIT_TERMINAL_PROMPT", "0")   # git échoue au lieu d'attendre un mot de passe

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


class Calage:
    # ------------------------------------------------------------------ 1. Régler
    def __init__(self, nom: str, periodes: list[dict], *, fictif: bool = False,
                 parametres: list[str] | None = None, depot_modele: str | None = None,
                 etude_lisos: str | None = None, recommencer: bool = False,
                 reglages: Path = rg.REGLAGES_DEFAUT, fiche: Path = gp.FICHE_DEFAUT):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", nom or ""):
            raise Arret("nom de campagne : lettres, chiffres, tirets et soulignés seulement, sans espace ni accent")
        self.nom, self.fictif = nom, fictif
        self.dossier = RACINE / "campagnes" / nom
        marque = self.dossier / "CAMPAGNE_FICTIVE"
        if self.dossier.exists():
            if fictif and not marque.exists():
                raise Arret(f"« {nom} » est une vraie campagne : choisissez un autre nom pour la démonstration")
            if not fictif and marque.exists():
                raise Arret(f"« {nom} » est une campagne fictive : choisissez un autre nom")
            if recommencer:
                if not fictif:
                    raise Arret("une vraie campagne ne s'efface pas d'ici : donnez un nouveau nom")
                shutil.rmtree(self.dossier)
        self.f_reglages, self.f_fiche = self.dossier / "reglages.yaml", self.dossier / "parametres.yaml"

        r = rg.lire_reglages(reglages)
        r["campagne"].update(nom=nom, parametres_actifs=parametres or [], duree_simulee_h=None)
        r["episodes"] = [self._episode(p) for p in periodes]
        if not r["episodes"]:
            raise Arret("indiquez au moins une période à simuler")
        if depot_modele:
            r["orchestrateur"]["depot_modele"] = str(Path(depot_modele).expanduser())
        if etude_lisos:
            r["orchestrateur"]["etude_lisos"] = str(etude_lisos)
        try:
            import openturns  # noqa: F401
        except ImportError:
            r["krigeage"]["moteur"] = "sklearn"
        try:
            rg.verifier(r)
            gp.parametres_actifs(gp.lire_fiche(fiche), parametres)
        except (ValueError, KeyError, TypeError) as e:
            raise Arret(str(e)) from None

        nouvelle_fiche = gp.lire_fiche(fiche)
        if self.f_reglages.exists():
            ancien, ancienne_fiche = rg.lire_reglages(self.f_reglages), gp.lire_fiche(self.f_fiche)
            if self._lots_lances():
                change = [s for s in ("campagne", "episodes", "sorties") if ancien[s] != r[s]]
                if change:
                    raise Arret(f"la campagne « {nom} » a déjà des simulations lancées avec d'autres réglages "
                                f"({', '.join(change)}). Remettez les réglages d'origine ({self.f_reglages}) "
                                "ou donnez un nouveau nom.")
                if ancienne_fiche != nouvelle_fiche:
                    print("Remarque : config/parametres.yaml a changé depuis le début de la campagne. "
                          "La campagne garde ses paramètres et ses bornes d'origine.")
                    nouvelle_fiche = None
        self.dossier.mkdir(parents=True, exist_ok=True)
        if fictif:
            marque.write_text("Résultats fictifs : aucune simulation TELEMAC.\n", encoding="utf-8")
        if nouvelle_fiche is not None and (not self.f_fiche.exists() or gp.lire_fiche(self.f_fiche) != nouvelle_fiche):
            shutil.copyfile(fiche, self.f_fiche)
        with open(self.f_reglages, "w", encoding="utf-8") as f:
            yaml.safe_dump(r, f, allow_unicode=True, sort_keys=False)
        self.r, self.fiche, self.crit = r, gp.lire_fiche(self.f_fiche), critere.lire_critere()
        self.params = gp.parametres_actifs(self.fiche, parametres)
        self.tous = gp.liste_parametres(self.fiche)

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
            raise Arret(f"période {p['nom']} : dossier de forçages introuvable ({p['forcages']})")
        return {"nom": str(p["nom"]), "debut": t.strftime("%Y-%m-%dT%H:%M"), "poids": float(p.get("poids", 1)),
                "duree_h": float(p["duree_h"]), "forcages": p.get("forcages"),
                "mots_cles": {"ORIGINAL DATE OF TIME": f"{t.year};{t.month};{t.day}"}}

    @property
    def episodes(self) -> list[dict]:
        return rg.episodes(self.r)

    def resume(self) -> None:
        """Réglages de la campagne et paramètres calés."""
        print(f"Campagne « {self.nom} »" + (" – DÉMONSTRATION, résultats fictifs" if self.fictif else ""))
        print(f"Dossier : campagnes/{self.nom}")
        d0 = float(self.r["sorties"]["debut_sortie_h"] or 0)
        display(af.tableau("Périodes simulées", pd.DataFrame([{
            "Période": e["nom"], "Début (UTC)": pd.Timestamp(e["debut"]).strftime("%d/%m/%Y %H h"),
            "Durée": f"{e['duree_h']:g} h", "Comparée aux mesures": f"après {af.nombre(d0)} h (mise en régime)",
            "Fichiers de forçage": e["forcages"] or "ceux du dépôt du modèle",
        } for e in self.episodes])))
        display(af.tableau_parametres(self.params))
        display(af.tableau_zones_fixes(self.fiche))

    # ------------------------------------------------------------------ état de la campagne
    def _plan(self) -> pd.DataFrame | None:
        f = self.dossier / "plan.csv"
        return pd.read_csv(f) if f.exists() else None

    def _exiger_plan(self) -> pd.DataFrame:
        plan = self._plan()
        if plan is None:
            raise Arret("aucun lot préparé : exécutez d'abord l'étape 2")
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
        return (pid, k) if "orchestrateur.py" in commande and self.nom in commande.split("\0") else None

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
            raise Arret(f"le lancement du lot {self._en_cours()[1] + 1} est en cours : attendez sa fin (étape 4)")
        if plan is None:
            return 0, None
        if self._lance(k):
            faits = self._erreurs()
            if faits is None or not faits["cas"].isin(plan.loc[plan["vague"] == k, "cas"]).any():
                raise Arret(f"le lot {k + 1} est lancé mais pas encore comparé aux mesures : "
                            "terminez les étapes 4 et 5 avant de préparer le lot suivant")
            return k + 1, plan
        return k, plan[plan["vague"] < k] if k else None       # lot pas encore lancé : on le remplace

    def _poser_lot(self, k: int, avant: pd.DataFrame | None, x: np.ndarray, origine: str, **trace) -> pd.DataFrame:
        """Écrit le lot dans plan.csv, à la place du lot préparé mais non lancé s'il y en avait un."""
        lignes = gp.lignes_plan(x, self.fiche, self.r["campagne"]["parametres_actifs"], k)
        for f in [*self.dossier.glob(f"cas/v{k}_c*"), *self.dossier.glob(f"lot_{k + 1}.yaml"),
                  *self.dossier.glob(f"orchestrateur_vague_{k}.csv")]:
            shutil.rmtree(f) if f.is_dir() else f.unlink()
        plan = lignes if avant is None or avant.empty else pd.concat([avant, lignes], ignore_index=True)
        plan.to_csv(self.dossier / "plan.csv", index=False, float_format="%.6g")
        with open(self.dossier / f"lot_{k + 1}.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump({"lot": k + 1, "vague": k, "cree_le": dt.datetime.now().isoformat(timespec="seconds"),
                            "origine": origine, "simulations": len(lignes) * len(self.episodes),
                            "modele": self.fiche["modele"], **trace}, f, allow_unicode=True, sort_keys=False)
        print(f"Lot {k + 1} préparé ({origine}) : {len(lignes)} combinaisons"
              + (f" × {len(self.episodes)} périodes = {len(lignes) * len(self.episodes)} simulations"
                 if len(self.episodes) > 1 else "") + ". Rien n'est lancé.")
        return plan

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

    def tirer_lot(self, n: int = 20, bornes: dict | None = None, lot: int | None = None, graine: int | None = None):
        """Tire n combinaisons par hypercube latin, entre les bornes de la campagne ou des bornes resserrées."""
        cible = self._vague_a_preparer(lot)
        if cible is None:
            print(f"Le lot {lot} est déjà lancé : il n'est pas modifié. Le voici.")
            return self.montrer_lot(lot)
        if int(n) < 2:
            raise Arret("un tirage demande au moins 2 combinaisons ; pour une seule, utilisez la saisie à la main")
        k, avant = cible
        b = np.array(self._bornes_internes(bornes))
        x = b[:, 0] + gp.tirer_hypercube(len(self.params), int(n), graine if graine is not None else k + 1) * (b[:, 1] - b[:, 0])
        origine = "tirage entre des bornes resserrées" if bornes else "tirage entre les bornes de la campagne"
        self._poser_lot(k, avant, x, origine, bornes={p["nom"]: [float(v) for v in bb] for p, bb in zip(self.params, b)})
        self.montrer_lot(k + 1, bornes=b)

    def saisir_lot(self, combinaisons: list, lot: int | None = None, libelles: list[str] | None = None):
        """Lot choisi à la main : une ligne par simulation, une valeur par paramètre calé, en unités affichées.

        None garde la valeur actuelle du modèle.
        """
        cible = self._vague_a_preparer(lot)
        if cible is None:
            print(f"Le lot {lot} est déjà lancé : il n'est pas modifié. Le voici.")
            return self.montrer_lot(lot)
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
        self._poser_lot(k, avant, np.array(x), "saisie à la main", libelles=libelles)
        self.montrer_lot(k + 1)

    def montrer_lot(self, lot: int | None = None, n_max: int = 30, bornes: np.ndarray | None = None) -> None:
        """Tableau des combinaisons du lot, et place des simulations entre les bornes."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max()) if lot is None else lot - 1
        ici = plan[plan["vague"] == k]
        if bornes is not None:
            display(af.tableau(f"Lot {k + 1} – bornes utilisées pour le tirage", pd.DataFrame([{
                "Paramètre": p["libelle"], "Unité": p["unite"],
                "Bornes de la campagne": f"{af.valeur(p, p['bornes'][0])} à {af.valeur(p, p['bornes'][1])}",
                "Bornes de ce lot": f"{af.valeur(p, b0)} à {af.valeur(p, b1)}",
                "Valeurs tirées": f"{af.valeur(p, ici[p['nom']].min())} à {af.valeur(p, ici[p['nom']].max())}",
            } for p, (b0, b1) in zip(self.params, bornes)])))
        display(af.tableau_simulations(ici, self.params, titre=f"Lot {k + 1} – une ligne par combinaison", n=n_max,
                                       libelles=self._libelles(k)))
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
                                "date, ou indiquez avec « forcages » le dossier des fichiers de cette période.")
                if duree + 1e-6 < e["duree_h"]:
                    raise Arret(f"période {e['nom']} : {nom} s'arrête à {af.nombre(duree)} h, "
                                f"la simulation dure {e['duree_h']:g} h")
        return remarques

    def _contexte(self) -> orch.Contexte:
        o = self.r["orchestrateur"]
        if not o["depot_modele"] or not Path(o["depot_modele"]).is_dir():
            raise Arret("DEPOT_MODELE (étape 1) doit indiquer la copie locale du projet GitLab du modèle")
        if not o["etude_lisos"]:
            raise Arret("ETUDE_LISOS (étape 1) doit indiquer l'identifiant de l'étude LISOS")
        if not shutil.which(o["commande_lisos"]):
            raise Arret(f"la commande {o['commande_lisos']} est introuvable : elle sert à parler à LISOS")
        return orch.Contexte.depuis_reglages(self.r, self.fiche, self.nom)

    def verifier_lancement(self) -> bool:
        """Vérification à blanc du dernier lot : tout est contrôlé, rien n'est envoyé."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims = self._simulations(plan, k)
        phrase = f"LANCER LE LOT {k + 1}"
        if self.fictif:
            print(f"Démonstration : le lot {k + 1} compte {len(sims)} simulations. Avec une vraie campagne, cette étape "
                  "contrôlerait\nl'accès à GitLab et à LISOS, les fichiers de forçage et les fichiers de chaque simulation.")
            return True
        if self._en_cours():
            print(f"Le lancement du lot {self._en_cours()[1] + 1} est en cours : voir l'étape 4.")
            return False
        ctx = self._contexte()
        try:
            with contextlib.redirect_stdout(io.StringIO()) as sortie:
                orch.verifier_depot(ctx)
                remarques = self._verifier_forcages(ctx.depot)
                j = orch.orchestrer(ctx, k, lancer=False)
                orch.git(ctx.depot, "push", "--dry-run", "origin", ctx.branche)
        except Arret:
            raise
        except (RuntimeError, ValueError, OSError) as e:
            raise Arret(re.sub(r"//[^/@\s]+@", "//", f"{e}") + "\n" +
                        "\n".join(l for l in sortie.getvalue().splitlines() if "ATTENTION" in l or "LISOS" in l)) from None
        reste = j.loc[j["lance_le"].isna(), "cas"].tolist()
        if not reste:
            print(f"Les {len(sims)} simulations du lot {k + 1} sont déjà lancées : voir l'étape 4.")
            return False
        projet = re.sub(r"//[^/@]+@", "//", orch.git(ctx.depot, "remote", "get-url", "origin"))
        display(af.tableau("Vérification à blanc – rien n'a été envoyé", pd.DataFrame([
            {"Contrôle": "Projet GitLab qui recevra les commits", "Résultat": f"{projet} (branche {ctx.branche})"},
            {"Contrôle": "Étude LISOS", "Résultat": f"{ctx.etude}, répond"},
            {"Contrôle": "Fichiers de forçage", "Résultat": " ; ".join(remarques) or "ils commencent à la bonne date et couvrent la période"},
            {"Contrôle": "Simulations à lancer", "Résultat": f"{len(reste)} sur {len(sims)} : de {reste[0]} à {reste[-1]}"},
            {"Contrôle": "Durée des envois", "Résultat": f"environ {max(1, round(len(reste) * ctx.t_lancement / 60))} min, "
                                                         f"un commit toutes les {ctx.t_lancement:g} s"},
        ])))
        print(f"Tout est prêt. Pour lancer, écrivez dans la cellule suivante : CONFIRMATION = \"{phrase}\"")
        return True

    def lancer(self, confirmation: str = "") -> None:
        """Lance le dernier lot en arrière-plan, si la confirmation porte bien sur lui. Relancer reprend."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims, phrase = self._simulations(plan, k), f"LANCER LE LOT {k + 1}"
        if self.fictif:
            if self._lance(k):
                print(f"Le lot {k + 1} est déjà « lancé » (démonstration).")
                return
            t = dt.datetime.now().isoformat(timespec="seconds")
            pd.DataFrame({"cas": sims, "fichier_attendu": "", "commit": "fictif", "lance_le": t, "recu_le": t,
                          "fichier": "fictif"}).to_csv(self.dossier / f"orchestrateur_vague_{k}.csv", index=False)
            print(f"Démonstration : les {len(sims)} simulations du lot {k + 1} sont remplacées par une formule. "
                  "Rien n'est envoyé.")
            return
        if self._en_cours():
            print(f"Le lancement du lot {self._en_cours()[1] + 1} est déjà en cours : voir l'étape 4.")
            return
        j = self._journal(k)
        if j is not None and set(sims) <= set(j.loc[j["recu_le"].notna(), "cas"]):
            print(f"Le lot {k + 1} est terminé : tous ses résultats sont reçus.")
            return
        if confirmation.strip() != phrase:
            print(f"Rien n'a été lancé. Pour lancer les {len(sims)} simulations du lot {k + 1}, écrivez : "
                  f"CONFIRMATION = \"{phrase}\"")
            return
        ctx = self._contexte()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                orch.verifier_depot(ctx)
        except RuntimeError as e:
            raise Arret(re.sub(r"//[^/@\s]+@", "//", str(e))) from None
        self._verifier_forcages(ctx.depot)
        journal = self.dossier / f"lancement_lot_{k + 1}.log"
        with open(journal, "a", encoding="utf-8") as sortie:
            p = subprocess.Popen([sys.executable, "-u", str(RACINE / "plan" / "orchestrateur.py"), "--campagne", self.nom,
                                  "--vague", str(k), "--reglages", str(self.f_reglages), "--fiche", str(self.f_fiche),
                                  "--oui"], stdout=sortie, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 cwd=RACINE, start_new_session=True)
        (self.dossier / "lancement.pid").write_text(f"{p.pid} {k}")
        print(f"Lot {k + 1} : lancement démarré en arrière-plan. Vous pouvez fermer le notebook.\n"
              "Pour savoir où il en est, exécutez la cellule de l'étape 4 autant de fois que nécessaire.")

    def arreter(self) -> None:
        """Arrête les envois et la surveillance. Les simulations déjà lancées continuent sur LISOS."""
        en_cours = self._en_cours()
        if not en_cours:
            print("Aucun lancement en cours.")
            return
        os.kill(en_cours[0], signal.SIGTERM)           # l'orchestrateur termine l'envoi en cours, puis s'arrête
        for _ in range(60):
            if not self._en_cours():
                break
            time.sleep(1)
        else:
            print("L'arrêt est demandé, mais un envoi est encore en cours : vérifiez avec l'étape 4.")
            return
        print(f"Envois du lot {en_cours[1] + 1} arrêtés. Les simulations déjà lancées continuent sur LISOS.\n"
              "Pour reprendre, exécutez de nouveau la cellule de lancement.")

    # ------------------------------------------------------------------ 4. Récupérer
    def suivre(self) -> None:
        """État de chaque simulation du dernier lot."""
        plan = self._exiger_plan()
        k = int(plan["vague"].max())
        sims, j = self._simulations(plan, k), self._journal(k)
        if j is None:
            print(f"Le lot {k + 1} n'est pas encore lancé (étape 3).")
            return
        j = j.set_index("cas").reindex(sims)
        lance, recu = j["lance_le"].notna(), j["recu_le"].notna()
        print(f"Lot {k + 1} : {recu.sum()} résultats reçus, {(lance & ~recu).sum()} simulations en calcul, "
              f"{(~lance).sum()} à lancer.")
        heure = lambda s: "" if pd.isna(s) else pd.Timestamp(s).strftime("%d/%m %H:%M")
        display(af.tableau("Avancement", pd.DataFrame([{
            "Simulation": s, "État": "résultat reçu" if recu[s] else "en calcul" if lance[s] else "à lancer",
            "Lancée le": heure(j.at[s, "lance_le"]), "Reçue le": heure(j.at[s, "recu_le"]),
        } for s in sims])))
        if self.fictif or recu.all():
            print("Tous les résultats sont là : passez à l'étape 5.")
        elif self._en_cours():
            print("L'outil continue d'envoyer et de surveiller. Exécutez de nouveau cette cellule pour actualiser.")
        else:
            journal = self.dossier / f"lancement_lot_{k + 1}.log"
            fin = journal.read_text(encoding="utf-8").strip().splitlines()[-3:] if journal.exists() else []
            print("L'envoi et la surveillance sont arrêtés. Pour reprendre là où ils en étaient, exécutez de nouveau la\n"
                  "cellule de lancement (étape 3). Dernières lignes du journal :")
            print("\n".join("  " + re.sub(r"//[^/@\s]+@", "//", l) for l in fin))

    # ------------------------------------------------------------------ 5. Comparer
    def _erreurs(self) -> pd.DataFrame | None:
        f = self.dossier / "erreurs.csv"
        return pd.read_csv(f) if f.exists() else None

    def comparer(self, n: int = 5) -> None:
        """Calcule les écarts aux marégraphes des résultats reçus, puis classe les simulations."""
        plan = self._exiger_plan()
        if not self._lots_lances():
            raise Arret("aucune simulation lancée : exécutez d'abord l'étape 3")
        if self.fictif:
            self._erreurs_fictives(plan)
        else:
            res = subprocess.run([sys.executable, str(RACINE / "plan" / "calculer_erreurs.py"), "--campagne", self.nom,
                                  "--reglages", str(self.f_reglages), "--fiche", str(self.f_fiche)],
                                 capture_output=True, text=True, cwd=RACINE)
            if res.returncode:
                raise Arret("la comparaison a échoué :\n" + "\n".join((res.stderr or res.stdout).strip().splitlines()[-4:]))
            for l in res.stdout.splitlines():
                if "simulations reçues" in l or "ATTENTION" in l:
                    print(l.strip())
        J, detail = self._notes()
        plan = self._exiger_plan().set_index("cas")
        ordre = J.sort_values()
        print(f"{len(J)} combinaisons notées. Meilleure note : {af.nombre(ordre.iloc[0])} ({ordre.index[0]}) ; "
              f"{int((J <= 1).sum())} combinaison(s) avec J ≤ 1.")
        lignes = []
        for rang, cas in enumerate(ordre.index[:n], 1):
            lignes.append({"Rang": rang, "Combinaison": cas, "Note J": af.nombre(J[cas]),
                           **{af.NOMS_TRONCONS.get(t, t): af.nombre(detail.at[cas, t]) for t in detail.columns},
                           **{f'{p["abrege"]} ({p["unite"]})'.replace("\n", " "): af.valeur(p, plan.at[cas, p["nom"]])
                              for p in self.params}})
        display(af.tableau(f"Les {len(lignes)} meilleures combinaisons (note plus basse = mieux)", pd.DataFrame(lignes)))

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
                df.insert(1, "episode", e["nom"])
                morceaux.append(df)
        pd.concat(morceaux).to_csv(self.dossier / "erreurs.csv", index=False, float_format="%.6g")

    def _notes(self) -> tuple[pd.Series, pd.DataFrame]:
        """Note J par combinaison complète, et par tronçon, dans l'ordre du plan."""
        plan, err = self._exiger_plan(), self._erreurs()
        if err is None:
            raise Arret("aucune comparaison faite : exécutez d'abord l'étape 5")
        noms = [e["nom"] for e in self.episodes]
        err = err[err["episode"].isin(noms)]
        complets = ego.cas_complets(err, self.crit, noms)
        err = err[err["cas"].isin(complets)]
        if err.empty:
            raise Arret("aucune combinaison n'a tous ses résultats aux marégraphes pour toutes les périodes")
        lances = {gp_cas for k in self._lots_lances() for gp_cas in plan.loc[plan["vague"] == k, "cas"]}
        ecartes = sorted(lances - set(complets))
        if ecartes:
            print(f"Sans résultat complet, donc non notées pour l'instant : {', '.join(ecartes)}")
        ordre = [c for c in plan["cas"] if c in complets]
        poids = {e["nom"]: e["poids"] for e in self.episodes}
        return (critere.critere_agrege(err, self.crit, poids).reindex(ordre),
                critere.detail_par_troncon(err, self.crit).reindex(ordre))

    def detailler(self, combinaison: str | None = None) -> None:
        """Bilan par marégraphe d'une combinaison (par défaut la meilleure), et courbes si elles existent."""
        J, _ = self._notes()
        cas = combinaison or str(J.idxmin())
        if cas not in J.index:
            raise Arret(f"« {cas} » n'a pas de note ; combinaisons notées : {', '.join(J.index[:8])}…")
        err = self._erreurs()
        for e in self.episodes:
            g = err[(err["cas"] == cas) & (err["episode"] == e["nom"])]
            display(af.tableau_maregraphes(g, self.crit, f"{cas}, période {e['nom']} – écarts par marégraphe"))
            f = self.dossier / "resultats" / gp.nom_simulation(cas, e["nom"]) / "comparaison.csv"
            if f.exists():
                figures.niveaux(pd.read_csv(f), f"{cas}, période {e['nom']} : niveaux simulés et mesurés")
                plt.show()

    # ------------------------------------------------------------------ 6. Analyser et décider
    def analyser(self) -> None:
        """Progression des notes, fiabilité du métamodèle, paramètres influents, bornes conseillées."""
        J, detail = self._notes()
        plan = self._exiger_plan().set_index("cas")
        figures.progression(J, plan.loc[J.index, "vague"], detail,
                            [af.NOMS_TRONCONS.get(t, t) for t in detail.columns])
        plt.show()
        d = len(self.params)
        self._km = None
        if len(J) < max(10, 2 * d):
            print(f"{len(J)} combinaisons notées : trop peu pour le métamodèle (il en faut au moins {max(10, 2 * d)}).")
        else:
            c = ego.lire_campagne(self.dossier, self.fiche, self.crit, self.r)
            self._km, cv = ego.ajuster_krigeage(c, self.r)
            q2 = cv["q2"]
            avis = ("fiable" if q2 >= 0.9 else "utilisable avec prudence" if q2 >= 0.7
                    else "peu fiable : préférez un tirage à ses conseils")
            print(f"Métamodèle : Q² = {af.nombre(q2)} (1 = prédictions parfaites), {avis}.")
            figures.fiabilite(c.y, cv)
            plt.show()
            display(af.tableau_portees(self._km.portees, self.params, float(self.r["krigeage"]["portee_max"])))
        b = self._bornes_internes(self.bornes_conseillees())
        meilleur = plan.loc[J.idxmin()]
        lignes = []
        for p, (b0, b1) in zip(self.params, b):
            u = (float(meilleur[p["nom"]]) - p["bornes"][0]) / (p["bornes"][1] - p["bornes"][0])
            lignes.append({"Paramètre": f'{p["libelle"]} ({p["unite"]})', "Valeur actuelle": af.valeur(p, p["reference"]),
                           "Meilleure combinaison": af.valeur(p, meilleur[p["nom"]]),
                           "Bornes conseillées pour un nouveau tirage": f"{af.valeur(p, b0)} à {af.valeur(p, b1)}",
                           "Remarque": "proche de la borne basse" if u < 0.05 else "proche de la borne haute" if u > 0.95 else ""})
        display(af.tableau("Ce que suggèrent les meilleures combinaisons", pd.DataFrame(lignes)))
        if any(l["Remarque"] for l in lignes):
            print("Un paramètre proche d'une borne peut signaler que la plage autorisée est trop étroite.")

    def bornes_conseillees(self, part: float = 0.25, marge: float = 0.1) -> dict:
        """Plage couverte par le meilleur quart des combinaisons (5 au moins), élargie d'un dixième de chaque côté."""
        J, _ = self._notes()
        plan = self._exiger_plan().set_index("cas")
        bons = J.sort_values().index[:max(5, int(np.ceil(part * len(J))))]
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
        if len(J) < max(10, 2 * len(self.params)):
            raise Arret(f"{len(J)} combinaisons notées : trop peu pour le métamodèle. Tirez plutôt un nouveau lot.")
        r = copy.deepcopy(self.r)
        c = ego.lire_campagne(self.dossier, self.fiche, self.crit, r)
        c.plan = avant
        km, cv = ego.ajuster_krigeage(c, r)
        v = ego.proposer_vague(c, km, int(n), r)
        if len(v.u) == 0:
            print("Le métamodèle n'espère plus d'amélioration : le calage peut sans doute s'arrêter là.")
            return
        self._poser_lot(k, avant, gp.mettre_a_echelle(v.u, self.params), "conseils du métamodèle",
                        q2=float(cv["q2"]), amelioration_esperee_max=v.ei_max)
        self.montrer_lot(k + 1)
        print("Notes prédites : " + ", ".join(af.nombre(x) for x in v.tableau["J prédit"])
              + f" (meilleure note obtenue à ce jour : {af.nombre(c.J.min())}).")

    def lot_suivant(self, choix: str | None, n: int = 20, bornes: dict | None = None,
                    combinaisons: list | None = None) -> None:
        """Applique la décision de l'étape 6."""
        if choix is None:
            print("Pas de décision : aucun nouveau lot.")
            return
        if choix == "arreter":
            print("Le calage s'arrête là : passez à l'étape 7.")
            return
        if choix == "resserrer":
            self.tirer_lot(n, bornes=bornes or self.bornes_conseillees())
        elif choix == "conseils":
            self.lot_conseille(n)
        elif choix == "saisir":
            self.saisir_lot(combinaisons or [])
        else:
            raise Arret(f"DECISION = {choix!r} : écrivez \"resserrer\", \"conseils\", \"saisir\" ou \"arreter\"")
        print("Pour continuer, remontez à l'étape 3.")

    # ------------------------------------------------------------------ 7. Confirmer
    def confirmer(self, combinaison: str | None, periode: dict) -> "Calage":
        """Prépare la vérification du réglage retenu, et du réglage actuel, sur une autre période."""
        J, _ = self._notes()
        if combinaison is None:
            if not self.fictif:
                raise Arret("indiquez la combinaison retenue, par exemple COMBINAISON_RETENUE = \"" + str(J.idxmin()) + "\"")
            combinaison = str(J.idxmin())
        if combinaison not in J.index:
            raise Arret(f"« {combinaison} » n'est pas une combinaison notée")
        d, h = pd.Timestamp(periode["debut"]), float(periode["duree_h"])
        for e in self.episodes:
            d0 = pd.Timestamp(e["debut"])
            if d < d0 + pd.Timedelta(hours=e["duree_h"]) and d0 < d + pd.Timedelta(hours=h):
                raise Arret(f"la période de confirmation chevauche la période de calage « {e['nom']} » : "
                            "choisissez des dates qui n'ont pas servi")
        o = self.r["orchestrateur"]
        conf = Calage(f"{self.nom}-confirmation", [periode], fictif=self.fictif, recommencer=self.fictif,
                      parametres=self.r["campagne"]["parametres_actifs"] or None, depot_modele=o["depot_modele"],
                      etude_lisos=o["etude_lisos"], fiche=self.f_fiche)
        ligne = self._exiger_plan().set_index("cas").loc[combinaison]
        valeurs = [float(af.en_clair(p, ligne[p["nom"]])) for p in self.params]
        reference = [float(af.en_clair(p, p["reference"])) for p in self.params]
        if np.allclose(valeurs, reference, rtol=1e-3):
            raise Arret("la combinaison retenue est le réglage actuel du modèle : il n'y a rien à confirmer")
        conf.saisir_lot([reference, valeurs], lot=1, libelles=["réglage actuel", f"réglage retenu ({combinaison})"])
        return conf

    def bilan_confirmation(self) -> None:
        """Réglage actuel et réglage retenu, côte à côte, sur la période de confirmation."""
        J, detail = self._notes()
        noms = self._libelles(0) or list(J.index)
        display(af.tableau("Bilan sur une période qui n'a pas servi au calage", pd.DataFrame([{
            "Réglage": n, "Combinaison": c, "Note J": af.nombre(J[c]) if c in J.index else "pas de résultat",
            **{af.NOMS_TRONCONS.get(t, t): af.nombre(detail.at[c, t]) if c in J.index else "" for t in detail.columns},
        } for n, c in zip(noms, self._exiger_plan()["cas"])])))
        if len(J) == 2:
            a, b = J.iloc[0], J.iloc[1]
            print("Le réglage retenu fait mieux que le réglage actuel." if b < a else
                  "Le réglage retenu ne fait pas mieux que le réglage actuel sur cette période : le calage est à revoir.")
            print("Ses erreurs sont, en moyenne, dans les seuils visés." if b <= 1 else
                  "Ses erreurs dépassent encore, en moyenne, les seuils visés.")
            self.detailler(J.index[1])
