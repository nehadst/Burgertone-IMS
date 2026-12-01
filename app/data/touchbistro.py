"""Parsers for daily sales exports.

Two layouts are accepted:

1. TouchBistro "Sales Dashboard" CSV (what the scraper downloads). It is a
   multi-section file: a title row such as ``SALES BY MENU ITEM``, a header row,
   data rows, then a blank row before the next section. Sections have different
   column counts, so it cannot be read with a single ``pandas.read_csv`` call
   (the old code tried, which is why many days silently failed to load).

2. A plain table with ``date``, ``item`` and ``quantity`` columns (``sales``
   optional), for exports from other tools or hand-made corrections.

The date of a TouchBistro export comes from its filename (``2025-01-12.csv`` or
``Burgertone-SalesDashboard-2025-01-12-2025-01-12.csv``). Multi-day exports
are rejected because they cannot be split back into days.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import date

DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
TOTAL_RE = re.compile(r"^\s*(grand\s+)?(sub\s*-?\s*)?totals?\b", re.I)
MENU_SECTION = "SALES BY MENU ITEM"

NAME_HEADERS = ("menu item", "item name", "item", "name")
QTY_HEADERS = ("quantity", "qty", "count", "# sold", "sold", "items sold", "#")
SALES_HEADERS = ("net sales", "gross sales", "sales", "amount", "total", "revenue")


class ParseError(ValueError):
    pass


@dataclass
class DayReport:
    day: date
    items: list[tuple[str, float, float]] = field(default_factory=list)  # (name, qty, sales)
    warnings: list[str] = field(default_factory=list)


def parse_money(text: str) -> float:
    """'$1,234.50' -> 1234.5, '(12.00)' -> -12.0, '' -> 0.0"""
    s = str(text).strip()
    if not s or s in {"-", "--"}:
        return 0.0
    negative = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = re.sub(r"[^\d.]", "", s)
    if not s:
        raise ValueError(f"not a number: {text!r}")
    value = float(s)
    return -value if negative else value


def date_from_filename(name: str) -> date:
    found = DATE_RE.findall(name)
    if not found:
        raise ParseError(f"no YYYY-MM-DD date in filename {name!r}")
    days = {date(int(y), int(m), int(d)) for y, m, d in found}
    if len(days) > 1:
        raise ParseError(f"{name!r} covers more than one day; export one day per file")
    return days.pop()


def _rows(text: str) -> list[list[str]]:
    text = text.lstrip("﻿")
    return [[c.strip() for c in row] for row in csv.reader(io.StringIO(text))]


def _is_blank(row: list[str]) -> bool:
    return not any(c for c in row)


def _find_col(header: list[str], candidates: tuple[str, ...]) -> int | None:
    lowered = [h.lower().strip() for h in header]
    for cand in candidates:  # candidates are in priority order
        for i, h in enumerate(lowered):
            if h == cand or h.startswith(cand + " ") or h.startswith(cand + "("):
                return i
    return None


def _looks_like_money(values: list[str]) -> bool:
    return any("$" in v or "." in v for v in values if v)


def parse_touchbistro(text: str, day: date) -> DayReport:
    rows = _rows(text)
    report = DayReport(day=day)

    start = None
    for i, row in enumerate(rows):
        if any(c.upper() == MENU_SECTION for c in row):
            start = i
            break
    if start is None:
        # A dashboard export with no menu-item section means nothing was sold
        # (closed day). Anything else is probably the wrong report type.
        if any("SALES" in c.upper() for row in rows for c in row):
            return report
        raise ParseError(f"no '{MENU_SECTION}' section found")

    # Header is the first non-blank row after the title.
    j = start + 1
    while j < len(rows) and _is_blank(rows[j]):
        j += 1
    if j >= len(rows):
        return report
    header = rows[j]
    body: list[list[str]] = []
    for row in rows[j + 1 :]:
        if _is_blank(row):
            break
        if len([c for c in row if c]) == 1 and row[0].isupper() and len(row[0]) > 3:
            break  # next section title
        body.append(row)

    name_i = _find_col(header, NAME_HEADERS)
    qty_i = _find_col(header, QTY_HEADERS)
    sales_i = _find_col(header, SALES_HEADERS)
    if name_i is None or qty_i is None:
        # Unknown header: fall back to the layout the original parser assumed
        # (name, sales, quantity), but check which column actually holds money.
        name_i = 0
        col1 = [r[1] for r in body if len(r) > 2]
        col2 = [r[2] for r in body if len(r) > 2]
        if _looks_like_money(col2) and not _looks_like_money(col1):
            qty_i, sales_i = 1, 2
        else:
            sales_i, qty_i = 1, 2
        report.warnings.append(f"unrecognised menu-item header {header!r}; assumed name/sales/qty columns")

    for row in body:
        if len(row) <= max(name_i, qty_i, sales_i or 0):
            continue
        name = row[name_i]
        if not name or TOTAL_RE.match(name):
            continue
        try:
            qty = parse_money(row[qty_i])
            sales = parse_money(row[sales_i]) if sales_i is not None else 0.0
        except ValueError:
            report.warnings.append(f"skipped unreadable row {row!r}")
            continue
        if qty == 0 and sales == 0:
            continue
        report.items.append((name, qty, sales))
    return report


def parse_table(text: str) -> list[DayReport]:
    """Plain table with date/item/quantity[/sales] columns -> one report per date."""
    rows = _rows(text)
    if not rows:
        return []
    header = [h.lower() for h in rows[0]]
    date_i = _find_col(header, ("date", "business date", "day"))
    name_i = _find_col(header, ("item_name",) + NAME_HEADERS)
    qty_i = _find_col(header, QTY_HEADERS)
    sales_i = _find_col(header, SALES_HEADERS)
    if date_i is None or name_i is None or qty_i is None:
        raise ParseError("table needs date, item and quantity columns")
    by_day: dict[date, DayReport] = {}
    for row in rows[1:]:
        if _is_blank(row) or len(row) <= max(date_i, name_i, qty_i):
            continue
        m = DATE_RE.search(row[date_i])
        if not m:
            continue
        d = date(int(m[1]), int(m[2]), int(m[3]))
        rep = by_day.setdefault(d, DayReport(day=d))
        name = row[name_i]
        if not name or TOTAL_RE.match(name):
            continue
        qty = parse_money(row[qty_i])
        sales = parse_money(row[sales_i]) if sales_i is not None and sales_i < len(row) else 0.0
        rep.items.append((name, qty, sales))
    return list(by_day.values())


def parse_day_table(text: str, day: date) -> DayReport:
    """One day's items as a plain table (item_name, quantity, sales, ...). Header only = closed."""
    rows = _rows(text)
    header = [h.lower() for h in rows[0]]
    name_i = _find_col(header, ("item_name",) + NAME_HEADERS)
    qty_i = _find_col(header, QTY_HEADERS)
    sales_i = _find_col(header, SALES_HEADERS)
    rep = DayReport(day=day)
    for row in rows[1:]:
        if _is_blank(row) or len(row) <= max(name_i, qty_i):
            continue
        name = row[name_i]
        if not name or TOTAL_RE.match(name):
            continue
        qty = parse_money(row[qty_i])
        sales = parse_money(row[sales_i]) if sales_i is not None and sales_i < len(row) else 0.0
        if qty or sales:
            rep.items.append((name, qty, sales))
    return rep


def parse_file(name: str, text: str) -> list[DayReport]:
    first = _rows(text[:2000])[:1]
    header = [h.lower() for h in first[0]] if first else []
    has_qty = _find_col(header, QTY_HEADERS) is not None
    if has_qty and _find_col(header, ("date", "business date")) is not None:
        return parse_table(text)
    if has_qty and _find_col(header, ("item_name",) + NAME_HEADERS) is not None:
        return [parse_day_table(text, date_from_filename(name))]
    return [parse_touchbistro(text, date_from_filename(name))]
