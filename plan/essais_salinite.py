#!/usr/bin/env python3
"""Essais de salinité : écrit les fichiers TELEMAC de chaque essai, puis les lance avec l'orchestrateur du calage.

Chaque essai part des mêmes fichiers, lus dans GitLab avant le premier envoi (campagnes/<nom>/modele_origine), et change au plus
trois réglages :
  diffusion_horizontale : COEFFICIENT FOR HORIZONTAL DIFFUSION OF TRACERS, dans le fichier de cas (m2/s) ;
  melange_vertical      : coefficient A de l'amortissement des traceurs, dans user_fortranR45/dricv.f (loi de Munk et Anderson) ;
  salinite_mer          : écart ajouté à la salinité à la limite marine, dans le fichier des frontières liquides (g/L).

Utilisé par 02_calage_salinite.ipynb. En commande :  python plan/essais_salinite.py --campagne sel1 --vague 0 --oui
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

import pandas as pd
import yaml

import generer_plan as gp
import orchestrateur as orch
import reglages as rg

MOT_CLE_DIFFUSION = "COEFFICIENT FOR HORIZONTAL DIFFUSION OF TRACERS"
F_MELANGE = "user_fortranR45/dricv.f"
F_ESSAIS = "essais.yaml"
REGLAGES = {        # nom -> (libellé, unité, minimum, maximum)
    "diffusion_horizontale": ("Diffusion horizontale du sel", "m²/s", 0.0, 1000.0),
    "melange_vertical": ("Frein au mélange vertical", "", 0.0, 100.0),
    "salinite_mer": ("Écart sur la salinité en mer", "g/L", -10.0, 10.0),
}
_MELANGE = re.compile(r"(DAMPING FUNCTION FOR TRACERS.*?\n[ \t]*A[ \t]*=[ \t]*)([0-9.]+(?:[DdEe][+-]?\d+)?)", re.DOTALL)


# ---------------------------------------------------------------------------
# Les trois réglages dans les fichiers du modèle
# ---------------------------------------------------------------------------
def lire_diffusion(cas: str) -> float | None:
    """Valeur écrite dans le fichier de cas ; None si le mot-clé n'y est pas (TELEMAC prend alors sa valeur par défaut)."""
    m = re.search(rf"^{MOT_CLE_DIFFUSION}\s*[=:]\s*([0-9.]+(?:[DdEe][+-]?\d+)?)", cas, re.MULTILINE)
    return float(m[1].lower().replace("d", "e")) if m else None


def ecrire_diffusion(cas: str, valeur: float) -> str:
    if lire_diffusion(cas) is not None:
        return gp.remplacer_mot_cle(cas, MOT_CLE_DIFFUSION, f"{float(valeur):g}")
    ancre = re.compile(r"^(COEFFICIENT FOR HORIZONTAL DIFFUSION OF VELOCITIES\s*[=:].*)$", re.MULTILINE)
    sortie, nb = ancre.subn(lambda m: f"{m[1]}\n{MOT_CLE_DIFFUSION} = {float(valeur):g}", cas)
    if nb != 1:
        raise ValueError("fichier de cas : impossible de trouver où écrire la diffusion horizontale du sel")
    return sortie


def lire_melange(fortran: str) -> float:
    m = _MELANGE.search(fortran)
    if not m:
        raise ValueError(f"{F_MELANGE} : coefficient d'amortissement des traceurs introuvable")
    return float(m[2].lower().replace("d", "e"))


def ecrire_melange(fortran: str, valeur: float) -> str:
    lire_melange(fortran)
    return _MELANGE.sub(lambda m: m[1] + f"{float(valeur):.6g}".replace("e", "D") + ("" if "e" in f"{float(valeur):.6g}" else "D0"),
                        fortran, count=1)


def _colonne_sel(lignes: list[str]) -> tuple[int, int]:
    """(ligne de l'en-tête, rang de la colonne) de la salinité en mer dans le fichier des frontières liquides."""
    for i, l in enumerate(lignes[:10]):
        champs = l.split()
        if "TR(1,1)" in champs:
            return i, champs.index("TR(1,1)")
    raise ValueError("fichier des frontières liquides : colonne TR(1,1) (salinité en mer) introuvable")


def lire_salinite_mer(forcage: str) -> float:
    """Moyenne de la salinité à la limite marine."""
    lignes = forcage.split("\n")
    i, c = _colonne_sel(lignes)
    v = [float(l.split()[c]) for l in lignes[i + 2:] if l.strip()]
    return sum(v) / len(v)


def ecrire_salinite_mer(forcage: str, ecart: float) -> str:
    lignes = forcage.split("\n")
    i, c = _colonne_sel(lignes)
    for n in range(i + 2, len(lignes)):
        if lignes[n].strip():
            champs = re.split(r"(\s+)", lignes[n].rstrip("\r"))          # les espaces d'origine sont gardés
            rang = 2 * c + (2 if champs[0] == "" else 0)
            champs[rang] = f"{max(0.0, float(champs[rang]) + float(ecart)):.3f}"
            lignes[n] = "".join(champs) + ("\r" if lignes[n].endswith("\r") else "")
    return "\n".join(lignes)


# ---------------------------------------------------------------------------
# Ce que l'orchestrateur appelle à la place de ses propres fonctions
# ---------------------------------------------------------------------------
class Outils:
    """essais : {nom: {reglage: valeur}} ; periode : {debut, duree_h, pas_sortie_s}."""

    def __init__(self, essais: dict[str, dict], periode: dict):
        self.essais, self.periode = essais, periode

    @classmethod
    def depuis_dossier(cls, dossier: Path) -> "Outils":
        d = yaml.safe_load((dossier / F_ESSAIS).read_text(encoding="utf-8"))
        return cls(d["essais"], d["periode"])

    def lances(self, ctx) -> set[str]:
        f = orch.chemin_journal(ctx, 0)
        if not f.exists():
            return set()
        j = pd.read_csv(f, dtype=str)
        return set(j.loc[j["lance_le"].notna(), "cas"])

    def verifier_depot(self, ctx) -> None:
        """Contrôle l'accès à GitLab. Les fichiers de départ ne sont relus que si aucun essai n'est parti : ensuite, GitLab contient
        les valeurs du dernier essai envoyé."""
        ctx.depot.controler()
        origine = ctx.dossier / "modele_origine"
        nom_cas = ctx.fiche["modele"]["fichier_cas"]
        if self.lances(ctx) and (origine / nom_cas).exists():
            return
        cas = ctx.depot.lire(nom_cas)
        for nom in [nom_cas, F_MELANGE, *gp.fichiers_forcage(cas.decode("latin-1"))]:
            contenu = cas if nom == nom_cas else ctx.depot.lire(nom)
            for cible in (origine / nom, ctx.modele / nom):
                cible.parent.mkdir(parents=True, exist_ok=True)
                cible.write_bytes(contenu)

    def contenu(self, ctx, essai: dict, nom: str | None = None) -> dict[str, bytes]:
        """Les trois fichiers d'un essai. nom=None : réglage à garder, sans toucher à la période ni aux sorties."""
        origine, nom_cas = ctx.dossier / "modele_origine", ctx.fiche["modele"]["fichier_cas"]
        lire = lambda f: (origine / f).read_bytes().decode("latin-1")
        cas, melange = lire(nom_cas), lire(F_MELANGE)
        f_mer = gp.fichiers_forcage(cas)[0]
        if nom is not None:
            d = pd.Timestamp(self.periode["debut"])
            cas = gp.ecrire_duree(cas, self.periode["duree_h"])
            cas = gp.ecrire_sorties(cas, {"periode_s": self.periode["pas_sortie_s"], "variables_2d": "S", "variables_3d": "Z,TA1"})
            cas = gp.remplacer_mot_cle(cas, "ORIGINAL DATE OF TIME", f"{d.year};{d.month};{d.day}")
            for dim in ("2D", "3D"):
                cas = re.sub(rf"^({dim} RESULT FILE\s*[=:]\s*)'[^']*'",
                             lambda m: m[1] + f"'{gp.nom_resultat(nom, ctx.campagne, dim)}'", cas, flags=re.MULTILINE)
        if essai.get("diffusion_horizontale") is not None:
            cas = ecrire_diffusion(cas, essai["diffusion_horizontale"])
        if essai.get("melange_vertical") is not None:
            melange = ecrire_melange(melange, essai["melange_vertical"])
        sortie = {F_MELANGE: melange, nom_cas: cas}
        if nom is not None:                                     # le forçage est propre à la période : jamais dans le réglage à garder
            mer = lire(f_mer)
            sortie[f_mer] = ecrire_salinite_mer(mer, essai["salinite_mer"]) if essai.get("salinite_mer") else mer
        return {n: t.encode("latin-1") for n, t in sortie.items()}

    def preparer(self, ctx, k: int) -> list[str]:
        for nom in set(self.essais) - self.lances(ctx):
            for f, octets in self.contenu(ctx, self.essais[nom], nom).items():
                cible = ctx.dossier / "cas" / nom / f
                cible.parent.mkdir(parents=True, exist_ok=True)
                cible.write_bytes(octets)
        return list(self.essais)

    def fichiers_cas(self, ctx, cas: str) -> dict[str, bytes]:
        d = ctx.dossier / "cas" / cas
        return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def contexte(r: dict, fiche: dict, campagne: str, outils: Outils) -> orch.Contexte:
    ctx = orch.Contexte.depuis_reglages(r, fiche, campagne)
    ctx.outils, ctx.dim = outils, "3D"
    return ctx


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--campagne", required=True)
    ap.add_argument("--vague", type=int, default=0)
    ap.add_argument("--reglages", type=Path, default=rg.REGLAGES_DEFAUT)
    ap.add_argument("--fiche", type=Path, default=gp.FICHE_DEFAUT)
    ap.add_argument("--oui", action="store_true", help="lance vraiment (sinon : à blanc)")
    a = ap.parse_args()
    outils = Outils.depuis_dossier(gp.RACINE / "campagnes" / a.campagne)
    orch.orchestrer(contexte(rg.lire_reglages(a.reglages), gp.lire_fiche(a.fiche), a.campagne, outils), a.vague, lancer=a.oui)


if __name__ == "__main__":
    main()
