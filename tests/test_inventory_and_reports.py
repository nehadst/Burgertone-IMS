from datetime import date, timedelta

import pandas as pd
import pytest

from app import reporting
from app.inventory import Inventory, plan


@pytest.fixture()
def inv(tmp_path):
    inv = Inventory(tmp_path / "test.db")
    bun = inv.add_ingredient({"name": "Bun", "unit": "each", "pack_size": 10, "lead_time_days": 1, "order_every_days": 2})
    patty = inv.add_ingredient({"name": "Patty", "unit": "each", "pack_size": 20, "lead_time_days": 2, "order_every_days": 3})
    inv.set_recipe("Classic", [{"ingredient_id": bun["id"], "qty": 1}, {"ingredient_id": patty["id"], "qty": 1}])
    inv.set_recipe("Rock", [{"ingredient_id": bun["id"], "qty": 1}, {"ingredient_id": patty["id"], "qty": 2}])
    return inv


def _sales():
    idx = pd.date_range("2025-03-01", periods=10, freq="D")
    return pd.DataFrame({"Classic": [10.0] * 10, "Rock": [5.0] * 10, "Fries": [8.0] * 10}, index=idx)


def _forecast(days=14, classic=10.0, rock=5.0, sigma=0.0):
    rows = []
    for h in range(1, days + 1):
        d = pd.Timestamp("2025-03-10") + pd.Timedelta(days=h)
        rows += [{"item": "Classic", "date": d, "h": h, "qty": classic, "sigma": sigma},
                 {"item": "Rock", "date": d, "h": h, "qty": rock, "sigma": sigma}]
    return pd.DataFrame(rows)


def test_on_hand_from_count_deliveries_waste_and_sales(inv):
    patty = next(i for i in inv.ingredients() if i["name"] == "Patty")
    inv.add_event(patty["id"], "count", 200, date(2025, 3, 7))
    inv.add_event(patty["id"], "delivery", 40, date(2025, 3, 9))
    inv.add_event(patty["id"], "waste", 5, date(2025, 3, 9))
    p = plan(inv, _sales(), _forecast())
    row = next(r for r in p["ingredients"] if r["name"] == "Patty")
    # 3 days of sales after the count (8th, 9th, 10th): 3 * (10 + 2*5) = 60
    assert row["used_since_count"] == 60
    assert row["on_hand"] == 200 + 40 - 5 - 60
    assert p["items_without_recipe"] == ["Fries"]


def test_reorder_quantity_and_status(inv):
    patty = next(i for i in inv.ingredients() if i["name"] == "Patty")
    bun = next(i for i in inv.ingredients() if i["name"] == "Bun")
    inv.add_event(patty["id"], "count", 60 + 30, date(2025, 3, 7))  # leaves 30 on hand
    inv.add_event(bun["id"], "count", 45 + 500, date(2025, 3, 7))  # leaves 500
    p = plan(inv, _sales(), _forecast(sigma=0.0))
    pr = next(r for r in p["ingredients"] if r["name"] == "Patty")
    # Patty use = 20/day, lead 2 + cycle 3 = 5 days -> order up to 100, on hand 30 -> need 70 -> 4 packs of 20
    assert pr["order_up_to"] == pytest.approx(100)
    assert pr["suggested_packs"] == 4 and pr["suggested_qty"] == 80
    assert pr["days_of_cover"] == pytest.approx(1.5)
    assert pr["status"] == "order_now"  # 30 < 40 needed over the 2-day lead time
    br = next(r for r in p["ingredients"] if r["name"] == "Bun")
    assert br["status"] == "ok" and br["suggested_packs"] == 0


def test_safety_stock_grows_with_uncertainty(inv):
    patty = next(i for i in inv.ingredients() if i["name"] == "Patty")
    inv.add_event(patty["id"], "count", 500, date(2025, 3, 7))
    calm = next(r for r in plan(inv, _sales(), _forecast(sigma=0.0))["ingredients"] if r["name"] == "Patty")
    noisy = next(r for r in plan(inv, _sales(), _forecast(sigma=3.0))["ingredients"] if r["name"] == "Patty")
    assert calm["safety_stock"] == 0
    assert noisy["safety_stock"] > 0 and noisy["order_up_to"] > calm["order_up_to"]


def test_future_delivery_counts_as_incoming(inv):
    patty = next(i for i in inv.ingredients() if i["name"] == "Patty")
    inv.add_event(patty["id"], "count", 60 + 30, date(2025, 3, 7))
    inv.add_event(patty["id"], "delivery", 80, date(2025, 3, 11))
    row = next(r for r in plan(inv, _sales(), _forecast())["ingredients"] if r["name"] == "Patty")
    assert row["on_hand"] == 30  # not delivered yet
    assert row["suggested_packs"] == 0  # 30 + 80 >= 100
    assert row["status"] == "ok"


def test_reports_use_open_days_and_equal_periods(demo_sales):
    s = reporting.summary(demo_sales, date(2026, 6, 1), date(2026, 6, 28))
    cur, prev = s["current"], s["previous"]
    assert cur["days"] == prev["days"] == 28
    assert prev["end"] == "2026-05-31"
    cal = demo_sales.calendar.loc["2026-06-01":"2026-06-28"]
    open_rev = cal.loc[cal["status"] == "open", "revenue"]
    assert cur["avg_daily_revenue"] == pytest.approx(open_rev.mean())

    items = reporting.items(demo_sales, date(2026, 6, 1), date(2026, 6, 28))
    assert sum(i["share"] for i in items) == pytest.approx(1.0)
    classic = next(i for i in items if i["item"] == "Classic")
    assert classic["avg_per_day"] == pytest.approx(classic["qty"] / cur["open_days"])


def test_report_range_is_calendar_days_not_rows(demo_sales):
    hist = reporting.item_history(demo_sales, "Poutine", date(2026, 6, 1), date(2026, 6, 30))
    assert len(hist) == 30
    assert hist[0]["date"] == "2026-06-01"
