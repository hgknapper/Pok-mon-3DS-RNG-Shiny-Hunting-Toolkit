"""Read the currently owned Pokémon Y 1.5 post-capture dialogue.

This reader is deliberately narrow.  It follows the already validated active
process chain, validates the process child object, and decodes the bounded
Gen-6 text stream stored in that object.  A string is reported as current only
when two fresh observations have identical ownership and content.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import re
import time

from .research.xy_registration_detector import classify_tuple
from .research.xy_registration_negative_control import (
    CANDIDATE_OFFSETS,
    CHILD_OFFSET,
    CHILD_SIZE,
    EXPECTED_CHILD_VTABLE,
    ptr,
    resolve_process,
    u32,
)

UNKNOWN = "UNKNOWN"
TEXT_OFFSET = 0x270
EXPERIENCE_CHILD_OFFSET = 0x34
EXPERIENCE_PROCESS_VTABLE = 0x00783DD0
EXPERIENCE_CHILD_VTABLE = 0x0059BAE8
EXPERIENCE_OWNER_TAG = 0x45585048  # "EXPH" in little endian


@dataclass(frozen=True)
class DialogueObservation:
    profile: str = "XY_Y_1.5"
    message_id: str = UNKNOWN
    text: str = ""
    available_pages: tuple[str, ...] = ()
    current_page: int | None = None
    current_page_verified: bool = False
    active: bool = False
    verified: bool = False
    reason: str = ""
    evidence: dict | None = None
    # The semantic ``message_id`` above is deliberately not the raw EXPH
    # number.  Keep the latter separate: current research proves that EXPH
    # 0x61C can name two different visible questions.
    runtime_message_id: int | None = None
    message_kind: int | None = None
    text_file: int | None = None
    text_entry: int | None = None
    text_mapping_status: str = UNKNOWN

    def as_dict(self):
        return asdict(self)


def decode_gen6_pages(raw: bytes) -> tuple[tuple[str, ...], list[str]]:
    """Decode known page delimiters without claiming which page is visible."""
    units=[int.from_bytes(raw[i:i+2],"little") for i in range(0,len(raw)-1,2)]
    pages=[]; chars=[]; controls=[]; index=0
    while index < len(units):
        value=units[index]
        if (value == 0x0010 and index + 2 < len(units) and
                units[index+1] == 0x0001 and units[index+2] in (0xBE00,0xBE01)):
            controls.append(f"+0x{index*2:02X}=PAGE_0x{units[index+2]:04X}")
            page="".join(chars).strip(" \x00\n")
            if page: pages.append(page)
            chars=[]; index += 3; continue
        if value == 0x0010 and index + 1 < len(units):
            count=units[index+1]
            end=min(len(units),index+2+count)
            controls.append(f"+0x{index*2:02X}=CONTROL_"+
                            "_".join(f"0x{x:04X}" for x in units[index+1:end]))
            index=end;continue
        if value == 0:
            index += 1; continue
        if value in (0x000A,0x000D): chars.append("\n")
        elif value == 0x0009 or 0x20 <= value <= 0x7E or 0xA0 <= value <= 0xFFFD:
            if value in (0x0010,0x0011): controls.append(f"+0x{index*2:02X}=0x{value:04X}")
            elif 0xE000 <= value <= 0xFFFF: controls.append(f"+0x{index*2:02X}=0x{value:04X}")
            else: chars.append(chr(value))
        else: controls.append(f"+0x{index*2:02X}=0x{value:04X}")
        index += 1
    page="".join(chars).strip(" \x00\n")
    if page: pages.append(page)
    return tuple(pages),controls


def decode_gen6_text(raw: bytes) -> tuple[str, list[str]]:
    """Decode printable UTF-16LE units while preserving control-code evidence.

    The Gen-6 stream embeds substitutions and formatting controls.  Full
    rendering is unnecessary for message identity: printable text is retained
    and every non-padding control unit is reported separately.
    """
    pages,controls=decode_gen6_pages(raw)
    return "\n".join(pages),controls


def normalize_dialogue(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _message_id(text: str, tuple_state: str) -> tuple[str, str]:
    normalized = normalize_dialogue(text)
    if "gotcha!" in normalized and "was caught" in normalized:
        return "GOTCHA", "owned text matches the capture announcement"
    if "wants to learn the move" in normalized:
        return "MOVE_LEARNING_INTRO", "owned text matches move-learning introduction"
    if "already knows four moves" in normalized:
        return "FOUR_MOVES_INFORMATION_DIALOGUE", "owned text matches four-move information"
    if "should a move be deleted" in normalized:
        return "SHOULD_DELETE_MOVE_CHOICE", "owned text matches delete-move choice"
    if "give up on learning" in normalized:
        return "GIVE_UP_LEARNING_PROMPT", "owned text matches give-up choice"
    if "did not learn" in normalized:
        return "MOVE_LEARNING_COMPLETE", "owned text matches move-learning completion"
    if "give a nickname to the" in normalized and "caught" in normalized:
        return "NICKNAME_PROMPT", "owned text matches the nickname question"
    if "has been transferred to" in normalized:
        return "TRANSFER_TO_BOX", "owned text matches the transfer message"
    if tuple_state == "REGISTRATION_CANDIDATE":
        return "POKEDEX_REGISTRATION", "verified registration tuple has no dialogue text"
    return UNKNOWN, "owned child is valid, but its current message is not identified"


def _observe_once(read) -> DialogueObservation:
    chain, _context, _manager, _handle = resolve_process(read)
    process_raw = read(chain["process"], 0x100)
    child = u32(process_raw, CHILD_OFFSET)
    if not ptr(child):
        return DialogueObservation(reason="process child +0x44 is invalid",
                                   evidence={"chain": {k: hex(v) for k, v in chain.items()}})
    child_raw = read(child, CHILD_SIZE)
    if len(child_raw) != CHILD_SIZE:
        return DialogueObservation(reason="short process-child read",
                                   evidence={"child": hex(child), "size": len(child_raw)})
    vtable = u32(child_raw)
    values = tuple(u32(child_raw, off) for off in CANDIDATE_OFFSETS)
    tuple_state = classify_tuple(values)
    pages, controls = decode_gen6_pages(child_raw[TEXT_OFFSET:])
    text="\n".join(pages)
    message_id, reason = _message_id(text, tuple_state)
    evidence = {
        "source": "active_process_child_+0x44_text_+0x270",
        "chain": {k: hex(v) for k, v in chain.items()},
        "child": hex(child),
        "vtable": hex(vtable),
        "tuple_state": tuple_state,
        "fields": {f"+0x{off:03X}": value
                   for off, value in zip(CANDIDATE_OFFSETS, values)},
        "text_offset": "+0x270",
        "text_sha256": hashlib.sha256(child_raw[TEXT_OFFSET:]).hexdigest(),
        "control_units": controls,
        "sample_monotonic": time.monotonic(),
    }
    if vtable != EXPECTED_CHILD_VTABLE:
        return DialogueObservation(text=text, reason=f"unexpected child vtable {vtable:#x}",
                                   evidence=evidence)
    return DialogueObservation(message_id=message_id, text=text,
                               available_pages=pages,
                               current_page=(0 if message_id != UNKNOWN and len(pages)==1 else None),
                               current_page_verified=bool(message_id != UNKNOWN and len(pages)==1),
                               active=True,
                               verified=False, reason=reason, evidence=evidence)


def read_current_dialogue(read, samples: int = 2) -> DialogueObservation:
    """Return a stable current dialogue observation, otherwise UNKNOWN.

    ``read`` is supplied by the caller's existing GDB owner.  This function
    opens no connection and sends no input.
    """
    if not callable(read):
        return DialogueObservation(reason="read callback unavailable")
    if samples < 2:
        raise ValueError("at least two fresh observations are required")
    observed = []
    for _ in range(samples):
        try:
            observed.append(_observe_once(read))
        except Exception as exc:
            observed.append(DialogueObservation(reason=f"dialogue read failed: {exc}"))
    def signature(item):
        ev = item.evidence or {}
        chain = ev.get("chain") or {}
        return (item.message_id, item.text, item.active, ev.get("child"), ev.get("vtable"),
                chain.get("process"), ev.get("tuple_state"), ev.get("text_sha256"))
    stable = all(item.active for item in observed) and len({signature(x) for x in observed}) == 1
    last = observed[-1]
    evidence = dict(last.evidence or {})
    evidence["stable"] = stable
    evidence["sample_count"] = len(observed)
    evidence["samples"] = [
        {"message_id": x.message_id, "active": x.active, "reason": x.reason,
         "child": (x.evidence or {}).get("child"),
         "vtable": (x.evidence or {}).get("vtable"),
         "text_sha256": (x.evidence or {}).get("text_sha256"),
         "sample_monotonic": (x.evidence or {}).get("sample_monotonic")}
        for x in observed
    ]
    if not stable:
        return DialogueObservation(text=last.text,available_pages=last.available_pages,
                                   active=last.active,
                                   reason="fresh dialogue observations disagree or are unreadable",
                                   evidence=evidence)
    if last.message_id == UNKNOWN:
        return DialogueObservation(text=last.text,available_pages=last.available_pages,
                                   active=True, verified=False,
                                   reason=last.reason, evidence=evidence)
    return DialogueObservation(message_id=last.message_id, text=last.text,
                               available_pages=last.available_pages,
                               current_page=last.current_page,
                               current_page_verified=last.current_page_verified,
                               active=True, verified=True, reason=last.reason,
                               evidence=evidence)


class DialogueSequenceTracker:
    """Track verified message transitions and invalidate on ambiguity."""
    def __init__(self):
        self.current=None; self.sequence=0; self.pending_input=False; self.invalid_reason=None

    def bind(self, observation):
        if not observation or not observation.active or not observation.verified:
            self.invalid_reason="initial dialogue is not verified"; return False
        self.current=observation; self.pending_input=False; return True

    def record_input(self, accepted):
        if self.invalid_reason or self.current is None or not accepted:
            self.invalid_reason="dialogue input was not accepted"; return False
        self.pending_input=True; return True

    def observe(self, observation):
        if self.invalid_reason or not observation or not observation.active or not observation.verified:
            self.invalid_reason="post-input dialogue is unknown"; return "UNKNOWN"
        def identity(item):
            return (item.message_id,item.evidence.get('child') if item.evidence else None,
                    item.evidence.get('text_sha256') if item.evidence else None)
        if not self.pending_input:
            return "STABLE" if identity(observation) == identity(self.current) else self._invalidate("untracked dialogue change")
        old=identity(self.current);new=identity(observation)
        if old == new: return "WAIT"
        self.current=observation;self.pending_input=False;self.sequence += 1;return "ADVANCED"

    def _invalidate(self, reason):
        self.invalid_reason=reason;return "UNKNOWN"


def _observe_experience_once(read) -> DialogueObservation:
    """Observe the bounded EXP/level/move dialogue owner at process +0x34."""
    chain, _context, _manager, _handle = resolve_process(read)
    process = chain["process"]
    process_raw = read(process, 0x100)
    process_vtable = u32(process_raw)
    child = u32(process_raw, EXPERIENCE_CHILD_OFFSET)
    if not ptr(child):
        return DialogueObservation(reason="experience child +0x34 is invalid",
                                   evidence={"chain": {k: hex(v) for k, v in chain.items()}})
    child_raw = read(child, CHILD_SIZE)
    if len(child_raw) != CHILD_SIZE:
        return DialogueObservation(reason="short experience-child read",
                                   evidence={"child": hex(child), "size": len(child_raw)})
    child_vtable = u32(child_raw)
    message_id = u32(child_raw, 0x08)
    mirror_id = u32(child_raw, 0x74)
    owner_tag = u32(child_raw, 0x38)
    message_kind = u32(child_raw, 0x4C)
    # The EXPH animation word changes while a single stationary message is
    # rendered.  It is deliberately excluded from the page fingerprint so a
    # later, stable structural change can prove a new page without treating a
    # frame animation as a new actionable message.
    page_bytes = bytearray(child_raw)
    page_bytes[0x168:0x16C] = b"\0" * 4
    evidence = {
        "source": "active_process_child_+0x34_exph_message_id",
        "chain": {k: hex(v) for k, v in chain.items()},
        "process_vtable": hex(process_vtable),
        "child": hex(child),
        "child_vtable": hex(child_vtable),
        "owner_tag": hex(owner_tag),
        "message_id": hex(message_id),
        "mirror_message_id": hex(mirror_id),
        "message_kind": hex(message_kind),
        "animation_state": u32(child_raw, 0x168),
        "page_fingerprint": hashlib.sha256(page_bytes).hexdigest(),
        "sample_monotonic": time.monotonic(),
    }
    valid_owner = (process_vtable == EXPERIENCE_PROCESS_VTABLE and
                   child_vtable == EXPERIENCE_CHILD_VTABLE and
                   owner_tag == EXPERIENCE_OWNER_TAG and message_id == mirror_id)
    if not valid_owner:
        return DialogueObservation(reason="experience dialogue ownership is invalid",
                                   evidence=evidence)
    if message_id == 0x625 and message_kind == 0x00040003:
        state, reason = "LEVEL_UP_DIALOGUE", "owned EXPH message ID 0x625 matches the operator-confirmed level-up screen"
    elif message_id == 0x61A and message_kind == 0x00040003:
        state, reason = "MOVE_LEARNING_INFORMATION", "owned EXPH message ID 0x61A is shared by recorded move-learning information screens"
    elif message_id == 0x61C and message_kind == 0x00040004:
        state, reason = "MOVE_LEARNING_CHOICE_AMBIGUOUS", "owned EXPH message ID 0x61C is shared by both recorded Yes/No prompts"
    else:
        state, reason = UNKNOWN, "owned EXPH message ID is not classified"
    return DialogueObservation(message_id=state, active=True, verified=False,
                               reason=reason, evidence=evidence,
                               runtime_message_id=message_id,
                               message_kind=message_kind,
                               text_mapping_status="RUNTIME_ID_UNMAPPED")


def read_experience_dialogue(read, samples: int = 2) -> DialogueObservation:
    """Read a stable EXP/level/move message ID without requiring static text.

    Volatile animation state is recorded but excluded from stability. This is
    necessary because two stationary level-up reads changed only child +0x168.
    """
    if not callable(read):
        return DialogueObservation(reason="read callback unavailable")
    if samples < 2:
        raise ValueError("at least two fresh observations are required")
    observed = []
    for _ in range(samples):
        try:
            observed.append(_observe_experience_once(read))
        except Exception as exc:
            observed.append(DialogueObservation(reason=f"experience dialogue read failed: {exc}"))
    def signature(item):
        ev=item.evidence or {}; chain=ev.get("chain") or {}
        return (item.message_id,item.active,chain.get("process"),ev.get("process_vtable"),
                ev.get("child"),ev.get("child_vtable"),ev.get("owner_tag"),
                ev.get("message_id"),ev.get("mirror_message_id"),ev.get("message_kind"),
                ev.get("page_fingerprint"))
    stable=all(item.active for item in observed) and len({signature(x) for x in observed}) == 1
    last=observed[-1]; evidence=dict(last.evidence or {})
    evidence.update(stable=stable, sample_count=len(observed), samples=[
        {"message_id":x.message_id,"reason":x.reason,
         "sample_monotonic":(x.evidence or {}).get("sample_monotonic"),
         "animation_state":(x.evidence or {}).get("animation_state"),
         "page_fingerprint":(x.evidence or {}).get("page_fingerprint")}
        for x in observed])
    if not stable:
        return DialogueObservation(reason="fresh experience observations disagree or are unreadable",
                                   evidence=evidence)
    # 0x625 has a positive operator-labelled sample and distinct archived
    # move-learning negative controls. The other IDs remain ambiguous.
    verified = last.message_id == "LEVEL_UP_DIALOGUE"
    return DialogueObservation(message_id=last.message_id, active=True,
                               verified=verified, reason=last.reason,
                               evidence=evidence,
                               runtime_message_id=last.runtime_message_id,
                               message_kind=last.message_kind,
                               text_mapping_status="RUNTIME_ID_UNMAPPED")


def read_active_battle_dialogue(read, *, application_address: int | None = None,
                                samples: int = 2) -> DialogueObservation:
    """Read the current Y 1.5 battle-message owner without inventing text.

    The active EXPH object at process ``+0x34`` is the only validated live
    battle-message owner.  The application ``+0x68`` substitution object is
    optional corroboration: it can prove that it points back to the same EXPH
    owner, but it contains battler-name substitutions rather than the rendered
    battle sentence.  This function therefore returns decoded text only when a
    future validated renderer supplies it; today it returns the live runtime
    ID, its kind and an explicit unmapped status.
    """
    result = read_experience_dialogue(read, samples=samples)
    evidence = dict(result.evidence or {})
    if not result.active:
        return result
    if application_address is not None:
        try:
            app = read(int(application_address), 0x6C)
            substitution = u32(app, 0x68)
            if not ptr(substitution):
                evidence["substitution_validation"] = "invalid application +0x68 pointer"
            else:
                raw = read(substitution, 0x4C)
                owner_a, owner_b = u32(raw, 0x04), u32(raw, 0x48)
                owner = int(evidence.get("child", "0"), 16)
                evidence["substitution"] = {
                    "address": hex(substitution), "owner_+0x04": hex(owner_a),
                    "owner_+0x48": hex(owner_b), "matches_exph": owner_a == owner == owner_b,
                }
        except Exception as exc:
            evidence["substitution_validation"] = f"unavailable: {exc}"
    evidence["active_text_status"] = "UNKNOWN_NO_RENDERER_OR_TEXT_ENTRY_POINTER"
    reason = result.reason
    if result.message_id == UNKNOWN:
        reason = "valid active EXPH owner, but its visible text and ROM entry are not mapped"
    return DialogueObservation(
        profile=result.profile, message_id=result.message_id, text=result.text,
        available_pages=result.available_pages, current_page=result.current_page,
        current_page_verified=result.current_page_verified, active=result.active,
        verified=result.verified, reason=reason, evidence=evidence,
        runtime_message_id=result.runtime_message_id,
        message_kind=result.message_kind,
        text_mapping_status="RUNTIME_ID_UNMAPPED",
    )

# The battle application owns a small message-substitution object at +0x68.
# This is intentionally kept separate from DialogueObservation: decoded names
# are evidence about message arguments, not an identified active battler.
BATTLE_SUBSTITUTION_SIZE = 0x300
BATTLE_SUBSTITUTION_RECORD_STRIDE = 0x180
BATTLE_SUBSTITUTION_NAME_LENGTH = 0x9E
BATTLE_SUBSTITUTION_NAME_TEXT = 0xD4
BATTLE_SUBSTITUTION_MAX_NAME_CHARS = 32


@dataclass(frozen=True)
class BattleNameSubstitutionObservation:
    """Read-only view of battle-message name arguments.

    The two records have been observed to carry player, opponent, move and
    numeric arguments.  Consequently every active/level recipient identity
    field remains ``None`` unless a future direct battle-to-party owner link is
    validated.  Callers must never use this observation to authorize input.
    """
    profile: str = "XY_Y_1.5"
    state: str = UNKNOWN
    candidate_names: tuple[str, ...] = ()
    active_party_slot: int | None = None
    active_species: int | None = None
    active_pid: int | None = None
    active_ec: int | None = None
    active_nickname: str | None = None
    leveling_party_slot: int | None = None
    leveling_species: int | None = None
    leveling_pid: int | None = None
    leveling_ec: int | None = None
    identity_verified: bool = False
    evidence_source: str = ""
    confidence_reason: str = ""
    evidence: dict | None = None

    def as_dict(self):
        return asdict(self)


def decode_battle_substitution_name(raw: bytes, record_offset: int = 0) -> str | None:
    """Decode one bounded UTF-16 name argument, rejecting stale/invalid data."""
    length_offset = record_offset + BATTLE_SUBSTITUTION_NAME_LENGTH
    text_offset = record_offset + BATTLE_SUBSTITUTION_NAME_TEXT
    if len(raw) < text_offset or length_offset >= len(raw):
        return None
    length = raw[length_offset]
    if not 0 < length <= BATTLE_SUBSTITUTION_MAX_NAME_CHARS:
        return None
    end = text_offset + length * 2
    if end > len(raw):
        return None
    try:
        name = raw[text_offset:end].decode("utf-16le")
    except UnicodeDecodeError:
        return None
    # Names must be printable; control-bearing substitution values such as an
    # old Poké Ball formatting token are not identity evidence.
    if not name or any(ord(char) < 0x20 for char in name):
        return None
    return name


def _observe_battle_name_substitutions_once(read, application_address: int) -> BattleNameSubstitutionObservation:
    app = read(application_address, 0x6C)
    if len(app) != 0x6C:
        return BattleNameSubstitutionObservation(
            confidence_reason="short battle-application read")
    substitution = u32(app, 0x68)
    if not ptr(substitution):
        return BattleNameSubstitutionObservation(
            confidence_reason="battle application +0x68 is not a valid dynamic pointer",
            evidence={"application": hex(application_address), "substitution": hex(substitution)})
    raw = read(substitution, BATTLE_SUBSTITUTION_SIZE)
    if len(raw) != BATTLE_SUBSTITUTION_SIZE:
        return BattleNameSubstitutionObservation(
            confidence_reason="short battle-substitution read",
            evidence={"application": hex(application_address), "substitution": hex(substitution)})
    names = tuple(filter(None, (
        decode_battle_substitution_name(raw, 0),
        decode_battle_substitution_name(raw, BATTLE_SUBSTITUTION_RECORD_STRIDE),
    )))
    evidence = {
        "source": "validated_battle_application_+0x68_name_substitution",
        "application": hex(application_address),
        "substitution": hex(substitution),
        "vtable": hex(u32(raw, 0)),
        "owner_+0x04": hex(u32(raw, 0x04)),
        "owner_+0x48": hex(u32(raw, 0x48)),
        "raw_sha256": hashlib.sha256(raw).hexdigest(),
        "sample_monotonic": time.monotonic(),
    }
    return BattleNameSubstitutionObservation(
        state="CANDIDATE" if names else UNKNOWN,
        candidate_names=names,
        evidence_source=evidence["source"],
        confidence_reason=("decoded message-substitution names; no direct battle-to-party identity link is verified"
                           if names else "no bounded printable name argument is available"),
        evidence=evidence,
    )


def read_battle_name_substitutions(read, application_address: int, *, samples: int = 2) -> BattleNameSubstitutionObservation:
    """Return a stable *candidate-only* battle name-substitution observation.

    ``application_address`` must come from the caller's existing validated
    ActionSelect/phase chain.  This function opens no connection and follows no
    guessed pointers.  It deliberately never maps a name to a party slot.
    """
    if not callable(read):
        return BattleNameSubstitutionObservation(confidence_reason="read callback unavailable")
    if not ptr(application_address):
        return BattleNameSubstitutionObservation(confidence_reason="application address is invalid")
    if samples < 2:
        raise ValueError("at least two fresh observations are required")
    observed = []
    for _ in range(samples):
        try:
            observed.append(_observe_battle_name_substitutions_once(read, application_address))
        except Exception as exc:
            observed.append(BattleNameSubstitutionObservation(confidence_reason=f"substitution read failed: {exc}"))
    def signature(item):
        ev = item.evidence or {}
        return (item.state, item.candidate_names, ev.get("application"),
                ev.get("substitution"), ev.get("raw_sha256"))
    last = observed[-1]
    stable = last.state == "CANDIDATE" and len({signature(item) for item in observed}) == 1
    evidence = dict(last.evidence or {})
    evidence.update(stable=stable, sample_count=len(observed), samples=[
        {"state": item.state, "candidate_names": item.candidate_names,
         "substitution": (item.evidence or {}).get("substitution"),
         "raw_sha256": (item.evidence or {}).get("raw_sha256"),
         "sample_monotonic": (item.evidence or {}).get("sample_monotonic")}
        for item in observed])
    if not stable:
        return BattleNameSubstitutionObservation(
            confidence_reason="fresh substitution observations disagree or lack bounded printable names",
            evidence=evidence)
    return BattleNameSubstitutionObservation(
        state="CANDIDATE", candidate_names=last.candidate_names,
        evidence_source=last.evidence_source,
        confidence_reason="stable message-substitution names; active or leveling party identity remains unverified",
        evidence=evidence)
