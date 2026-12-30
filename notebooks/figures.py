"""Figures du notebook de calage. Chaque fonction trace une figure et la renvoie."""
from __future__ import annotations

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.stats import norm

BLEU, GRIS, VERT, ORANGE = "#4C72B0", "#B8B8B8", "#2CA02C", "#DD8452"


def _virgule(v: float) -> str:
    return f"{v:g}".replace(".", ",")


def repartition(plan: pd.DataFrame, params: list[dict], U: np.ndarray, vague: int) -> plt.Figure:
    """Place des simulations entre les bornes : lot courant en bleu, lots précédents en gris."""
    d, ici = len(params), (plan["vague"] == vague).to_numpy()
    fig, axes = plt.subplots(d, d, figsize=(1.75 * d, 1.75 * d), squeeze=False)
    for i in range(d):
        for j in range(d):
            ax = axes[i, j]
            if j > i:
                ax.axis("off")
                continue
            if i == j:
                ax.hist(U[ici, i], bins=np.linspace(0, 1, 11), color=BLEU, edgecolor="white")
                ax.set_title(params[i]["abrege"], fontsize=9, fontweight="bold")
                ax.yaxis.tick_right()
                ax.yaxis.get_major_locator().set_params(integer=True)
            else:
                ax.scatter(U[~ici, j], U[~ici, i], s=9, color=GRIS)
                ax.scatter(U[ici, j], U[ici, i], s=11, color=BLEU)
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
             "Diagonale : nombre de simulations du lot\ndans chaque dixième de la plage\n\n"
             "Autres cases : un point par simulation\n(bleu : ce lot ; gris : lots précédents)",
             fontsize=10, va="top")
    fig.suptitle(f"Où se placent les {ici.sum()} simulations du lot {vague + 1}", y=0.95)
    fig.subplots_adjust(wspace=0.15, hspace=0.15)
    return fig


def progression(J: pd.Series, vagues: pd.Series, detail: pd.DataFrame, noms_troncons: list[str]) -> plt.Figure:
    """À gauche, la note de chaque simulation dans l'ordre des lots ; à droite, l'aval contre l'amont."""
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2))
    x, y = np.arange(1, len(J) + 1), J.to_numpy()
    a.scatter(x, y, s=22, color=BLEU, label="une simulation", zorder=3)
    a.step(x, np.minimum.accumulate(y), where="post", color=ORANGE, label="meilleure note obtenue")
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
    fig.suptitle("Les notes des simulations")
    fig.tight_layout()
    return fig


def fiabilite(y: np.ndarray, cv: dict) -> plt.Figure:
    """Validation croisée du métamodèle."""
    fig, ax = plt.subplots(1, 2, figsize=(11, 4))
    ax[0].errorbar(y, cv["prediction"], yerr=2 * cv["ecart_type"], fmt="o", ms=4, alpha=0.6, color=BLEU)
    lim = [min(y.min(), cv["prediction"].min()), max(y.max(), cv["prediction"].max())]
    ax[0].plot(lim, lim, "k--", lw=1)
    ax[0].set(xlabel="log(J) obtenu par la simulation", ylabel="log(J) prédit sans cette simulation",
              title="Prédictions (barres : ± 2 écarts types)")
    ax[1].hist(cv["residus_normalises"], bins=15, density=True, alpha=0.7, color=BLEU)
    z = np.linspace(-4, 4, 200)
    ax[1].plot(z, norm.pdf(z), "k")
    ax[1].set(xlabel="résidu normalisé", title="Résidus, comparés à la loi normale")
    fig.suptitle("Fiabilité du métamodèle")
    fig.tight_layout()
    return fig


def niveaux(comparaison: pd.DataFrame, titre: str) -> plt.Figure:
    """Niveaux simulés et mesurés, un graphique par marégraphe."""
    stations = list(dict.fromkeys(comparaison["station"]))
    lignes = int(np.ceil(len(stations) / 2))
    fig, axes = plt.subplots(lignes, 2, figsize=(12, 2.3 * lignes), sharex=True, squeeze=False)
    for ax, s in zip(axes.flat, stations):
        g = comparaison[comparaison["station"] == s]
        t = pd.to_datetime(g["t"])
        ax.plot(t, g["observe_mZH"], color="black", lw=1.2, label="mesuré")
        ax.plot(t, g["simule_mZH"], color=ORANGE, lw=1.2, label="simulé")
        ax.set_title(s, fontsize=10)
        ax.set_ylabel("m ZH", fontsize=8)
        ax.tick_params(labelsize=8)
    for ax in list(axes.flat)[len(stations):]:
        ax.axis("off")
    axes[0, 0].legend(fontsize=8)
    fig.autofmt_xdate()
    fig.suptitle(titre)
    fig.tight_layout()
    return fig
