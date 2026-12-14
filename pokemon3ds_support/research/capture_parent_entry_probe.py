"""Offline planning and validation for a dormant DllBattle P-entry probe."""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Callable, Mapping, Sequence

BASE_ENTRY = 0x0070FAD0
UPDATE_ENTRY_CANDIDATE = 0x0070FAC0
BASE_ENTRY_BYTES = bytes.fromhex("f04f2de90050a0e13cd04de20190a0e1")
P_RESULT_OFFSET = 0x4464
P_RESULT_END = 0x4467

@dataclass(frozen=True)
class CallerRoute:
    name: str
    entry: int
    source_register: str
    call_site: int
    argument_register: str = "r0"
    copy_site: int | None = None
    @property
    def p_register(self) -> str:
        return self.source_register

BASE_ROUTES = (
    CallerRoute("context_r5_first", 0x006C5BAC, "r5", 0x006C5D50, copy_site=0x006C5D4C),
    CallerRoute("context_r5_second", 0x006C5BAC, "r5", 0x006C5E04, copy_site=0x006C5E00),
    CallerRoute("context_r3_to_r7", 0x0070A33C, "r7", 0x0070AB48, copy_site=0x0070A34C),
    CallerRoute("context_r4", 0x0071A420, "r4", 0x0071A458, copy_site=0x0071A454),
)
COMMON_ENTRY = CallerRoute("common_callee_r0", BASE_ENTRY, "r0", BASE_ENTRY)

def extract_candidate(route: CallerRoute, registers: Mapping[str, int], *, at_call_boundary: bool = True) -> int | None:
    register = route.argument_register if at_call_boundary else route.source_register
    value = registers.get(register)
    if not isinstance(value, int):
        return None
    value &= 0xFFFFFFFF
    return value if value and not (value & 3) else None

def _mapped(address: int, size: int, mapped_ranges: Sequence[tuple[int, int]] | None) -> bool:
    return mapped_ranges is None or any(start <= address and address + size <= end for start, end in mapped_ranges)

def validate_candidate(pointer: int, read: Callable[[int, int], bytes | None], *, mapped_ranges: Sequence[tuple[int, int]] | None = None, sample_timestamp: float | None = None, previous_timestamp: float | None = None, require_full_extent: bool = False) -> dict:
    if not isinstance(pointer, int) or pointer < 0x08000000 or pointer >= 0x10000000:
        return {"valid": False, "reason": "implausible-pointer"}
    if pointer & 3:
        return {"valid": False, "reason": "unaligned-pointer"}
    if sample_timestamp is not None and previous_timestamp is not None and sample_timestamp <= previous_timestamp:
        return {"valid": False, "reason": "stale-observation"}
    ranges = [(0, P_RESULT_END)] if require_full_extent else [(0, 4), (0x18, 1), (P_RESULT_OFFSET, 3)]
    observations: dict[str, str | int] = {}
    for offset, size in ranges:
        address = pointer + offset
        if not _mapped(address, size, mapped_ranges):
            return {"valid": False, "reason": "unmapped-range", "offset": offset}
        raw = read(address, size)
        if raw is None or len(raw) != size:
            return {"valid": False, "reason": "read-failed", "offset": offset, "length": len(raw) if raw else 0}
        if offset == 0: observations["header"] = raw.hex()
        elif offset == 0x18: observations["state_18"] = raw[0]
        elif offset == P_RESULT_OFFSET: observations["result_record"] = raw.hex()
    return {"valid": True, "pointer": pointer, "observations": observations, "identity_verified": False, "outcome_verified": False, "full_extent_read": require_full_extent}

def validate_extent(pointer: int, read: Callable[[int, int], bytes | None], *, extent: int = P_RESULT_END) -> dict:
    if extent < P_RESULT_END:
        return {"valid": False, "reason": "invalid-alignment-or-extent"}
    return validate_candidate(pointer, read, require_full_extent=True)

@dataclass
class OneShotLifecycle:
    state: str = "DORMANT"
    original_instruction: bytes | None = None
    error: str | None = None
    events: list[dict] = field(default_factory=list)
    def arm(self, original_instruction: bytes, *, fingerprint_ok: bool) -> bool:
        if self.state != "DORMANT" or not fingerprint_ok or len(original_instruction) != 4:
            self.error = "fingerprint-or-state-rejected"; return False
        self.original_instruction = bytes(original_instruction); self.state = "ARMED"; self.events.append({"event":"ARMED"}); return True
    def stopped(self, registers: Mapping[str, int]) -> bool:
        if self.state != "ARMED": self.error = "unexpected-stop"; return False
        self.state = "STOPPED"; self.events.append({"event":"STOPPED", "r0":registers.get("r0")}); return True
    def cleanup(self) -> None:
        if self.state in {"ARMED", "STOPPED"}:
            self.state = "REMOVED"; self.events.append({"event":"BREAKPOINT_REMOVED", "restored":self.original_instruction is not None})
    def resume(self) -> bool:
        if self.state not in {"REMOVED", "STOPPED"}: self.error = "resume-before-cleanup"; return False
        self.state = "RESUMED"; self.events.append({"event":"RESUMED"}); return True

def verify_code_fingerprint(actual: bytes, expected: bytes = BASE_ENTRY_BYTES) -> bool:
    return bytes(actual) == expected

def probe_plan(route: CallerRoute = COMMON_ENTRY) -> dict:
    return {"profile":"pokemon_y_eu_1.5_base_dllbattle", "route":route.name, "entry":route.entry, "call_site":route.call_site, "source_register":route.source_register, "argument_register":route.argument_register, "gdb_command":f"Z0,{route.entry:08x},4", "activation_required":True, "guest_instruction_modified":True, "safe_to_activate_automatically":False, "cleanup_required":True, "expected_entry_bytes":BASE_ENTRY_BYTES.hex()}
