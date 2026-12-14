"""Conservative, read-only daycare dialogue state reader.

The existing XY post-capture readers validate their own owners and offsets.  No
equivalent daycare owner/menu chain has yet been proven, so this module keeps
the public API in place while refusing to turn ``egg_ready`` or a stale generic
two-choice menu into an actionable state.  A supervised research capture can
feed the bounded fields below once their ownership is verified.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from enum import Enum
from typing import Mapping, Any
import struct


def read_live_daycare_menu(g, trainer, profile, *, phase: str = "FIRST"):
    """Read the bounded Y 1.5 daycare menu from the existing state chain.

    The repeated captures established the event-owned menu object and cursor:
    ``event + 0x5c -> menu + 0xbc`` (mirrored at ``event + 0x60``).  Prompt
    identity is sequence-scoped: ``FIRST`` is the egg-offer choice and
    ``SECOND`` is the follow-up rejection confirmation.  This avoids treating
    a generic two-choice menu as daycare unless the verified egg-ready/lane
    gates and active Fieldmap event are all present.
    """
    if phase not in ("FIRST", "SECOND"):
        return DaycareDialogueObservation(reason="invalid daycare menu phase")
    try:
        from .breeding_movement import BreedingLane, read_profile_position
        lane = BreedingLane()
        pos = read_profile_position(g.read, profile)
        if not lane.contains(pos.xyz):
            return DaycareDialogueObservation(reason="player is outside the verified daycare lane",
                                               evidence={"position": pos.xyz, "facing": pos.facing})
        ready_a, ready_b = g.read(0x08C80124, 1)[0], g.read(0x08C80124, 1)[0]
        if ready_a != ready_b or ready_a != 1:
            return DaycareDialogueObservation(reason="egg-ready is not stably active")
        # The daycare captures use a different linked menu offset from the
        # starter nickname menu: event+0x5C points at the menu object and
        # event+0x60 points at its mirror.  The pane readiness bit may be zero
        # while the rendered choice is already actionable, so it is not used
        # as a menu gate here.
        event_address = int(profile.get("event", {}).get("pointer_address", 0x08C61BF8))
        event = struct.unpack("<I", g.read(event_address, 4))[0]
        if event != 0x08803BA4:
            return DaycareDialogueObservation(reason="active daycare event owner is not verified",
                                               evidence={"event": hex(event)})
        menu_ptr = struct.unpack("<I", g.read(event + 0x5C, 4))[0]
        mirror_ptr = struct.unpack("<I", g.read(event + 0x60, 4))[0]
        if not (0x08000000 <= menu_ptr < 0x10000000 and menu_ptr % 4 == 0 and
                0x08000000 <= mirror_ptr < 0x10000000 and mirror_ptr % 4 == 0):
            return DaycareDialogueObservation(reason="daycare menu links are invalid")
        cursor = struct.unpack("<I", g.read(menu_ptr + 0xBC, 4))[0]
        mirror_cursor = struct.unpack("<I", g.read(mirror_ptr + 0x80, 4))[0]
        if cursor not in (0, 1) or mirror_cursor != cursor:
            return DaycareDialogueObservation(reason="daycare cursor/mirror is unstable",
                                               evidence={"menu": hex(menu_ptr), "cursor": cursor,
                                                         "mirror": mirror_cursor})
        menu = {"pointer": menu_ptr, "mirror": mirror_ptr, "count": 2,
                "cursor": cursor, "vtable": struct.unpack("<I", g.read(menu_ptr, 4))[0]}
        state = (DaycareState.FIRST_YES_SELECTED if cursor == 0 else DaycareState.FIRST_NO_SELECTED) if phase == "FIRST" else \
                (DaycareState.SECOND_YES_SELECTED if cursor == 0 else DaycareState.SECOND_NO_SELECTED)
        evidence = {"source": "Y15_event_owned_daycare_menu", "phase": phase,
                    "event": hex(event), "process": "FieldmapProc",
                    "menu": menu, "position": pos.xyz, "facing": pos.facing,
                    "egg_ready": ready_a, "cursor_address": "event+0x5C->menu+0xBC",
                    "mirror_address": "event+0x60->mirror+0x80",
                    "owner_confidence": "REPEATED_DAYCARE_CAPTURE_CHAIN"}
        return DaycareDialogueObservation(state, True, True, cursor, 2,
                                          "Y15_event_owned_daycare_menu", "verified bounded daycare menu", evidence)
    except Exception as exc:
        return DaycareDialogueObservation(reason=f"daycare menu read failed: {exc}")


def read_live_daycare_final_message(g, profile):
    """Recognize the final rejection acknowledgement from the owned pane.

    The visible text is stored in the existing message-marker object.  The
    bounded capture chain consistently exposes it at marker ``+0x3C0``; two
    identical reads are required before this becomes actionable.
    """
    try:
        event_address = int(profile.get("event", {}).get("pointer_address", 0x08C61BF8))
        event = struct.unpack("<I", g.read(event_address, 4))[0]
        if event != 0x08803BA4:
            return DaycareDialogueObservation(reason="active daycare event owner is not verified")
        context = struct.unpack("<I", g.read(0x005EDA08, 4))[0]
        field = struct.unpack("<I", g.read(context + 0x48, 4))[0]
        manager = struct.unpack("<I", g.read(field + 0x194, 4))[0]
        marker = struct.unpack("<I", g.read(manager + 0x34, 4))[0]
        # The marker link is also available through the validated pane chain;
        # reject malformed pointers before reading text.
        if not (0x08000000 <= marker < 0x10000000 and marker % 4 == 0):
            return DaycareDialogueObservation(reason="dialogue marker pointer is invalid")
        raw1, raw2 = g.read(marker + 0x3C0, 0x80), g.read(marker + 0x3C0, 0x80)
        if raw1 != raw2:
            return DaycareDialogueObservation(reason="final message text is unstable")
        text = raw1.decode("utf-16le", "ignore").split("\x00", 1)[0].replace("\x00", "")
        normalized = " ".join(text.casefold().split())
        if "well then, i’ll hang on to it" not in normalized and "well then, i'll hang on to it" not in normalized:
            return DaycareDialogueObservation(reason="current owned message is not final rejection acknowledgement",
                                               evidence={"marker": hex(marker), "text": text})
        return DaycareDialogueObservation(DaycareState.REJECTION_FINAL_DIALOGUE, True, True,
                                          owner="Y15_event_owned_final_rejection_message",
                                          reason="owned final rejection acknowledgement is stable",
                                          evidence={"event": hex(event), "marker": hex(marker),
                                                    "text_offset": "+0x3C0", "text": text})
    except Exception as exc:
        return DaycareDialogueObservation(reason=f"final rejection message read failed: {exc}")


class DaycareState(str, Enum):
    FIELD = "FIELD"
    NPC_INTERACTION = "DAYCARE_NPC_INTERACTION"
    EGG_OFFER = "EGG_OFFER"
    FIRST_YES_NO = "FIRST_YES_NO"
    FIRST_YES_SELECTED = "FIRST_YES_SELECTED"
    FIRST_NO_SELECTED = "FIRST_NO_SELECTED"
    FIRST_NO_CONFIRMED = "FIRST_NO_CONFIRMED"
    SECOND_CONFIRMATION = "SECOND_CONFIRMATION"
    SECOND_YES_SELECTED = "SECOND_YES_SELECTED"
    SECOND_NO_SELECTED = "SECOND_NO_SELECTED"
    SECOND_NO_CONFIRMED = "SECOND_NO_CONFIRMED"
    REJECTION_FINAL_DIALOGUE = "REJECTION_FINAL_DIALOGUE"
    YES_NO = "YES_NO"
    YES_SELECTED = "YES_SELECTED"
    NO_SELECTED = "NO_SELECTED"
    REJECTION_COMPLETE = "REJECTION_COMPLETE"
    ACCEPTED = "ACCEPTED"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class DaycareDialogueObservation:
    state: DaycareState = DaycareState.UNKNOWN
    verified: bool = False
    egg_ready: bool | None = None
    selected_index: int | None = None
    option_count: int | None = None
    owner: str | None = None
    reason: str = ""
    evidence: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["state"] = self.state.value
        return value


class DaycareRamReader:
    """Adapter over the existing GDB-owned XY state reader.

    It samples the real process/menu chain twice.  Generic menu observations
    are retained as candidates, but are not promoted to daycare semantics
    until a daycare-specific owner or script discriminator is validated.
    """
    def __init__(self, state_reader, read, *, profile="XY_Y_1.5"):
        self.state_reader = state_reader
        self.read = read
        self.profile = profile

    def _once(self) -> dict[str, Any]:
        observation = self.state_reader()
        evidence = dict(getattr(observation, "evidence", None) or {})
        state = getattr(observation, "state", "UNKNOWN")
        result = {"profile": self.profile, "reader_state": state,
                "reader_verified": bool(getattr(observation, "verified", False)),
                "state_evidence": evidence}
        # The expanded supervised capture found a mirrored event-owned
        # selection field.  Read it as diagnostic evidence only; daycare menu
        # ownership and first/second prompt identity are still separate gates.
        event = evidence.get("event")
        if isinstance(event, int):
            try:
                p1 = struct.unpack("<I", self.read(event + 0x5C, 4))[0]
                p2 = struct.unpack("<I", self.read(event + 0x60, 4))[0]
                if (0x08000000 <= p1 < 0x10000000 and p1 % 4 == 0 and
                        0x08000000 <= p2 < 0x10000000 and p2 % 4 == 0):
                    value = struct.unpack("<I", self.read(p1 + 0xBC, 4))[0]
                    mirror = struct.unpack("<I", self.read(p2 + 0x80, 4))[0]
                    result["selection_candidate"] = {
                        "event": hex(event), "object": hex(p1),
                        "mirror": hex(p2), "object_vtable": hex(struct.unpack("<I", self.read(p1, 4))[0]),
                        "offset": hex(0xBC), "value": value,
                        "mirror_offset": hex(0x80), "mirror_value": mirror,
                        "bounds_valid": value in (0, 1) and mirror == value,
                        "verified_semantics": False,
                    }
            except (struct.error, ValueError):
                pass
        return result

    def read_current(self, *, egg_ready: int | None = None) -> DaycareDialogueObservation:
        first, second = self._once(), self._once()
        stable = first == second
        candidate = dict(second)
        candidate["egg_ready"] = egg_ready
        candidate["samples_stable"] = stable
        candidate["owner_verified"] = False
        candidate["candidate_menu"] = (second.get("state_evidence") or {}).get("generic_menu")
        if not stable:
            return DaycareDialogueObservation(egg_ready=egg_ready,
                                              reason="daycare RAM observations are unstable",
                                              evidence=candidate)
        return classify_daycare_observation(candidate, _internal=True)


def classify_daycare_observation(observation: Mapping[str, Any] | None, *, _internal: bool = False) -> DaycareDialogueObservation:
    """Classify only explicitly owned/verified semantic evidence.

    ``egg_ready`` is deliberately treated as a corroborating field, never as
    proof that the egg offer or its Yes/No menu is currently visible.  The
    private ``_internal`` path is used only after the RAM adapter has produced
    the bounded evidence; callers cannot submit semantic labels through the
    public reader API.
    """
    if not isinstance(observation, Mapping):
        return DaycareDialogueObservation(reason="no bounded daycare observation")
    ev = dict(observation)
    if not _internal and any(key in ev for key in
                             ("owner_verified", "menu_verified", "dialogue_verified",
                              "field_verified", "npc_verified", "party_diff_verified")):
        return DaycareDialogueObservation(
            egg_ready=ev.get("egg_ready"), owner=ev.get("owner"),
            reason="externally asserted semantic flags are not accepted by the RAM reader",
            evidence=ev)
    if ev.get("profile") not in (None, "XY_Y_1.5", "XY_X_1.5"):
        return DaycareDialogueObservation(reason="unsupported game profile", evidence=ev)
    owner = ev.get("owner")
    if not ev.get("owner_verified"):
        return DaycareDialogueObservation(
            egg_ready=ev.get("egg_ready"), owner=owner,
            reason="daycare dialogue owner is not verified", evidence=ev)
    semantic = ev.get("semantic")
    if semantic == "FIELD" and ev.get("field_verified"):
        return DaycareDialogueObservation(DaycareState.FIELD, True,
                                          ev.get("egg_ready"), owner=owner,
                                          reason="field state positively identified", evidence=ev)
    if semantic == "DAYCARE_NPC_INTERACTION" and ev.get("npc_verified"):
        return DaycareDialogueObservation(DaycareState.NPC_INTERACTION, True,
                                          ev.get("egg_ready"), owner=owner,
                                          reason="daycare NPC interaction positively identified", evidence=ev)
    if semantic == "EGG_OFFER" and ev.get("dialogue_verified"):
        return DaycareDialogueObservation(DaycareState.EGG_OFFER, True,
                                          ev.get("egg_ready"), owner=owner,
                                          reason="egg offer dialogue positively identified", evidence=ev)
    if semantic in ("YES_NO", "YES_SELECTED", "NO_SELECTED",
                    "FIRST_YES_NO", "FIRST_YES_SELECTED", "FIRST_NO_SELECTED",
                    "SECOND_CONFIRMATION", "SECOND_YES_SELECTED", "SECOND_NO_SELECTED"):
        count = ev.get("option_count")
        index = ev.get("selected_index")
        if not (ev.get("menu_verified") and count == 2 and index in (0, 1)):
            return DaycareDialogueObservation(
                egg_ready=ev.get("egg_ready"), owner=owner,
                reason="two-choice menu/cursor is not verified", evidence=ev)
        state = {
            "YES_NO": DaycareState.YES_NO,
            "YES_SELECTED": DaycareState.YES_SELECTED if index == 0 else DaycareState.UNKNOWN,
            "NO_SELECTED": DaycareState.NO_SELECTED if index == 1 else DaycareState.UNKNOWN,
            "FIRST_YES_NO": DaycareState.FIRST_YES_NO,
            "FIRST_YES_SELECTED": DaycareState.FIRST_YES_SELECTED if index == 0 else DaycareState.UNKNOWN,
            "FIRST_NO_SELECTED": DaycareState.FIRST_NO_SELECTED if index == 1 else DaycareState.UNKNOWN,
            "SECOND_CONFIRMATION": DaycareState.SECOND_CONFIRMATION,
            "SECOND_YES_SELECTED": DaycareState.SECOND_YES_SELECTED if index == 0 else DaycareState.UNKNOWN,
            "SECOND_NO_SELECTED": DaycareState.SECOND_NO_SELECTED if index == 1 else DaycareState.UNKNOWN,
        }[semantic]
        if state is DaycareState.UNKNOWN:
            return DaycareDialogueObservation(egg_ready=ev.get("egg_ready"), owner=owner,
                                              selected_index=index,
                                              option_count=count,
                                              reason="semantic selection contradicts cursor", evidence=ev)
        return DaycareDialogueObservation(state, True, ev.get("egg_ready"), index, count,
                                          owner, "verified owned two-choice menu", ev)
    if semantic == "REJECTION_COMPLETE" and ev.get("dialogue_verified"):
        return DaycareDialogueObservation(DaycareState.REJECTION_COMPLETE, True,
                                          ev.get("egg_ready"), owner=owner,
                                          reason="rejection completion positively identified", evidence=ev)
    if semantic == "ACCEPTED" and ev.get("party_diff_verified"):
        return DaycareDialogueObservation(DaycareState.ACCEPTED, True,
                                          ev.get("egg_ready"), owner=owner,
                                          reason="new egg identity verified in party/PC", evidence=ev)
    return DaycareDialogueObservation(egg_ready=ev.get("egg_ready"), owner=owner,
                                      reason="no verified daycare semantic state", evidence=ev)


class DaycareRejectSequence:
    """Offline, fail-closed transition tracker for the two-confirmation route.

    This class only consumes already verified observations.  It never reads RAM
    or sends input; the live controller must provide the guarded input layer.
    """
    _allowed = {
        "START": {DaycareState.EGG_OFFER: "EGG_OFFER"},
        "EGG_OFFER": {DaycareState.FIRST_YES_NO: "FIRST_YES_NO"},
        "FIRST_YES_NO": {DaycareState.FIRST_NO_CONFIRMED: "FIRST_NO_CONFIRMED"},
        "FIRST_NO_CONFIRMED": {DaycareState.SECOND_CONFIRMATION: "SECOND_CONFIRMATION"},
        "SECOND_CONFIRMATION": {DaycareState.SECOND_NO_CONFIRMED: "SECOND_NO_CONFIRMED"},
        "SECOND_NO_CONFIRMED": {DaycareState.REJECTION_FINAL_DIALOGUE: "REJECTION_FINAL_DIALOGUE"},
        "REJECTION_FINAL_DIALOGUE": {DaycareState.FIELD: "FIELD_AFTER_REJECTION"},
    }

    def __init__(self):
        self.stage = "START"
        self.history = []
        self.error = None

    def observe(self, observation: DaycareDialogueObservation) -> str:
        if not isinstance(observation, DaycareDialogueObservation) or not observation.verified:
            self.error = "unverified daycare observation"
            return "UNKNOWN"
        next_stage = self._allowed.get(self.stage, {}).get(observation.state)
        if next_stage is None:
            self.error = f"unexpected {observation.state.value} at {self.stage}"
            return "UNKNOWN"
        self.history.append((self.stage, observation.state.value, next_stage))
        self.stage = next_stage
        return self.stage

    @property
    def complete(self) -> bool:
        return self.stage == "FIELD_AFTER_REJECTION"


def read_daycare_dialogue(read, observation: Mapping[str, Any] | None = None,
                          *, samples: int = 2, state_reader=None,
                          egg_ready_address: int | None = None) -> DaycareDialogueObservation:
    """Read a caller-owned bounded observation without opening GDB or input.

    The profile-specific pointer chain is intentionally supplied by the
    caller's existing observation owner.  Until that chain is validated, the
    result is UNKNOWN rather than guessing from a generic menu or egg flag.
    """
    if not callable(read):
        return DaycareDialogueObservation(reason="read callback unavailable")
    if samples < 2:
        raise ValueError("at least two observations are required")
    if state_reader is not None:
        if samples != 2:
            raise ValueError("the bounded state adapter currently uses two samples")
        ready = None
        if egg_ready_address is not None:
            raw = read(egg_ready_address, 1)
            if len(raw) != 1:
                return DaycareDialogueObservation(reason="short egg-ready read")
            ready = raw[0]
        return DaycareRamReader(state_reader, read).read_current(egg_ready=ready)
    if observation is None:
        return DaycareDialogueObservation(reason="daycare pointer chain not yet validated")
    return DaycareDialogueObservation(
        egg_ready=observation.get("egg_ready") if isinstance(observation, Mapping) else None,
        reason="pre-labelled observations are not accepted as RAM evidence",
        evidence=dict(observation) if isinstance(observation, Mapping) else None)
