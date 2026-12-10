"""Krigeage du critère de calage et validation croisée.

Le métamodèle porte sur y = log(J), en fonction des paramètres actifs ramenés dans [0, 1]
(bornes de la fiche des paramètres). Deux moteurs, même interface :
  - « openturns » (référence, méthode EDF) : covariance de Matérn 5/2 anisotrope,
    tendance constante, portées estimées par maximum de vraisemblance ;
  - « sklearn » (secours, pour les essais là où OpenTURNS n'est pas installé).

Usage :
    km = ajuster(U, y, moteur="openturns")   # U : (n, d) dans [0, 1], y : (n,)
    moyenne, ecart_type = km.predire(U_nouveaux)
    km.portees                                # une portée par paramètre (dans [0, 1])
    cv = validation_croisee(U, y, moteur="openturns")   # Q², résidus normalisés

Les bornes des portées et le nombre de départs de l'optimisation (OpenTURNS) ont les
valeurs par défaut ci-dessous ; on peut les changer à l'appel (portee_min=, portee_max=,
n_departs=), ce que fait la boucle EGO à partir de config/calage.yaml.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
from scipy.stats import qmc

PORTEE_MIN, PORTEE_MAX = 0.02, 20.0   # bornes des portées, paramètres dans [0, 1]
N_DEPARTS = 20                        # départs de l'optimisation des portées (OpenTURNS)


@dataclass
class Krigeage:
    moteur: str
    predire: Callable[[np.ndarray], tuple[np.ndarray, np.ndarray]]
    portees: np.ndarray
    ecart_type_processus: float
    _brut: object = None


# ---------------------------------------------------------------------------
# Moteur OpenTURNS
# ---------------------------------------------------------------------------
def _ajuster_openturns(U: np.ndarray, y: np.ndarray, portees_fixees=None,
                       sigma_fixe=None, portee_min=PORTEE_MIN, portee_max=PORTEE_MAX,
                       n_departs=N_DEPARTS) -> Krigeage:
    import openturns as ot

    n, d = U.shape
    X = ot.Sample(U)
    Y = ot.Sample(y.reshape(-1, 1))
    base = ot.ConstantBasisFactory(d).build()
    cov = ot.MaternModel([0.3] * d, [float(np.std(y)) or 1.0], 2.5)
    optimiser = portees_fixees is None
    if not optimiser:
        cov.setScale(list(portees_fixees))
        cov.setAmplitude([sigma_fixe])
    bornes = ot.Interval([portee_min] * d, [portee_max] * d)
    # Vraisemblance multimodale : un seul départ (portées à 0,3) reste souvent bloqué près
    # du point de départ. On lance l'optimiseur depuis plusieurs jeux de portées tirés en
    # hypercube latin, sur une échelle logarithmique entre les bornes.
    departs = np.exp(np.log(portee_min) + qmc.LatinHypercube(d=d, seed=0).random(n_departs)
                     * (np.log(portee_max) - np.log(portee_min)))
    multi = ot.MultiStart(ot.TNC(), ot.Sample(departs))

    if hasattr(ot, "GaussianProcessFitter"):          # OpenTURNS >= 1.24
        fitter = ot.GaussianProcessFitter(X, Y, cov, base)
        fitter.setOptimizationBounds(bornes)
        fitter.setOptimizeParameters(optimiser)
        if optimiser:
            fitter.setOptimizationAlgorithm(multi)
        fitter.run()
        gpr = ot.GaussianProcessRegression(fitter.getResult())
        gpr.run()
        res = gpr.getResult()
        cond = ot.GaussianProcessConditionalCovariance(res)

        def variance(Xn):
            return np.array(cond.getConditionalMarginalVariance(ot.Sample(Xn))).ravel()
    else:                                              # API historique
        algo = ot.KrigingAlgorithm(X, Y, cov, base)
        algo.setOptimizationBounds(bornes)
        algo.setOptimizeParameters(optimiser)
        if optimiser:
            algo.setOptimizationAlgorithm(multi)
        algo.run()
        res = algo.getResult()

        def variance(Xn):
            return np.array(res.getConditionalMarginalVariance(ot.Sample(Xn))).ravel()

    meta = res.getMetaModel()
    cov_finale = res.getCovarianceModel()

    def predire(Un):
        Un = np.atleast_2d(Un)
        m = np.array(meta(ot.Sample(Un))).ravel()
        v = np.clip(variance(Un), 0.0, None)
        return m, np.sqrt(v)

    return Krigeage("openturns", predire, np.array(cov_finale.getScale()),
                    float(cov_finale.getAmplitude()[0]), res)


# ---------------------------------------------------------------------------
# Moteur scikit-learn (secours)
# ---------------------------------------------------------------------------
def _ajuster_sklearn(U: np.ndarray, y: np.ndarray, portees_fixees=None,
                     sigma_fixe=None, portee_min=PORTEE_MIN, portee_max=PORTEE_MAX,
                     n_departs=N_DEPARTS) -> Krigeage:
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern

    d = U.shape[1]
    if portees_fixees is None:
        noyau = ConstantKernel(np.var(y) or 1.0, (1e-4, 1e4)) * Matern(
            length_scale=[0.3] * d, length_scale_bounds=(portee_min, portee_max), nu=2.5)
        gp = GaussianProcessRegressor(noyau, normalize_y=False, alpha=1e-8,
                                      n_restarts_optimizer=5, random_state=0)
    else:
        noyau = ConstantKernel(sigma_fixe ** 2, "fixed") * Matern(
            length_scale=list(portees_fixees), length_scale_bounds="fixed", nu=2.5)
        gp = GaussianProcessRegressor(noyau, alpha=1e-8, optimizer=None)
    # tendance constante : on centre y
    moy = float(np.mean(y))
    gp.fit(U, y - moy)
    k = gp.kernel_

    def predire(Un):
        m, s = gp.predict(np.atleast_2d(Un), return_std=True)
        return m + moy, s

    return Krigeage("sklearn", predire, np.atleast_1d(k.k2.length_scale).astype(float),
                    float(np.sqrt(k.k1.constant_value)), gp)


def ajuster(U: np.ndarray, y: np.ndarray, moteur: str = "openturns", **kw) -> Krigeage:
    U, y = np.asarray(U, float), np.asarray(y, float).ravel()
    if moteur == "openturns":
        return _ajuster_openturns(U, y, **kw)
    if moteur == "sklearn":
        return _ajuster_sklearn(U, y, **kw)
    raise ValueError(f"moteur inconnu : {moteur}")


# ---------------------------------------------------------------------------
# Validation croisée
# ---------------------------------------------------------------------------
def validation_croisee(U: np.ndarray, y: np.ndarray, moteur: str = "openturns", **kw) -> dict:
    """Validation croisée « un cas retiré à la fois ».

    Les portées sont estimées une fois sur tous les cas, puis gardées fixes pour chaque
    retrait (pratique courante, et beaucoup plus rapide).
    Retourne Q², les prédictions, et les résidus normalisés (y - ŷ) / σ̂ : s'ils suivent
    à peu près une loi normale centrée réduite, l'incertitude du krigeage est fiable.
    """
    U, y = np.asarray(U, float), np.asarray(y, float).ravel()
    complet = ajuster(U, y, moteur, **kw)
    n = len(y)
    pred, sig = np.empty(n), np.empty(n)
    for i in range(n):
        garde = np.arange(n) != i
        km = ajuster(U[garde], y[garde], moteur, portees_fixees=complet.portees,
                     sigma_fixe=complet.ecart_type_processus, **kw)
        m, s = km.predire(U[i:i + 1])
        pred[i], sig[i] = m[0], max(s[0], 1e-12)
    q2 = 1.0 - np.sum((y - pred) ** 2) / np.sum((y - y.mean()) ** 2)
    res_norm = (y - pred) / sig
    return {"q2": float(q2), "prediction": pred, "ecart_type": sig,
            "residus_normalises": res_norm,
            "part_residus_hors_2sigma": float(np.mean(np.abs(res_norm) > 2)),
            "krigeage": complet}
