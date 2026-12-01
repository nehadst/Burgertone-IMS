from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.data import demo
from app.data.aliases import Aliases
from app.data.sales import SalesData
from app.data.sources import load_folder

DEMO_END = date(2026, 6, 30)


def write_day(folder: Path, day: date, items: list[tuple[str, int, float]]) -> None:
    lines = ['"Burgertone - Sales Dashboard"', "", '"SALES TOTALS"', '"Gross Sales","Bills"', '"$100.00","3"', ""]
    if items:
        lines += ['"SALES BY MENU ITEM"', '"Menu Item","Sales","Quantity"']
        lines += [f'"{n}","${s:,.2f}","{q}"' for n, q, s in items]
        lines += ['"Total","$1.00","1"', ""]
    lines += ['"SALES BY PAYMENT TYPE"', '"Payment Type","Amount","Count","Tips"', '"Card","$1.00","1","$0.00"']
    (folder / f"{day.isoformat()}.csv").write_text("\n".join(lines) + "\n")


@pytest.fixture(scope="session")
def demo_folder(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("demo") / "reports"
    demo.generate(folder, end=DEMO_END, days=400)
    return folder


@pytest.fixture(scope="session")
def demo_sales(demo_folder, tmp_path_factory) -> SalesData:
    aliases = Aliases(tmp_path_factory.mktemp("cfg") / "aliases.json")
    return SalesData(load_folder(demo_folder, aliases), demo=True, source=str(demo_folder))


@pytest.fixture(scope="session")
def forecast_result(demo_sales):
    from app.forecasting.service import ForecastService

    return ForecastService(demo_sales, horizon=14, folds=3).run()
