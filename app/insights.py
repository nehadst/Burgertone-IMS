"""Plain-language insights computed from the data (no LLM, so nothing is made up).

The old version sent numbers to OpenAI's o1-preview, which has been retired, and
the replies were never checked against the data. Every line here is a
calculation you can trace back to the reports.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .data.sales import SalesData
from .forecasting.service import ForecastResult


def _fmt_money(x: float) -> str:
    return f"${x:,.0f}"


def build(sd: SalesData, result: ForecastResult | None, plan: dict | None, today: date | None = None) -> list[dict]:
    out: list[dict] = []
    today = today or date.today()

    lag = (today - sd.end).days
    if lag > 2:
        out.append({"level": "warn", "title": "Sales data is out of date",
                    "text": f"The latest export is from {sd.end:%b %d} ({lag} days ago). Forecasts and stock levels assume nothing has been sold since then."})

    s28 = sd.dates[-28:]
    missing = int((sd.calendar.loc[s28, "status"] == "missing").sum())
    if missing:
        out.append({"level": "warn", "title": f"{missing} day(s) missing in the last 4 weeks",
                    "text": "No export was found for those days. They are left out of averages instead of being counted as zero sales."})

    if plan:
        urgent = [i for i in plan["ingredients"] if i.get("status") in ("out", "order_now")]
        if urgent:
            names = ", ".join(i["name"] for i in urgent[:5]) + ("…" if len(urgent) > 5 else "")
            out.append({"level": "alert", "title": f"Order now: {len(urgent)} ingredient(s)",
                        "text": f"{names} will run short before a new delivery could arrive."})
        nocount = [i for i in plan["ingredients"] if i.get("status") == "no_count" and i.get("used_by")]
        if nocount and len(nocount) == len([i for i in plan["ingredients"] if i.get("used_by")]):
            out.append({"level": "info", "title": "Enter a stock count to get reorder suggestions",
                        "text": "Recipes are set up, but no ingredient has been counted yet. Add counts on the Inventory page."})
        if plan.get("items_without_recipe"):
            n = len(plan["items_without_recipe"])
            out.append({"level": "info", "title": f"{n} menu item(s) have no recipe",
                        "text": "Their sales don't count toward ingredient usage: " + ", ".join(plan["items_without_recipe"][:6]) + ("…" if n > 6 else "")})

    if result is not None and not result.forecast.empty:
        f = result.forecast
        prices = {i: sd.recent_price(i) for i in f["item"].unique()}
        next7 = f[f["h"] <= 7]
        proj = float((next7["qty"] * next7["item"].map(prices)).sum())
        # Compare with a typical recent week (avg per open day x open days ahead), so a
        # missing export or closed day last week doesn't fake a jump.
        cal = sd.calendar.iloc[-28:]
        per_open_day = cal.loc[cal["status"] == "open", "revenue"].mean()
        open_ahead = int((~next7.groupby("date")["closed"].all()).sum())
        typical = float(per_open_day * open_ahead) if open_ahead and np.isfinite(per_open_day) else 0.0
        change = (proj - typical) / typical if typical else None
        by_day = (next7.assign(rev=next7["qty"] * next7["item"].map(prices)).groupby("date")["rev"].sum())
        busiest = by_day.idxmax()
        out.append({"level": "info", "title": f"Next 7 days: about {_fmt_money(proj)} in sales",
                    "text": (f"{'Up' if change >= 0 else 'Down'} {abs(change):.0%} on a typical week over the last 4 ({_fmt_money(typical)}). " if change is not None else "")
                    + f"Busiest day: {busiest:%A %b %d} (~{_fmt_money(by_day[busiest])})."})
        cands = result.backtest.get("candidates", {})
        chosen = cands.get(result.model)
        if chosen and "skill_vs_naive" in chosen:
            out.append({"level": "info", "title": f"Forecast accuracy: off by {chosen['wape']:.0%} per item-day on average",
                        "text": f"Tested on the last {result.backtest['folds'] * result.backtest['horizon']} days without peeking. "
                                f"That is {chosen['skill_vs_naive']:.0%} more accurate than assuming each day matches the same weekday last week."})

    # Biggest movers: last 4 weeks vs the 4 before, items selling at least 2/day.
    if len(sd.dates) >= 56:
        cur = sd.qty.iloc[-28:].mean()
        prev = sd.qty.iloc[-56:-28].mean()
        df = pd.DataFrame({"cur": cur, "prev": prev}).dropna()
        df = df[(df["prev"] >= 2) | (df["cur"] >= 2)]
        df["chg"] = (df["cur"] - df["prev"]) / df["prev"].replace(0, np.nan)
        df = df.dropna()
        up = df[df["chg"] >= 0.2].sort_values("chg", ascending=False).head(3)
        down = df[df["chg"] <= -0.2].sort_values("chg").head(3)
        if not up.empty:
            out.append({"level": "info", "title": "Trending up (last 4 weeks vs previous 4)",
                        "text": ", ".join(f"{i} +{r.chg:.0%} ({r.prev:.1f}→{r.cur:.1f}/day)" for i, r in up.iterrows())})
        if not down.empty:
            out.append({"level": "info", "title": "Trending down (last 4 weeks vs previous 4)",
                        "text": ", ".join(f"{i} {r.chg:.0%} ({r.prev:.1f}→{r.cur:.1f}/day)" for i, r in down.iterrows())})

    gone = [i for i in sd.items if i not in sd.active_items and sd.last_sale[i] >= sd.dates[-120]]
    if gone:
        out.append({"level": "info", "title": "Recently stopped selling",
                    "text": ", ".join(f"{i} (last sold {sd.last_sale[i]:%b %d})" for i in gone[:4]) + ". These are left out of forecasts."})
    return out
