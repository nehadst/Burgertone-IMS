"""Ingredients, recipes, stock counts and reorder planning (SQLite).

Stock is tracked as a ledger: you record a physical **count**, **deliveries**
and **waste**. Between counts, usage is worked out from actual sales x recipes,
so the on-hand figure stays current without counting every day.

Reorder suggestions use a periodic-review order-up-to policy:

    order up to = forecast usage over (lead time + days until next order)
                  + z x forecast uncertainty over that window
    order       = order up to - on hand - deliveries already booked, rounded up to whole packs

z comes from the service level (95% by default = 1.645) and the uncertainty
comes from each item's real backtest errors, not a guess.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

SCHEMA = """
CREATE TABLE IF NOT EXISTS ingredients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    unit TEXT NOT NULL DEFAULT 'each',
    pack_size REAL NOT NULL DEFAULT 1,
    lead_time_days INTEGER NOT NULL DEFAULT 2,
    order_every_days INTEGER NOT NULL DEFAULT 7,
    cost_per_unit REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recipe_lines (
    item TEXT NOT NULL,
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id) ON DELETE CASCADE,
    qty REAL NOT NULL,
    PRIMARY KEY (item, ingredient_id)
);
CREATE TABLE IF NOT EXISTS stock_events (
    id INTEGER PRIMARY KEY,
    ingredient_id INTEGER NOT NULL REFERENCES ingredients(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('count', 'delivery', 'waste')),
    qty REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

INGREDIENT_FIELDS = ("name", "unit", "pack_size", "lead_time_days", "order_every_days", "cost_per_unit")


class NotFound(LookupError):
    pass


class Inventory:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ------------------------------------------------------------------ helpers
    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _exec(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur.lastrowid

    @property
    def is_empty(self) -> bool:
        return not self._all("SELECT 1 FROM ingredients LIMIT 1")

    # ------------------------------------------------------------------ ingredients
    def ingredients(self) -> list[dict]:
        return self._all("SELECT * FROM ingredients ORDER BY name")

    def ingredient(self, ing_id: int) -> dict:
        rows = self._all("SELECT * FROM ingredients WHERE id = ?", (ing_id,))
        if not rows:
            raise NotFound(f"ingredient {ing_id} not found")
        return rows[0]

    def add_ingredient(self, data: dict) -> dict:
        cols = [f for f in INGREDIENT_FIELDS if f in data]
        new_id = self._exec(
            f"INSERT INTO ingredients ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
            tuple(data[c] for c in cols),
        )
        return self.ingredient(new_id)

    def update_ingredient(self, ing_id: int, data: dict) -> dict:
        self.ingredient(ing_id)
        cols = [f for f in INGREDIENT_FIELDS if f in data]
        if cols:
            self._exec(
                f"UPDATE ingredients SET {', '.join(f'{c} = ?' for c in cols)} WHERE id = ?",
                tuple(data[c] for c in cols) + (ing_id,),
            )
        return self.ingredient(ing_id)

    def delete_ingredient(self, ing_id: int) -> None:
        self.ingredient(ing_id)
        self._exec("DELETE FROM ingredients WHERE id = ?", (ing_id,))

    # ------------------------------------------------------------------ recipes
    def recipes(self) -> dict[str, list[dict]]:
        rows = self._all(
            "SELECT r.item, r.ingredient_id, r.qty, i.name, i.unit FROM recipe_lines r "
            "JOIN ingredients i ON i.id = r.ingredient_id ORDER BY r.item, i.name"
        )
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["item"], []).append(
                {"ingredient_id": r["ingredient_id"], "name": r["name"], "unit": r["unit"], "qty": r["qty"]}
            )
        return out

    def set_recipe(self, item: str, lines: list[dict]) -> list[dict]:
        with self.lock:
            self.db.execute("DELETE FROM recipe_lines WHERE item = ?", (item,))
            for line in lines:
                if line["qty"] > 0:
                    self.db.execute(
                        "INSERT OR REPLACE INTO recipe_lines (item, ingredient_id, qty) VALUES (?, ?, ?)",
                        (item, int(line["ingredient_id"]), float(line["qty"])),
                    )
            self.db.commit()
        return self.recipes().get(item, [])

    def recipe_matrix(self, items: list[str]) -> tuple[list[dict], np.ndarray]:
        """(ingredients, matrix[item, ingredient] of qty per item sold)."""
        ings = self.ingredients()
        col = {ing["id"]: j for j, ing in enumerate(ings)}
        row = {it: i for i, it in enumerate(items)}
        R = np.zeros((len(items), len(ings)))
        for r in self._all("SELECT item, ingredient_id, qty FROM recipe_lines"):
            if r["item"] in row and r["ingredient_id"] in col:
                R[row[r["item"]], col[r["ingredient_id"]]] = r["qty"]
        return ings, R

    # ------------------------------------------------------------------ stock events
    def add_event(self, ing_id: int, kind: str, qty: float, day: date, note: str = "") -> dict:
        self.ingredient(ing_id)
        if kind not in ("count", "delivery", "waste"):
            raise ValueError("kind must be count, delivery or waste")
        if qty < 0:
            raise ValueError("quantity cannot be negative")
        new_id = self._exec(
            "INSERT INTO stock_events (ingredient_id, day, kind, qty, note, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (ing_id, day.isoformat(), kind, qty, note, datetime.now().isoformat(timespec="seconds")),
        )
        return self._all("SELECT * FROM stock_events WHERE id = ?", (new_id,))[0]

    def events(self, ing_id: int | None = None, limit: int = 200) -> list[dict]:
        if ing_id is None:
            return self._all("SELECT * FROM stock_events ORDER BY day DESC, id DESC LIMIT ?", (limit,))
        return self._all(
            "SELECT * FROM stock_events WHERE ingredient_id = ? ORDER BY day DESC, id DESC LIMIT ?", (ing_id, limit)
        )

    def delete_event(self, event_id: int) -> None:
        self._exec("DELETE FROM stock_events WHERE id = ?", (event_id,))

    # ------------------------------------------------------------------ seeding
    def seed(self, ingredients: list[tuple], recipes: dict[str, dict[str, float]]) -> None:
        for name, unit, pack, lead, every, cost in ingredients:
            self.add_ingredient(
                {"name": name, "unit": unit, "pack_size": pack, "lead_time_days": lead,
                 "order_every_days": every, "cost_per_unit": cost}
            )
        ids = {i["name"]: i["id"] for i in self.ingredients()}
        for item, lines in recipes.items():
            self.set_recipe(item, [{"ingredient_id": ids[n], "qty": q} for n, q in lines.items()])


# ---------------------------------------------------------------------- planning
def actual_usage(inv: Inventory, qty: pd.DataFrame) -> tuple[list[dict], pd.DataFrame]:
    """Daily ingredient usage implied by actual sales (dates x ingredient ids)."""
    items = list(qty.columns)
    ings, R = inv.recipe_matrix(items)
    usage = qty.fillna(0.0).to_numpy() @ R
    return ings, pd.DataFrame(usage, index=qty.index, columns=[i["id"] for i in ings])


def plan(inv: Inventory, sales_qty: pd.DataFrame, forecast: pd.DataFrame | None, service_level: float = 0.95) -> dict:
    """Stock position, projected usage and order suggestion for every ingredient."""
    ings, usage = actual_usage(inv, sales_qty)
    data_end = sales_qty.index[-1].date() if len(sales_qty.index) else date.today()
    z = NormalDist().inv_cdf(service_level)

    # Forecast usage mean and variance per ingredient per future day.
    items = list(sales_qty.columns)
    _, R = inv.recipe_matrix(items)
    f_mean = f_var = None
    f_dates: list[date] = []
    if forecast is not None and not forecast.empty:
        piv_q = forecast.pivot_table(index="date", columns="item", values="qty").reindex(columns=items).fillna(0.0)
        piv_s = forecast.pivot_table(index="date", columns="item", values="sigma").reindex(columns=items).fillna(0.0)
        f_dates = [d.date() for d in piv_q.index]
        f_mean = piv_q.to_numpy() @ R
        f_var = (piv_s.to_numpy() ** 2) @ (R**2)

    recipes = inv.recipes()
    used_by: dict[int, list[str]] = {}
    for item, lines in recipes.items():
        for line in lines:
            used_by.setdefault(line["ingredient_id"], []).append(item)

    events = pd.DataFrame(inv.events(limit=100000))
    out = []
    for j, ing in enumerate(ings):
        ev = events[events["ingredient_id"] == ing["id"]] if not events.empty else events
        row = _position(ing, ev, usage[ing["id"]] if ing["id"] in usage else None, data_end)
        lead, every = int(ing["lead_time_days"]), int(ing["order_every_days"])
        window = lead + every
        row.update({"used_by": sorted(used_by.get(ing["id"], [])), "lead_time_days": lead, "order_every_days": every})

        recent = usage[ing["id"]].iloc[-28:] if ing["id"] in usage else pd.Series(dtype=float)
        row["avg_daily_usage_28d"] = float(recent.mean()) if len(recent) else 0.0

        if f_mean is None:
            out.append(row)
            continue
        start = row["as_of"]
        daily = [(d, f_mean[k, j], f_var[k, j]) for k, d in enumerate(f_dates) if d > date.fromisoformat(start)]
        incoming = {}
        if not ev.empty:
            for _, e in ev[(ev["kind"] == "delivery") & (ev["day"] > start)].iterrows():
                incoming[e["day"]] = incoming.get(e["day"], 0.0) + e["qty"]
        row["incoming"] = [{"day": k, "qty": v} for k, v in sorted(incoming.items())]
        row["forecast_daily_usage"] = [{"date": d.isoformat(), "qty": round(m, 3)} for d, m, _ in daily]
        mu_w = sum(m for _, m, _ in daily[:window])
        var_w = sum(v for _, _, v in daily[:window])
        mu_l = sum(m for _, m, _ in daily[:lead])
        var_l = sum(v for _, _, v in daily[:lead])
        row["forecast_usage_next_7d"] = float(sum(m for _, m, _ in daily[:7]))
        row["window_days"] = min(window, len(daily))
        row["safety_stock"] = float(z * np.sqrt(var_w))
        row["order_up_to"] = float(mu_w + z * np.sqrt(var_w))
        row["reorder_point"] = float(mu_l + z * np.sqrt(var_l))

        on_hand = row["on_hand"]
        if on_hand is None:
            row["status"] = "no_count"
            out.append(row)
            continue

        # Day-by-day projection with booked deliveries, no new orders.
        stock, cover = on_hand, (0.0 if on_hand <= 0 else None)
        for k, (d, m, _) in enumerate(daily):
            if cover is not None:
                break
            stock += incoming.get(d.isoformat(), 0.0)
            stock -= m
            if stock < 0 and cover is None:
                cover = k + (stock + m) / m if m > 0 else k
        row["days_of_cover"] = None if cover is None else round(float(cover), 1)
        row["cover_beyond_horizon"] = cover is None

        incoming_w = sum(q for dd, q in incoming.items() if dd <= daily[min(window, len(daily)) - 1][0].isoformat()) if daily else 0.0
        incoming_l = sum(q for dd, q in incoming.items() if daily and lead and dd <= daily[min(lead, len(daily)) - 1][0].isoformat())
        need = row["order_up_to"] - on_hand - incoming_w
        pack = float(ing["pack_size"]) or 1.0
        packs = int(np.ceil(need / pack - 1e-9)) if need > 0 else 0
        row["suggested_packs"] = packs
        row["suggested_qty"] = packs * pack
        row["suggested_cost"] = round(packs * pack * float(ing["cost_per_unit"]), 2)
        if on_hand <= 0:
            row["status"] = "out"
        elif on_hand + incoming_l < row["reorder_point"]:
            row["status"] = "order_now"
        elif packs > 0:
            row["status"] = "order_soon"
        else:
            row["status"] = "ok"
        out.append(row)

    unmapped = [i for i in sales_qty.columns if i not in recipes]
    return {"data_end": data_end.isoformat(), "service_level": service_level, "ingredients": out, "items_without_recipe": unmapped}


def _position(ing: dict, ev: pd.DataFrame, usage: pd.Series | None, data_end: date) -> dict:
    """On-hand estimate from the latest count, later deliveries/waste and sales-based usage."""
    base = {k: ing[k] for k in ("id", "name", "unit", "pack_size", "cost_per_unit")}
    counts = ev[ev["kind"] == "count"].sort_values(["day", "id"]) if not ev.empty else ev
    if counts.empty:
        return {**base, "on_hand": None, "last_count": None, "as_of": data_end.isoformat(), "used_since_count": 0.0}
    last = counts.iloc[-1]
    count_day = last["day"]
    as_of = max(count_day, data_end.isoformat())
    later = ev[(ev["day"] > count_day) & (ev["day"] <= as_of)]
    delivered = float(later.loc[later["kind"] == "delivery", "qty"].sum())
    wasted = float(later.loc[later["kind"] == "waste", "qty"].sum())
    used = 0.0
    if usage is not None:
        idx = usage.index
        used = float(usage[(idx > pd.Timestamp(count_day)) & (idx <= pd.Timestamp(as_of))].sum())
    on_hand = float(last["qty"]) + delivered - wasted - used
    return {
        **base,
        "on_hand": on_hand,
        "last_count": {"day": count_day, "qty": float(last["qty"])},
        "as_of": as_of,
        "used_since_count": used,
        "delivered_since_count": delivered,
        "wasted_since_count": wasted,
    }


def seed_demo_counts(inv: Inventory, sales_qty: pd.DataFrame, seed: int = 3) -> None:
    """Give the demo a believable spread of stock levels: some fine, some low, one out."""
    rng = np.random.default_rng(seed)
    ings, usage = actual_usage(inv, sales_qty)
    end = sales_qty.index[-1].date()
    count_day = end - timedelta(days=2)
    # Days of stock beyond lead time + one order cycle: mostly comfortable, a few tight.
    extra = [6, 9, 4, 12, 7, 0.5, 10, 5, 8, 2, 11, 6]
    for k, ing in enumerate(ings):
        daily = float(usage[ing["id"]].iloc[-28:].mean()) if ing["id"] in usage else 0.0
        if daily <= 0:
            continue
        cover = (ing["lead_time_days"] + ing["order_every_days"] * 0.6 + extra[k % len(extra)]) * rng.uniform(0.9, 1.1)
        if ing["name"] == "Hoagie roll":
            cover = -0.2  # demo: one item has run out
        elif ing["name"] in ("Beef patty", "Cheese curds"):
            cover = ing["lead_time_days"] * 0.7  # demo: two need ordering today
        used_since = float(usage[ing["id"]].loc[pd.Timestamp(count_day) + pd.Timedelta(days=1):].sum())
        qty = round(max(0.0, used_since + daily * cover), 1)
        inv.add_event(ing["id"], "count", qty, count_day, "demo count")
        if k % 5 == 0:
            inv.add_event(ing["id"], "delivery", float(ing["pack_size"]) * 2, end + timedelta(days=2), "demo booked delivery")
