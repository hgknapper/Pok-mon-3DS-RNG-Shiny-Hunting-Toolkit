"""Read-only ORAS wild/Trainer candidate reader.

The addresses come from the local PokeReader ORAS 1.4 reference and remain
explicitly unverified for the current Azahar update.  This module is useful
for the supervised comparison only; callers must not authorize hunt input
from its result until live ownership and executable identity are verified.
"""
from __future__ import annotations

from .pokemon import decode, shiny_xor
import hashlib
import time

ORAS_CANDIDATE_ADDRESSES = {
    "trainer_tid_sid": 0x08C81340,
    "wild_base": 0x081FFA6C,
    "wild_stride": 484,
    "wild_slots": 5,
}

AS_BATTLE_PROCESS = 0x08C69214
AS_BATTLE_PROCESS_VTABLE = 0x007D85D0
AS_FIELD_PROCESS_VTABLE = 0x007FA2DC
AS_BAG_CURSOR_CANDIDATE = 0x084725E8 + 0x2C
AS_PARTY_BASE = 0x08CFB26C
AS_PARTY_STRIDE = 484
AS_PARTY_SLOTS = 6
AS_PC_BASE = 0x08C9E134
AS_PC_BOXES = 31
AS_PC_SLOTS_PER_BOX = 30
AS_PK6_SIZE = 232
AS_UI_PARENT_OFFSET = 0x34
AS_UI_PARENT_VTABLE = 0x005DE4AC
AS_UI_ROOT_OFFSET = 0xD4
AS_UI_ROOT_VTABLE = 0x007D87E0
AS_ACTION_OWNER_OFFSET = 0x190
AS_ACTION_OBJECT_OFFSET = 0x5C
AS_ACTION_SELECT_VTABLE = 0x007D87C0
# After a successful throw ORAS swaps the battle process for a short-lived
# post-capture process.  This vtable was captured on the live Alpha Sapphire
# nickname prompt (the screen says "Give a nickname ...?").  It is deliberately
# kept separate from the battle/menu vtables; seeing it alone never authorizes
# input, it only identifies the bounded post-capture handoff.
AS_POSTCAPTURE_PROCESS_VTABLE = 0x00739044
AS_POSTCAPTURE_EXPH_VTABLE = 0x45585048


def read_as_transfer_candidate(read) -> dict:
    """Identify the live AS ``transferred to Box`` message.

    Registration and nickname objects can remain published after the visible
    message changes.  The transfer text is held by two bounded dialogue
    objects linked from the AS post-capture process at +0xB0/+0xB8.  Search
    only those linked objects for the UTF-16 marker; this is evidence for the
    transfer handoff and never authorizes input by itself.
    """
    try:
        process = AS_BATTLE_PROCESS
        p = read(process, 0xC0)
        if int.from_bytes(p[:4], 'little') != AS_POSTCAPTURE_PROCESS_VTABLE:
            return {'status': 'AS_TRANSFER_UNKNOWN', 'input_authorized': False}
        marker = 'has been transferred to'.encode('utf-16le')
        box_marker = 'BOX '.encode('utf-16le')
        for off in (0xB0, 0xB8):
            obj = int.from_bytes(p[off:off + 4], 'little')
            if not (0x08000000 <= obj < 0x09000000):
                continue
            raw = read(obj, 0x1000)
            at = raw.find(marker)
            if at < 0:
                at = raw.find(box_marker)
            if at >= 0:
                return {'status': 'AS_TRANSFER_CANDIDATE',
                        'process': hex(process), 'object': hex(obj),
                        'object_offset': hex(off), 'text_offset': hex(at),
                        'input_authorized': False}
        return {'status': 'AS_TRANSFER_UNKNOWN', 'input_authorized': False}
    except Exception as exc:
        return {'status': 'AS_TRANSFER_UNKNOWN', 'reason': str(exc),
                'input_authorized': False}


def read_as_registration_candidate(read) -> dict:
    """Identify the live AS Pokédex registration card.

    Registration and nickname use the same post-capture process owner.  The
    registration card has its own owned EXPH child with the stable tuple
    observed on the live AS screen; this is evidence only until the caller
    also proves the exact newly caught PK6.
    """
    try:
        process = AS_BATTLE_PROCESS
        p = read(process, 0x60)
        if int.from_bytes(p[:4], 'little') != AS_POSTCAPTURE_PROCESS_VTABLE:
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'input_authorized': False}
        child = int.from_bytes(p[0x20:0x24], 'little')
        if not (0x08000000 <= child < 0x09000000):
            child = int.from_bytes(p[0x34:0x38], 'little')
        if not (0x08000000 <= child < 0x09000000):
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': 'UI parent missing',
                    'input_authorized': False}
        cr = read(child, 0x80)
        if int.from_bytes(cr[:4], 'little') != AS_UI_PARENT_VTABLE:
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': 'UI owner mismatch',
                    'input_authorized': False}
        exph = int.from_bytes(cr[0x44:0x48], 'little')
        if not (0x08000000 <= exph < 0x09000000):
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': 'EXPH child missing',
                    'input_authorized': False}
        er = read(exph, 0x60)
        fields = (int.from_bytes(er[0x14:0x18], 'little'),
                  int.from_bytes(er[0x3C:0x40], 'little'),
                  int.from_bytes(er[0x40:0x44], 'little'),
                  int.from_bytes(er[0x50:0x54], 'little'))
        if int.from_bytes(er[:4], 'little') != AS_POSTCAPTURE_EXPH_VTABLE:
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': 'EXPH owner mismatch',
                    'input_authorized': False}
        if fields != (0x40000, 5, 1, 0x66):
            return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': 'registration tuple mismatch',
                    'fields': fields, 'input_authorized': False}
        return {'status': 'AS_REGISTRATION_CANDIDATE', 'process': hex(process),
                'process_vtable': hex(AS_POSTCAPTURE_PROCESS_VTABLE),
                'ui_parent': hex(child), 'ui_parent_vtable': hex(AS_UI_PARENT_VTABLE),
                'exph': hex(exph), 'exph_vtable': hex(AS_POSTCAPTURE_EXPH_VTABLE),
                'fields': fields, 'input_authorized': False}
    except Exception as exc:
        return {'status': 'AS_REGISTRATION_UNKNOWN', 'reason': str(exc),
                'input_authorized': False}


def read_as_postcapture_candidate(read) -> dict:
    """Identify the live ORAS post-capture handoff without guessing a cursor.

    The selection highlight itself is animated (the nearby byte at
    ``0x08C690A2`` alternates while a row is stationary), so it must not be
    used as a cursor.  The process vtable plus its recurring UI-parent link is
    the stable screen-ownership evidence.  The normal ORAS prompt opens with
    YES selected; the caller still verifies the resulting PK6 after the
    guarded Down+A sequence.
    """
    try:
        process = AS_BATTLE_PROCESS
        vtable = int.from_bytes(read(process, 4), 'little')
        if vtable != AS_POSTCAPTURE_PROCESS_VTABLE:
            return {'status': 'AS_POSTCAPTURE_UNKNOWN', 'process': hex(process),
                    'observed_vtable': hex(vtable), 'input_authorized': False}
        raw = read(process, 0x60)
        child = int.from_bytes(raw[0x20:0x24], 'little')
        if not (0x08000000 <= child < 0x09000000):
            child = int.from_bytes(raw[0x34:0x38], 'little')
        if not (0x08000000 <= child < 0x09000000):
            return {'status': 'AS_POSTCAPTURE_UNKNOWN', 'process': hex(process),
                    'observed_vtable': hex(vtable), 'reason': 'UI parent pointer missing',
                    'input_authorized': False}
        child_vtable = int.from_bytes(read(child, 4), 'little')
        if child_vtable != AS_UI_PARENT_VTABLE:
            return {'status': 'AS_POSTCAPTURE_UNKNOWN', 'process': hex(process),
                    'observed_vtable': hex(vtable), 'child': hex(child),
                    'child_vtable': hex(child_vtable), 'reason': 'UI owner mismatch',
                    'input_authorized': False}
        return {'status': 'AS_NICKNAME_PROMPT_CANDIDATE', 'process': hex(process),
                'process_vtable': hex(vtable), 'ui_parent': hex(child),
                'ui_parent_vtable': hex(child_vtable),
                'default_selection': 'YES',
                'cursor_field': 'animated-highlight-excluded',
                'input_authorized': False}
    except Exception as exc:
        return {'status': 'AS_POSTCAPTURE_UNKNOWN', 'reason': str(exc),
                'input_authorized': False}


def read_as_nickname_cursor_candidate(read) -> dict:
    """Read the verified ORAS nickname Yes/No selection.

    Live Alpha Sapphire comparison found a stable three-field selection tuple
    on the post-capture UI chain:

    process +0x50 -> owner +0x178 -> menu +0xE0
    menu +0xDC/+0xE0/+0xE4 = (0,2,0) for YES and (1,3,1) for NO.

    The tuple is checked together with the post-capture process vtable and
    pointer chain.  The old animated highlight byte is deliberately ignored.
    """
    try:
        process = AS_BATTLE_PROCESS
        p = read(process, 0x60)
        if int.from_bytes(p[:4], 'little') != AS_POSTCAPTURE_PROCESS_VTABLE:
            return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN',
                    'reason': 'post-capture owner is not active',
                    'input_authorized': False}
        owner = int.from_bytes(p[0x50:0x54], 'little')
        if not (0x08000000 <= owner < 0x09000000) or owner % 4:
            return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN', 'reason': 'owner pointer missing',
                    'input_authorized': False}
        owner_raw = read(owner, 0x1c0)
        link = int.from_bytes(owner_raw[0x178:0x17c], 'little')
        if not (0x08000000 <= link < 0x09000000) or link % 4:
            return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN', 'reason': 'menu link missing',
                    'input_authorized': False}
        link_raw = read(link, 0xF0)
        menu = int.from_bytes(link_raw[0xE0:0xE4], 'little')
        if not (0x08000000 <= menu < 0x09000000) or menu % 4:
            return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN', 'reason': 'selection menu missing',
                    'input_authorized': False}
        menu_raw = read(menu, 0xE8)
        tuple_value = (menu_raw[0xDC], int.from_bytes(menu_raw[0xE0:0xE4], 'little'),
                       menu_raw[0xE4])
        if tuple_value == (0, 2, 0):
            selected = 'YES'
        elif tuple_value == (1, 3, 1):
            selected = 'NO'
        else:
            return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN', 'reason': 'selection tuple mismatch',
                    'process': hex(process), 'owner': hex(owner), 'link': hex(link),
                    'menu': hex(menu), 'tuple': tuple_value, 'input_authorized': False}
        return {'status': 'AS_NICKNAME_CURSOR_CANDIDATE', 'selected': selected,
                'process': hex(process), 'process_vtable': hex(AS_POSTCAPTURE_PROCESS_VTABLE),
                'owner': hex(owner), 'link': hex(link), 'menu': hex(menu),
                'tuple': tuple_value, 'input_authorized': True}
    except Exception as exc:
        return {'status': 'AS_NICKNAME_CURSOR_UNKNOWN', 'reason': str(exc),
                'input_authorized': False}


def verify_as_nickname_no_transition(before: dict, observations, *, stable_required: int = 5) -> bool:
    """Verify a settled YES-to-NO transition from cursor observations.

    ``observations`` may contain transient unknown/YES records while the
    post-capture menu is becoming input-ready.  They never count as NO.
    A transition is accepted only after at least one post-input NO record and
    ``stable_required`` consecutive matching NO tuples.
    """
    if not isinstance(before, dict) or before.get('status') != 'AS_NICKNAME_CURSOR_CANDIDATE':
        return False
    if before.get('selected') != 'YES':
        return False
    required = max(1, int(stable_required))
    count = 0
    transitioned = False
    for row in observations:
        if (isinstance(row, dict) and
                row.get('status') == 'AS_NICKNAME_CURSOR_CANDIDATE' and
                row.get('selected') == 'NO'):
            transitioned = True
            count += 1
            if count >= required:
                return True
        else:
            count = 0
    return False


def _u16(raw: bytes, offset: int) -> int:
    if len(raw) < offset + 2:
        raise ValueError("short ORAS trainer record")
    return int.from_bytes(raw[offset:offset + 2], "little")


def shiny_result(pid: int, tid: int, sid: int) -> dict:
    """Return the full Gen 6 shiny evidence for one PID and player IDs."""
    value = shiny_xor(int(pid), int(tid), int(sid))
    return {"pid": int(pid), "tid": int(tid), "sid": int(sid),
            "shiny_xor": value, "shiny": value < 16,
            "trainer_source": "ORAS candidate trainer_tid_sid"}


def read_candidate_snapshot(read, *, game: str = "ORAS") -> dict:
    """Decode bounded candidate wild slots and player TID/SID read-only.

    ``read(address, size)`` is supplied by the existing GDB owner.  Invalid
    slots are retained as evidence rather than treated as empty encounters.
    """
    if game not in ("OR", "AS", "Omega Ruby", "Alpha Sapphire"):
        raise ValueError("unsupported ORAS game label")
    addresses = ORAS_CANDIDATE_ADDRESSES
    ids = read(addresses["trainer_tid_sid"], 4)
    tid, sid = _u16(ids, 0), _u16(ids, 2)
    raw = read(addresses["wild_base"], addresses["wild_stride"] * addresses["wild_slots"])
    slots = []
    for index in range(addresses["wild_slots"]):
        block = raw[index * addresses["wild_stride"]:index * addresses["wild_stride"] + 232]
        item = {"slot": index, "address": hex(addresses["wild_base"] + index * addresses["wild_stride"]),
                "checksum_valid": False, "decoded": None}
        try:
            decoded = decode(block, trainer={"tid": tid, "sid": sid})
            evidence = shiny_result(decoded["pid"], tid, sid)
            item.update(checksum_valid=True, decoded=decoded,
                        shiny_evidence=evidence,
                        player_shiny=evidence["shiny"],
                        player_shiny_xor=evidence["shiny_xor"])
        except (ValueError, IndexError, TypeError) as exc:
            item["error"] = str(exc)
        slots.append(item)
    return {"status": "CANDIDATE_ONLY", "game": game,
            "profile_status": "EXTERNAL_REFERENCE_UNVERIFIED",
            "trainer": {"tid": tid, "sid": sid, "tsv": (tid ^ sid) >> 4},
            "slots": slots,
            "ownership_verified": False,
            "input_authorized": False}


def read_oras_party_snapshot(read, *, tid: int, sid: int,
                             base: int = AS_PARTY_BASE) -> dict:
    """Read the six party PK6 records through the existing bounded reader."""
    slots = []
    for index in range(AS_PARTY_SLOTS):
        address = base + index * AS_PARTY_STRIDE
        raw = read(address, 0x104)
        item = {"slot": index, "address": hex(address),
                "checksum_valid": False, "decoded": None}
        try:
            decoded = decode(raw[:232], trainer={"tid": int(tid), "sid": int(sid)})
            # In the ORAS resident party object the words after the PK6 core
            # are runtime links, not inline HP values.  In particular +0xF0
            # and +0xF2 look numeric when decoded as u16, but are pointer
            # fragments (the resulting values can be 0x08xxxxxx).  Treating
            # them as HP falsely reported live members as having 45k HP and
            # made a stale/partial party look authoritative.  Keep the raw
            # link evidence and leave HP unresolved until a linked battle
            # stats object has been validated.
            status = int.from_bytes(raw[0xE8:0xEC], 'little') if len(raw) >= 0xEC else None
            level = raw[0xEC] if len(raw) > 0xEC else None
            link_f0 = int.from_bytes(raw[0xF0:0xF4], 'little') if len(raw) >= 0xF4 else None
            link_f4 = int.from_bytes(raw[0xF4:0xF8], 'little') if len(raw) >= 0xF8 else None
            item.update(checksum_valid=True, decoded=decoded, status=status,
                        level=level, current_hp=None, max_hp=None,
                        hp_status='UNVERIFIED_LINKED_RUNTIME',
                        hp_links={'f0': link_f0, 'f4': link_f4},
                        healthy=None, eligible=None)
        except (ValueError, IndexError, TypeError) as exc:
            item["error"] = str(exc)
        slots.append(item)
    return {"status": "ORAS_PARTY_SNAPSHOT", "slots": slots,
            "input_authorized": False}


def oras_replacement_slots(party: dict, active_slot: int | None = None,
                           *, allow_single_unknown: bool = False) -> list[int]:
    """Return occupied party slots eligible for replacement selection.

    This is deliberately fail-closed until ORAS linked HP objects are
    decoded.  It never assumes that valid slots are numerically after the
    active slot, and it never converts an unknown HP value into healthy.
    Callers must supply a verified active slot and a separately verified
    replacement-menu transition before sending input.
    """
    if not isinstance(party, dict) or party.get('status') != 'ORAS_PARTY_SNAPSHOT':
        return []
    try:
        active = None if active_slot is None else int(active_slot)
    except (TypeError, ValueError):
        active = None
    result = []
    unknown = []
    for row in party.get('slots', ()):
        if not isinstance(row, dict) or row.get('checksum_valid') is not True:
            continue
        try:
            slot = int(row.get('slot', -1))
        except (TypeError, ValueError):
            continue
        if slot < 0 or slot >= AS_PARTY_SLOTS or slot == active:
            continue
        # Unknown HP is unsafe: selecting it could choose another fainted
        # Pokémon.  Require a linked reader (or a native row reader that has
        # explicitly promoted the row) to prove eligibility.
        if row.get('healthy') is not True and row.get('eligible') is not True:
            unknown.append(slot)
            continue
        result.append(slot)
    # A single occupied non-active slot is the only bounded case where the
    # native replacement menu can be tested without choosing among unknown
    # rows.  This remains diagnostic and is followed by battle-owner
    # verification; it is never used when multiple unknown slots exist.
    if allow_single_unknown and not result and len(unknown) == 1:
        return unknown
    return result


def read_oras_pc_snapshot(read, *, tid: int, sid: int,
                          base: int = AS_PC_BASE, boxes: int = AS_PC_BOXES) -> dict:
    """Read bounded ORAS PC PK6 storage for post-capture identity proof.

    A caller must compare this snapshot with a pre-capture PC snapshot; a
    single matching record is not by itself a capture event.
    """
    if boxes < 1 or boxes > AS_PC_BOXES:
        raise ValueError("boxes must be between 1 and 31")
    slots = []
    # Read one complete box per GDB request.  The old one-packet-per-slot
    # implementation made a full 31-box verification needlessly slow and
    # could disconnect Azahar during the transfer prompt.  The live AS box
    # layout is contiguous 30 x 232-byte PK6 records, so bulk reads preserve
    # the same bounds while keeping the observation window short.
    box_bytes = AS_PC_SLOTS_PER_BOX * AS_PK6_SIZE
    for box in range(boxes):
        box_address = base + box * box_bytes
        raw_box = read(box_address, box_bytes)
        for index in range(AS_PC_SLOTS_PER_BOX):
            address = box_address + index * AS_PK6_SIZE
            raw = raw_box[index * AS_PK6_SIZE:(index + 1) * AS_PK6_SIZE]
            item = {"box": box, "slot": index, "address": hex(address),
                    "checksum_valid": False, "decoded": None}
            try:
                decoded = decode(raw, trainer={"tid": int(tid), "sid": int(sid)})
                item.update(checksum_valid=True, decoded=decoded)
            except (ValueError, IndexError, TypeError) as exc:
                item["error"] = str(exc)
            slots.append(item)
    return {"status": "ORAS_PC_SNAPSHOT", "slots": slots,
            "input_authorized": False}


def verify_oras_capture(before: dict, after: dict, target: dict) -> dict:
    """Require an exact new species/PID/EC target in the post-capture party."""
    wanted = (int(target.get("species", -1)), int(target.get("pid", -1)),
              int(target.get("ec", -1)))
    def identities(snapshot):
        out = set()
        for row in snapshot.get("slots", ()):
            d = row.get("decoded") or {}
            if row.get("checksum_valid") is True:
                out.add((int(d.get("species", -1)), int(d.get("pid", -1)),
                         int(d.get("ec", -1))))
        return out
    before_ids, after_ids = identities(before), identities(after)
    matches = [row.get("slot") for row in after.get("slots", ())
               if row.get("checksum_valid") is True and
               (int((row.get("decoded") or {}).get("species", -1)),
                int((row.get("decoded") or {}).get("pid", -1)),
                int((row.get("decoded") or {}).get("ec", -1))) == wanted]
    new_target = wanted in after_ids and wanted not in before_ids
    if new_target and len(matches) == 1:
        return {"status": "ORAS_CAPTURE_VERIFIED", "slot": matches[0],
                "target": {"species": wanted[0], "pid": wanted[1], "ec": wanted[2]},
                "input_authorized": False}
    return {"status": "ORAS_CAPTURE_UNKNOWN", "reason":
            "target PK6 was absent, stale, or ambiguous in party delta",
            "matches": matches, "input_authorized": False}


def verify_oras_capture_storage(before_party: dict, after_party: dict,
                                before_pc: dict, after_pc: dict,
                                target: dict) -> dict:
    """Verify a new caught PK6 in party or PC storage.

    This is the full-party fallback needed when the party is already full.
    Both pre/post snapshots are required so an old matching Pokémon cannot be
    mistaken for the newly caught target.
    """
    def identities(snapshot):
        out = set()
        for row in snapshot.get("slots", ()):
            d = row.get("decoded") or {}
            if row.get("checksum_valid") is True:
                out.add((int(d.get("species", -1)), int(d.get("pid", -1)), int(d.get("ec", -1))))
        return out
    wanted = (int(target.get("species", -1)), int(target.get("pid", -1)), int(target.get("ec", -1)))
    before = identities(before_party) | identities(before_pc)
    after = identities(after_party) | identities(after_pc)
    if wanted in after and wanted not in before:
        locations = []
        for source, snapshot in (("party", after_party), ("pc", after_pc)):
            for row in snapshot.get("slots", ()):
                d = row.get("decoded") or {}
                value = (int(d.get("species", -1)), int(d.get("pid", -1)), int(d.get("ec", -1)))
                if row.get("checksum_valid") is True and value == wanted:
                    locations.append({"storage": source, "box": row.get("box"), "slot": row.get("slot")})
        if len(locations) == 1:
            return {"status": "ORAS_CAPTURE_VERIFIED", "location": locations[0],
                    "target": {"species": wanted[0], "pid": wanted[1], "ec": wanted[2]},
                    "input_authorized": False}
    return {"status": "ORAS_CAPTURE_UNKNOWN", "reason":
            "target PK6 was absent, stale, or ambiguous in party/PC delta",
            "input_authorized": False}


def read_stable_candidate_snapshot(read, *, game: str = "ORAS", samples: int = 2,
                                  interval: float = 0.0) -> dict:
    """Read the bounded candidate twice and report whether it is stable.

    Stability is useful evidence for a supervised transition, but it is not
    battle ownership.  The function deliberately never upgrades the
    candidate reader into an input-authorizing observer.
    """
    if samples < 2 or samples > 5:
        raise ValueError("samples must be between 2 and 5")
    rows = []
    for _ in range(samples):
        row = read_candidate_snapshot(read, game=game)
        # Hash only the decoded candidate region and trainer tuple; this keeps
        # diagnostics compact and makes changes attributable to this reader.
        material = repr((row.get("trainer"), [
            (slot.get("checksum_valid"), slot.get("decoded"))
            for slot in row.get("slots", ())])).encode()
        row["observation_sha256"] = hashlib.sha256(material).hexdigest()
        rows.append(row)
        if interval:
            time.sleep(interval)
    stable = len({row["observation_sha256"] for row in rows}) == 1
    latest = dict(rows[-1])
    latest["status"] = "CANDIDATE_STABLE" if stable else "CANDIDATE_UNSTABLE"
    latest["stable"] = stable
    latest["samples"] = [{"observation_sha256": row["observation_sha256"],
                          "trainer": row.get("trainer")} for row in rows]
    latest["ownership_verified"] = False
    latest["input_authorized"] = False
    return latest


def candidate_transition(baseline: dict, current: dict) -> dict:
    """Compare two candidate observations without asserting battle ownership."""
    def identities(row):
        out = []
        for slot in row.get("slots", ()):
            decoded = slot.get("decoded") or {}
            if slot.get("checksum_valid") is True:
                out.append((slot.get("slot"), decoded.get("species"),
                            decoded.get("pid"), decoded.get("ec")))
        return tuple(out)
    before, after = identities(baseline), identities(current)
    return {"status": "TRANSITION_CANDIDATE" if before != after else "NO_TRANSITION",
            "before": before, "after": after,
            "changed": before != after,
            "battle_ownership_verified": False,
            "input_authorized": False}


def read_action_select_candidate(read, object_address: int) -> dict:
    """Inspect a dynamically resolved AS ActionSelect object.

    AS update-7280 evidence identifies the native ``BtlvUiActSelect`` vtable
    at ``0x007D87C0`` and its generic ``app::ActionSelect`` child at ``+0x20``.
    The child navigation object is currently observed at ``+0x11C`` with a
    selected-row byte at ``+0x14``.  This helper reports that evidence only;
    it intentionally requires a caller-supplied heap pointer and never
    authorizes input until a dynamic owner/root and reversible cursor proof
    have been established.
    """
    def u32(address):
        raw = read(address, 4)
        if len(raw) != 4:
            raise ValueError("short AS ActionSelect read")
        return int.from_bytes(raw, "little")
    if not (0x08000000 <= object_address < 0x09000000 and object_address % 4 == 0):
        return {"status": "UNKNOWN", "reason": "invalid heap object pointer", "input_authorized": False}
    try:
        vtable = u32(object_address)
        if vtable != 0x007D87C0:
            return {"status": "UNKNOWN", "reason": "AS ActionSelect vtable mismatch",
                    "vtable": hex(vtable), "input_authorized": False}
        child = u32(object_address + 0x20)
        navigation = u32(child + 0x11C)
        option_count = u32(navigation + 0x10)
        selected = read(navigation + 0x14, 1)[0]
        previous = read(navigation + 0x15, 1)[0]
        if selected > 3 or previous > 3:
            return {"status": "UNKNOWN", "reason": "selected-row bounds invalid",
                    "input_authorized": False}
        return {"status": "AS_ACTION_SELECT_CANDIDATE", "object": hex(object_address),
                "vtable": hex(vtable), "generic_action_select": hex(child),
                "navigation": hex(navigation), "option_count": option_count,
                "selected_index": selected,
                "previous_index": previous, "ownership_verified": False,
                "input_authorized": False}
    except Exception as exc:
        return {"status": "UNKNOWN", "reason": str(exc), "input_authorized": False}


def read_action_select_from_battle_process(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Resolve the live AS ActionSelect through the verified battle/UI chain.

    The chain is deliberately bounded and update-specific.  It is an evidence
    reader only until battle phase and menu ownership are independently gated:
    process +0x34 -> UI parent +0xD4 -> UI root +0x190 -> owner +0x5C.
    """
    def u32(address):
        raw = read(address, 4)
        if len(raw) != 4:
            raise ValueError("short AS UI-chain read")
        return int.from_bytes(raw, "little")
    try:
        process_vtable = u32(process_address)
        if process_vtable != AS_BATTLE_PROCESS_VTABLE:
            return {"status": "UNKNOWN", "reason": "AS battle process vtable mismatch",
                    "process": hex(process_address), "observed_vtable": hex(process_vtable),
                    "input_authorized": False}
        parent = u32(process_address + AS_UI_PARENT_OFFSET)
        if not (0x08000000 <= parent < 0x09000000):
            raise ValueError("invalid AS UI parent pointer")
        parent_vtable = u32(parent)
        if parent_vtable != AS_UI_PARENT_VTABLE:
            return {"status": "UNKNOWN", "reason": "AS UI parent vtable mismatch",
                    "parent": hex(parent), "observed_vtable": hex(parent_vtable),
                    "input_authorized": False}
        root = parent + AS_UI_ROOT_OFFSET
        root_vtable = u32(root)
        if root_vtable != AS_UI_ROOT_VTABLE:
            return {"status": "UNKNOWN", "reason": "AS UI root vtable mismatch",
                    "root": hex(root), "observed_vtable": hex(root_vtable),
                    "input_authorized": False}
        owner = u32(root + AS_ACTION_OWNER_OFFSET)
        if not (0x08000000 <= owner < 0x09000000):
            raise ValueError("invalid AS ActionSelect owner pointer")
        action = owner + AS_ACTION_OBJECT_OFFSET
        result = read_action_select_candidate(read, action)
        if result.get("status") == "AS_ACTION_SELECT_CANDIDATE":
            result["battle_menu_verified"] = result.get("option_count") == 4
            if result["battle_menu_verified"]:
                result["status"] = "AS_ACTION_SELECT_VERIFIED"
                result["ownership_verified"] = True
        result.update({"process": hex(process_address), "process_vtable": hex(process_vtable),
                       "ui_parent": hex(parent), "ui_parent_vtable": hex(parent_vtable),
                       "ui_root": hex(root), "ui_root_vtable": hex(root_vtable),
                       "action_owner": hex(owner), "action_object_offset": hex(AS_ACTION_OBJECT_OFFSET)})
        return result
    except Exception as exc:
        return {"status": "UNKNOWN", "reason": str(exc),
                "process": hex(process_address), "input_authorized": False}


def read_as_fainted_menu_candidate(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Recognize the AS post-faint two-option menu.

    The fainted screen reuses the battle owner but its action object has no
    normal four-row child.  The live AS tuple is bounded to that owner chain,
    the alternate object layout, and its two stable flags.  The screenshot
    and repeated RAM reads show the default selection is ``USE_NEXT``; the
    caller must still guard the resulting Field transition.
    """
    try:
        p = read(process_address, 4)
        if len(p) != 4 or int.from_bytes(p, 'little') != AS_BATTLE_PROCESS_VTABLE:
            return {"status": "AS_FAINTED_MENU_UNKNOWN", "input_authorized": False}
        parent = int.from_bytes(read(process_address + AS_UI_PARENT_OFFSET, 4), 'little')
        if not (0x08000000 <= parent < 0x09000000) or \
                int.from_bytes(read(parent, 4), 'little') != AS_UI_PARENT_VTABLE:
            return {"status": "AS_FAINTED_MENU_UNKNOWN", "input_authorized": False}
        root = parent + AS_UI_ROOT_OFFSET
        if int.from_bytes(read(root, 4), 'little') != AS_UI_ROOT_VTABLE:
            return {"status": "AS_FAINTED_MENU_UNKNOWN", "input_authorized": False}
        owner = int.from_bytes(read(root + AS_ACTION_OWNER_OFFSET, 4), 'little')
        action = owner + AS_ACTION_OBJECT_OFFSET
        ar = read(action, 0x50)
        if len(ar) < 0x4C:
            return {"status": "AS_FAINTED_MENU_UNKNOWN", "input_authorized": False}
        action_vtable = int.from_bytes(ar[:4], 'little')
        parent_link = int.from_bytes(ar[0x14:0x18], 'little')
        normal_child = int.from_bytes(ar[0x20:0x24], 'little')
        flag_a = int.from_bytes(ar[0x1C:0x20], 'little')
        flag_b = int.from_bytes(ar[0x30:0x34], 'little')
        if (action_vtable != AS_ACTION_SELECT_VTABLE or parent_link != root or
                normal_child != 0 or flag_a != 0x01000000 or flag_b != 1):
            return {"status": "AS_FAINTED_MENU_UNKNOWN", "input_authorized": False}
        return {"status": "AS_FAINTED_MENU_CANDIDATE", "menu": "USE_NEXT_OR_RUN",
                "option_count": 2, "selected": "USE_NEXT", "selected_index": 0,
                "process": hex(process_address), "ui_parent": hex(parent),
                "ui_root": hex(root), "action_owner": hex(owner),
                "action": hex(action), "input_authorized": False}
    except Exception as exc:
        return {"status": "AS_FAINTED_MENU_UNKNOWN", "reason": str(exc),
                "input_authorized": False}


def read_as_replacement_selection_candidate(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Recognize the party replacement screen opened after USE NEXT.

    ORAS keeps the same ActionSelect owner while replacing the two-row
    USE-NEXT/RUN object with a party list.  The list publishes the owner/root
    pointer at action +0x50 and nonzero row descriptors at +0x58/+0x5c.
    This bounded marker is only a transition observation; it never selects a
    party member by itself.
    """
    try:
        p = read(process_address, 4)
        if len(p) != 4 or int.from_bytes(p, 'little') != AS_BATTLE_PROCESS_VTABLE:
            return {"status": "AS_REPLACEMENT_UNKNOWN", "input_authorized": False}
        parent = int.from_bytes(read(process_address + AS_UI_PARENT_OFFSET, 4), 'little')
        root = parent + AS_UI_ROOT_OFFSET
        if int.from_bytes(read(root, 4), 'little') != AS_UI_ROOT_VTABLE:
            return {"status": "AS_REPLACEMENT_UNKNOWN", "input_authorized": False}
        owner = int.from_bytes(read(root + AS_ACTION_OWNER_OFFSET, 4), 'little')
        action = owner + AS_ACTION_OBJECT_OFFSET
        raw = read(action, 0x60)
        if len(raw) < 0x60:
            return {"status": "AS_REPLACEMENT_UNKNOWN", "input_authorized": False}
        link = int.from_bytes(raw[0x50:0x54], 'little')
        row_a = int.from_bytes(raw[0x58:0x5c], 'little')
        row_b = int.from_bytes(raw[0x5c:0x60], 'little')
        if link != root or row_a == 0 or row_b == 0:
            return {"status": "AS_REPLACEMENT_UNKNOWN", "input_authorized": False}
        return {"status": "AS_REPLACEMENT_SELECTION_CANDIDATE",
                "process": hex(process_address), "ui_root": hex(root),
                "action_owner": hex(owner), "action": hex(action),
                "rows": (row_a, row_b), "input_authorized": False}
    except Exception as exc:
        return {"status": "AS_REPLACEMENT_UNKNOWN", "reason": str(exc),
                "input_authorized": False}


def read_verified_as_battle_snapshot(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Combine the verified AS command phase with a live wild PK6 candidate.

    This is a read-only battle-state gate. It proves that the bounded AS
    battle process owns the four-option ActionSelect and that at least one
    resident wild record is checksum-valid. It does not authorize gameplay.
    """
    action = read_action_select_from_battle_process(read, process_address)
    if action.get("status") != "AS_ACTION_SELECT_VERIFIED":
        return {"status": "UNKNOWN", "reason": "AS command menu not verified",
                "action_select": action, "input_authorized": False}
    candidate = read_candidate_snapshot(read, game="AS")
    valid = [slot for slot in candidate.get("slots", ()) if slot.get("checksum_valid") is True]
    if not valid:
        return {"status": "AS_BATTLE_MENU_NO_VALID_WILD", "action_select": action,
                "candidate": candidate, "input_authorized": False}
    return {"status": "AS_WILD_BATTLE_VERIFIED", "battle_phase": "ACTION_SELECT",
            "action_select": action, "candidate": candidate,
            "valid_wild_slots": [slot.get("slot") for slot in valid],
            "ownership_verified": True, "input_authorized": False}


def read_as_runtime_state(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Classify the bounded AS process as battle ActionSelect or overworld."""
    raw = read(process_address, 4)
    if len(raw) != 4:
        return {"status": "UNKNOWN", "reason": "short AS process read", "input_authorized": False}
    vtable = int.from_bytes(raw, "little")
    if vtable == AS_BATTLE_PROCESS_VTABLE:
        # A normal four-option ActionSelect owns the same process while a
        # fainted menu is settling.  Prefer a complete verified battle over a
        # loose two-option candidate so a breakout is never mistaken for a
        # fainted party.
        battle = read_verified_as_battle_snapshot(read, process_address)
        if battle.get('status') == 'AS_WILD_BATTLE_VERIFIED':
            return battle
        fainted = read_as_fainted_menu_candidate(read, process_address)
        if fainted.get('status') == 'AS_FAINTED_MENU_CANDIDATE':
            # Require the owner/action chain to persist across a second
            # observation.  A stale two-option object can survive briefly
            # after a breakout while the normal battle menu is rebuilding.
            import time
            time.sleep(.05)
            again = read_as_fainted_menu_candidate(read, process_address)
            if (again.get('status') == 'AS_FAINTED_MENU_CANDIDATE' and
                    again.get('action') == fainted.get('action') and
                    again.get('ui_root') == fainted.get('ui_root')):
                return fainted
        return battle
    if vtable == AS_FIELD_PROCESS_VTABLE:
        return {"status": "AS_FIELD_VERIFIED", "process": hex(process_address),
                "process_vtable": hex(vtable), "input_authorized": False}
    return {"status": "UNKNOWN", "reason": "unknown AS process vtable",
            "process": hex(process_address), "observed_vtable": hex(vtable),
            "input_authorized": False}


def read_as_input_ui_ownership(read, process_address: int = AS_BATTLE_PROCESS) -> dict:
    """Classify the currently owned native UI without authorizing input.

    The battle process can remain resident while the Bag overlay is open, so
    its vtable alone is insufficient.  A complete, readable four-option
    ActionSelect chain is the positive battle-menu signal.  If that chain is
    absent or incomplete, this function deliberately returns an overlay or
    unknown result and never permits a button action.
    """
    action = read_action_select_from_battle_process(read, process_address)
    if action.get("status") == "AS_ACTION_SELECT_VERIFIED":
        return {
            "status": "AS_BATTLE_COMMAND_MENU",
            "ownership": "native_action_select",
            "action_select": action,
            "input_authorized": False,
        }
    reason = str(action.get("reason", "action-select unavailable"))
    return {
        "status": "AS_UI_OVERLAY_OR_UNKNOWN",
        "ownership": "not_proven",
        "reason": reason,
        "action_select": action,
        "input_authorized": False,
    }


def read_as_bag_cursor_candidate(read) -> dict:
    """Read the bounded Bag-list cursor candidate found in AS UI evidence.

    The field changed 15 -> 16 during a manual list movement in the current
    Poké Ball pocket. It remains a candidate until a reversible stationary
    repeat and item-ID correlation are captured; it never authorizes a throw.
    """
    raw = read(AS_BAG_CURSOR_CANDIDATE, 4)
    if len(raw) != 4:
        return {"status": "UNKNOWN", "reason": "short AS Bag cursor read",
                "input_authorized": False}
    return {"status": "AS_BAG_CURSOR_CANDIDATE", "address": hex(AS_BAG_CURSOR_CANDIDATE),
            "value": int.from_bytes(raw, "little"),
            "input_authorized": False}
