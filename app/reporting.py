"""Sales reports.

Rules that the old reports broke:
* averages are per **open** day and include days an item sold zero
* date ranges are calendar ranges, not "last N rows"
* closed and missing days are reported, not silently skipped
* period-over-period changes compare equal-length periods
"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from .data.sales import SalesData

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def resolve_range(sd: SalesData, start: date | None, end: date | None, default_days: int = 28) -> tuple[pd.Timestamp, pd.Timestamp]:
    last = pd.Timestamp(sd.end)
    e = min(pd.Timestamp(end), last) if end else last
    s = pd.Timestamp(start) if start else e - pd.Timedelta(days=default_days - 1)
    s = max(s, pd.Timestamp(sd.start))
    if s > e:
        raise ValueError("start date is after end date")
    return s, e


def _previous(s: pd.Timestamp, e: pd.Timestamp) -> tuple[pd.Timestamp, pd.Timestamp]:
    length = (e - s).days + 1
    return s - pd.Timedelta(days=length), s - pd.Timedelta(days=1)


def _pct(cur: float, prev: float) -> float | None:
    if prev is None or not np.isfinite(prev) or prev == 0:
        return None
    return (cur - prev) / prev


def _period(sd: SalesData, s: pd.Timestamp, e: pd.Timestamp) -> dict:
    cal = sd.calendar.loc[s:e]
    open_ = cal[cal["status"] == "open"]
    n_open = len(open_)
    revenue = float(open_["revenue"].sum())
    units = float(open_["units"].sum())
    return {
        "start": s.date().isoformat(),
        "end": e.date().isoformat(),
        "days": int(len(cal)),
        "open_days": n_open,
        "closed_days": int((cal["status"] == "closed").sum()),
        "missing_days": int((cal["status"] == "missing").sum()),
        "revenue": revenue,
        "units": units,
        "avg_daily_revenue": revenue / n_open if n_open else None,
        "avg_daily_units": units / n_open if n_open else None,
    }


def summary(sd: SalesData, start: date | None = None, end: date | None = None) -> dict:
    s, e = resolve_range(sd, start, end)
    cur = _period(sd, s, e)
    ps, pe = _previous(s, e)
    prev = _period(sd, max(ps, pd.Timestamp(sd.start)), pe) if pe >= pd.Timestamp(sd.start) else None
    out = {"current": cur, "previous": prev}
    if prev:
        # Compare daily averages so a closed day or missing export doesn't look like a sales drop.
        out["change"] = {
            "avg_daily_revenue": _pct(cur["avg_daily_revenue"] or 0, prev["avg_daily_revenue"] or 0),
            "avg_daily_units": _pct(cur["avg_daily_units"] or 0, prev["avg_daily_units"] or 0),
            "revenue": _pct(cur["revenue"], prev["revenue"]),
        }
    cal = sd.calendar.loc[s:e]
    open_ = cal[cal["status"] == "open"]
    if not open_.empty:
        best = open_["revenue"].idxmax()
        out["best_day"] = {"date": best.date().isoformat(), "revenue": float(open_.loc[best, "revenue"])}
    return out


def daily(sd: SalesData, start: date | None = None, end: date | None = None) -> list[dict]:
    s, e = resolve_range(sd, start, end, default_days=90)
    cal = sd.calendar
    rev_open = cal["revenue"].where(cal["status"] == "open")
    trailing = rev_open.rolling(7, min_periods=3).mean()  # 7 calendar days, open days only
    part = cal.loc[s:e]
    return [
        {
            "date": d.date().isoformat(),
            "status": row.status,
            "revenue": float(row.revenue) if row.status == "open" else None,
            "units": float(row.units) if row.status == "open" else None,
            "revenue_7d_avg": None if pd.isna(trailing[d]) else float(trailing[d]),
        }
        for d, row in part.iterrows()
    ]


def items(sd: SalesData, start: date | None = None, end: date | None = None) -> list[dict]:
    s, e = resolve_range(sd, start, end)
    ps, pe = _previous(s, e)
    q, r = sd.qty.loc[s:e], sd.rev.loc[s:e]
    pq = sd.qty.loc[ps:pe] if pe >= pd.Timestamp(sd.start) else None
    total_rev = float(np.nansum(r.to_numpy()))
    out = []
    for item in sd.items:
        qty = float(q[item].sum())
        if qty == 0 and q[item].notna().sum() == 0:
            continue
        days = int(q[item].notna().sum())  # open days the item was on the menu
        avg = qty / days if days else None
        prev_avg = None
        if pq is not None and pq[item].notna().sum() > 0:
            prev_avg = float(pq[item].sum() / pq[item].notna().sum())
        revenue = float(r[item].sum())
        out.append(
            {
                "item": item,
                "qty": qty,
                "revenue": revenue,
                "share": revenue / total_rev if total_rev else 0.0,
                "avg_per_day": avg,
                "days_on_menu": days,
                "days_sold": int((q[item] > 0).sum()),
                "avg_price": revenue / qty if qty else None,
                "prev_avg_per_day": prev_avg,
                "change": _pct(avg or 0, prev_avg) if prev_avg else None,
                "active": item in sd.active_items,
            }
        )
    out.sort(key=lambda x: -x["revenue"])
    return out


def weekday(sd: SalesData, start: date | None = None, end: date | None = None) -> list[dict]:
    s, e = resolve_range(sd, start, end, default_days=84)
    cal = sd.calendar.loc[s:e]
    open_ = cal[cal["status"] == "open"]
    g = open_.groupby(open_.index.day_of_week)
    out = []
    for w in range(7):
        if w in g.groups:
            part = g.get_group(w)
            out.append({"weekday": WEEKDAYS[w], "days": len(part), "avg_revenue": float(part["revenue"].mean()), "avg_units": float(part["units"].mean())})
        else:
            out.append({"weekday": WEEKDAYS[w], "days": 0, "avg_revenue": None, "avg_units": None})
    return out


def item_history(sd: SalesData, item: str, start: date | None = None, end: date | None = None) -> list[dict]:
    if item not in sd.qty.columns:
        raise KeyError(item)
    s, e = resolve_range(sd, start, end, default_days=56)
    q, r = sd.qty[item].loc[s:e], sd.rev[item].loc[s:e]
    status = sd.calendar["status"].loc[s:e]
    return [
        {"date": d.date().isoformat(), "qty": None if pd.isna(q[d]) else float(q[d]), "revenue": None if pd.isna(r[d]) else float(r[d]), "status": status[d]}
        for d in q.index
    ]


def export_csv(sd: SalesData, start: date | None = None, end: date | None = None) -> str:
    s, e = resolve_range(sd, start, end)
    long = sd.long[(sd.long["date"] >= s) & (sd.long["date"] <= e)].copy()
    long["date"] = long["date"].dt.date
    return long.rename(columns={"item": "item_name", "qty": "quantity"}).to_csv(index=False)


def default_window(sd: SalesData, days: int) -> tuple[date, date]:
    end = sd.end
    return end - timedelta(days=days - 1), end
