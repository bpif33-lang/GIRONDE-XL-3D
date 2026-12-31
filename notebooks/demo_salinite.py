"""Résultats et mesures fictifs pour s'entraîner avec 02_calage_salinite.ipynb : ni GitLab ni LISOS ne sont contactés.

Le maillage est un extrait du vrai, autour des points de mesure. La salinité est une formule : elle ne dit rien du modèle.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from demo_reception import ecrire_selafin
from pilote import RACINE

PLANS = 5
VRAI = {"diffusion_horizontale": 12.0, "melange_vertical": 2.0, "salinite_mer": 0.5}       # « réalité » inventée
DEPART = {"diffusion_horizontale": 0.0, "melange_vertical": 3.0, "salinite_mer": 0.0}


class Demo:
    def __init__(self, c):
        self.c, self.dossier = c, c.dossier / "demonstration"
        self.dossier.mkdir(parents=True, exist_ok=True)
        z = np.load(RACINE / "config" / "zones_egis.npz")
        x, y, tri = z["x"].astype(float), z["y"].astype(float), z["triangles"]
        cx, cy = x[tri].mean(1), y[tri].mean(1)
        garde = np.zeros(len(tri), bool)
        for p in c.points.values():
            garde |= (cx - p["x"]) ** 2 + (cy - p["y"]) ** 2 < 1500 ** 2
        utiles, t = np.unique(tri[garde], return_inverse=True)
        self.x, self.y, self.tri = x[utiles], y[utiles], t.reshape(-1, 3)

    @staticmethod
    def sel(h, r: dict, depart: float = 0.0):
        """Salinité près de la surface et écart entre fond et surface, à l'heure h, pour les réglages r."""
        maree = np.cos(2 * np.pi * h / 12.42)
        base = 6.0 + 0.12 * r["diffusion_horizontale"] + 0.5 * r["salinite_mer"] + 0.8 * np.sin(2 * np.pi * h / (14.8 * 24))
        return np.maximum(0.1, base + 2.2 * maree + depart * np.exp(-h / 48)), 0.6 * r["melange_vertical"]

    def _reglages(self, essai: str) -> dict:
        if essai == "modele_actuel":
            return {**DEPART, "salinite_mer": -1.0}
        e = self.c._essais()[essai]
        return {k: (DEPART[k] + e[k] if k == "salinite_mer" else e[k]) if k in e else DEPART[k] for k in DEPART}

    def resultat(self, essai: str) -> Path:
        f, c, r = self.dossier / f"gir3d_{essai}.slf", self.c, self._reglages(essai)
        temps, n = np.arange(0, c.duree_j * 86400 + 1, c.pas_s), len(self.x)
        niveaux = np.linspace(0, 1, PLANS)

        def champs(k):
            s, ecart = self.sel(temps[k] / 3600, r, depart=-3.0)
            surface = 2.0 * np.cos(2 * np.pi * temps[k] / 3600 / 12.42)
            return [np.concatenate([np.full(n, -8 + a * (surface + 8)) for a in niveaux]), np.concatenate([np.full(n, s + ecart * (1 - a)) for a in niveaux])]
        ecrire_selafin(f, ["ELEVATION Z", "SALINITE"], self.x, self.y, self.tri, temps, champs, c.debut, PLANS)
        return f

    def fichier_mesures(self, nom: str) -> Path:
        c, i = self.c, list(self.c.points).index(nom)
        t = pd.date_range(c.debut, c.fin, freq="10min")
        h = (t - c.debut).total_seconds().values / 3600
        s, ecart = self.sel(h, VRAI)
        bruit = np.random.default_rng(i).normal(0, 0.15, len(t))
        prof = c.points[nom]["profondeur_m"] / (8 + 2 * np.cos(2 * np.pi * h / 12.42))
        f = self.dossier / f"mesures_{i + 1}.csv"
        pd.DataFrame({"date": t.strftime("%Y-%m-%d %H:%M"), "salinite": np.round(np.maximum(0, s + ecart * prof + bruit), 2)}).to_csv(f, index=False, sep=";")
        return f
