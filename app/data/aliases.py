"""Menu item name cleanup.

POS item names drift over time (typos, renamed buttons, "Combo 1" vs "Combo").
``data/item_aliases.json`` maps any spelling to the name you want in reports.
Matching is exact after lowercasing and collapsing spaces. The old version used
partial regex matching, so anything containing "classic" (fries, shakes, a
student special) was silently counted as a Classic burger.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

DEFAULT_ALIASES = {
    "clssic combo": "Classic Combo",
    "classic meal deal": "Classic Combo",
    "classic combo meal": "Classic Combo",
    "classic burger combo 1": "Classic Combo",
    "classic burger": "Classic",
}


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", str(name)).strip().lower()


class Aliases:
    def __init__(self, path: Path):
        self.path = path
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(DEFAULT_ALIASES, indent=2) + "\n")
        raw = json.loads(path.read_text() or "{}")
        self.mapping = {normalize(k): v.strip() for k, v in raw.items()}

    def canonical(self, name: str) -> str:
        clean = re.sub(r"\s+", " ", str(name)).strip()
        return self.mapping.get(normalize(clean), clean)
