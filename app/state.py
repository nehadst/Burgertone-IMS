"""Application state: loaded sales data, the trained forecast and the inventory DB."""

from __future__ import annotations

import hashlib
import logging
import pickle
import shutil
import threading
import time
from datetime import date, datetime
from pathlib import Path

from .config import Settings
from .data import demo
from .data.aliases import Aliases
from .data.sales import SalesData
from .data.sources import load_folder, sync_from_gcs
from .forecasting.service import ForecastResult, ForecastService
from .inventory import Inventory, seed_demo_counts

log = logging.getLogger(__name__)
MODEL_VERSION = "3"  # bump to invalidate cached forecasts when the model code changes


class AppState:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.lock = threading.RLock()
        self.sd: SalesData | None = None
        self.inventory: Inventory | None = None
        self.result: ForecastResult | None = None
        self.training = False
        self.train_error: str | None = None
        self.loaded_at: datetime | None = None
        self.sync_message: str | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ data
    def _has_reports(self) -> bool:
        d = self.settings.reports_dir
        return d.exists() and any(d.rglob("*.csv"))

    def _ensure_demo(self) -> Path:
        folder = self.settings.demo_dir / "reports"
        files = sorted(folder.glob("*.csv")) if folder.exists() else []
        stale = not files or (date.today() - date.fromisoformat(files[-1].stem)).days > 3
        if stale:
            log.info("generating demo data in %s", folder)
            shutil.rmtree(self.settings.demo_dir, ignore_errors=True)
            demo.generate(folder)
        return folder

    def load(self, train: bool = True) -> None:
        s = self.settings
        if s.gcs_bucket:
            try:
                n = sync_from_gcs(s.gcs_bucket, s.gcs_prefix, s.reports_dir)
                self.sync_message = f"Downloaded {n} new export(s) from gs://{s.gcs_bucket}/{s.gcs_prefix}"
            except Exception as exc:  # keep working from local files
                self.sync_message = f"GCS sync failed: {exc}"
                log.warning(self.sync_message)

        if self._has_reports():
            folder, is_demo = s.reports_dir, False
        elif s.allow_demo:
            folder, is_demo = self._ensure_demo(), True
        else:
            folder, is_demo = s.reports_dir, False
        aliases = Aliases(s.aliases_file)
        sd = SalesData(load_folder(folder, aliases), demo=is_demo, source=str(folder))

        inv = Inventory(s.db_path(is_demo))
        if inv.is_empty:
            # Real Burgertone menu and ingredients as a starting point; edit them in the app.
            inv.seed(demo.INGREDIENTS, demo.RECIPES)
            if is_demo and not sd.empty:
                seed_demo_counts(inv, sd.qty)

        with self.lock:
            self.sd, self.inventory = sd, inv
            self.result = None
            self.train_error = None
            self.loaded_at = datetime.now()
        if train and not sd.empty:
            self.train_async()

    # ------------------------------------------------------------------ model
    def _cache_path(self) -> Path:
        sd, s = self.sd, self.settings
        folder = Path(sd.source)
        h = hashlib.sha256()
        for p in sorted(folder.rglob("*.csv")):
            st = p.stat()
            h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns}".encode())
        h.update(s.aliases_file.read_bytes() if s.aliases_file.exists() else b"")
        h.update(f"{MODEL_VERSION}:{s.horizon_days}:{s.backtest_folds}:{s.holiday_country}:{s.holiday_subdiv}".encode())
        return folder.parent / ".cache" / f"forecast-{h.hexdigest()[:16]}.pkl"

    def train_async(self) -> None:
        with self.lock:
            if self.training:
                return
            self.training = True
        self._thread = threading.Thread(target=self._train, daemon=True)
        self._thread.start()

    def _train(self) -> None:
        try:
            cache = self._cache_path()
            result = None
            if cache.exists():
                try:
                    result = pickle.loads(cache.read_bytes())
                    log.info("loaded cached forecast %s", cache.name)
                except Exception:
                    result = None
            if result is None:
                s = self.settings
                result = ForecastService(self.sd, s.horizon_days, s.backtest_folds, s.holiday_country, s.holiday_subdiv).run()
                cache.parent.mkdir(parents=True, exist_ok=True)
                for old in cache.parent.glob("forecast-*.pkl"):
                    old.unlink(missing_ok=True)
                cache.write_bytes(pickle.dumps(result))
            with self.lock:
                self.result = result
        except Exception as exc:
            log.exception("training failed")
            with self.lock:
                self.train_error = str(exc)
        finally:
            with self.lock:
                self.training = False

    def wait_for_model(self, timeout: float = 300) -> None:
        t = time.time()
        while self.training and time.time() - t < timeout:
            time.sleep(0.1)

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        sd, r = self.sd, self.result
        out = {
            "demo": bool(sd and sd.demo),
            "source": sd.source if sd else None,
            "files": sd.files if sd else 0,
            "data_start": sd.start.isoformat() if sd and sd.start else None,
            "data_end": sd.end.isoformat() if sd and sd.end else None,
            "items": len(sd.items) if sd else 0,
            "active_items": len(sd.active_items) if sd and not sd.empty else 0,
            "problems": (sd.problems[:50] if sd else []),
            "problem_count": len(sd.problems) if sd else 0,
            "sync_message": self.sync_message,
            "model": {
                "state": "training" if self.training else ("error" if self.train_error else ("ready" if r else "idle")),
                "error": self.train_error,
                "chosen": r.model if r else None,
                "trained_at": r.trained_at.isoformat(timespec="seconds") if r else None,
                "seconds": round(r.seconds, 1) if r else None,
            },
        }
        if sd and not sd.empty:
            out["days"] = sd.status_counts(sd.dates[0], sd.dates[-1])
        return out
