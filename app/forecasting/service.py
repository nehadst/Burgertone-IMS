"""Backtest every candidate, keep the most accurate one, forecast the next days.

Backtesting is rolling-origin: pretend it is N weeks ago, train only on data up
to then, forecast the following ``horizon`` days, compare with what actually
sold, and repeat for several start points. The reported accuracy is therefore
what you would have got using the model for real, unlike the old R² which was
computed on randomly shuffled rows (and in the dashboard was ``Math.random()``).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from ..data.sales import SalesData
from .features import FeatureStore
from .models import CANDIDATES, DESCRIPTIONS, GBMForecaster, metrics, predict_all

log = logging.getLogger(__name__)

MIN_DAYS_FOR_GBM = 120
POOL_MIN_RESIDUALS = 40


@dataclass
class ForecastResult:
    model: str
    forecast: pd.DataFrame  # item, date, h, qty, lo, hi, sigma
    backtest: dict
    trained_at: datetime
    seconds: float
    item_backtests: dict[str, pd.DataFrame] = field(default_factory=dict)


def _z(y: np.ndarray, p: np.ndarray) -> np.ndarray:
    return (y - p) / np.sqrt(np.maximum(p, 0.5))


class ForecastService:
    def __init__(self, sd: SalesData, horizon: int = 14, folds: int = 6, country: str = "CA", subdiv: str | None = "ON"):
        self.sd = sd
        self.horizon = horizon
        self.folds = folds
        self.country = country
        self.subdiv = subdiv

    # ------------------------------------------------------------------ main
    def run(self) -> ForecastResult:
        started = time.time()
        sd, H = self.sd, self.horizon
        fs = FeatureStore(sd, H, self.country, self.subdiv)
        T = len(fs.dates)
        candidates = list(CANDIDATES) if len(sd.open_days) >= MIN_DAYS_FOR_GBM else ["seasonal_naive", "weekday_avg"]

        X_all, M_all = fs.rows(np.arange(T - 1))
        keep = ~np.isnan(M_all["y"].to_numpy())
        X_all, M_all = X_all[keep].reset_index(drop=True), M_all[keep].reset_index(drop=True)

        backtest, preds, test_meta = self._backtest(fs, X_all, M_all, candidates)
        if backtest["candidates"]:
            chosen = min(backtest["candidates"], key=lambda c: backtest["candidates"][c]["wape"])
        else:
            chosen = "weekday_avg"
        backtest["chosen"] = chosen

        # Residual spread per item from the chosen model's backtest -> prediction intervals.
        spread = self._residual_spread(test_meta, preds.get(chosen))
        backtest["items"] = self._item_metrics(test_meta, preds, chosen)

        forecast = self._final_forecast(fs, X_all, M_all, chosen, spread)
        item_bt = self._item_backtest_series(fs, test_meta, preds, chosen)
        secs = time.time() - started
        log.info("forecast ready: model=%s wape=%s in %.1fs", chosen, backtest["candidates"].get(chosen, {}).get("wape"), secs)
        return ForecastResult(chosen, forecast, backtest, datetime.now(), secs, item_bt)

    # ------------------------------------------------------------------ backtest
    def _backtest(self, fs: FeatureStore, X_all, M_all, candidates):
        T, H = len(fs.dates), self.horizon
        # Space folds H+1 days apart when H is a whole number of weeks, so each
        # fold starts on a different weekday ("1 day ahead" isn't always a Monday).
        step = H + 1 if H % 7 == 0 else H
        n_folds = max(0, min(self.folds, (T - 90) // step))
        origins = [T - 1 - H - k * step for k in range(n_folds)][::-1]
        tests, pred_parts = [], {c: [] for c in candidates}
        for t0 in origins:
            X_test, m_test = fs.rows(np.array([t0]))
            ok = ~np.isnan(m_test["y"].to_numpy())
            X_test, m_test = X_test[ok], m_test[ok]
            if m_test.empty:
                continue
            train = (M_all["d"] <= t0).to_numpy()
            p = predict_all(fs, X_all[train], M_all[train], X_test, m_test, candidates)
            tests.append(m_test.assign(fold=t0))
            for c in candidates:
                pred_parts[c].append(p[c])
        if not tests:
            return {"candidates": {}, "folds": 0, "horizon": H, "start": None, "end": None}, {}, pd.DataFrame()

        test_meta = pd.concat(tests, ignore_index=True)
        preds = {c: np.concatenate(v) for c, v in pred_parts.items()}
        y = test_meta["y"].to_numpy()
        naive_mae = float(np.mean(np.abs(preds["seasonal_naive"] - y))) if "seasonal_naive" in preds else None
        cands = {}
        for c in candidates:
            m = metrics(y, preds[c], naive_mae)
            m["description"] = DESCRIPTIONS[c]
            if naive_mae:
                m["skill_vs_naive"] = 1 - m["mae"] / naive_mae
            by_h = {}
            for h in (1, 7, H):
                sel = (test_meta["h"] == h).to_numpy()
                if sel.any():
                    by_h[str(h)] = metrics(y[sel], preds[c][sel])["wape"]
            m["wape_by_horizon"] = by_h
            cands[c] = m
        dates = fs.dates
        return (
            {
                "candidates": cands,
                "folds": len(tests),
                "horizon": H,
                "start": str(dates[origins[0] + 1].date()),
                "end": str(dates[min(origins[-1] + H, T - 1)].date()),
            },
            preds,
            test_meta,
        )

    def _residual_spread(self, test_meta: pd.DataFrame, pred: np.ndarray | None) -> pd.DataFrame:
        n_items = len(self.sd.items)
        pooled = {"q10": -1.28, "q90": 1.28, "std": 1.0}
        if pred is not None and len(pred) >= POOL_MIN_RESIDUALS:
            z = _z(test_meta["y"].to_numpy(), pred)
            pooled = {"q10": float(np.quantile(z, 0.1)), "q90": float(np.quantile(z, 0.9)), "std": float(np.std(z))}
        rows = []
        for n in range(n_items):
            row = dict(pooled)
            if pred is not None:
                sel = (test_meta["n"] == n).to_numpy()
                if sel.sum() >= POOL_MIN_RESIDUALS:
                    z = _z(test_meta["y"].to_numpy()[sel], pred[sel])
                    row = {"q10": float(np.quantile(z, 0.1)), "q90": float(np.quantile(z, 0.9)), "std": float(np.std(z))}
            rows.append(row)
        return pd.DataFrame(rows)

    def _item_metrics(self, test_meta, preds, chosen) -> dict[str, dict]:
        out = {}
        if test_meta.empty:
            return out
        y = test_meta["y"].to_numpy()
        for n, item in enumerate(self.sd.items):
            sel = (test_meta["n"] == n).to_numpy()
            if not sel.any():
                continue
            m = metrics(y[sel], preds[chosen][sel])
            if "seasonal_naive" in preds:
                m["naive_wape"] = metrics(y[sel], preds["seasonal_naive"][sel])["wape"]
            out[item] = m
        return out

    def _item_backtest_series(self, fs, test_meta, preds, chosen) -> dict[str, pd.DataFrame]:
        out = {}
        if test_meta.empty:
            return out
        df = test_meta.assign(pred=preds[chosen], date=fs.all_dates[test_meta["d"].to_numpy()])
        for n, item in enumerate(self.sd.items):
            part = df[df["n"] == n]
            if not part.empty:
                out[item] = part[["date", "y", "pred"]].sort_values("date").reset_index(drop=True)
        return out

    # ------------------------------------------------------------------ forecast
    def _final_forecast(self, fs: FeatureStore, X_all, M_all, chosen: str, spread: pd.DataFrame) -> pd.DataFrame:
        T, H = len(fs.dates), self.horizon
        active = [fs.items.index(i) for i in self.sd.active_items]
        X_f, m_f = fs.rows(np.array([T - 1]), items=np.array(active, dtype=int))
        if chosen in ("gbm", "ensemble") and not X_f.empty:
            gbm = GBMForecaster().fit(X_all, M_all).predict(X_f, m_f)
        else:
            gbm = None
        if chosen == "seasonal_naive":
            qty = fs.seasonal_naive(m_f)
        elif chosen == "weekday_avg":
            qty = fs.weekday_mean(m_f)
        elif chosen == "gbm":
            qty = gbm
        else:
            qty = 0.5 * (gbm + fs.weekday_mean(m_f))
        qty = np.maximum(np.asarray(qty, dtype=float), 0.0)
        out = m_f[["n", "h", "d"]].assign(qty=qty)

        # Brand-new items without enough history: flat average of what we have.
        have = set(out["n"])
        extra = []
        for n in active:
            if n in have:
                continue
            obs = fs.Y[:, n][~np.isnan(fs.Y[:, n])]
            level = float(obs[-28:].mean()) if len(obs) else 0.0
            for h in range(1, H + 1):
                extra.append({"n": n, "h": h, "d": T - 1 + h, "qty": level})
        if extra:
            out = pd.concat([out, pd.DataFrame(extra)], ignore_index=True)

        out["date"] = fs.all_dates[out["d"].to_numpy()]
        closed = out["date"].map(lambda d: self.expected_closed(fs, d)).to_numpy()
        out.loc[closed, "qty"] = 0.0
        sp = spread.iloc[out["n"].to_numpy()].reset_index(drop=True)
        root = np.sqrt(np.maximum(out["qty"].to_numpy(), 0.5))
        out["lo"] = np.where(closed, 0.0, np.maximum(0.0, out["qty"] + sp["q10"].to_numpy() * root))
        out["hi"] = np.where(closed, 0.0, np.maximum(out["qty"], out["qty"] + sp["q90"].to_numpy() * root))
        out["sigma"] = np.where(closed, 0.0, sp["std"].to_numpy() * root)
        out["item"] = [fs.items[n] for n in out["n"]]
        out["closed"] = closed
        return out[["item", "date", "h", "qty", "lo", "hi", "sigma", "closed"]].sort_values(["item", "date"]).reset_index(drop=True)

    def expected_closed(self, fs: FeatureStore, day: pd.Timestamp) -> bool:
        status = self.sd.calendar["status"]
        # Regularly closed weekday (e.g. closed Mondays): closed on 6+ of the last 8.
        same = status[status.index.day_of_week == day.day_of_week].iloc[-8:]
        if len(same) >= 4 and (same == "closed").sum() >= 0.75 * len(same):
            return True
        # Holidays you closed for last time they came round (e.g. Christmas).
        name = fs.holidays.get(day)
        fixed = (day.month, day.day) in {(12, 25), (1, 1)}
        if name or fixed:
            for years_back in (1, 2):
                prev = day - pd.DateOffset(years=years_back)
                if name:
                    matches = [d for d, nm in fs.holidays.items() if nm == name and abs((d - prev).days) <= 7]
                    prev = matches[0] if matches else prev
                if prev in status.index and status[prev] != "missing":
                    return status[prev] == "closed"
        return False
