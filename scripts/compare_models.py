"""Head-to-head forecast benchmark, including the old Random Forest setup.

    python -m scripts.compare_models                 # uses data/reports (or demo data)
    python -m scripts.compare_models --folds 8 --json results.json

Every method is scored on exactly the same rolling-origin backtest: train on
data up to a cutoff, forecast the next 14 days, compare with actual sales on
open days (zero-sale days count). Methods:

  legacy_rf       the original approach: per-item RandomForest, rolling means that
                  include the target day, random train/test split, and the same
                  frozen features for every future day
  holt_winters    classic exponential smoothing with weekly seasonality (statsmodels, optional)
  seasonal_naive / weekday_avg / gbm / ensemble   the candidates the app chooses from

It also prints the R² the old code would have reported (random split, leaky
features) next to the R² it actually achieves on future days.
"""

from __future__ import annotations

import argparse
import json
import time
import warnings
from datetime import timedelta

import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import r2_score
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import StandardScaler

from app.config import settings
from app.data.aliases import Aliases
from app.data.sales import SalesData
from app.data.sources import load_folder
from app.forecasting.features import FeatureStore
from app.forecasting.models import CANDIDATES, metrics, predict_all
from app.state import AppState

LEGACY_FEATURES = ["day_of_week", "month", "is_weekend", "qty_7day_avg", "qty_30day_avg", "qty_prev_day", "qty_prev_week"]


# --------------------------------------------------------------------------- legacy RF (faithful copy)
def _legacy_features(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["day_of_week"] = df["date"].dt.day_of_week
    df["month"] = df["date"].dt.month
    df["is_weekend"] = df["date"].dt.day_of_week.isin([5, 6]).astype(int)
    g = df.groupby("item_name")["quantity"]
    df["qty_7day_avg"] = g.transform(lambda x: x.rolling(window=7, min_periods=1).mean())   # includes the target day
    df["qty_30day_avg"] = g.transform(lambda x: x.rolling(window=30, min_periods=1).mean())
    df["qty_prev_day"] = g.shift(1)
    df["qty_prev_week"] = g.shift(7)  # 7 *rows* back, not 7 days
    return df.fillna({"qty_prev_day": 0, "qty_prev_week": 0, "qty_7day_avg": 0, "qty_30day_avg": 0})


def legacy_rf(long: pd.DataFrame, cutoff: pd.Timestamp, horizon: int, items: list[str]) -> tuple[dict, dict]:
    """Train on rows <= cutoff exactly like the old InventoryPredictor; return (predictions, claimed R²)."""
    df = long[long["date"] <= cutoff].rename(columns={"item": "item_name", "qty": "quantity"}).sort_values(["item_name", "date"])
    df = _legacy_features(df)
    preds, claimed = {}, {}
    for item in items:
        part = df[df["item_name"] == item]
        if len(part) < 10:
            continue
        X, y = part[LEGACY_FEATURES], part["quantity"]
        X_tr, X_te, y_tr, y_te = train_test_split(X, y, test_size=0.2, random_state=42)
        scaler = StandardScaler().fit(X_tr)
        model = RandomForestRegressor(n_estimators=100, random_state=42, n_jobs=-1).fit(scaler.transform(X_tr), y_tr)
        claimed[item] = model.score(scaler.transform(X_te), y_te)
        q = part["quantity"]
        for i in range(horizon):
            d = cutoff + timedelta(days=i + 1)
            row = pd.DataFrame({
                "day_of_week": [d.day_of_week], "month": [d.month], "is_weekend": [int(d.day_of_week in (5, 6))],
                "qty_7day_avg": [q.tail(7).mean()], "qty_30day_avg": [q.tail(30).mean()],
                "qty_prev_day": [q.iloc[-1]], "qty_prev_week": [q.iloc[-7] if len(q) > 7 else 0],
            })
            preds[(item, d)] = max(0, round(model.predict(scaler.transform(row))[0]))
    return preds, claimed


# --------------------------------------------------------------------------- Holt-Winters (optional)
def holt_winters(fs: FeatureStore, t0: int, horizon: int, n: int) -> np.ndarray | None:
    try:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing
    except ImportError:
        return None
    y = pd.Series(fs.Y[: t0 + 1, n]).iloc[-365:]
    y = y.fillna(y.groupby(np.arange(len(y)) % 7).transform("mean")).fillna(0.0)
    if (y > 0).sum() < 21:
        return np.full(horizon, float(y.mean()))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = ExponentialSmoothing(y.to_numpy(), trend="add", damped_trend=True, seasonal="add", seasonal_periods=7,
                                   initialization_method="estimated").fit()
    return np.maximum(fit.forecast(horizon), 0.0)


# --------------------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--folds", type=int, default=settings.backtest_folds)
    ap.add_argument("--horizon", type=int, default=settings.horizon_days)
    ap.add_argument("--json", help="also write results to this file")
    args = ap.parse_args()

    state = AppState(settings)
    state.load(train=False)
    sd: SalesData = state.sd
    if sd.empty:
        raise SystemExit("No data found.")
    print(f"Data: {sd.source}  ({sd.start} to {sd.end}, {len(sd.items)} items{', DEMO DATA' if sd.demo else ''})")

    H = args.horizon
    fs = FeatureStore(sd, H, settings.holiday_country, settings.holiday_subdiv)
    T = len(fs.dates)
    X_all, M_all = fs.rows(np.arange(T - 1))
    keep = ~np.isnan(M_all["y"].to_numpy())
    X_all, M_all = X_all[keep].reset_index(drop=True), M_all[keep].reset_index(drop=True)

    step = H + 1 if H % 7 == 0 else H
    origins = [T - 1 - H - k * step for k in range(args.folds)][::-1]
    methods = ["legacy_rf", "holt_winters"] + CANDIDATES
    preds = {m: [] for m in methods}
    ys, items_n, claimed_all, timings = [], [], [], {m: 0.0 for m in methods}
    for k, t0 in enumerate(origins, 1):
        cutoff = fs.dates[t0]
        X_te, m_te = fs.rows(np.array([t0]))
        ok = ~np.isnan(m_te["y"].to_numpy())
        X_te, m_te = X_te[ok], m_te[ok]
        train = (M_all["d"] <= t0).to_numpy()
        t = time.time()
        p = predict_all(fs, X_all[train], M_all[train], X_te, m_te, CANDIDATES)
        timings["gbm"] += time.time() - t
        for c in CANDIDATES:
            preds[c].append(p[c])

        t = time.time()
        legacy, claimed = legacy_rf(sd.long, cutoff, H, fs.items)
        timings["legacy_rf"] += time.time() - t
        claimed_all.append(np.mean(list(claimed.values())))
        dates = fs.all_dates[m_te["d"].to_numpy()]
        # Items the old code skipped (<10 rows) fall back to the weekday average so every method scores the same rows.
        preds["legacy_rf"].append(np.array([legacy.get((fs.items[n], d), w) for n, d, w in zip(m_te["n"], dates, p["weekday_avg"])]))

        t = time.time()
        hw = np.empty(len(m_te))
        for n in np.unique(m_te["n"]):
            sel = (m_te["n"] == n).to_numpy()
            f = holt_winters(fs, t0, H, n)
            hw[sel] = np.nan if f is None else f[m_te["h"].to_numpy()[sel] - 1]
        timings["holt_winters"] += time.time() - t
        preds["holt_winters"].append(hw)
        ys.append(m_te["y"].to_numpy())
        items_n.append(m_te["n"].to_numpy())
        print(f"  fold {k}/{len(origins)}: forecast {fs.dates[t0 + 1].date()} to {fs.all_dates[t0 + H].date()}")

    y = np.concatenate(ys)
    item_of = np.concatenate(items_n)

    def item_r2(p: np.ndarray) -> float:
        """R² per item, averaged, the same way the old code reported it."""
        scores = [r2_score(y[item_of == n], p[item_of == n]) for n in np.unique(item_of) if (item_of == n).sum() >= 10]
        return float(np.mean(scores))
    naive_mae = float(np.mean(np.abs(np.concatenate(preds["seasonal_naive"]) - y)))
    rows = []
    for m in methods:
        p = np.concatenate(preds[m])
        if np.isnan(p).all():
            continue
        r = metrics(y, p, naive_mae)
        r["r2"] = item_r2(p)
        r["method"] = m
        r["seconds"] = round(timings.get(m, 0.0), 1)
        rows.append(r)
    rows.sort(key=lambda r: r["wape"])

    print(f"\nBacktest: {len(origins)} folds x {H} days, {len(y)} item-days scored\n")
    print(f"{'method':16s} {'WAPE':>7s} {'bias':>7s} {'MAE':>6s} {'MASE':>6s} {'item R²':>8s}")
    for r in rows:
        print(f"{r['method']:16s} {r['wape']:7.1%} {r['bias']:+7.1%} {r['mae']:6.2f} {r['mase']:6.2f} {r['r2']:8.2f}")
    legacy = next(r for r in rows if r["method"] == "legacy_rf")
    best = rows[0]
    print(f"\nOld RF: average item R² it reported (shuffled split) = {np.mean(claimed_all):.2f}; on real future days = {legacy['r2']:.2f}")
    print(f"Best: {best['method']}, {1 - best['wape'] / legacy['wape']:.0%} lower error than the old RF.")
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"rows": rows, "legacy_claimed_r2": float(np.mean(claimed_all)), "folds": len(origins), "horizon": H,
                       "demo": sd.demo, "data": [str(sd.start), str(sd.end)]}, fh, indent=2)


if __name__ == "__main__":
    main()
