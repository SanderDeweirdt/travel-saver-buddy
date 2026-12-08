"""Airport names for IATA codes: `Frankfurt (FRA)` instead of a bare `FRA`.

The list ships with the `airportsdata` package, so nothing is fetched or stored. A code the list
does not know is shown as itself: a name must never hide the code.
"""

from __future__ import annotations

import unicodedata
from functools import lru_cache


@lru_cache(maxsize=1)
def _table() -> dict[str, dict]:
    import airportsdata

    return airportsdata.load("IATA")


def _entry(code: str | None) -> tuple[str, dict | None]:
    key = (code or "").strip().upper()
    return key, (_table().get(key) if key else None)


def place_name(code: str | None) -> str:
    """`City (CODE)`; the airport's name when the data has no city; the bare code when unknown."""
    key, entry = _entry(code)
    if not key:
        return ""
    label = (entry or {}).get("city") or (entry or {}).get("name")
    return f"{label} ({key})" if label else key


def _plain(text: str) -> str:
    """Lower-case without accents, so "Hà Nội" is found by typing "ha noi"."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c)).replace("đ", "d")


def airport_search_text(code: str) -> str:
    """Lower-case text a picker matches typing against: city, airport name, country, code."""
    key, entry = _entry(code)
    if entry is None:
        return key.lower()
    parts = (entry.get("city"), entry.get("name"), entry.get("country"), key)
    words = " ".join(p for p in parts if p)
    city = entry.get("city") or ""
    return _plain(f"{words} {city.replace(' ', '')}")  # "hanoi" finds "Hà Nội"
