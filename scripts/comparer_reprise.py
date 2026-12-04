#!/usr/bin/env python3
"""Valide la reprise a chaud en comparant trois fichiers de resultats 2D.

  --veille  resultats 2D de la simulation du 30/11 (se termine le 01/12 a 00:00)
  --froid   resultats 2D du 01/12 parti de init_gironde.slf (depart habituel)
  --chaud   resultats 2D du 01/12 parti de la reprise du 30/11

Produit dans --dossier :
  1_continuite.txt   dernier etat de la veille vs premier etat du depart a chaud (doit etre ~0)
  2_ecart_froid_chaud.png / .csv   ecart froid - chaud sur tout le domaine au fil du temps
  3_points.png       cote et vitesse aux points de controle (froid, chaud, veille)
  resume.txt         verdict

Usage :
  python3 scripts/comparer_reprise.py --veille gir2d_30.slf --froid gir2d_01_froid.slf \
      --chaud gir2d_01_chaud.slf --dossier comparaison
"""
import argparse
import csv
import datetime as dt
import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from reprise_chaud import Selafin  # noqa: E402

# Points de controle (WGS84) ; le noeud le plus proche du maillage est utilise et sa distance affichee
POINTS = {
    "Le Verdon": (45.553, -1.060),
    "Pauillac": (45.199, -0.744),
    "Bec d'Ambes": (45.040, -0.560),
    "Bordeaux": (44.845, -0.565),
}


def lambert93(lat, lon):
    """WGS84 -> Lambert-93 (EPSG:2154), formules IGN."""
    a, e = 6378137.0, 0.0818191910428158
    phi0, phi1, phi2 = map(math.radians, (46.5, 44.0, 49.0))
    lon0, x0, y0 = math.radians(3.0), 700000.0, 6600000.0

    def m(p):
        return math.cos(p) / math.sqrt(1 - (e * math.sin(p)) ** 2)

    def t(p):
        return math.tan(math.pi / 4 - p / 2) / ((1 - e * math.sin(p)) / (1 + e * math.sin(p))) ** (e / 2)

    n = (math.log(m(phi1)) - math.log(m(phi2))) / (math.log(t(phi1)) - math.log(t(phi2)))
    f = m(phi1) / (n * t(phi1) ** n)
    r0 = a * f * t(phi0) ** n
    r = a * f * t(math.radians(lat)) ** n
    th = n * (math.radians(lon) - lon0)
    return x0 + r * math.sin(th), y0 + r0 - r * math.cos(th)


def var(noms, *candidats):
    for c in candidats:
        for nom in noms:
            if nom.upper().startswith(c):
                return nom
    return None


def charger(chemin):
    """Retourne (selafin, dates absolues, cote [n,npoin], vitesse [n,npoin])."""
    s = Selafin(chemin)
    zs = var(s.noms, "FREE SURFACE", "SURFACE LIBRE")
    u = var(s.noms, "VELOCITY U", "VITESSE U")
    v = var(s.noms, "VELOCITY V", "VITESSE V")
    if not (zs and u and v):
        raise SystemExit(f"{chemin} : il faut S (surface libre), U et V dans les sorties 2D ; trouve {s.noms}")
    d0 = s.date_origine() or dt.datetime(1900, 1, 1)
    dates, cote, vit = [], [], []
    for t, val in s.enregistrements():
        dates.append(d0 + dt.timedelta(seconds=round(t)))
        cote.append(np.array(val[zs], dtype=float))
        vit.append(np.hypot(val[u], val[v]).astype(float))
    return s, dates, np.array(cote), np.array(vit)


def xy(chemin):
    """Coordonnees des noeuds (lues dans l'en-tete)."""
    import struct
    with open(chemin, "rb") as f:
        def rec():
            (n,) = struct.unpack(">i", f.read(4)); d = f.read(n); f.read(4); return d
        rec(); nb = sum(struct.unpack(">2i", rec()))
        for _ in range(nb): rec()
        ip = struct.unpack(">10i", rec())
        if ip[9] == 1: rec()
        _, npoin, _, _ = struct.unpack(">4i", rec()); rec(); rec()
        x = rec(); dtype = ">f8" if len(x) // npoin == 8 else ">f4"
        return np.frombuffer(x, dtype).astype(float), np.frombuffer(rec(), dtype).astype(float)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--veille", required=True)
    p.add_argument("--froid", required=True)
    p.add_argument("--chaud", required=True)
    p.add_argument("--dossier", default="comparaison")
    p.add_argument("--seuil-cote", type=float, default=0.02, help="ecart RMS de cote juge negligeable (m)")
    a = p.parse_args(argv)
    os.makedirs(a.dossier, exist_ok=True)
    resume = []

    _, dv, zv, uv = charger(a.veille)
    _, df, zf, uf = charger(a.froid)
    _, dc, zc, uc = charger(a.chaud)
    x, y = xy(a.chaud)
    sec = lambda d: (d - dc[0]).total_seconds() / 3600.0  # noqa: E731

    # 1. continuite : dernier etat de la veille = premier etat du depart a chaud
    lignes = []
    if dv[-1] == dc[0]:
        ez, eu = np.abs(zv[-1] - zc[0]), np.abs(uv[-1] - uc[0])
        lignes += [f"Instant commun : {dc[0]:%Y-%m-%d %H:%M}",
                   f"Cote    : ecart max {ez.max():.2e} m, moyen {ez.mean():.2e} m",
                   f"Vitesse : ecart max {eu.max():.2e} m/s, moyen {eu.mean():.2e} m/s"]
        ok_cont = ez.max() < 1e-3 and eu.max() < 1e-3
        resume.append(f"Continuite veille -> chaud : {'OK' if ok_cont else 'ECART'} (cote max {ez.max():.1e} m)")
    else:
        lignes.append(f"Pas d'instant commun : la veille finit le {dv[-1]}, le chaud commence le {dc[0]}")
        resume.append("Continuite veille -> chaud : NON TESTABLE (dates)")
    open(os.path.join(a.dossier, "1_continuite.txt"), "w").write("\n".join(lignes) + "\n")

    # 2. ecart froid - chaud au fil du temps
    communs = sorted(set(df) & set(dc))
    i_f = {d: i for i, d in enumerate(df)}
    i_c = {d: i for i, d in enumerate(dc)}
    h, rms_z, max_z, rms_u = [], [], [], []
    for d in communs:
        dz = zf[i_f[d]] - zc[i_c[d]]
        du = uf[i_f[d]] - uc[i_c[d]]
        h.append(sec(d)); rms_z.append(float(np.sqrt(np.mean(dz ** 2)))); max_z.append(float(np.abs(dz).max()))
        rms_u.append(float(np.sqrt(np.mean(du ** 2))))
    with open(os.path.join(a.dossier, "2_ecart_froid_chaud.csv"), "w", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["heure", "rms_cote_m", "max_cote_m", "rms_vitesse_m_s"])
        w.writerows(zip(h, rms_z, max_z, rms_u))
    # premier instant a partir duquel l'ecart reste durablement sous le seuil
    au_dessus = [k for k, r in enumerate(rms_z) if r >= a.seuil_cote]
    stab = h[0] if not au_dessus else (h[au_dessus[-1] + 1] if au_dessus[-1] + 1 < len(h) else None)
    resume.append(f"Ecart froid/chaud au depart : RMS cote {rms_z[0]:.3f} m, RMS vitesse {rms_u[0]:.3f} m/s" if h else
                  "Aucun instant commun entre froid et chaud")
    if h:
        resume.append(f"Le depart a froid rejoint durablement le chaud (RMS cote < {a.seuil_cote} m) apres : "
                      + (f"{stab:.1f} h" if stab is not None else "jamais sur la periode"))

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
    ax[0].plot(h, rms_z, label="RMS"); ax[0].plot(h, max_z, label="max", alpha=0.6)
    ax[0].axhline(a.seuil_cote, color="grey", ls="--", lw=0.8)
    ax[0].set_ylabel("Ecart de cote froid - chaud (m)"); ax[0].legend(); ax[0].set_yscale("log")
    ax[1].plot(h, rms_u); ax[1].set_ylabel("RMS ecart vitesse (m/s)"); ax[1].set_xlabel(f"Heures depuis {dc[0]:%d/%m %H:%M}")
    for axe in ax: axe.axvline(6, color="red", ls=":", lw=0.8); axe.grid(alpha=0.3)
    fig.suptitle("Ecart entre depart habituel et depart a chaud, tout le domaine")
    fig.tight_layout(); fig.savefig(os.path.join(a.dossier, "2_ecart_froid_chaud.png"), dpi=130); plt.close(fig)

    # 3. series aux points de controle
    fig, ax = plt.subplots(len(POINTS), 2, figsize=(12, 2.6 * len(POINTS)), sharex=True)
    for k, (nom, (lat, lon)) in enumerate(POINTS.items()):
        px, py = lambert93(lat, lon)
        i = int(np.argmin((x - px) ** 2 + (y - py) ** 2))
        dist = math.hypot(x[i] - px, y[i] - py)
        for dates, z, u, lab, st in ((dv, zv, uv, "30/11", ":"), (df, zf, uf, "01/12 habituel", "-"),
                                     (dc, zc, uc, "01/12 a chaud", "-")):
            hh = [sec(d) for d in dates]
            ax[k, 0].plot(hh, z[:, i], st, label=lab); ax[k, 1].plot(hh, u[:, i], st, label=lab)
        ax[k, 0].set_ylabel(f"{nom}\ncote (m)"); ax[k, 1].set_ylabel("vitesse (m/s)")
        ax[k, 0].set_title(f"noeud {i + 1} a {dist:.0f} m du point", fontsize=8, loc="left")
        for axe in ax[k]: axe.axvline(0, color="grey", lw=0.6); axe.axvline(6, color="red", ls=":", lw=0.8); axe.grid(alpha=0.3)
    ax[0, 0].legend(fontsize=8)
    ax[-1, 0].set_xlabel(f"Heures depuis {dc[0]:%d/%m %H:%M}"); ax[-1, 1].set_xlabel(f"Heures depuis {dc[0]:%d/%m %H:%M}")
    fig.tight_layout(); fig.savefig(os.path.join(a.dossier, "3_points.png"), dpi=130); plt.close(fig)

    open(os.path.join(a.dossier, "resume.txt"), "w").write("\n".join(resume) + "\n")
    print("\n".join(resume))
    print(f"Fichiers ecrits dans {a.dossier}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
