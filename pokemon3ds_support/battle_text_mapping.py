"""Version-scoped X/Y ROM text catalogue.

This is source metadata, not a runtime EXPH dispatch table.  A caller must
provide an independently verified ``(text_file, text_entry)`` before an entry
may classify the live message.
"""
from __future__ import annotations

ROM_PROFILE = "XY_ROM_ENGLISH"
ROM_ARCHIVE_PATH = "romfs/a/0/7/4"
CATALOGUE_STATUS = "ROM_CATALOG_ONLY"

_ROWS = (
    (124, 62, "LEVEL_UP"),
    (124, 63, "BALL_BREAKOUT_0_SHAKES"), (124, 64, "BALL_BREAKOUT_1_SHAKE"),
    (124, 65, "BALL_BREAKOUT_2_SHAKES"), (124, 66, "BALL_BREAKOUT_3_SHAKES"),
    (124, 67, "CAPTURE_SUCCESS"), (124, 68, "POKEDEX_REGISTERED_TEXT"),
    (124, 75, "PLAYER_ESCAPED"), (124, 76, "ESCAPE_FAILED"),
    (124, 77, "ESCAPE_PREVENTED"), (124, 78, "TARGET_FLED"),
    (125, 0, "TARGET_FAINTED_PARTY"), (125, 1, "TARGET_FAINTED_WILD"),
    (125, 2, "TARGET_FAINTED_OPPOSING"),
    (12, 4, "MOVE_LEARNING_INTRO_AND_FIRST_CHOICE"),
    (12, 7, "GIVE_UP_LEARNING_PROMPT"),
    (121, 0, "NICKNAME_PROMPT"), (121, 1, "TRANSFER_TO_PC"),
)
ROM_TEXT_ENTRIES = {(text_file, entry): event for text_file, entry, event in _ROWS}


def event_for_verified_rom_entry(text_file: int | None, text_entry: int | None) -> dict:
    """Resolve only an explicit, independently verified ROM resource pair."""
    key = (text_file, text_entry)
    event = ROM_TEXT_ENTRIES.get(key)
    if event is None:
        return {"event": "UNKNOWN", "status": CATALOGUE_STATUS,
                "reason": "no catalogued X/Y text entry"}
    return {"event": event, "text_file": text_file, "text_entry": text_entry,
            "status": "VERIFIED_ROM_CATALOGUE_ONLY",
            "reason": "ROM entry is known, but still requires a verified live resource pair"}
