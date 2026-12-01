"""Settings, read from environment variables (or a .env file in the project root)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name)
    return Path(value).expanduser().resolve() if value else default


@dataclass
class Settings:
    # Folder of daily TouchBistro exports (one CSV per day). If it has no CSVs,
    # the app generates demo data in data/demo/ and labels everything as demo.
    reports_dir: Path = field(default_factory=lambda: _path("REPORTS_DIR", PROJECT_ROOT / "data" / "reports"))
    demo_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data" / "demo")
    aliases_file: Path = field(default_factory=lambda: _path("ALIASES_FILE", PROJECT_ROOT / "data" / "item_aliases.json"))
    allow_demo: bool = field(default_factory=lambda: os.getenv("ALLOW_DEMO", "1") != "0")

    # Optional: pull new CSVs from the Google Cloud Storage bucket the scraper uploads to.
    gcs_bucket: str | None = field(default_factory=lambda: os.getenv("GCS_BUCKET") or None)
    gcs_prefix: str = field(default_factory=lambda: os.getenv("GCS_PREFIX", "reports/"))

    # Public holidays used as forecast features (Burgertone is in Ontario, Canada).
    holiday_country: str = field(default_factory=lambda: os.getenv("HOLIDAY_COUNTRY", "CA"))
    holiday_subdiv: str | None = field(default_factory=lambda: os.getenv("HOLIDAY_SUBDIV", "ON") or None)

    # Forecasting
    horizon_days: int = field(default_factory=lambda: int(os.getenv("FORECAST_HORIZON", "14")))
    backtest_folds: int = field(default_factory=lambda: int(os.getenv("BACKTEST_FOLDS", "6")))
    service_level: float = field(default_factory=lambda: float(os.getenv("SERVICE_LEVEL", "0.95")))

    def db_path(self, demo: bool) -> Path:
        override = os.getenv("DB_PATH")
        if override:
            return Path(override).expanduser().resolve()
        return (self.demo_dir if demo else PROJECT_ROOT / "data") / "burgertone.db"


settings = Settings()
