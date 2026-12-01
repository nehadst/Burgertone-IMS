"""Load daily exports from a folder (and optionally sync them from GCS first)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

from .aliases import Aliases, normalize
from .touchbistro import ParseError, parse_file

log = logging.getLogger(__name__)


@dataclass
class LoadResult:
    sales: pd.DataFrame  # columns: date, item, qty, sales (one row per item per day sold)
    report_days: set[date]  # days that have an export (sold nothing => closed)
    files: int = 0
    problems: list[str] = field(default_factory=list)


def load_folder(folder: Path, aliases: Aliases) -> LoadResult:
    rows: list[tuple[date, str, float, float]] = []
    report_days: set[date] = set()
    problems: list[str] = []
    files = sorted(p for p in folder.rglob("*.csv") if p.is_file())
    for path in files:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if not text.strip():
            problems.append(f"{path.name}: empty file (failed download?), day treated as missing")
            continue
        try:
            reports = parse_file(path.name, text)
        except (ParseError, ValueError) as exc:
            problems.append(f"{path.name}: {exc}")
            continue
        for rep in reports:
            if rep.day in report_days:
                problems.append(f"{path.name}: {rep.day} appears in more than one file; using both")
            report_days.add(rep.day)
            problems.extend(f"{path.name}: {w}" for w in rep.warnings)
            for name, qty, amount in rep.items:
                item = aliases.canonical(name)
                if item is not None:  # None = not a menu item ("To Go", gift cards)
                    rows.append((rep.day, item, qty, amount))

    df = pd.DataFrame(rows, columns=["date", "item", "qty", "sales"])
    if not df.empty:
        df["date"] = pd.to_datetime(df["date"])
        # Same item with different capitalisation -> one item, shown with its most common spelling.
        df["key"] = df["item"].map(normalize)
        display = df.groupby("key")["item"].agg(lambda s: s.value_counts().index[0])
        df["item"] = df["key"].map(display)
        df = df.groupby(["date", "item"], as_index=False)[["qty", "sales"]].sum()
        df = df[df["qty"] > 0].sort_values(["date", "item"]).reset_index(drop=True)
    for p in problems[:20]:
        log.warning(p)
    return LoadResult(sales=df, report_days=report_days, files=len(files), problems=problems)


def sync_from_gcs(bucket_name: str, prefix: str, dest: Path) -> int:
    """Download any exports in the bucket that are not in ``dest`` yet. Returns the count."""
    from google.cloud import storage  # optional dependency

    client = storage.Client()  # uses GOOGLE_APPLICATION_CREDENTIALS
    dest.mkdir(parents=True, exist_ok=True)
    new = 0
    for blob in client.bucket(bucket_name).list_blobs(prefix=prefix):
        if not blob.name.endswith(".csv"):
            continue
        target = dest / Path(blob.name).name
        if target.exists() and target.stat().st_size == blob.size:
            continue
        blob.download_to_filename(target)
        new += 1
    return new
