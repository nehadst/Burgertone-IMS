"""Leak-free features for multi-day-ahead demand forecasting.

Each training row is (origin day t, horizon h, item). Every feature uses only
data up to and including t, and the target is the quantity sold on t + h. This
is the "direct" multi-horizon setup: one model learns all horizons at once, so
there is no recursion and nothing about the target day leaks into its inputs.

The old model computed 7/30-day rolling averages that *included the day being
predicted*, then at prediction time fed the same frozen averages for all seven
future days. That is why its training scores looked fine while its forecasts
were basically a flat line.
"""

from __future__ import annotations

from dataclasses import dataclass

import holidays as holidays_lib
import numpy as np
import pandas as pd

from ..data.sales import SalesData

FEATURES = [
    "h", "dow", "month", "doy_sin", "doy_cos", "holiday", "near_holiday",
    "item", "log_scale", "m7_r", "sw_last_r", "sw_mean4_r", "sw_mean12_r",
    "zero28", "store_trend", "store_dow_r", "ly_ratio", "store_ly_ratio", "age",
]
CATEGORICAL = ["item"]
MIN_HISTORY = 7  # open days with data before an item gets forecast rows


def _roll(a: np.ndarray, window: int, center: bool = False) -> np.ndarray:
    return pd.DataFrame(a).rolling(window, min_periods=1, center=center).mean().to_numpy()


def holiday_dates(start: pd.Timestamp, end: pd.Timestamp, country: str, subdiv: str | None) -> dict[pd.Timestamp, str]:
    try:
        cal = holidays_lib.country_holidays(country, subdiv=subdiv, years=range(start.year, end.year + 1))
    except (NotImplementedError, KeyError):
        return {}
    return {pd.Timestamp(d): name for d, name in cal.items() if start <= pd.Timestamp(d) <= end}


@dataclass
class FeatureStore:
    """Per-day, per-item statistics precomputed once, then indexed by (origin, target)."""

    sd: SalesData
    horizon: int
    country: str = "CA"
    subdiv: str | None = "ON"

    def __post_init__(self) -> None:
        sd = self.sd
        self.items = list(sd.items)
        self.dates = sd.dates
        T, H = len(self.dates), self.horizon
        Y = sd.qty.to_numpy(dtype=float)  # T x N, NaN = not open / not launched
        self.Y = Y
        self.all_dates = pd.date_range(self.dates[0], periods=T + H, freq="D")
        self.holidays = holiday_dates(self.all_dates[0], self.all_dates[-1], self.country, self.subdiv)

        self.m7 = _roll(Y, 7)
        self.m28 = _roll(Y, 28)
        self.m84 = _roll(Y, 84)
        self.c7 = _roll(Y, 7, center=True)  # centred level, only ever read a year back
        self.zero28 = _roll(np.where(np.isnan(Y), np.nan, (Y == 0).astype(float)), 28)
        self.n_obs = np.cumsum(~np.isnan(Y), axis=0)

        store = np.where(sd.calendar["status"].to_numpy() == "open", np.nansum(Y, axis=1), np.nan)[:, None]
        self.store_m7 = _roll(store, 7)[:, 0]
        self.store_m28 = _roll(store, 28)[:, 0]
        self.store_c7 = _roll(store, 7, center=True)[:, 0]

        # Same-weekday stats, as known at each day t, for each target weekday w.
        dow = self.dates.day_of_week.to_numpy()
        self.sw_last = np.full((7, T, Y.shape[1]), np.nan)
        self.sw_mean4 = np.full_like(self.sw_last, np.nan)
        self.sw_mean12 = np.full_like(self.sw_last, np.nan)
        self.store_sw4 = np.full((7, T), np.nan)
        for w in range(7):
            idx = np.flatnonzero(dow == w)
            sub = pd.DataFrame(Y[idx])
            for arr, values in (
                (self.sw_last, sub.ffill().to_numpy()),
                (self.sw_mean4, sub.rolling(4, min_periods=1).mean().to_numpy()),
                (self.sw_mean12, sub.rolling(12, min_periods=2).mean().to_numpy()),
            ):
                arr[w, idx] = values
                arr[w] = pd.DataFrame(arr[w]).ffill().to_numpy()
            s = pd.Series(store[idx, 0]).rolling(4, min_periods=1).mean().to_numpy()
            self.store_sw4[w, idx] = s
            self.store_sw4[w] = pd.Series(self.store_sw4[w]).ffill().to_numpy()

        first = sd.first_sale.reindex(self.items)
        self.first_idx = np.array([(f - self.dates[0]).days for f in first])

    # ------------------------------------------------------------------ rows
    def rows(self, origins: np.ndarray, horizons: range | None = None, items: np.ndarray | None = None):
        """Feature matrix for every (origin, h, item) combination that has enough history.

        Returns (X DataFrame, meta DataFrame with t, h, n, d, y, scale).
        """
        horizons = horizons or range(1, self.horizon + 1)
        items = np.arange(len(self.items)) if items is None else items
        T = len(self.dates)
        tt, hh, nn = np.meshgrid(origins, np.fromiter(horizons, int), items, indexing="ij")
        t, h, n = tt.ravel(), hh.ravel(), nn.ravel()
        d = t + h
        ok = (self.n_obs[t, n] >= MIN_HISTORY) & ~np.isnan(self.m28[t, n])
        t, h, n, d = t[ok], h[ok], n[ok], d[ok]

        target_dates = self.all_dates[d]
        w = target_dates.day_of_week.to_numpy()
        scale = np.maximum(self.m28[t, n], 0.25)
        doy = target_dates.day_of_year.to_numpy()
        hol = np.array([dt in self.holidays for dt in target_dates], dtype=float)
        near = np.array(
            [(dt - pd.Timedelta(days=1)) in self.holidays or (dt + pd.Timedelta(days=1)) in self.holidays for dt in target_dates],
            dtype=float,
        )

        ly_d, ly_t = d - 364, t - 364
        has_ly = ly_t >= 0
        ly_d_c, ly_t_c = np.clip(ly_d, 0, T - 1), np.clip(ly_t, 0, T - 1)
        with np.errstate(divide="ignore", invalid="ignore"):
            ly_ratio = np.where(has_ly, self.c7[ly_d_c, n] / np.maximum(self.m28[ly_t_c, n], 0.25), np.nan)
            store_ly = np.where(has_ly, self.store_c7[ly_d_c] / self.store_m28[ly_t_c], np.nan)
            X = pd.DataFrame(
                {
                    "h": h,
                    "dow": w,
                    "month": target_dates.month.to_numpy(),
                    "doy_sin": np.sin(2 * np.pi * doy / 365.25),
                    "doy_cos": np.cos(2 * np.pi * doy / 365.25),
                    "holiday": hol,
                    "near_holiday": near,
                    "item": n,
                    "log_scale": np.log(scale),
                    "m7_r": self.m7[t, n] / scale,
                    "sw_last_r": self.sw_last[w, t, n] / scale,
                    "sw_mean4_r": self.sw_mean4[w, t, n] / scale,
                    "sw_mean12_r": self.sw_mean12[w, t, n] / scale,
                    "zero28": self.zero28[t, n],
                    "store_trend": self.store_m7[t] / self.store_m28[t],
                    "store_dow_r": self.store_sw4[w, t] / self.store_m28[t],
                    "ly_ratio": ly_ratio,
                    "store_ly_ratio": store_ly,
                    "age": np.minimum(t - self.first_idx[n], 400),
                }
            )
        y = np.where(d < T, self.Y[np.minimum(d, T - 1), n], np.nan)
        meta = pd.DataFrame({"t": t, "h": h, "n": n, "d": d, "y": y, "scale": scale})
        return X[FEATURES], meta

    # ------------------------------------------------------------------ baselines
    def seasonal_naive(self, meta: pd.DataFrame) -> np.ndarray:
        w = self.all_dates[meta["d"].to_numpy()].day_of_week.to_numpy()
        v = self.sw_last[w, meta["t"].to_numpy(), meta["n"].to_numpy()]
        return np.where(np.isnan(v), meta["scale"].to_numpy(), v)

    def weekday_mean(self, meta: pd.DataFrame) -> np.ndarray:
        w = self.all_dates[meta["d"].to_numpy()].day_of_week.to_numpy()
        v = self.sw_mean4[w, meta["t"].to_numpy(), meta["n"].to_numpy()]
        return np.where(np.isnan(v), meta["scale"].to_numpy(), v)
