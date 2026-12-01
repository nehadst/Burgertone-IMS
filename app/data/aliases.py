"""Menu item name cleanup.

POS item names drift over time (typos, renamed buttons, "Combo 1" vs "Combo",
online-menu copies like "Rock Burger" next to "Rock"). ``data/item_aliases.json``
maps any spelling to the name you want in reports; map a name to ``null`` to
drop it (order-type markers such as "To Go" that TouchBistro lists as items).
Matching is exact after lowercasing and collapsing spaces. The old version used
partial regex matching, so anything containing "classic" (fries, shakes, a
student special) was silently counted as a Classic burger.

The defaults below come from Burgertone's TouchBistro exports, June 2022 to March 2025.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

DEFAULT_ALIASES: dict[str, str | None] = {
    # Classic combo, renamed several times
    "classic burger combo 1": "Classic Combo",
    "classic meal deal": "Classic Combo",
    "classic combo meal": "Classic Combo",
    "clssic combo": "Classic Combo",
    # Online-menu copies of the same burgers
    "classic burger": "Classic",
    "rock burger": "Rock",
    "jazz burger": "Jazz",
    "heavy metal burger": "Heavy Metal",
    "pop burger": "Pop",
    "rock burger combo": "Rock Combo",
    "jazz burger combo": "Jazz Combo",
    "jazz meal deal": "Jazz Combo",
    "heavy metal burger combo": "Heavy Metal Combo",
    "pop burger combo": "Pop Combo",
    "pop burger combo 1": "Pop Combo",
    "country burger combo": "Country Combo",
    "alternative burger combo": "Alternative Combo",
    "hot dog combo": "Who Let The Dogs Out Combo",
    # Sides and drinks: POS names -> plain names (matches the recipes)
    "featuring": "Fresh-Cut Fries",
    "loops": "Onion Rings",
    "remix (poutine)": "Poutine",
    "album (veggie fries": "Loaded Fries",  # truncated in the POS
    "chicken tenders & fries": "Chicken Tenders",
    "shake it off": "Milkshake",
    "pop can": "Canned Pop",
    "soft drink": "Canned Pop",
    "family meal 2.0": "Family Meal",
    # Spelling/case drift in the POS (e.g. "JAZZ", "POP", "R&B combo" since 2025)
    "jazz": "Jazz",
    "pop": "Pop",
    "rock": "Rock",
    "classic": "Classic",
    "country": "Country",
    "alternative": "Alternative",
    "heavy metal": "Heavy Metal",
    "r&b": "R&B",
    "r&b combo": "R&B Combo",
    "who let the dogs out": "Who Let The Dogs Out",
    "tone sauce on the side": "Tone Sauce (side)",
    "tonesauce": "Tone Sauce (side)",
    # Not menu items
    "to go": None,
    "dine in": None,
    "gift card value add": None,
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
        self.mapping = {normalize(k): (v.strip() if isinstance(v, str) and v.strip() else None) for k, v in raw.items()}

    def canonical(self, name: str) -> str | None:
        """Report name for a POS item name, or None if it should be ignored."""
        clean = re.sub(r"\s+", " ", str(name)).strip()
        return self.mapping.get(normalize(clean), clean)
