"""Lecture légère des fichiers Selafin (.slf) de TELEMAC, sans bibliothèque TELEMAC.

    import selafin
    f = selafin.Selafin("resultat.slf")
    f.noms, f.temps                          # variables, temps des enregistrements (s)
    noeuds, poids = f.localiser(x, y)        # triangle contenant (x, y) et coordonnées barycentriques
    serie = f.serie("FREE SURFACE", noeuds, poids)   # valeur interpolée à chaque enregistrement
"""
from __future__ import annotations

import struct
from pathlib import Path

import numpy as np


class Selafin:
    def __init__(self, chemin: str | Path):
        self.chemin = Path(chemin)
        with open(self.chemin, "rb") as f:
            tete = f.read(4)
        self.bo = ">" if struct.unpack(">i", tete)[0] == 80 else "<"
        with open(self.chemin, "rb") as f:
            self._lire_entete(f)
        taille = self.chemin.stat().st_size
        self.taille_pas = (8 + self.fs) + len(self.noms) * (8 + self.npoin * self.fs)
        self.npas = (taille - self.debut_donnees) // self.taille_pas
        self.temps = np.array([self._temps(k) for k in range(self.npas)])

    def _enreg(self, f) -> bytes:
        n = struct.unpack(self.bo + "i", f.read(4))[0]
        bloc = f.read(n)
        f.read(4)
        return bloc

    def _lire_entete(self, f) -> None:
        bo = self.bo
        self.titre = self._enreg(f).decode("latin-1").strip()
        nbv1, nbv2 = struct.unpack(bo + "2i", self._enreg(f))
        self.noms = [self._enreg(f).decode("latin-1")[:16].strip() for _ in range(nbv1 + nbv2)]
        self.iparam = struct.unpack(bo + "10i", self._enreg(f))
        self.date = struct.unpack(bo + "6i", self._enreg(f)) if self.iparam[9] == 1 else None
        self.nelem, self.npoin, self.ndp, _ = struct.unpack(bo + "4i", self._enreg(f))
        self.ikle = np.frombuffer(self._enreg(f), dtype=bo + "i4").reshape(self.nelem, self.ndp) - 1
        self._enreg(f)                                   # IPOBO
        bx = self._enreg(f)
        self.fs = len(bx) // self.npoin                  # 4 : simple précision, 8 : double
        self.ft = bo + ("f4" if self.fs == 4 else "f8")
        self.x = np.frombuffer(bx, dtype=self.ft).astype(float)
        self.y = np.frombuffer(self._enreg(f), dtype=self.ft).astype(float)
        self.debut_donnees = f.tell()

    def _temps(self, k: int) -> float:
        with open(self.chemin, "rb") as f:
            f.seek(self.debut_donnees + k * self.taille_pas + 4)
            return float(np.frombuffer(f.read(self.fs), dtype=self.ft)[0])

    def indice(self, nom: str) -> int:
        """Indice d'une variable, par le début de son nom (« FREE SURFACE », « SURFACE LIBRE »...)."""
        for i, n in enumerate(self.noms):
            if n.upper().startswith(nom.upper()):
                return i
        raise KeyError(f"variable {nom!r} absente de {self.chemin.name} ; variables : {', '.join(self.noms)}")

    def localiser(self, x: float, y: float) -> tuple[np.ndarray, np.ndarray]:
        """Nœuds du triangle qui contient (x, y) et poids barycentriques. Erreur si hors maillage."""
        t = self.ikle[:, :3]
        x1, y1 = self.x[t[:, 0]], self.y[t[:, 0]]
        x2, y2 = self.x[t[:, 1]], self.y[t[:, 1]]
        x3, y3 = self.x[t[:, 2]], self.y[t[:, 2]]
        det = (y2 - y3) * (x1 - x3) + (x3 - x2) * (y1 - y3)
        with np.errstate(divide="ignore", invalid="ignore"):
            l1 = ((y2 - y3) * (x - x3) + (x3 - x2) * (y - y3)) / det
            l2 = ((y3 - y1) * (x - x3) + (x1 - x3) * (y - y3)) / det
        l3 = 1 - l1 - l2
        dedans = (l1 >= -1e-9) & (l2 >= -1e-9) & (l3 >= -1e-9)
        if not dedans.any():
            raise ValueError(f"le point ({x:.1f}, {y:.1f}) est hors du maillage de {self.chemin.name}")
        e = int(np.argmax(dedans))
        return t[e].copy(), np.array([l1[e], l2[e], l3[e]])

    def serie(self, nom: str, noeuds: np.ndarray, poids: np.ndarray) -> np.ndarray:
        """Valeur de la variable interpolée (barycentre) à chaque enregistrement."""
        v = self.indice(nom)
        lo, hi = int(noeuds.min()), int(noeuds.max())
        sortie = np.empty(self.npas)
        with open(self.chemin, "rb") as f:
            for k in range(self.npas):
                pos = (self.debut_donnees + k * self.taille_pas + (8 + self.fs)
                       + v * (8 + self.npoin * self.fs) + 4 + lo * self.fs)
                f.seek(pos)
                bloc = np.frombuffer(f.read((hi - lo + 1) * self.fs), dtype=self.ft)
                sortie[k] = float(np.dot(bloc[noeuds - lo], poids))
        return sortie
