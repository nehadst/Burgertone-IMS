"""The cleaned daily sales panel that reporting and forecasting both read from.

Every calendar day between the first and last export gets a status:

* ``open``    an export exists and something was sold
* ``closed``  an export exists but nothing was sold (holiday, renovation...)
* ``missing`` no export for that day (scraper failed); excluded from averages

Item quantities are zero-filled on open days from the item's first sale onward,
so "average per day" means per *open* day, including days the item didn't sell.
The old code only had rows for days an item sold, so every average was inflated
and "last week" (``shift(7)``) could point weeks back.
"""

from __future__ import annotations

from datetime import date
from functools import cached_property

import numpy as np
import pandas as pd

from .sources import LoadResult

ACTIVE_WINDOW = 28  # open days without a sale before an item counts as discontinued


class SalesData:
    def __init__(self, load: LoadResult, demo: bool = False, source: str = ""):
        self.demo = demo
        self.source = source
        self.files = load.files
        self.problems = load.problems
        long = load.sales
        self.long = long
        if not load.report_days:
            self.dates = pd.DatetimeIndex([])
            self.calendar = pd.DataFrame(columns=["status", "revenue", "units"])
            self.qty = pd.DataFrame()
            self.rev = pd.DataFrame()
            self.items: list[str] = []
            return

        days = pd.to_datetime(sorted(load.report_days))
        self.dates = pd.date_range(days.min(), days.max(), freq="D")
        revenue = long.groupby("date")["sales"].sum().reindex(self.dates, fill_value=0.0)
        units = long.groupby("date")["qty"].sum().reindex(self.dates, fill_value=0.0)
        status = pd.Series("missing", index=self.dates)
        status[self.dates.isin(days)] = "closed"
        status[(units > 0).to_numpy()] = "open"
        self.calendar = pd.DataFrame({"status": status, "revenue": revenue, "units": units})

        open_ = (status == "open").to_numpy()
        qty = long.pivot_table(index="date", columns="item", values="qty", aggfunc="sum")
        rev = long.pivot_table(index="date", columns="item", values="sales", aggfunc="sum")
        qty = qty.reindex(self.dates).fillna(0.0)
        rev = rev.reindex(self.dates).fillna(0.0)
        first = long.groupby("item")["date"].min()
        launched = np.stack([(self.dates >= first[c]) for c in qty.columns], axis=1)
        mask = launched & open_[:, None]
        self.qty = qty.where(mask)
        self.rev = rev.where(mask)
        totals = long.groupby("item")["qty"].sum().sort_values(ascending=False)
        self.items = list(totals.index)
        self.qty = self.qty[self.items]
        self.rev = self.rev[self.items]

    # ------------------------------------------------------------------ basics
    @property
    def empty(self) -> bool:
        return len(self.dates) == 0 or not self.items

    @property
    def start(self) -> date | None:
        return None if self.empty else self.dates[0].date()

    @property
    def end(self) -> date | None:
        return None if self.empty else self.dates[-1].date()

    @property
    def open_days(self) -> pd.DatetimeIndex:
        return self.dates[(self.calendar["status"] == "open").to_numpy()]

    @cached_property
    def first_sale(self) -> pd.Series:
        return self.long.groupby("item")["date"].min()

    @cached_property
    def last_sale(self) -> pd.Series:
        return self.long.groupby("item")["date"].max()

    @cached_property
    def active_items(self) -> list[str]:
        recent = self.open_days[-ACTIVE_WINDOW:]
        if len(recent) == 0:
            return []
        cutoff = recent[0]
        return [i for i in self.items if self.last_sale[i] >= cutoff]

    def recent_price(self, item: str, days: int = 56) -> float:
        q = self.qty[item].iloc[-days:].sum()
        r = self.rev[item].iloc[-days:].sum()
        if q > 0:
            return float(r / q)
        q, r = self.qty[item].sum(), self.rev[item].sum()
        return float(r / q) if q > 0 else 0.0

    def status_counts(self, start: pd.Timestamp, end: pd.Timestamp) -> dict[str, int]:
        s = self.calendar.loc[start:end, "status"].value_counts()
        return {k: int(s.get(k, 0)) for k in ("open", "closed", "missing")}
