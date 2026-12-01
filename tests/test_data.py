from datetime import date

import numpy as np
import pandas as pd
import pytest

from app.data.aliases import Aliases
from app.data.sales import SalesData
from app.data.sources import load_folder
from app.data.touchbistro import ParseError, date_from_filename, parse_file, parse_money, parse_touchbistro

from .conftest import write_day


def test_parse_money():
    assert parse_money("$1,234.50") == 1234.5
    assert parse_money("(12.00)") == -12.0
    assert parse_money("") == 0.0
    assert parse_money("7") == 7.0


def test_date_from_filename():
    assert date_from_filename("2025-01-12.csv") == date(2025, 1, 12)
    assert date_from_filename("Burgertone-SalesDashboard-2025-01-12-2025-01-12.csv") == date(2025, 1, 12)
    with pytest.raises(ParseError):
        date_from_filename("Burgertone-SalesDashboard-2025-01-01-2025-01-31.csv")


def test_multi_section_file_with_uneven_columns():
    text = "\n".join([
        '"Burgertone - Sales Dashboard"',
        '"SALES TOTALS"',
        '"Gross Sales","Net Sales","Bills"',
        '"$1,573.25","$1,500.00","48"',
        "",
        '"SALES BY MENU ITEM"',
        '"Menu Item","Sales","Quantity"',
        '"Classic","$199.80","20"',
        '"R&B Combo","$1,023.36","48"',
        '"Subtotal","$1,223.16","68"',
        '"Total","$1,223.16","68"',
        "",
        '"SALES BY PAYMENT TYPE"',
        '"Payment Type","Amount","Count","Tips","Extra"',
        '"Card","$1,000.00","40","$90.00","x"',
    ])
    rep = parse_touchbistro(text, date(2025, 1, 12))
    assert rep.items == [("Classic", 20.0, 199.8), ("R&B Combo", 48.0, 1023.36)]


def test_header_by_name_any_column_order():
    text = '"SALES BY MENU ITEM"\n"Quantity","Menu Item","Net Sales","Gross Sales"\n"3","Poutine","$26.97","$27.00"\n'
    rep = parse_touchbistro(text, date(2025, 1, 1))
    assert rep.items == [("Poutine", 3.0, 26.97)]  # net sales preferred over gross


def test_unknown_header_detects_money_column():
    text = '"SALES BY MENU ITEM"\n"A","B","C"\n"Classic","20","$199.80"\n'
    rep = parse_touchbistro(text, date(2025, 1, 1))
    assert rep.items == [("Classic", 20.0, 199.8)]
    assert rep.warnings


def test_closed_day_export_has_no_items():
    text = '"SALES TOTALS"\n"Gross Sales"\n"$0.00"\n'
    assert parse_touchbistro(text, date(2025, 12, 25)).items == []


def test_plain_table_format():
    text = "date,item_name,quantity,sales\n2025-01-01,Classic,3,29.97\n2025-01-02,Classic,1,9.99\n"
    reps = parse_file("anything.csv", text)
    assert {r.day: r.items for r in reps} == {date(2025, 1, 1): [("Classic", 3.0, 29.97)], date(2025, 1, 2): [("Classic", 1.0, 9.99)]}


def test_day_table_from_scraper():
    text = ("item_name,quantity,sales,gross_sales,void_quantity,menu_group,sales_category\n"
            "Classic Burger Combo 1,19.0,352.87,352.87,0.0,Combos 1,Food\nToneSauce,7.0,0.00,0.00,0.0,Sides,Sides\n")
    rep = parse_file("2025-03-16.csv", text)[0]
    assert rep.day == date(2025, 3, 16)
    assert rep.items == [("Classic Burger Combo 1", 19.0, 352.87), ("ToneSauce", 7.0, 0.0)]
    closed = parse_file("2025-12-25.csv", "item_name,quantity,sales,gross_sales,void_quantity,menu_group,sales_category\n")[0]
    assert closed.items == [] and closed.day == date(2025, 12, 25)


def test_aliases_ignore_non_items(tmp_path):
    aliases = Aliases(tmp_path / "aliases.json")
    assert aliases.canonical("To Go") is None
    assert aliases.canonical("Album (Veggie Fries") == "Loaded Fries"
    assert aliases.canonical("Rock Burger Combo") == "Rock Combo"


def test_aliases_are_exact_not_partial(tmp_path):
    aliases = Aliases(tmp_path / "aliases.json")
    assert aliases.canonical("Clssic Combo") == "Classic Combo"
    assert aliases.canonical("  classic   BURGER ") == "Classic"
    # The old regex mapped anything containing "classic" to the Classic burger.
    assert aliases.canonical("Student Special Classic + Pop") == "Student Special Classic + Pop"


def test_zero_fill_closed_and_missing_days(tmp_path):
    folder = tmp_path / "reports"
    folder.mkdir()
    write_day(folder, date(2025, 3, 1), [("Classic", 10, 99.9), ("Poutine", 2, 17.98)])
    write_day(folder, date(2025, 3, 2), [("Classic", 6, 59.94)])  # no poutine sold -> 0
    write_day(folder, date(2025, 3, 3), [])  # closed
    # 2025-03-04 missing entirely
    write_day(folder, date(2025, 3, 5), [("classic", 4, 39.96), ("Pop", 1, 12.99)])  # lowercase merges; Pop launches
    sd = SalesData(load_folder(folder, Aliases(tmp_path / "a.json")))

    assert list(sd.calendar["status"]) == ["open", "open", "closed", "missing", "open"]
    assert sd.items == ["Classic", "Poutine", "Pop"]
    assert sd.qty["Poutine"].tolist()[:2] == [2.0, 0.0]
    assert np.isnan(sd.qty["Classic"].iloc[2]) and np.isnan(sd.qty["Classic"].iloc[3])
    assert np.isnan(sd.qty["Pop"].iloc[0])  # not on the menu yet: unknown, not zero
    # Average per open day includes the zero day: (2 + 0 + 0) / 3
    assert sd.qty["Poutine"].mean() == pytest.approx(2 / 3)


def test_demo_data_loads_cleanly(demo_sales):
    assert not demo_sales.problems
    assert "Clssic Combo" not in demo_sales.items  # misspellings merged
    assert "Classic Combo" in demo_sales.items
    status = demo_sales.calendar["status"]
    assert (status == "missing").sum() > 0 and (status == "closed").sum() > 0
    # Christmas is closed in the demo
    assert status[pd.Timestamp("2025-12-25")] == "closed"
