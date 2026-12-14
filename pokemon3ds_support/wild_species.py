"""Wild-only Gen 6 species-name lookup.

The English resource is the toolkit's existing verified species table.  Its
first line is the Egg entry, so subsequent line numbers are National Dex IDs.
"""
from __future__ import annotations

from pathlib import Path

_RESOURCE = Path(__file__).resolve().parent / 'data' / 'species_names_en.txt'


def _load_names() -> dict[int, str]:
    try:
        lines = _RESOURCE.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return {}
    return {index: name.strip() for index, name in enumerate(lines)
            if index > 0 and name.strip()}


SPECIES_NAMES = _load_names()


def species_name(species: object) -> str:
    """Return a verified name or an explicit safe numeric fallback."""
    if isinstance(species, bool):
        return f"Unknown species (#{species})"
    try:
        number = int(species)
    except (TypeError, ValueError):
        return "Unknown species"
    return SPECIES_NAMES.get(number, f"Unknown species (#{number})")
