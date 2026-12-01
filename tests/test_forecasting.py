import numpy as np
import pandas as pd
import pytest

from app.forecasting.features import FeatureStore
from app.forecasting.models import GBMForecaster


def test_features_do_not_use_the_target_day(demo_sales):
    """Changing sales on or after the target day must not change that row's features."""
    fs = FeatureStore(demo_sales, horizon=14)
    t = len(fs.dates) - 30
    X1, m1 = fs.rows(np.array([t]))

    tampered = demo_sales.qty.copy()
    tampered.iloc[t + 1 :] = tampered.iloc[t + 1 :] * 10 + 5
    original = demo_sales.qty
    demo_sales.qty = tampered
    try:
        X2, m2 = FeatureStore(demo_sales, horizon=14).rows(np.array([t]))
    finally:
        demo_sales.qty = original
    pd.testing.assert_frame_equal(X1.reset_index(drop=True), X2.reset_index(drop=True))
    assert not np.allclose(m1["y"].to_numpy(), m2["y"].to_numpy(), equal_nan=True)  # targets did change


def test_gbm_handles_under_a_year_of_history(demo_sales):
    """'Same time last year' is all-NaN with short history; that used to crash scikit-learn."""
    fs = FeatureStore(demo_sales, horizon=7)
    X, m = fs.rows(np.arange(20, 200))
    keep = ~np.isnan(m["y"].to_numpy())
    X, m = X[keep], m[keep]
    assert X["ly_ratio"].isna().all()
    p = GBMForecaster(max_iter=20).fit(X, m).predict(X, m)
    assert np.isfinite(p).all() and (p >= 0).all()


def test_backtest_picks_best_and_beats_naive(forecast_result):
    bt = forecast_result.backtest
    cands = bt["candidates"]
    assert forecast_result.model == min(cands, key=lambda c: cands[c]["wape"])
    assert cands[forecast_result.model]["wape"] < cands["seasonal_naive"]["wape"]
    assert bt["folds"] == 3


def test_forecast_shape_and_intervals(forecast_result, demo_sales):
    f = forecast_result.forecast
    assert set(f["item"]) == set(demo_sales.active_items)
    assert f.groupby("item")["h"].apply(lambda s: sorted(s) == list(range(1, 15))).all()
    assert (f["lo"] <= f["qty"] + 1e-9).all() and (f["qty"] <= f["hi"] + 1e-9).all()
    assert (f["qty"] >= 0).all()
    assert f["date"].min() == pd.Timestamp(demo_sales.end) + pd.Timedelta(days=1)


def test_weekend_forecast_higher_than_weekday(forecast_result):
    f = forecast_result.forecast
    totals = f.groupby("date")["qty"].sum()
    by_dow = totals.groupby(totals.index.day_of_week).mean()
    assert by_dow[[4, 5]].mean() > by_dow[[0, 1]].mean() * 1.4  # Fri/Sat vs Mon/Tue, as in the real data


def test_discontinued_item_not_forecast(forecast_result, demo_sales):
    # The student special ended 2026-04-30 and the demo data ends 2026-06-30.
    assert "Student Special Classic + Pop" in demo_sales.items
    assert "Student Special Classic + Pop" not in set(forecast_result.forecast["item"])


def test_christmas_predicted_closed(demo_sales):
    from app.forecasting.service import ForecastService

    svc = ForecastService(demo_sales)
    fs = FeatureStore(demo_sales, horizon=14)
    # demo_sales includes Christmas 2025 (closed); ask about Christmas 2026.
    fs.holidays[pd.Timestamp("2026-12-25")] = "Christmas Day"
    assert svc.expected_closed(fs, pd.Timestamp("2026-12-25"))
    assert not svc.expected_closed(fs, pd.Timestamp("2026-07-14"))
