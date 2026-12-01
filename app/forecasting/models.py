"""Forecasting candidates.

* ``seasonal_naive``  same weekday last week. The baseline everything must beat.
* ``weekday_avg``     average of the last 4 same weekdays, the usual restaurant rule of thumb.
* ``gbm``             one gradient-boosted tree model shared by all menu items
                      (scikit-learn HistGradientBoosting, the LightGBM algorithm),
                      Poisson loss for count data, trained on item-relative targets
                      so busy and slow items share what they learn about weekdays,
                      holidays, seasons and trends.
* ``ensemble``        mean of ``gbm`` and ``weekday_avg``.

The service backtests all of them on your own history and uses whichever is
most accurate, so a simple method wins if the data says it should.
"""

from __future__ import annotations

import os

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from .features import CATEGORICAL, FEATURES, FeatureStore

CANDIDATES = ["seasonal_naive", "weekday_avg", "gbm", "ensemble"]

DESCRIPTIONS = {
    "seasonal_naive": "Same weekday last week",
    "weekday_avg": "Average of the last 4 same weekdays",
    "gbm": "Gradient-boosted trees (global, Poisson)",
    "ensemble": "Average of gradient-boosted trees and 4-week weekday average",
}


THREADS = max(1, min(6, os.cpu_count() or 1))  # more threads than this is slower on small data


class GBMForecaster:
    def __init__(self, max_iter: int = 200, seed: int = 0):
        self.model = HistGradientBoostingRegressor(
            loss="poisson",
            learning_rate=0.08,
            max_iter=max_iter,
            max_leaf_nodes=31,
            min_samples_leaf=40,
            l2_regularization=1.0,
            categorical_features=[FEATURES.index(c) for c in CATEGORICAL],
            early_stopping=False,
            random_state=seed,
        )
        self.blank: np.ndarray | None = None

    def _matrix(self, X: pd.DataFrame) -> np.ndarray:
        a = X.to_numpy(dtype=float, copy=True)
        a[:, self.blank] = 0.0  # e.g. "same time last year" when there is < 1 year of data
        return a

    def fit(self, X: pd.DataFrame, meta: pd.DataFrame) -> "GBMForecaster":
        self.blank = np.isnan(X.to_numpy(dtype=float)).all(axis=0)
        # Poisson on y/scale weighted by scale == Poisson on y with a log(scale) offset.
        with threadpool_limits(THREADS):
            self.model.fit(self._matrix(X), meta["y"].to_numpy() / meta["scale"].to_numpy(), sample_weight=meta["scale"].to_numpy())
        return self

    def predict(self, X: pd.DataFrame, meta: pd.DataFrame) -> np.ndarray:
        with threadpool_limits(THREADS):
            return self.model.predict(self._matrix(X)) * meta["scale"].to_numpy()


def predict_all(
    fs: FeatureStore, X_train: pd.DataFrame, m_train: pd.DataFrame, X: pd.DataFrame, meta: pd.DataFrame,
    candidates: list[str] = CANDIDATES,
) -> dict[str, np.ndarray]:
    out: dict[str, np.ndarray] = {}
    if "seasonal_naive" in candidates:
        out["seasonal_naive"] = fs.seasonal_naive(meta)
    if "weekday_avg" in candidates or "ensemble" in candidates:
        out["weekday_avg"] = fs.weekday_mean(meta)
    if "gbm" in candidates or "ensemble" in candidates:
        out["gbm"] = GBMForecaster().fit(X_train, m_train).predict(X, meta)
    if "ensemble" in candidates:
        out["ensemble"] = 0.5 * (out["gbm"] + out["weekday_avg"])
    return {k: np.maximum(v, 0.0) for k, v in out.items() if k in candidates}


def metrics(y: np.ndarray, p: np.ndarray, naive_mae: float | None = None) -> dict[str, float]:
    err = p - y
    total = float(np.sum(y))
    mae = float(np.mean(np.abs(err)))
    out = {
        "wape": float(np.sum(np.abs(err)) / total) if total else float("nan"),
        "bias": float(np.sum(err) / total) if total else float("nan"),
        "mae": mae,
        "rmse": float(np.sqrt(np.mean(err**2))),
        "n": int(len(y)),
    }
    if naive_mae:
        out["mase"] = mae / naive_mae
    return out
