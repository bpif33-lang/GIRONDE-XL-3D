"""Figures du notebook de calage. Chaque fonction trace une figure et la renvoie."""
from __future__ import annotations

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import ListedColormap
from matplotlib.dates import DateFormatter
from matplotlib.patches import Patch

import affichage as af

# Mêmes couleurs que les tableaux : vert hypothèses, bleu résultats, orange métamodèle.
VERT, BLEU, ORANGE, GRIS = (*(af.GENRES[g][1] for g in ("hypotheses", "resultats", "metamodele")), "#B8B8B8")


def _cadre(fig: plt.Figure, couleur: str) -> plt.Figure:
    """Cadre de la couleur du bandeau : on voit d'un coup d'œil d'où vient la figure."""
    fig.patch.set(edgecolor=couleur, linewidth=4)
    return fig


def _virgule(v: float) -> str:
    return f"{v:g}".replace(".", ",")


def repartition(plan: pd.DataFrame, params: list[dict], U: np.ndarray, vague: int) -> plt.Figure:
    """Place des simulations entre les bornes : lot courant en vert, lots précédents en gris."""
    d, ici = len(params), (plan["vague"] == vague).to_numpy()
    fig, axes = plt.subplots(d, d, figsize=(1.75 * d, 1.75 * d), squeeze=False)
    for i in range(d):
        for j in range(d):
            ax = axes[i, j]
            if j > i:
                ax.axis("off")
                continue
            if i == j:
                ax.hist(U[ici, i], bins=np.linspace(0, 1, 11), color=VERT, edgecolor="white")
                ax.set_title(params[i]["abrege"], fontsize=9, fontweight="bold")
                ax.yaxis.tick_right()
                ax.yaxis.get_major_locator().set_params(integer=True)
            else:
                ax.scatter(U[~ici, j], U[~ici, i], s=9, color=GRIS)
                ax.scatter(U[ici, j], U[ici, i], s=11, color=VERT)
                ax.set_ylim(-0.05, 1.05)
                ax.set_yticks([0, 0.5, 1], ["0", "0,5", "1"] if j == 0 else [])
                if j == 0:
                    ax.set_ylabel(params[i]["abrege"], fontsize=9, fontweight="bold")
            ax.set_xlim(-0.05, 1.05)
            ax.set_xticks([0, 0.5, 1], ["0", "0,5", "1"] if i == d - 1 else [])
            if i == d - 1:
                ax.set_xlabel(params[j]["abrege"], fontsize=9, fontweight="bold")
            ax.tick_params(labelsize=8)
    fig.text(0.58, 0.82, "Axes : 0 = borne basse, 1 = borne haute\n\n"
             "Diagonale : nombre de combinaisons du lot\ndans chaque dixième de la plage\n\n"
             "Autres cases : un point par combinaison\n(vert : ce lot ; gris : lots précédents)",
             fontsize=10, va="top")
    fig.suptitle(f"HYPOTHÈSES – Où se placent les {ici.sum()} combinaisons du lot {vague + 1}", y=0.95, color=VERT, fontweight="bold")
    fig.subplots_adjust(wspace=0.15, hspace=0.15)
    return _cadre(fig, VERT)


def progression(J: pd.Series, vagues: pd.Series, detail: pd.DataFrame, noms_troncons: list[str],
                fictif: bool = False) -> plt.Figure:
    """À gauche, la note de chaque simulation dans l'ordre des lots ; à droite, l'aval contre l'amont."""
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2))
    x, y = np.arange(1, len(J) + 1), J.to_numpy()
    a.scatter(x, y, s=22, color=BLEU, label="une simulation", zorder=3)
    a.step(x, np.minimum.accumulate(y), where="post", color="black", label="meilleure note obtenue")
    a.axhline(1, color=VERT, lw=1.3, label="seuils visés (J = 1)")
    v = vagues.to_numpy()
    for k in np.flatnonzero(np.diff(v)) + 1:
        a.axvline(k + 0.5, color="grey", ls=":", lw=1)
    a.set_yscale("log")
    for k in np.unique(v):
        a.text(x[v == k].mean(), 1.01, f"lot {k + 1}", transform=a.get_xaxis_transform(), ha="center", fontsize=9)
    a.xaxis.get_major_locator().set_params(integer=True)
    a.set_xlabel("simulations, dans l'ordre")
    a.set_ylabel("note J (plus bas = mieux)")
    a.legend(fontsize=8)
    ja, jb = detail.iloc[:, 0], detail.iloc[:, 1]
    lim = [min(0.5, ja.min(), jb.min()) * 0.8, max(ja.max(), jb.max(), 2) * 1.2]
    b.plot(lim, lim, color="grey", ls=":", lw=1)
    b.fill_between([lim[0], 1], lim[0], 1, color=VERT, alpha=0.12, lw=0)
    b.scatter(ja, jb, s=22, color=BLEU, zorder=3)
    b.set(xscale="log", yscale="log", xlim=lim, ylim=lim,
          xlabel=f"note du tronçon {noms_troncons[0]}", ylabel=f"note du tronçon {noms_troncons[1]}")
    for axe in (a.yaxis, b.xaxis, b.yaxis):
        t = [k for k in (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500)]
        axe.set_ticks(t, [_virgule(k) for k in t])
        axe.set_minor_locator(plt.NullLocator())
    a.set_ylim(min(0.7, y.min() * 0.8), max(y.max() * 1.3, 2))
    b.set_xlim(lim), b.set_ylim(lim)
    fig.suptitle(f"RÉSULTATS{' FICTIFS' if fictif else ''} – Les notes J des simulations", color=BLEU, fontweight="bold")
    fig.tight_layout()
    return _cadre(fig, BLEU)


def balayage(km, params: list[dict], u_ref: np.ndarray) -> list[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Par paramètre : ses valeurs d'une borne à l'autre, et log(J) deviné (moyenne, écart type), les autres restant à u_ref."""
    u, sortie = np.linspace(0, 1, 101), []
    for i, p in enumerate(params):
        U = np.tile(u_ref, (len(u), 1))
        U[:, i] = u
        sortie.append((af.en_clair(p, p["bornes"][0] + u * (p["bornes"][1] - p["bornes"][0])), *km.predire(U)))
    return sortie


def courbes_metamodele(km, params: list[dict], u_ref: np.ndarray, cas_ref: str) -> plt.Figure:
    """Une courbe par paramètre : note J devinée quand il varie seul, les autres restant à la meilleure valeur connue."""
    d = len(params)
    colonnes = min(3, d)
    fig, axes = plt.subplots(int(np.ceil(d / colonnes)), colonnes, figsize=(12, 3.3 * np.ceil(d / colonnes)),
                             squeeze=False, sharey=True)
    for i, (ax, p, (x, m, s)) in enumerate(zip(axes.flat, params, balayage(km, params, u_ref))):
        ax.fill_between(x, np.exp(m - 2 * s), np.exp(m + 2 * s), color=ORANGE, alpha=0.18, lw=0, label="marge d'erreur")
        ax.plot(x, np.exp(m), color=ORANGE, lw=2, label="note J devinée")
        ax.axvline(float(af.en_clair(p, p["bornes"][0] + u_ref[i] * (p["bornes"][1] - p["bornes"][0]))), color=BLEU, ls="--",
                   lw=1.3, label=f"meilleure simulation : {cas_ref}")
        if p["echelle"] == "log10":
            ax.set_xscale("log")
            t = [v for v in (0.01, 0.1, 1, 10) if x[0] * 0.99 <= v <= x[-1] * 1.01]
            ax.set_xticks(t, [_virgule(v) for v in t])
            ax.xaxis.set_minor_formatter(plt.NullFormatter())
        else:
            ax.xaxis.set_major_locator(plt.MaxNLocator(5))
            ax.xaxis.set_major_formatter(lambda v, _: _virgule(round(v, 4)))
        ax.set_yscale("log")
        ax.set_title(p["abrege"].replace("\n", " "), fontsize=10, fontweight="bold")
        ax.set_xlabel(p["unite"], fontsize=9)
        ax.tick_params(labelsize=8)
    bas, haut = axes[0, 0].get_ylim()
    t = [v for v in (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500) if bas <= v <= haut]
    for ax in axes.flat:
        ax.yaxis.set_major_locator(plt.FixedLocator(t))
        ax.yaxis.set_major_formatter(lambda v, _: _virgule(v))
        ax.yaxis.set_minor_locator(plt.NullLocator())
    for ax in axes[:, 0]:
        ax.set_ylabel("note J devinée (plus bas = mieux)", fontsize=9)
    for ax in list(axes.flat)[d:]:
        ax.axis("off")
    axes[0, 0].legend(fontsize=8)
    fig.suptitle("MÉTAMODÈLE – Note J devinée quand un seul paramètre varie (pas un résultat de simulation)", color=ORANGE, fontweight="bold")
    fig.tight_layout()
    return _cadre(fig, ORANGE)


def fiabilite(J: pd.Series, cv: dict) -> plt.Figure:
    """Chaque simulation : sa vraie note, et celle que le métamodèle devine sans l'avoir vue."""
    fig, ax = plt.subplots(figsize=(8, 5.8))
    vrai, m, s = J.to_numpy(), cv["prediction"], cv["ecart_type"]
    devine, bas, haut = np.exp(m), np.exp(m - 2 * s), np.exp(m + 2 * s)
    ax.errorbar(vrai, devine, yerr=[devine - bas, haut - devine], fmt="o", ms=5, color=ORANGE, ecolor=ORANGE, elinewidth=1,
                alpha=0.75, zorder=2)
    for cas, x, y in zip(J.index, vrai, devine):
        ax.annotate(str(cas).replace("lot", "").replace("_c", "-").replace("-0", "-").replace("-0", "-"), (x, y),
                    xytext=(5, 4), textcoords="offset points", fontsize=7)
    lim = [min(vrai.min(), devine.min()) * 0.85, max(vrai.max(), devine.max()) * 1.15]
    ax.plot(lim, lim, "k--", lw=1, zorder=1)
    ax.set(xscale="log", yscale="log", xlim=lim, ylim=lim, xlabel="note J obtenue par la simulation",
           ylabel="note J devinée par le métamodèle, sans avoir vu cette simulation")
    for axe in (ax.xaxis, ax.yaxis):
        t = [v for v in (0.1, 0.2, 0.3, 0.5, 0.7, 1, 1.5, 2, 3, 5, 7, 10, 15, 20, 30, 50, 100, 200) if lim[0] <= v <= lim[1]]
        axe.set_ticks(t, [_virgule(v) for v in t])
        axe.set_minor_locator(plt.NullLocator())
    ax.text(0.02, 0.98, "Étiquettes : 1-4 = lot 1, n° 4\nPointillés : prédiction parfaite", transform=ax.transAxes, va="top", fontsize=9)
    ax.set_title("MÉTAMODÈLE – Est-il fiable ?", color=ORANGE, fontweight="bold")
    fig.tight_layout()
    return _cadre(fig, ORANGE)


def niveaux(comparaison: pd.DataFrame, titre: str) -> plt.Figure:
    """Niveaux simulés et mesurés, un graphique par marégraphe."""
    stations = list(dict.fromkeys(comparaison["station"]))
    lignes = int(np.ceil(len(stations) / 2))
    fig, axes = plt.subplots(lignes, 2, figsize=(12, 2.3 * lignes), sharex=True, squeeze=False)
    for ax, s in zip(axes.flat, stations):
        g = comparaison[comparaison["station"] == s]
        t = pd.to_datetime(g["t"])
        ax.plot(t, g["observe_mZH"], color="black", lw=1.2, label="mesuré")
        ax.plot(t, g["simule_mZH"], color=BLEU, lw=1.2, label="simulé")
        ax.set_title(s, fontsize=10)
        ax.set_ylabel("m ZH", fontsize=8)
        ax.tick_params(labelsize=8)
    for ax in list(axes.flat)[len(stations):]:
        ax.axis("off")
    axes[0, 0].legend(fontsize=8)
    axes[0, 0].xaxis.set_major_formatter(DateFormatter("%d/%m %H h"))
    fig.autofmt_xdate()
    fig.suptitle(f"RÉSULTATS – {titre}", color=BLEU, fontweight="bold")
    fig.tight_layout()
    return _cadre(fig, BLEU)


COULEURS_ZONES = ["#9AA0A6", "#4E79A7", "#59A14F", "#F1A340", "#E58FB0", "#6B6F73", "#CC3D77", "#8A2352", "#C4C7CA"]
NOMS_ZONES = ["Z1 – Mer et embouchure (fixe)", "Z2 – Gironde aval", "Z3 – Gironde moyenne", "Z4 – Gironde amont",
              "Z5 – Dordogne aval", "Z6 – Dordogne amont (fixe)", "Z7 – Garonne, Bec d'Ambès à Bordeaux",
              "Z8 – Garonne, amont de Bordeaux", "Z9 – Garonne lointaine (fixe)"]


def carte_zones(fichier, stations: dict) -> plt.Figure:
    """Les 9 zones de frottement d'EGIS sur le maillage du modèle, avec les marégraphes."""
    f = np.load(fichier)
    x, y, tri, zone = f["x"] / 1000, f["y"] / 1000, f["triangles"], f["zone"]
    fig, axes = plt.subplots(1, 2, figsize=(12.5, 8), gridspec_kw={"width_ratios": [1.25, 1]})
    # couleur d'un triangle : zone la plus fréquente de ses trois nœuds
    zt = np.where(zone[tri[:, 1]] == zone[tri[:, 2]], zone[tri[:, 1]], zone[tri[:, 0]])
    cadres = [(372, 432, 6434, 6516), (407, 471, 6387, 6446)]
    etiquettes = [{1: (377, 6496), 2: (404.5, 6489), 3: (413, 6466), 4: (418, 6449)},
                  {4: (421, 6443), 5: (437, 6428), 6: (460, 6424), 7: (414.8, 6417), 8: (438, 6402), 9: (451, 6394)}]
    for ax, (x0, x1, y0, y1), noms, titre in zip(axes, cadres, etiquettes,
                                               ["La Gironde, de l'embouchure au Bec d'Ambès", "La Garonne et la Dordogne"]):
        ax.tripcolor(x, y, tri, facecolors=zt.astype(float), cmap=ListedColormap(COULEURS_ZONES), vmin=0.5, vmax=9.5,
                     edgecolors="face", linewidth=0.8 if ax is axes[1] else 0.2, rasterized=True)
        for z, (a, b) in noms.items():
            ax.text(a, b, f"Z{z}", fontsize=14, fontweight="bold", ha="center", va="center",
                    color="#555" if z in (1, 6, 9) else COULEURS_ZONES[z - 1],
                    bbox={"fc": "white", "ec": COULEURS_ZONES[z - 1], "boxstyle": "round,pad=0.2", "lw": 1.5})
        for nom, s in stations.items():
            a, b = s["x"] / 1000, s["y"] / 1000
            if x0 < a < x1 and y0 < b < y1:
                ax.plot(a, b, "o", ms=6, color="black", mec="white", zorder=5)
                gauche = nom in ("Richard", "Lamena", "Pauillac", "Port-Bloc", "Fort-Médoc", "Bordeaux", "Le Marquis")
                ax.annotate(nom, (a, b), xytext=(-8 if gauche else 8, 0), textcoords="offset points", fontsize=9, va="center",
                            ha="right" if gauche else "left", zorder=6,
                            bbox={"fc": "white", "ec": "none", "alpha": 0.75, "pad": 0.8})
        ax.set(xlim=(x0, x1), ylim=(y0, y1), aspect="equal", title=titre)
        ax.set_xlabel("X, Lambert 93 (km)", fontsize=8)
        ax.tick_params(labelsize=8)
        ax.ticklabel_format(useOffset=False, style="plain")
    axes[0].set_ylabel("Y, Lambert 93 (km)", fontsize=8)
    pastilles = [Patch(color=c, label=n) for c, n in zip(COULEURS_ZONES, NOMS_ZONES)]
    pastilles.append(plt.Line2D([], [], marker="o", ls="", color="black", label="Marégraphe"))
    fig.legend(handles=pastilles, loc="lower center", ncol=4, fontsize=9, frameon=False)
    fig.suptitle("Où s'applique chaque rugosité : les 9 zones d'EGIS (Z5, Z7 et Z8 partagent la même valeur)", fontweight="bold")
    fig.tight_layout(rect=(0, 0.09, 1, 1))
    return fig
