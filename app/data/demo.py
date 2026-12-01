"""Realistic demo data, used only when no real exports are present.

Built from the real Burgertone menu and prices. Daily revenue by weekday is
calibrated to the TouchBistro "Sales by Period" export for Nov 2023 - Nov 2026
(Fri/Sat peak, Mon/Tue quietest, about $1.5k/day on average). On top of that it
adds growth, summer/winter swings per item, Ontario holidays, a new item launch,
a discontinued student special, random closures, a few missing export days and
some misspelled item names, so every part of the pipeline gets exercised.

Files are written in the same multi-section layout as the TouchBistro Sales
Dashboard export the scraper downloads.
"""

from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path

import holidays as holidays_lib
import numpy as np

# Average net sales by weekday (Mon..Sun), from the real 3-year export / ~156.6 weeks.
WEEKDAY_REVENUE = np.array([1023.0, 1081.0, 1132.0, 1421.0, 2116.0, 2044.0, 1617.0])

# name, price, base units/day, start, end, seasonality ("summer", "winter", None)
MENU = [
    ("Classic", 9.99, 14, None, None, None),
    ("Classic Combo", 16.99, 16, None, None, None),
    ("Pop", 12.99, 5, date(2025, 5, 1), None, None),
    ("Pop Combo", 19.99, 5, date(2025, 5, 1), None, None),
    ("Rock", 14.99, 6, None, None, None),
    ("Rock Combo", 21.99, 7, None, None, None),
    ("Heavy Metal", 17.99, 3, None, None, None),
    ("Heavy Metal Combo", 24.99, 3, None, None, None),
    ("Country", 11.99, 3, None, None, None),
    ("Country Combo", 18.99, 3, None, None, None),
    ("Jazz", 11.99, 4, None, None, None),
    ("Jazz Combo", 18.99, 4, None, None, None),
    ("Alternative", 11.99, 1.4, None, None, None),
    ("Alternative Combo", 18.99, 0.9, None, None, None),
    ("R&B", 15.99, 3, None, None, None),
    ("R&B Combo", 23.99, 3, None, None, None),
    ("Who Let The Dogs Out", 7.99, 1.5, None, None, None),
    ("Who Let The Dogs Out Combo", 14.99, 1.0, None, None, None),
    ("Fresh-Cut Fries", 5.99, 8, None, None, None),
    ("Onion Rings", 6.99, 3, None, None, None),
    ("Poutine", 8.99, 5, None, None, "winter"),
    ("Loaded Fries", 7.99, 3, None, None, None),
    ("Chicken Tenders", 13.99, 4, date(2024, 6, 1), None, None),
    ("Milkshake", 7.99, 7, None, None, "summer"),
    ("Canned Pop", 1.99, 9, None, None, None),
    ("Student Special Classic + Pop", 11.99, 4, None, date(2026, 4, 30), None),
]

MISSPELLINGS = {"Classic Combo": ["Clssic Combo", "Classic Meal Deal", "Classic Combo Meal"]}


def _season(day: date, kind: str | None) -> float:
    phase = math.cos(2 * math.pi * (day.timetuple().tm_yday - 200) / 365.25)  # peak ~Jul 19
    base = 1 + 0.08 * phase
    if kind == "summer":
        return base * (1 + 0.45 * phase)
    if kind == "winter":
        return base * (1 - 0.30 * phase)
    return base


def _csv_line(*cells: str) -> str:
    return ",".join('"' + c.replace('"', '""') + '"' for c in cells) + "\n"


def _money(x: float) -> str:
    return f"${x:,.2f}"


def generate(folder: Path, end: date | None = None, days: int = 1096, seed: int = 7) -> int:
    """Write one CSV per day into ``folder``. Returns the number of files."""
    rng = np.random.default_rng(seed)
    end = end or date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    folder.mkdir(parents=True, exist_ok=True)
    ont = holidays_lib.country_holidays("CA", subdiv="ON", years=range(start.year, end.year + 1))

    # Scale base units so average revenue matches the real weekday totals.
    base_revenue = sum(m[1] * m[2] for m in MENU if not m[0].startswith("Student Special"))
    scale = WEEKDAY_REVENUE.mean() / base_revenue
    weekday_factor = WEEKDAY_REVENUE / WEEKDAY_REVENUE.mean()
    promo_days = {start + timedelta(days=int(d)) for d in rng.choice(days, size=days // 60, replace=False)}

    written = 0
    for offset in range(days):
        day = start + timedelta(days=offset)
        if rng.random() < 0.012:
            continue  # export missing (scraper failed that day)
        closed = (day.month, day.day) in {(12, 25), (1, 1)} or rng.random() < 0.003
        years = offset / 365.25
        store = 0.91 * 1.09**years * weekday_factor[day.weekday()] * rng.lognormal(0, 0.09)
        if day in ont:
            store *= 1.25 if (day.month, day.day) == (7, 1) else 1.12
        if day in promo_days:
            store *= 1.4

        lines: list[tuple[str, int, float]] = []
        if not closed:
            for name, price, units, first, last, season in MENU:
                if (first and day < first) or (last and day > last):
                    continue
                mu = units * scale * store * _season(day, season)
                if name.startswith("Alternative"):
                    mu *= 0.8**years  # slowly declining
                if name.startswith("Pop") and first:
                    mu *= min(1.0, 0.35 + (day - first).days / 120)  # launch ramp-up
                if name.startswith("Student Special"):
                    in_term = day.month in (1, 2, 3, 4, 9, 10, 11, 12) and day.weekday() < 5
                    mu = units * (1.0 if in_term else 0.08) * rng.lognormal(0, 0.1)
                if name == "Milkshake" and day.weekday() >= 4:
                    mu *= 1.15
                lam = rng.gamma(8.0, mu / 8.0) if mu > 0 else 0.0
                qty = int(rng.poisson(lam))
                if qty == 0:
                    continue
                if name in MISSPELLINGS and rng.random() < 0.04:
                    name = str(rng.choice(MISSPELLINGS[name]))
                lines.append((name, qty, round(qty * price, 2)))

        gross = sum(s for _, _, s in lines)
        bills = int(round(gross / 30.5)) if gross else 0
        out = [
            _csv_line("Burgertone - Sales Dashboard"),
            _csv_line("Date Range", f"{day} - {day}"),
            "\n",
            _csv_line("SALES TOTALS"),
            _csv_line("Gross Sales", "Net Sales", "Bills"),
            _csv_line(_money(gross), _money(gross * 0.985), str(bills)),
            "\n",
        ]
        if lines:
            out.append(_csv_line("SALES BY MENU ITEM"))
            out.append(_csv_line("Menu Item", "Sales", "Quantity"))
            for name, qty, sales in sorted(lines, key=lambda r: -r[2]):
                out.append(_csv_line(name, _money(sales), str(qty)))
            out.append(_csv_line("Total", _money(gross), str(sum(q for _, q, _ in lines))))
            out.append("\n")
        out.append(_csv_line("SALES BY PAYMENT TYPE"))
        out.append(_csv_line("Payment Type", "Amount", "Count", "Tips"))
        out.append(_csv_line("Card", _money(gross * 0.82), str(int(bills * 0.8)), _money(gross * 0.09)))
        out.append(_csv_line("Cash", _money(gross * 0.18), str(bills - int(bills * 0.8)), _money(0)))
        (folder / f"{day.isoformat()}.csv").write_text("".join(out))
        written += 1
    return written


# --------------------------------------------------------------------------- inventory seed
# name, unit, pack size, lead time (days), order every (days), cost per unit ($)
INGREDIENTS = [
    ("Beef patty", "each", 80, 2, 3, 1.45),
    ("Pop patty (cheese-stuffed)", "each", 40, 2, 3, 2.10),
    ("Breaded chicken fillet", "each", 40, 2, 3, 1.60),
    ("Cajun chicken breast", "each", 40, 2, 3, 1.75),
    ("Beyond patty", "each", 24, 3, 7, 2.40),
    ("Philly steak", "g", 4540, 2, 3, 0.022),
    ("Hot dog", "each", 40, 3, 7, 0.85),
    ("Chicken tenders", "each", 120, 2, 3, 0.70),
    ("Beef bacon", "slice", 150, 3, 7, 0.38),
    ("Eggs", "each", 180, 2, 7, 0.30),
    ("Brioche bun", "each", 48, 1, 2, 0.55),
    ("Hoagie roll", "each", 24, 1, 2, 0.70),
    ("Hot dog bun", "each", 24, 1, 2, 0.35),
    ("Cheddar slice", "each", 160, 3, 7, 0.18),
    ("Mozzarella", "g", 2270, 3, 7, 0.012),
    ("Shredded cheese", "g", 2270, 3, 7, 0.011),
    ("Cheese curds", "g", 2270, 2, 3, 0.016),
    ("Potatoes", "kg", 22.7, 2, 3, 1.10),
    ("Onion rings (frozen)", "kg", 4.5, 3, 7, 6.50),
    ("Lettuce", "g", 2000, 1, 2, 0.006),
    ("Tomatoes", "g", 4540, 1, 2, 0.005),
    ("Onions", "g", 4540, 2, 7, 0.002),
    ("Mushrooms", "g", 2270, 1, 2, 0.009),
    ("Pickles", "g", 3780, 3, 7, 0.004),
    ("Jalapeños", "g", 3000, 3, 7, 0.005),
    ("Green onions", "g", 500, 1, 2, 0.012),
    ("Tone sauce", "ml", 4000, 2, 7, 0.006),
    ("Mayo", "ml", 3780, 3, 7, 0.004),
    ("Sour cream", "g", 2000, 2, 7, 0.005),
    ("Gravy", "ml", 4000, 2, 3, 0.003),
    ("Ice cream", "ml", 11400, 3, 7, 0.006),
    ("Milk", "ml", 4000, 1, 3, 0.0015),
    ("Canned pop", "each", 24, 3, 7, 0.55),
]

_VEG = {"Lettuce": 15, "Onions": 15, "Pickles": 10, "Tomatoes": 25, "Tone sauce": 20}
_FRIES = {"Potatoes": 0.3}
_POP_CAN = {"Canned pop": 1}

_BURGERS = {
    "Classic": {"Beef patty": 1, "Brioche bun": 1, "Cheddar slice": 1, **_VEG},
    "Pop": {"Pop patty (cheese-stuffed)": 1, "Brioche bun": 1, "Cheddar slice": 1, **_VEG},
    "Rock": {"Beef patty": 2, "Brioche bun": 1, "Cheddar slice": 2, "Beef bacon": 2, "Mushrooms": 30, **_VEG},
    "Heavy Metal": {"Beef patty": 3, "Brioche bun": 1, "Cheddar slice": 3, "Beef bacon": 3, "Eggs": 1, "Mushrooms": 40, **_VEG},
    "Country": {"Cajun chicken breast": 1, "Brioche bun": 1, "Cheddar slice": 1, "Jalapeños": 10, "Lettuce": 15, "Pickles": 10, "Tomatoes": 25, "Tone sauce": 20},
    "Jazz": {"Breaded chicken fillet": 1, "Brioche bun": 1, "Cheddar slice": 1, "Lettuce": 15, "Pickles": 10, "Tomatoes": 25, "Mayo": 20},
    "Alternative": {"Beyond patty": 1, "Brioche bun": 1, "Cheddar slice": 1, **_VEG},
    "R&B": {"Philly steak": 150, "Hoagie roll": 1, "Mozzarella": 40, "Onions": 40, "Mushrooms": 30, "Jalapeños": 10, "Mayo": 20},
    "Who Let The Dogs Out": {"Hot dog": 1, "Hot dog bun": 1},
}

RECIPES: dict[str, dict[str, float]] = {}
for _name, _lines in _BURGERS.items():
    RECIPES[_name] = dict(_lines)
    combo = dict(_lines)
    for k, v in {**_FRIES, **_POP_CAN}.items():
        combo[k] = combo.get(k, 0) + v
    RECIPES[f"{_name} Combo"] = combo
RECIPES.update(
    {
        "Fresh-Cut Fries": dict(_FRIES),
        "Onion Rings": {"Onion rings (frozen)": 0.2},
        "Poutine": {**_FRIES, "Cheese curds": 100, "Gravy": 150},
        "Loaded Fries": {**_FRIES, "Shredded cheese": 50, "Sour cream": 30, "Green onions": 10, "Tomatoes": 25},
        "Chicken Tenders": {"Chicken tenders": 3, **_FRIES},
        "Chicken Dance Combo": {"Chicken tenders": 3, **_FRIES, **_POP_CAN},
        "Gravy": {"Gravy": 120},
        "Milkshake": {"Ice cream": 300, "Milk": 150},
        "Canned Pop": dict(_POP_CAN),
        "Student Special Classic + Pop": {**_BURGERS["Classic"], **_POP_CAN},
    }
)
