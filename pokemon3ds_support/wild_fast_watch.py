"""Minimal RAM-only transition watcher for experimental FAST Wild hunting.

This module deliberately does not perform ownership, PK6, menu, window or
evidence work.  A fully verified Wild session arms it; its one contiguous read
only notices whether the shared CRO allocation currently contains the already
validated DllField or DllBattle signatures.  Full observations remain the
authority before movement, inspection, escape and return-to-Field admission.
"""
from __future__ import annotations
from .wild_module_state import _reference_matches

import statistics
import struct
import threading
import time
from collections import defaultdict, deque
from typing import Mapping

from .action_cursor import ActionSelectReader
from .wild_module_state import BATTLE_FILE, BATTLE_POINTS, FIELD_FILE, _source_hash


TIER1_FIELD = "FIELD"
TIER1_POSSIBLE_BATTLE = "POSSIBLE_BATTLE"
TIER1_UNKNOWN = "UNKNOWN"
TIER1_BATTLE_NOT_READY = "BATTLE_NOT_READY"
TIER1_BATTLE_READY_CANDIDATE = "BATTLE_READY_CANDIDATE"

WALK_FIELD_WATCH = "WALK_FIELD_WATCH"
BATTLE_ENTRY_WATCH = "BATTLE_ENTRY_WATCH"
BATTLE_READY_WATCH = "BATTLE_READY_WATCH"
FULL_POKEMON_INSPECTION = "FULL_POKEMON_INSPECTION"
FIELD_RETURN_WATCH = "FIELD_RETURN_WATCH"


def _u32(value: bytes, offset: int = 0) -> int:
    return struct.unpack_from("<I", value, offset)[0]


def _summary(values) -> Mapping:
    rows = sorted(values)
    if not rows:
        return {"count": 0, "average": None, "median": None,
                "minimum": None, "maximum": None, "p95": None}
    p95 = rows[0] if len(rows) == 1 else statistics.quantiles(
        rows, n=20, method="inclusive")[18]
    return {"count": len(rows), "average": statistics.fmean(rows),
            "median": statistics.median(rows), "minimum": rows[0],
            "maximum": rows[-1], "p95": p95}


def _transient_rsp_memory_read(error: BaseException) -> bool:
    """Identify a valid RSP memory refusal/short read, not a lost transport."""
    message = str(error)
    return (message.startswith("Memory read 0x")
            or message.startswith("Short memory response:"))


class FastWildStateWatcher:
    """Read both proven module signatures with one non-overlapping GDB read."""

    def __init__(self):
        self.start = min(BATTLE_POINTS)
        self.end = max(BATTLE_POINTS) + 16
        self.length = self.end - self.start
        self._battle = tuple(_source_hash(BATTLE_FILE, point) for point in BATTLE_POINTS)
        self._field = tuple(_source_hash(FIELD_FILE, point) for point in BATTLE_POINTS)
        # Pokémon X 1.5 has no static Field fingerprint profile yet.  During
        # its explicitly experimental route, this holds the two code chunks
        # captured from a freshly admitted, null-battle Field observation.
        # It is never used by the verified Pokémon Y route.
        self._experimental_field = None
        self._profile = WALK_FIELD_WATCH
        self._lock = threading.RLock()
        self._durations = defaultdict(lambda: deque(maxlen=4096))
        self._gdb_durations = defaultdict(lambda: deque(maxlen=4096))
        self._decode_durations = defaultdict(lambda: deque(maxlen=4096))
        self._requests = defaultdict(int)
        self._bytes = defaultdict(int)
        self._started = {}
        # Valid only for the current positively observed DllBattle lifetime.
        # The complete ownership chain is resolved once; later readiness polls
        # reread only the volatile cursor bytes while the module signature read
        # continues to prove that the same kind of battle module is resident.
        self._battle_chain = None

    def set_profile(self, profile: str) -> None:
        if profile not in {WALK_FIELD_WATCH, BATTLE_ENTRY_WATCH,
                           BATTLE_READY_WATCH, FULL_POKEMON_INSPECTION,
                           FIELD_RETURN_WATCH}:
            raise ValueError(f"unknown FAST watch profile: {profile}")
        with self._lock:
            if profile in {WALK_FIELD_WATCH, FIELD_RETURN_WATCH}:
                self._battle_chain = None
            self._profile = profile

    def calibrate_experimental_field(self, observation: Mapping) -> None:
        """Use one freshly admitted X Field sample as a run-local signature.

        The caller has already established executable identity, null battle/UI
        state, persisted reads, and host ownership.  A later mismatch is only
        a transition trigger: it cannot prove a battle menu or authorize input.
        """
        if observation.get("identity", {}).get("profile") != "XY_X_1.5":
            raise ValueError("experimental Field calibration is limited to XY_X_1.5")
        points = observation.get("battle_module", {}).get("points", ())
        if len(points) < len(BATTLE_POINTS):
            raise ValueError("experimental Field calibration has incomplete module points")
        values = []
        for point in points[:len(BATTLE_POINTS)]:
            actual = point.get("actual") if isinstance(point, Mapping) else None
            try:
                raw = bytes.fromhex(actual) if isinstance(actual, str) else b""
            except ValueError:
                raw = b""
            if len(raw) != 16:
                raise ValueError("experimental Field calibration has invalid module bytes")
            values.append(raw)
        with self._lock:
            self._experimental_field = tuple(values)

    @property
    def profile(self) -> str:
        with self._lock:
            return self._profile

    def _read(self, gdb, address: int, length: int, metrics: dict,
              purpose: str = "unnamed") -> bytes:
        started = time.monotonic()
        metrics["gdb_read_count"] += 1
        chunk = max(1, int(getattr(gdb, "chunk_size", length)))
        metrics["rsp_memory_requests"] += (length + chunk - 1) // chunk
        try:
            value = gdb.read(address, length)
            metrics["bytes_read"] += len(value)
            return value
        finally:
            elapsed = time.monotonic() - started
            metrics["gdb_read_seconds"] += elapsed
            metrics["gdb_reads"].append({"purpose": purpose,
                                           "address": hex(address),
                                           "bytes": length,
                                           "seconds": elapsed})

    def _module(self, gdb, metrics: dict):
        raw = self._read(gdb, self.start, self.length, metrics,
                         "DllField/DllBattle signatures")
        actual = tuple(raw[point - self.start:point - self.start + 16]
                       for point in BATTLE_POINTS)
        battle_matches = tuple(_reference_matches(got, expected) for got, expected in zip(actual, self._battle))
        with self._lock:
            expected_field = self._experimental_field or self._field
        field_matches = tuple(_reference_matches(got, expected) for got, expected in zip(actual, expected_field))
        return battle_matches, field_matches

    def _battle_ready(self, gdb, metrics: dict) -> bool:
        try:
            cached = self._battle_chain
            if isinstance(cached, Mapping):
                cursor = self._read(gdb, cached["child"] + 0x14, 2, metrics,
                                    "cached ActionSelect cursor")
                metrics["battle_chain_cache_hit"] = True
                return cursor[0] <= 3 and cursor[1] <= 3
            root_raw = self._read(gdb, 0x08156410, 0x20, metrics,
                                  "battle session root")
            root = _u32(root_raw)
            if not root:
                return False
            app = _u32(self._read(gdb, root + 0x14, 4, metrics,
                                  "battle application pointer"))
            if not app:
                return False
            app_raw = self._read(gdb, app, 0x194, metrics,
                                 "battle application ownership")
            if _u32(app_raw) != ActionSelectReader.APP_VPTR or _u32(app_raw, 0x0c) != root:
                return False
            ui = _u32(app_raw, 0x190)
            if not ui:
                return False
            ui_raw = self._read(gdb, ui, 0x90, metrics, "battle UI owner")
            action = _u32(ui_raw, 0x7c)
            if _u32(ui_raw) != app or not action or _u32(ui_raw, 0x88) != action:
                return False
            action_raw = self._read(gdb, action, 0x120, metrics,
                                    "ActionSelect object")
            if _u32(action_raw) != ActionSelectReader.ACTION_VPTR:
                return False
            child = _u32(action_raw, 0x11c)
            if not child:
                return False
            child_raw = self._read(gdb, child, 0x16, metrics,
                                   "ActionSelect navigation child")
            self._battle_chain = {"root": root, "application": app,
                                  "ui_owner": ui, "action_select": action,
                                  "child": child}
            metrics["battle_chain_resolved"] = True
            return child_raw[0x14] <= 3 and child_raw[0x15] <= 3
        except OSError as exc:
            # A dependent object can disappear while the game is constructing
            # or tearing down the menu. A normal RSP memory-error response is
            # therefore NOT_READY; transport disconnects/timeouts still escape
            # and fail the sole owner closed.
            if _transient_rsp_memory_read(exc):
                self._battle_chain = None
                return False
            raise

    def sample(self, gdb, sequence: int) -> Mapping:
        started = time.monotonic()
        profile = self.profile
        metrics = {"gdb_read_count": 0, "rsp_memory_requests": 0,
                   "bytes_read": 0, "gdb_read_seconds": 0.0,
                   "gdb_reads": [], "battle_chain_cache_hit": False,
                   "battle_chain_resolved": False}
        decode_started = time.monotonic()
        read_errors = []
        try:
            battle_matches, field_matches = self._module(gdb, metrics)
        except OSError as exc:
            # During the DllField/DllBattle CRO handoff Azahar can answer the
            # otherwise valid signature request with an empty/short memory
            # packet.  That is precisely a NOT-FIELD trigger while walking:
            # publish UNKNOWN so movement stops and Tier 2 performs the full
            # authoritative reconciliation.  Connection loss, timeout,
            # malformed packets and other transport errors still escape and
            # invalidate the sole owner.
            if not _transient_rsp_memory_read(exc):
                raise
            battle_matches = tuple(False for _ in BATTLE_POINTS)
            field_matches = tuple(False for _ in BATTLE_POINTS)
            read_errors.append({"name": "fast_module_signatures",
                                "error": str(exc), "transient_transition": True})
        if all(field_matches):
            self._battle_chain = None
            state = TIER1_FIELD
        elif all(battle_matches):
            if profile == BATTLE_READY_WATCH:
                state = (TIER1_BATTLE_READY_CANDIDATE
                         if self._battle_ready(gdb, metrics) else TIER1_BATTLE_NOT_READY)
            else:
                state = TIER1_POSSIBLE_BATTLE
                # The observer itself owns the knowledge that DllBattle is
                # exact. Start readiness work on its very next GDB operation;
                # the controller receives this publication concurrently only
                # to release movement.
                if profile == WALK_FIELD_WATCH:
                    with self._lock:
                        if self._profile == WALK_FIELD_WATCH:
                            self._profile = BATTLE_READY_WATCH
        else:
            self._battle_chain = None
            state = TIER1_UNKNOWN
        decode_seconds = time.monotonic() - decode_started
        duration = time.monotonic() - started
        with self._lock:
            self._started.setdefault(profile, started)
            self._durations[profile].append(duration)
            self._gdb_durations[profile].append(metrics["gdb_read_seconds"])
            self._decode_durations[profile].append(
                max(0.0, decode_seconds - metrics["gdb_read_seconds"]))
            self._requests[profile] += metrics["rsp_memory_requests"]
            self._bytes[profile] += metrics["bytes_read"]
        return {
            "sample": f"tier1-{sequence}",
            "fast_tier1": True,
            "fast_watch_profile": profile,
            "fast_tier1_state": state,
            "observation_mode": "fast_state_watch",
            "observation_seconds": duration,
            "battle_module": {
                "status": state,
                "points": [
                    {"guest": hex(point), "battle_match": battle_matches[index],
                     "field_match": field_matches[index]}
                    for index, point in enumerate(BATTLE_POINTS)
                ],
            },
            "read_errors": read_errors,
            "fast_battle_chain": (dict(self._battle_chain)
                                  if isinstance(self._battle_chain, Mapping) else None),
            "timing": {
                **metrics,
                "decode_seconds": max(0.0, decode_seconds - metrics["gdb_read_seconds"]),
                "persistence_seconds": 0.0,
                "owner_identity_seconds": 0.0,
                "owner_enrich_seconds": 0.0,
                "owner_manifest_persistence_seconds": 0.0,
            },
        }

    def metrics(self) -> Mapping:
        now = time.monotonic()
        with self._lock:
            profiles = set(self._durations) | {self._profile}
            result = {}
            for profile in sorted(profiles):
                durations = list(self._durations[profile])
                count = len(durations)
                elapsed = max(now - self._started.get(profile, now), 1e-9)
                result[profile] = {
                    "poll_duration": _summary(durations),
                    "gdb_rsp_latency": _summary(list(self._gdb_durations[profile])),
                    "processing_seconds": _summary(list(self._decode_durations[profile])),
                    "polls_per_second": count / elapsed,
                    "ram_requests_total": self._requests[profile],
                    "ram_requests_per_poll": (self._requests[profile] / count if count else None),
                    "bytes_total": self._bytes[profile],
                    "bytes_per_poll": (self._bytes[profile] / count if count else None),
                }
            return {"active_profile": self._profile, "profiles": result}
