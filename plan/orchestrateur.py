#!/usr/bin/env python3
"""Orchestrateur : lance les simulations d'une vague sur LISOS et récupère leurs résultats.

Pour chaque cas de la vague (lu dans campagnes/<campagne>/plan.csv) :
  1. écrit ses fichiers (Fortran du frottement, .cas) directement dans le projet GitLab du
     modèle, en un commit « calage <campagne> <cas> » : le webhook lance la simulation sur
     LISOS. Un cas toutes les intervalle_lancement_s secondes ;
  2. toutes les intervalle_scrutation_s secondes, liste les fichiers de l'étude LISOS
     (lisos-download <étude> --list). Le fichier résultat d'un cas, gir2d_<campagne>_<cas>.slf,
     n'apparaît qu'à la fin de son calcul : dès qu'il apparaît, il est téléchargé et rangé
     dans campagnes/<campagne>/resultats/<cas>/ ;
  3. à la fin (tous les résultats reçus, ou delai_max_h dépassé), fait le bilan : cas reçus,
     durées de calcul, cas manquants.

Un journal (campagnes/<campagne>/orchestrateur_vague_<k>.csv) est tenu à chaque étape :
relancer la même commande reprend là où on s'était arrêté, sans refaire de commit.

Tous les réglages sont dans la section « orchestrateur » de config/calage.yaml. La clé API
LISOS n'y figure pas : lisos-login l'a déjà enregistrée.

Exemples :
  python plan/orchestrateur.py --vague 0           # à blanc : vérifie tout, ne lance rien
  python plan/orchestrateur.py --vague 0 --oui     # lance et suit la vague 0
  python plan/orchestrateur.py --vague 0 --bilan   # bilan seul, d'après le journal
"""
from __future__ import annotations

import argparse
import datetime as dt
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

import generer_plan as gp
import reglages as rg
from gitlab_modele import DepotGitLab

COLONNES_JOURNAL = ["cas", "fichier_attendu", "commit", "lance_le", "recu_le", "fichier"]


# ---------------------------------------------------------------------------
# Contexte
# ---------------------------------------------------------------------------
@dataclass
class Contexte:
    campagne: str
    dossier: Path            # campagnes/<campagne>/
    fiche: dict
    duree_h: float | None
    sorties: dict            # section sorties des réglages (période, variables)
    episodes: list           # épisodes (vide : un seul, celui du .cas)
    depot: DepotGitLab       # projet GitLab du modèle (lecture et écriture directes)
    branche: str
    etude: str
    commande: str            # lisos-download
    telechargement: Path     # dossier où lisos-download dépose les fichiers
    dim: str                 # 2D ou 3D
    t_lancement: float
    t_scrutation: float
    delai_max_s: float
    outils: object = None    # essais de salinité : remplace la lecture du modèle et l'écriture des simulations

    @classmethod
    def depuis_reglages(cls, r: dict, fiche: dict, campagne: str) -> "Contexte":
        o = r["orchestrateur"]
        manquants = [c for c in ("projet_gitlab", "etude_lisos") if not o[c]]
        if manquants:
            raise ValueError(f"réglages absents dans calage.yaml (section orchestrateur) : {manquants}")
        return cls(campagne=campagne, dossier=gp.RACINE / "campagnes" / campagne, fiche=fiche,
                   duree_h=r["campagne"]["duree_simulee_h"], sorties=r["sorties"],
                   episodes=rg.episodes(r),
                   depot=DepotGitLab(o["projet_gitlab"], o["branche"], o["feuille_download_forcing"]),
                   branche=str(o["branche"]),
                   etude=str(o["etude_lisos"]), commande=str(o["commande_lisos"]),
                   telechargement=Path(o["dossier_telechargement"]).expanduser(),
                   dim=str(o["resultat_attendu"]).upper(),
                   t_lancement=float(o["intervalle_lancement_s"]),
                   t_scrutation=float(o["intervalle_scrutation_s"]),
                   delai_max_s=float(o["delai_max_h"]) * 3600)

    @property
    def modele(self) -> Path:
        """Fichiers du modèle lus dans GitLab, sur lesquels sont préparées les simulations."""
        return self.dossier / "modele_lu_dans_gitlab"


def horodatage() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Projet GitLab du modèle
# ---------------------------------------------------------------------------
def verifier_depot(ctx: Contexte) -> None:
    """Contrôle l'accès au projet GitLab, puis lit les fichiers du modèle dont les simulations ont besoin."""
    if ctx.outils:
        return ctx.outils.verifier_depot(ctx)
    ctx.depot.controler()
    m = ctx.fiche["modele"]
    cas = ctx.depot.lire(m["fichier_cas"])
    noms = [m["fichier_cas"], m["sous_programme_frottement"], *gp.fichiers_forcage(cas.decode("latin-1"))]
    origine = ctx.dossier / "modele_origine"
    for i, nom in enumerate(noms):
        contenu = cas if i == 0 else ctx.depot.lire(nom)
        cibles = [ctx.modele / nom]
        if i < 2 and not (origine / nom).exists():       # état avant le calage, gardé une fois pour toutes
            cibles.append(origine / nom)
        for cible in cibles:
            cible.parent.mkdir(parents=True, exist_ok=True)
            cible.write_bytes(contenu)


def fichiers_cas(ctx: Contexte, cas: str) -> dict[str, bytes]:
    """Fichiers d'une simulation, par chemin dans le projet GitLab : .cas, Fortran, forçages de la période."""
    if ctx.outils:
        return ctx.outils.fichiers_cas(ctx, cas)
    source, m = ctx.dossier / "cas" / cas, ctx.fiche["modele"]
    sortie = {c: (source / Path(c).name).read_bytes() for c in (m["sous_programme_frottement"], m["fichier_cas"])}
    for f in gp.fichiers_forcage(sortie[m["fichier_cas"]].decode("latin-1")):
        if (source / f).exists():
            sortie[f] = (source / f).read_bytes()
    return sortie


def commit_cas(ctx: Contexte, cas: str) -> str:
    """Écrit les fichiers de la simulation dans GitLab, en un commit ; vérifie qu'il est arrivé."""
    fichiers = fichiers_cas(ctx, cas)
    if all(ctx.depot.lire(nom) == contenu for nom, contenu in fichiers.items()):
        raise RuntimeError(f"{cas} : aucun changement par rapport au projet GitLab, l'envoi ne lancerait rien")
    sha = ctx.depot.envoyer(f"calage {ctx.campagne} {cas}", fichiers)
    if ctx.depot.lire(ctx.fiche["modele"]["fichier_cas"], sha) != fichiers[ctx.fiche["modele"]["fichier_cas"]]:
        raise RuntimeError(f"{cas} : le fichier de cas lu dans GitLab n'est pas celui qui a été envoyé")
    return sha


def commit_deja_fait(ctx: Contexte, cas: str, historique: list[dict]) -> tuple[str, str] | None:
    """(commit, date) si ce cas a déjà été envoyé avec exactement les mêmes fichiers.

    Sert après une coupure survenue entre l'envoi d'un cas et son inscription dans le journal.
    """
    if not (ctx.dossier / "cas" / cas).exists():
        return None
    for c in historique:
        if c["title"] != f"calage {ctx.campagne} {cas}":
            continue
        if any(ctx.depot.lire(nom, c["id"]) != contenu for nom, contenu in fichiers_cas(ctx, cas).items()):
            return None
        date = dt.datetime.fromisoformat(c["created_at"].replace("Z", "+00:00"))
        return c["id"], date.astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    return None


# ---------------------------------------------------------------------------
# LISOS
# ---------------------------------------------------------------------------
def lister_lisos(ctx: Contexte, filtre: str) -> set[str] | None:
    """Noms des fichiers de l'étude contenant filtre (None si LISOS ne répond pas)."""
    res = subprocess.run([ctx.commande, ctx.etude, "--list", f"--filter={filtre}"],
                         capture_output=True, text=True)
    if res.returncode != 0:
        print(f"{horodatage()}  LISOS ne répond pas ({res.stderr.strip()[:200]}) ; nouvel essai plus tard")
        return None
    return {l.strip() for l in res.stdout.splitlines() if l.strip().startswith("RESULT-")}


def present(nom: str, listes: set[str]) -> bool:
    return any(f == nom or f.endswith("-" + nom) for f in listes)


def telecharger(ctx: Contexte, nom: str, cas: str) -> Path:
    """Télécharge un fichier de l'étude et le range dans resultats/<cas>/."""
    debut = time.time()
    res = subprocess.run([ctx.commande, ctx.etude, f"--filter={nom}"], capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"téléchargement de {nom} : {res.stderr.strip()[:200]}")
    trouves = [p for p in ctx.telechargement.rglob(f"*{nom}") if p.stat().st_mtime >= debut - 5]
    if not trouves:
        raise RuntimeError(f"{nom} téléchargé mais introuvable dans {ctx.telechargement}")
    source = max(trouves, key=lambda p: p.stat().st_mtime)
    destination = ctx.dossier / "resultats" / cas
    destination.mkdir(parents=True, exist_ok=True)
    return Path(shutil.move(str(source), destination / source.name))


# ---------------------------------------------------------------------------
# Journal et bilan
# ---------------------------------------------------------------------------
def chemin_journal(ctx: Contexte, k: int) -> Path:
    return ctx.dossier / f"orchestrateur_vague_{k}.csv"


def lire_journal(ctx: Contexte, k: int, cas: list[str]) -> pd.DataFrame:
    chemin = chemin_journal(ctx, k)
    if chemin.exists():
        j = pd.read_csv(chemin, dtype=str).reindex(columns=COLONNES_JOURNAL)
    else:
        j = pd.DataFrame(columns=COLONNES_JOURNAL, dtype=str)
    nouveaux = [c for c in cas if c not in set(j["cas"])]
    if nouveaux:
        j = pd.concat([j, pd.DataFrame({"cas": nouveaux})], ignore_index=True)
    j["fichier_attendu"] = [gp.nom_resultat(c, ctx.campagne, ctx.dim) for c in j["cas"]]
    return j.set_index("cas").loc[cas].reset_index()


def ecrire_journal(ctx: Contexte, k: int, j: pd.DataFrame) -> None:
    j.to_csv(chemin_journal(ctx, k), index=False)


def bilan(j: pd.DataFrame) -> str:
    lance = j["lance_le"].notna()
    recu = j["recu_le"].notna()
    lignes = [f"Bilan : {int(lance.sum())} cas lancés sur {len(j)}, {int(recu.sum())} résultats reçus."]
    if recu.any():
        duree = (pd.to_datetime(j.loc[recu, "recu_le"]) - pd.to_datetime(j.loc[recu, "lance_le"]))
        minutes = duree.dt.total_seconds() / 60
        lignes.append(f"Durée entre commit et résultat : de {minutes.min():.1f} à {minutes.max():.1f} min "
                      f"(médiane {minutes.median():.1f} min).")
    manquants = j.loc[lance & ~recu, "cas"].tolist()
    non_lances = j.loc[~lance, "cas"].tolist()
    if manquants:
        lignes.append(f"Lancés sans résultat ({len(manquants)}) : {', '.join(manquants)}")
        lignes.append("  -> calcul en cours, planté ou non abouti : à vérifier dans LISOS ; relancer "
                      "la même commande reprend la scrutation sans refaire de commit.")
    if non_lances:
        lignes.append(f"Non lancés ({len(non_lances)}) : {', '.join(non_lances)}")
    if not manquants and not non_lances:
        lignes.append("Tous les résultats sont là. Étape suivante : python plan/calculer_erreurs.py "
                      "(mêmes --campagne et --reglages) pour compléter erreurs.csv.")
    return "\n".join(lignes)


# ---------------------------------------------------------------------------
# Boucle
# ---------------------------------------------------------------------------
def preparer(ctx: Contexte, k: int) -> list[str]:
    """Simulations de la vague k (jeu de paramètres × épisode) ; écrit les dossiers de celles
    qui ne sont pas lancées (avant tout commit)."""
    if ctx.outils:
        return ctx.outils.preparer(ctx, k)
    plan = pd.read_csv(ctx.dossier / "plan.csv")
    vague = plan[plan["vague"] == k]
    if vague.empty:
        raise RuntimeError(f"aucun cas de la vague {k} dans {ctx.dossier / 'plan.csv'}")
    noms_ep = [e["nom"] for e in ctx.episodes] or [None]
    sims = [gp.nom_simulation(c, e) for c in vague["cas"] for e in noms_ep]
    lances = set()
    if chemin_journal(ctx, k).exists():
        j = pd.read_csv(chemin_journal(ctx, k), dtype=str)
        lances = set(j.loc[j["lance_le"].notna(), "cas"])
    manque = [c for c in vague["cas"] if any(gp.nom_simulation(c, e) not in lances for e in noms_ep)]
    if manque:                                       # pas encore lancées : fichiers refaits avec les réglages du moment
        ecrits = gp.ecrire_dossiers_cas(vague[vague["cas"].isin(manque)], ctx.fiche, ctx.modele,
                                        ctx.dossier / "cas", ctx.duree_h, ctx.campagne,
                                        ctx.sorties, ctx.episodes)
        print(f"{len(ecrits)} dossiers de simulation écrits dans {ctx.dossier / 'cas'}")
    return sims


def orchestrer(ctx: Contexte, k: int, lancer: bool = True) -> pd.DataFrame:
    """Lance les cas non encore lancés de la vague k et attend leurs résultats."""
    verifier_depot(ctx)
    cas = preparer(ctx, k)
    j = lire_journal(ctx, k, cas)
    filtre = f"gir{ctx.dim.lower()}_{ctx.campagne}_"

    historique = ctx.depot.commits() if j["lance_le"].isna().any() else []
    for i in j.index[j["lance_le"].isna()]:          # envoyés juste avant une coupure : on les reprend
        fait = commit_deja_fait(ctx, j.at[i, "cas"], historique)
        if fait:
            j.loc[i, ["commit", "lance_le"]] = list(fait)
            print(f"  {j.at[i, 'cas']} : déjà envoyé avant une interruption, repris")
            if lancer:
                ecrire_journal(ctx, k, j)

    deja = lister_lisos(ctx, filtre)
    if deja is None:
        raise RuntimeError("LISOS ne répond pas : vérifier lisos-login et l'identifiant d'étude")
    conflits = [c for c, f, l in zip(j["cas"], j["fichier_attendu"], j["lance_le"])
                if pd.isna(l) and present(f, deja)]
    if conflits:
        raise RuntimeError(f"LISOS contient déjà des résultats au nom de simulations pas encore lancées ({', '.join(conflits)}). "
                           "L'outil récupérerait ces anciens résultats à la place des nouveaux : donnez un autre nom à la "
                           "campagne, ou effacez ces résultats dans LISOS")

    a_lancer = j.loc[j["lance_le"].isna(), "cas"].tolist()
    if ctx.episodes:
        print(f"Épisodes : {', '.join(e['nom'] for e in ctx.episodes)} "
              f"(une simulation par jeu de paramètres et par épisode)")
    print(f"Vague {k} de {ctx.campagne} : {len(cas)} simulations, {len(a_lancer)} à lancer, "
          f"{int(j['recu_le'].notna().sum())} déjà reçus.")
    print(f"  projet GitLab {ctx.depot.adresse} (branche {ctx.branche}), étude LISOS {ctx.etude}")
    print(f"  un lancement toutes les {ctx.t_lancement:g} s, scrutation toutes les {ctx.t_scrutation:g} s, "
          f"délai maximal {ctx.delai_max_s / 3600:g} h")
    if not lancer:
        print("\nÀ blanc : rien n'a été commité. Commits prévus :")
        for c in a_lancer:
            print(f"  « calage {ctx.campagne} {c} »  ->  résultat attendu {gp.nom_resultat(c, ctx.campagne, ctx.dim)}")
        print("Relancer avec --oui pour lancer.")
        return j

    # Arrêt demandé (SIGTERM, Ctrl+C) : on termine l'envoi en cours, puis on s'arrête proprement.
    arret = []
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: arret.append(True))

    dernier_lancement = (pd.to_datetime(j["lance_le"]).max().to_pydatetime().timestamp()   # heure locale
                         if j["lance_le"].notna().any() else -float("inf"))
    derniere_scrutation = -float("inf")
    while True:
        if arret:
            print(f"{horodatage()}  arrêt demandé : les simulations déjà lancées continuent sur LISOS")
            break
        maintenant = time.time()
        if a_lancer and maintenant - dernier_lancement >= ctx.t_lancement:
            c = a_lancer.pop(0)
            sha = commit_cas(ctx, c)
            dernier_lancement = time.time()
            j.loc[j["cas"] == c, ["commit", "lance_le"]] = [sha, horodatage()]
            ecrire_journal(ctx, k, j)
            print(f"{horodatage()}  lancé  {c}  (commit {sha[:8]})")
        if maintenant - derniere_scrutation >= ctx.t_scrutation:
            derniere_scrutation = maintenant
            listes = lister_lisos(ctx, filtre)
            attente = j["lance_le"].notna() & j["recu_le"].isna()
            for i in j.index[attente]:
                if listes is not None and present(j.at[i, "fichier_attendu"], listes):
                    try:
                        chemin = telecharger(ctx, j.at[i, "fichier_attendu"], j.at[i, "cas"])
                    except (RuntimeError, OSError) as e:     # nouvel essai au prochain passage
                        print(f"{horodatage()}  {j.at[i, 'cas']} : résultat annoncé par LISOS mais pas récupéré ({e})")
                        continue
                    j.loc[i, ["recu_le", "fichier"]] = [horodatage(), str(chemin.relative_to(ctx.dossier))]
                    ecrire_journal(ctx, k, j)
                    print(f"{horodatage()}  reçu   {j.at[i, 'cas']}  ({chemin.name})")
        if not a_lancer and j["recu_le"].notna().all():
            break
        if not a_lancer and time.time() - dernier_lancement > ctx.delai_max_s:
            print(f"{horodatage()}  délai maximal dépassé : arrêt de la scrutation")
            break
        time.sleep(min(1.0, ctx.t_scrutation))
    print()
    print(bilan(j))
    return j


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--vague", type=int, required=True, help="numéro de la vague (0 = plan initial)")
    ap.add_argument("--oui", action="store_true", help="lance vraiment (sinon : à blanc)")
    ap.add_argument("--bilan", action="store_true", help="affiche le bilan du journal, sans rien lancer")
    ap.add_argument("--campagne", help="défaut : campagne.nom des réglages")
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT)
    ap.add_argument("--fiche", type=Path, default=gp.FICHE_DEFAUT)
    args = ap.parse_args()

    r = rg.lire_reglages(args.reglages)
    campagne = args.campagne or r["campagne"]["nom"]
    if not campagne:
        ap.error("nom de campagne absent : --campagne ou campagne.nom dans les réglages")
    ctx = Contexte.depuis_reglages(r, gp.lire_fiche(args.fiche), campagne)
    if args.bilan:
        plan = pd.read_csv(ctx.dossier / "plan.csv")
        noms_ep = [e["nom"] for e in ctx.episodes] or [None]
        sims = [gp.nom_simulation(c, e) for c in plan.loc[plan["vague"] == args.vague, "cas"] for e in noms_ep]
        print(bilan(lire_journal(ctx, args.vague, sims)))
        return
    orchestrer(ctx, args.vague, lancer=args.oui)


if __name__ == "__main__":
    main()
