"""Read-only party/PC identity evidence for supervised Auto Catch.

This module never writes RAM and does not assume the historical PC address is
valid for a new session.  A caller must explicitly validate the Y 1.5 profile
and provide a reader for the current storage layout.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Callable, Iterable, Mapping, Sequence

from .pokemon import decode, decrypt

PC_BOXES = 31
PC_SLOTS = 30
PK6_SIZE = 232
PC_TOTAL_SIZE = PC_BOXES * PC_SLOTS * PK6_SIZE
HISTORICAL_PC_BASE = 0x08C861C8
Y15_TITLE_ID = "0004000000055E00"

@dataclass(frozen=True)
class TargetIdentity:
    species: int
    pid: int
    ec: int
    encounter_identity: str

    @classmethod
    def from_mapping(cls, value: Mapping) -> "TargetIdentity":
        pid = int(value["pid"], 0) if isinstance(value["pid"], str) else int(value["pid"])
        ec = int(value["ec"], 0) if isinstance(value["ec"], str) else int(value["ec"])
        identity = str(value.get("encounter_identity") or f"pid:{pid:08X}/ec:{ec:08X}")
        return cls(int(value["species"]), pid, ec, identity)

    def matches(self, decoded: Mapping) -> bool:
        return (decoded.get("species") == self.species and
                int(decoded.get("pid", -1)) == self.pid and
                int(decoded.get("ec", -1)) == self.ec and
                decoded.get("checksum_valid") is True)

@dataclass(frozen=True)
class StorageRecord:
    source: str
    index: int
    address: int | None
    raw_sha256: str
    decoded: Mapping

    @property
    def identity(self) -> tuple[int, int, int]:
        return (int(self.decoded["species"]), int(self.decoded["pid"]), int(self.decoded["ec"]))

@dataclass
class StorageBaseline:
    profile: Mapping
    source: str
    records: tuple[StorageRecord, ...]
    identities: frozenset[tuple[int, int, int]]
    read_bytes: int

    @classmethod
    def from_raw(cls, raw: bytes, *, profile: Mapping, base: int = HISTORICAL_PC_BASE, source: str = "pc") -> "StorageBaseline":
        records = tuple(scan_pc_bytes(raw, base=base, source=source))
        return cls(profile, source, records, frozenset(r.identity for r in records), len(raw))

@dataclass(frozen=True)
class IdentityObservation:
    status: str
    reason: str
    source: str
    index: int | None = None
    address: int | None = None
    evidence: Mapping | None = None


def party_identity_tuples(slots: Sequence[Mapping] | None) -> frozenset[tuple[int, int, int]]:
    values = set()
    for entry in slots or ():
        pokemon = entry.get("pokemon") if isinstance(entry, Mapping) else None
        if not (isinstance(entry, Mapping) and entry.get("core_stable") is True
                and isinstance(pokemon, Mapping) and pokemon.get("checksum_valid") is True):
            continue
        try:
            values.add((int(pokemon["species"]), int(pokemon["pid"]), int(pokemon["ec"])))
        except (KeyError, TypeError, ValueError):
            continue
    return frozenset(values)


def stable_new_party_target(target: TargetIdentity, baseline: frozenset[tuple[int, int, int]],
                            first_slots: Sequence[Mapping] | None,
                            second_slots: Sequence[Mapping] | None, *, sequence: int,
                            timestamp: float) -> IdentityObservation:
    """Prove an exact target newly occupies one stable party slot."""
    key = (target.species, target.pid, target.ec)
    if key in baseline:
        return IdentityObservation("UNKNOWN", "target was already in party baseline", "party")
    for one, two in zip(first_slots or (), second_slots or ()):
        p1 = one.get("pokemon") if isinstance(one, Mapping) else None
        p2 = two.get("pokemon") if isinstance(two, Mapping) else None
        if not (isinstance(one, Mapping) and isinstance(two, Mapping)
                and one.get("core_stable") and two.get("core_stable")
                and isinstance(p1, Mapping) and isinstance(p2, Mapping)):
            continue
        try:
            first_key = (int(p1["species"]), int(p1["pid"]), int(p1["ec"]))
            second_key = (int(p2["species"]), int(p2["pid"]), int(p2["ec"]))
        except (KeyError, TypeError, ValueError):
            continue
        if first_key == second_key == key:
            return IdentityObservation("VERIFIED_NEW_TARGET",
                "exact target newly occupies the same stable party slot in two reads", "party",
                int(one.get("slot", -1)), evidence={"sequence": sequence, "timestamp": timestamp,
                "pid_ec_match": True})
    return IdentityObservation("NOT_FOUND", "exact target not stably present in party", "party",
                               evidence={"sequence": sequence, "timestamp": timestamp})


def validate_y15_storage_layout(profile: Mapping, *, base: int, explicit_verified: bool) -> tuple[bool, str]:
    """Require an explicit current-session validation; historical address alone is insufficient."""
    if not isinstance(profile, Mapping) or profile.get("title_id") != Y15_TITLE_ID or str(profile.get("version")) != "1.5":
        return False, "unsupported profile"
    if base != HISTORICAL_PC_BASE:
        return False, "unvalidated PC base"
    if not explicit_verified:
        return False, "historical PC base requires current-session validation"
    return True, "Y 1.5 layout explicitly validated"


def decode_pk6(raw: bytes) -> Mapping | None:
    if len(raw) != PK6_SIZE:
        return None
    try:
        # Empty encrypted records decrypt to 232 zero bytes.
        if decrypt(raw) == bytes(PK6_SIZE):
            return None
        value = decode(raw, encrypted=True)
        if not value.get("checksum_valid") or value.get("egg"):
            return None
        value = dict(value)
        value["raw_sha256"] = hashlib.sha256(raw).hexdigest()
        return value
    except (ValueError, TypeError, IndexError):
        return None


def scan_pc_bytes(raw: bytes, *, base: int = HISTORICAL_PC_BASE, source: str = "pc") -> Iterable[StorageRecord]:
    if len(raw) != PC_TOTAL_SIZE:
        raise ValueError(f"expected {PC_TOTAL_SIZE} bytes, got {len(raw)}")
    for index in range(PC_BOXES * PC_SLOTS):
        block = raw[index * PK6_SIZE:(index + 1) * PK6_SIZE]
        decoded = decode_pk6(block)
        if decoded is not None:
            yield StorageRecord(source, index, base + index * PK6_SIZE, decoded["raw_sha256"], decoded)


def stable_target_observation(target: TargetIdentity, baseline: StorageBaseline, read_record: Callable[[int], bytes | None], *, candidate_indices: Sequence[int] | None = None, sequence: int, baseline_sequence: int, timestamp: float, source: str = "pc") -> IdentityObservation:
    """Read only selected records twice and require an exact new identity."""
    if sequence <= baseline_sequence:
        return IdentityObservation("UNKNOWN", "stale storage observation", source)
    indices = tuple(candidate_indices) if candidate_indices is not None else tuple(range(PC_BOXES * PC_SLOTS))
    for index in indices:
        if not 0 <= index < PC_BOXES * PC_SLOTS:
            continue
        first = read_record(index)
        second = read_record(index)
        if first is None or second is None:
            continue
        if len(first) != PK6_SIZE or first != second:
            continue
        decoded = decode_pk6(second)
        if decoded is None or not target.matches(decoded):
            continue
        key = (target.species, target.pid, target.ec)
        if key in baseline.identities:
            return IdentityObservation("UNKNOWN", "target identity was already present in baseline", source, index, None, {"baseline_duplicate": True})
        return IdentityObservation("VERIFIED_NEW_TARGET", "stable checksum-valid PK6 exactly matches current encounter and was absent from baseline", source, index, HISTORICAL_PC_BASE + index * PK6_SIZE, {"sequence": sequence, "timestamp": timestamp, "pid_ec_match": True, "raw_sha256": hashlib.sha256(second).hexdigest()})
    return IdentityObservation("NOT_FOUND", "no stable new target record in requested slots", source, evidence={"sequence": sequence, "timestamp": timestamp})

def capture_evidence_from_storage(observation: IdentityObservation, *, encounter_identity: str, throw_sequence: int) -> dict | None:
    """Convert only a verified-new storage observation into classifier evidence."""
    if observation.status != "VERIFIED_NEW_TARGET" or not observation.evidence:
        return None
    sequence = observation.evidence.get("sequence")
    if not isinstance(sequence, int) or sequence <= throw_sequence:
        return None
    return {
        "verified": True,
        "source": f"{observation.source}_storage",
        "encounter_identity": encounter_identity,
        "sequence": sequence,
        "pid_ec_match": observation.evidence.get("pid_ec_match") is True,
        "storage_index": observation.index,
        "address": observation.address,
        "timestamp": observation.evidence.get("timestamp"),
        "raw_sha256": observation.evidence.get("raw_sha256"),
    }
