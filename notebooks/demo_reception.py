"""Simulation fictive pour s'entraîner avec 03_reception.ipynb : ni GitLab, ni LISOS, ni SHOM ne sont contactés.

Le maillage est un extrait du vrai, autour des marégraphes ; les niveaux et la salinité sont inventés.
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np
import pandas as pd

from gitlab_modele import ErreurGitLab

DEBUT, DUREE_H, PAS_S = pd.Timestamp(2026, 9, 8), 72, 600
CAS = """GEOMETRY FILE = 'geometrie_demo.slf'
LIQUID BOUNDARIES FILE = 'forcage_FRLIQ_ST.dat'
ASCII ATMOSPHERIC DATA FILE = 'forcage_atmos_OM.dat'
2D RESULT FILE = 'gir2d_demonstration.slf'
3D RESULT FILE = 'gir3d_demonstration.slf'
ORIGINAL DATE OF TIME = 2026;9;8
TIME STEP = 30.
NUMBER OF TIME STEPS = 8640
GRAPHIC PRINTOUT PERIOD = 20
COEFFICIENT TO CALIBRATE SEA LEVEL = 0.35
COEFFICIENT TO CALIBRATE TIDAL RANGE = 0.95
"""


def ecrire_selafin(chemin: Path, noms: list[str], x, y, triangles, temps, valeurs, date=None, plans: int = 0) -> None:
    """valeurs(k) -> liste des champs de l'instant k. Avec plans > 0 : prismes, un maillage par plan."""
    def bloc(b: bytes) -> bytes:
        return struct.pack(">i", len(b)) + b + struct.pack(">i", len(b))
    n, ikle = len(x), np.asarray(triangles)
    if plans:
        ikle = np.concatenate([np.hstack([ikle + p * n, ikle + (p + 1) * n]) for p in range(plans - 1)])
        x, y = np.tile(x, plans), np.tile(y, plans)
    with open(chemin, "wb") as f:
        f.write(bloc("RESULTAT FICTIF".ljust(80).encode()) + bloc(struct.pack(">2i", len(noms), 0)))
        for nom in noms:
            f.write(bloc(nom.ljust(32)[:32].encode()))
        f.write(bloc(struct.pack(">10i", 1, 0, 0, 0, 0, 0, plans, 0, 0, 1 if date is not None else 0)))
        if date is not None:
            f.write(bloc(struct.pack(">6i", date.year, date.month, date.day, date.hour, date.minute, date.second)))
        f.write(bloc(struct.pack(">4i", len(ikle), len(x), ikle.shape[1], 1)) + bloc((ikle + 1).astype(">i4").tobytes()))
        f.write(bloc(np.zeros(len(x), ">i4").tobytes()) + bloc(np.asarray(x, ">f4").tobytes()) + bloc(np.asarray(y, ">f4").tobytes()))
        for k, t in enumerate(temps):
            f.write(bloc(struct.pack(">f", t)))
            for v in valeurs(k):
                f.write(bloc(np.asarray(v, ">f4").tobytes()))


def maree(heures, rang, retard_min: float = 0.0, gain: float = 1.0, decalage: float = 0.0):
    """Niveau fictif (m IGN69). rang : 0 à l'embouchure, 1 à Bordeaux."""
    h = np.asarray(heures, float) - retard_min / 60 - 3.0 * rang
    w = 2 * np.pi / 12.42
    return decalage + 0.5 + 0.4 * rang + gain * ((1.9 + 0.4 * rang) * np.cos(w * h) + 0.25 * rang * np.cos(2 * w * h - 1.2))


class FauxDepot:
    """Tient lieu de projet GitLab pendant la démonstration."""
    _jeton = None

    def __init__(self, fichiers: dict[str, bytes]):
        self.fichiers = fichiers

    def lire(self, nom: str, ref: str | None = None) -> bytes:
        if nom not in self.fichiers and nom.endswith(".dat"):
            return CAS.encode()
        if nom not in self.fichiers:
            raise ErreurGitLab(f"{nom} absent de la démonstration", 404)
        return self.fichiers[nom]

    def tete(self) -> dict:
        return {"id": "demonstration", "created_at": "2026-09-08", "title": "version fictive"}

    def _json(self, chemin: str) -> dict:
        return {"diffs": []}


class Demo:
    def __init__(self, dossier: Path, stations: dict, zones: Path):
        self.dossier, self.stations = dossier / "demonstration", stations
        self.dossier.mkdir(parents=True, exist_ok=True)
        noms = list(stations)
        z = np.load(zones)
        x, y, tri = z["x"].astype(float), z["y"].astype(float), z["triangles"]
        cx, cy = x[tri].mean(1), y[tri].mean(1)
        garde = np.zeros(len(tri), bool)
        for s in stations.values():
            garde |= (cx - s["x"]) ** 2 + (cy - s["y"]) ** 2 < 1500 ** 2
        utiles, tri = np.unique(tri[garde], return_inverse=True)
        self.x, self.y, self.tri = x[utiles], y[utiles], tri.reshape(-1, 3)
        self.rang = np.linspace(0, 1, len(noms))
        d = np.array([(self.x - s["x"]) ** 2 + (self.y - s["y"]) ** 2 for s in stations.values()])
        self.proche = d.argmin(0)                                    # marégraphe le plus proche de chaque nœud
        self.temps = np.arange(0, DUREE_H * 3600 + 1, PAS_S)
        fond = -8.0 - 0.0005 * (self.x - self.x.min())
        self.f2, self.f3, geo = (self.dossier / n for n in ("gir2d_demonstration.slf", "gir3d_demonstration.slf", "geometrie_demo.slf"))
        niveaux = np.array([maree(self.temps / 3600, r, retard_min=3 + 14 * r, gain=1.02, decalage=0.02) for r in self.rang])
        ecrire_selafin(geo, ["BOTTOM"], self.x, self.y, self.tri, [0], lambda k: [fond])
        ecrire_selafin(self.f2, ["FREE SURFACE", "BOTTOM"], self.x, self.y, self.tri, self.temps, lambda k: [niveaux[self.proche, k], fond], DEBUT)
        plans, heures = 5, self.temps[::3] / 3600

        def tranche(k):
            z2, r = niveaux[self.proche, k * 3], self.rang[self.proche]
            surface = np.clip(33 - 36 * r + 5 * np.cos(2 * np.pi / 12.42 * (heures[k] - 3 * r - 1.5)), 0.2, 34)
            s = np.linspace(0, 1, plans)
            return [np.concatenate([fond + a * (z2 - fond) for a in s]), np.concatenate([surface + 2.5 * (1 - a) * (surface > 1) for a in s])]
        ecrire_selafin(self.f3, ["ELEVATION Z", "SALINITE"], self.x, self.y, self.tri, self.temps[::3], tranche, DEBUT, plans)
        entete = b"# Donnees fictives du 08-Sep-2026\n"
        self.depot = FauxDepot({"geometrie_demo.slf": geo.read_bytes(), "forcage_FRLIQ_ST.dat": entete + b"0 300\n259200 300\n",
                                "forcage_atmos_OM.dat": entete + b"0 18\n259200 18\n"})

    def resultat(self, dim: str) -> Path:
        return self.f2 if dim == "2D" else self.f3

    def mesures(self, nom: str, debut, fin) -> pd.Series:
        """Mesures fictives, en m ZH toutes les 5 min, avec un peu de bruit."""
        i = list(self.stations).index(nom)
        t = pd.date_range(debut.ceil("5min"), fin, freq="5min")
        bruit = np.random.default_rng(i).normal(0, 0.02, len(t))
        return pd.Series(maree((t - DEBUT).total_seconds() / 3600, self.rang[i]) + bruit + self.stations[nom]["dzh"], index=t)
