"""Conservative merger of battle dialogue and existing Auto Catch state."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from .battle_text_mapping import event_for_verified_rom_entry


@dataclass(frozen=True)
class BattleEvent:
    event: str
    verified: bool
    reason: str
    runtime_message_id: int | None = None
    text_file: int | None = None
    text_entry: int | None = None
    decoded_text: str = ""
    evidence: dict | None = None

    def as_dict(self):
        return asdict(self)


def classify_battle_event(dialogue=None, *, postcapture=None, command_menu_same_target=False,
                          field_verified=False) -> BattleEvent:
    """Classify only independently established, current state.

    Raw EXPH IDs never enter the ROM lookup.  A valid same-target command menu
    remains the existing authoritative breakout detector.
    """
    if field_verified:
        return BattleEvent("FIELD_RETURN", True, "existing two-positive Field verifier passed")
    if command_menu_same_target:
        return BattleEvent("BALL_BREAKOUT", True,
                           "fresh same-target battle command menu followed the throw")
    if postcapture is not None and getattr(postcapture, "state", None) in (
            "POKEDEX_REGISTRATION", "NICKNAME_PROMPT", "TRANSFER"):
        return BattleEvent("CAPTURE_SUCCESS_CANDIDATE", False,
                           "fresh known post-capture screen is candidate evidence; not a battle-text proof",
                           evidence=getattr(postcapture, "evidence", None))
    if dialogue is None or not getattr(dialogue, "active", False):
        return BattleEvent("UNKNOWN", False, "no active validated battle dialogue owner")
    if getattr(dialogue, "text_file", None) is not None and getattr(dialogue, "text_entry", None) is not None:
        resolved = event_for_verified_rom_entry(dialogue.text_file, dialogue.text_entry)
        if resolved["event"] != "UNKNOWN":
            return BattleEvent(resolved["event"], True, resolved["reason"],
                               dialogue.runtime_message_id, dialogue.text_file,
                               dialogue.text_entry, dialogue.text, dialogue.evidence)
    if dialogue.message_id == "LEVEL_UP_DIALOGUE" and dialogue.verified:
        return BattleEvent("LEVEL_UP", True, dialogue.reason, dialogue.runtime_message_id,
                           decoded_text=dialogue.text, evidence=dialogue.evidence)
    if dialogue.message_id in ("MOVE_LEARNING_INFORMATION", "MOVE_LEARNING_CHOICE_AMBIGUOUS"):
        return BattleEvent("MOVE_LEARNING", False,
                           "valid EXPH group, but current move-learning page remains ambiguous",
                           dialogue.runtime_message_id, evidence=dialogue.evidence)
    return BattleEvent("UNKNOWN", False,
                       "active EXPH runtime ID has no verified text-file/entry mapping",
                       getattr(dialogue, "runtime_message_id", None),
                       decoded_text=getattr(dialogue, "text", ""), evidence=getattr(dialogue, "evidence", None))
