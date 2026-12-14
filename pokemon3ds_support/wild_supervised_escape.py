"""Fail-closed admission checks for one human-authorised Wild Encounter escape.

This module never emits input.  It binds each possible directional/A pulse to
the immutable V37 preflight and a fresh observation from the current process.
"""

from dataclasses import dataclass
from typing import Mapping

import time

from .wild_lifecycle import _identity, _shiny, _valid_slot


FIGHT, BAG, POKEMON, RUN = range(4)


@dataclass(frozen=True)
class EscapeAdmission:
    allowed: bool
    reason: str
    expected_index: int


def _slot0(sample: Mapping):
    slots = sample.get("slots")
    if not isinstance(slots, (list, tuple)) or not slots:
        return None
    return _identity(slots[0])


class SupervisedEscapeGate:
    """Require a current, stable V37 identity for every individual pulse."""

    def __init__(self, preflight: Mapping):
        self.preflight = preflight

    @staticmethod
    def _live_battle_signatures(sample: Mapping):
        points = sample.get("battle_module", {}).get("points", ())
        return len(points) >= 2 and all(row.get("battle_match") is True for row in points[:2])

    @staticmethod
    def _chain(sample: Mapping):
        return {key: sample.get(key) for key in
                ("session_root", "application", "ui_owner", "action_select", "navigation_child")}

    @staticmethod
    def _window_valid(value: Mapping | None, expected: Mapping | None):
        return (isinstance(value, Mapping) and isinstance(expected, Mapping)
                and value.get("window_id") == expected.get("window_id")
                and value.get("caption") in {"Azahar 2126.1.1 | Pokémon X",
                                               "Azahar 2126.1.1 | Pokémon Y"}
                and (expected.get("caption") is None
                     or value.get("caption") == expected.get("caption"))
                and value.get("resource_class") == "org.azahar_emu.Azahar"
                and isinstance(value.get("window_id"), str)
                and bool(value.get("window_id")))

    @staticmethod
    def _process_tuple(value):
        if not isinstance(value, (list, tuple)) or not value:
            return None
        rows = []
        for row in value:
            if not isinstance(row, Mapping):
                return None
            if not isinstance(row.get("pid"), int) or not isinstance(row.get("start_ticks"), int):
                return None
            if not isinstance(row.get("cmdline_sha256"), str):
                return None
            if not isinstance(row.get("exe_path"), str):
                return None
            if not isinstance(row.get("exe_device"), int) or not isinstance(row.get("exe_inode"), int):
                return None
            rows.append((row["pid"], row["start_ticks"], row["cmdline_sha256"],
                         row["exe_path"], row["exe_device"], row["exe_inode"]))
        return tuple(sorted(rows))

    @staticmethod
    def _extras_safe(sample: Mapping, resolved_opponents=None):
        slots = sample.get("slots")
        if not isinstance(slots, (list, tuple)) or len(slots) != 5:
            return False, "all five resident opposing slots were not captured"
        if resolved_opponents is not None:
            if not isinstance(resolved_opponents, (list, tuple)) or len(resolved_opponents) != 5:
                return False, "resolved Horde opponent identities are incomplete"
            expected = {row.get("slot"): row for row in resolved_opponents if isinstance(row, Mapping)}
            if set(expected) != set(range(5)):
                return False, "resolved Horde opponent slots are incomplete"
            for index, slot in enumerate(slots):
                wanted = expected[index]
                decoded = slot.get("decoded") if isinstance(slot, Mapping) else {}
                if not (_valid_slot(slot) and decoded.get("shiny") is False
                        and decoded.get("species") == wanted.get("pokemon", {}).get("species")
                        and decoded.get("ec") == wanted.get("pokemon", {}).get("ec")
                        and decoded.get("pid") == wanted.get("pokemon", {}).get("pid")
                        and slot.get("raw_sha256") == wanted.get("raw_sha256")):
                    return False, f"resolved Horde slot {index} changed, is unreadable, or is not explicit non-shiny"
            return True, "all five resolved Horde opponents are stable and explicit non-shiny"
        for index, slot in enumerate(slots[1:], start=1):
            if not isinstance(slot, Mapping):
                return False, f"slot {index} is unreadable"
            if _valid_slot(slot):
                if _shiny(slot) is True:
                    return False, f"additional slot {index} is shiny; preserve battle"
                return False, f"additional valid slot {index} vetoes a supervised single battle"
        return True, "invalid additional slots remain unresolved but visual single-battle review scopes this one test"

    @staticmethod
    def _recorder_ready(value: Mapping | None):
        if not isinstance(value, Mapping):
            return False
        if value.get("status") != "RECORDING" or value.get("errors") or value.get("file_failures"):
            return False
        if not isinstance(value.get("samples"), int) or value["samples"] < 1:
            return False
        # New one-owner recorders include a PID/start-tick heartbeat, so a
        # stale JSON file left by a killed process cannot authorize input.
        if "process" in value or "heartbeat" in value:
            try:
                from .wild_gdb_owner import recorder_status_live
                return recorder_status_live(value, maximum_age=5.0)
            except Exception:
                return False
        # Retain fixture compatibility for historical V37 test evidence.  New
        # live escape entry points always take the branch above.
        last = value.get("last_success_time")
        return isinstance(last, (int, float)) and 0 <= time.time() - last <= 5.0

    def admit(self, first: Mapping, second: Mapping, expected_index: int, *, recorder: Mapping | None = None) -> EscapeAdmission:
        prerequisites = self.preflight.get("run_preconditions")
        if not isinstance(prerequisites, Mapping):
            return EscapeAdmission(False, "immutable supervised preflight is incomplete", expected_index)
        # Historical V35 comparison fields are evidence only.  Current input
        # admission is bound to the exact identity captured for this encounter.
        current = self.preflight.get("current_encounter_identity")
        expected = self.preflight.get("expected_v35", {})
        expected_chain = self.preflight.get("current_chain") or expected.get("chain")
        expected_window = self.preflight.get("current_provenance") or expected.get("provenance")
        if current is None:
            current = expected.get("slot0")
        review = self.preflight.get("review_binding")
        multi = self.preflight.get("allow_resolved_multi_opponent_escape") is True
        if (not isinstance(review, Mapping) or review.get("menu_visible") is not True
                or (not multi and review.get("ordinary_single") is not True)
                or (multi and review.get("resolved_current_opponents") is not True)):
            return EscapeAdmission(False, "fresh resolved-opponent/menu review is not bound to the reviewed proposal", expected_index)
        resolved_opponents = self.preflight.get("resolved_current_opponents") if multi else None
        if not isinstance(current, Mapping):
            return EscapeAdmission(False, "current encounter identity is missing", expected_index)
        if self.preflight.get("current_encounter_ready") is not True and self.preflight.get("run_eligible") is not True:
            return EscapeAdmission(False, "current encounter preflight is not eligible", expected_index)
        expected_process = self._process_tuple(self.preflight.get("emulator_process_after"))
        if not isinstance(expected_chain, Mapping) or expected_process is None:
            return EscapeAdmission(False, "preflight lacks complete chain/process provenance", expected_index)
        if not self._recorder_ready(recorder):
            return EscapeAdmission(False, "transition recorder is not alive with a recent persisted sample", expected_index)
        for label, observation in (("first", first), ("second", second)):
            if observation.get("game_identity", {}).get("status") != "GAME_IDENTITY_VERIFIED":
                return EscapeAdmission(False, f"{label} game identity is not verified", expected_index)
            if (observation.get("battle_module", {}).get("status") != "BATTLE_MODULE_VERIFIED"
                    and not self._live_battle_signatures(observation)):
                return EscapeAdmission(False, f"{label} DllBattle is not verified", expected_index)
            if observation.get("cursor_valid") is not True:
                return EscapeAdmission(False, f"{label} ActionSelect cursor is invalid", expected_index)
            if observation.get("navigation_index") != expected_index:
                return EscapeAdmission(False, f"{label} cursor is not expected index {expected_index}", expected_index)
            if self._chain(observation) != dict(expected_chain):
                return EscapeAdmission(False, f"{label} battle application/UI/ActionSelect chain changed", expected_index)
            if not self._window_valid(observation.get("session_provenance"), expected_window):
                return EscapeAdmission(False, f"{label} Azahar window provenance changed", expected_index)
            if self._process_tuple(observation.get("emulator_process")) != expected_process:
                return EscapeAdmission(False, f"{label} Azahar process continuity changed", expected_index)
            # v36's persisted identity does not store `slot`; slot 0 is implicit.
            wanted = current or {}
            got = _slot0(observation)
            if not (got and got[0] == 0 and got[1:] == (wanted.get("species"), wanted.get("ec"),
                                                         wanted.get("pid"), wanted.get("raw_sha256"))):
                return EscapeAdmission(False, f"{label} Caterpie identity changed", expected_index)
            decoded = observation["slots"][0].get("decoded", {})
            if decoded.get("shiny") is not False:
                return EscapeAdmission(False, f"{label} shiny status is not explicit non-shiny", expected_index)
            if observation.get("read_errors"):
                return EscapeAdmission(False, f"{label} has read errors", expected_index)
            persisted_rows = observation.get("reads") or ()
            persisted = (observation.get("persisted_verified") is True
                         or (bool(persisted_rows) and all(
                             isinstance(row, Mapping) and row.get("persisted_verified") is True
                             for row in persisted_rows)))
            if not persisted:
                return EscapeAdmission(False, f"{label} raw capture persistence is not verified", expected_index)
            safe, reason = self._extras_safe(observation, resolved_opponents)
            if not safe:
                return EscapeAdmission(False, reason, expected_index)
        if _slot0(first) != _slot0(second):
            return EscapeAdmission(False, "current Caterpie identity is unstable", expected_index)
        if self._chain(first) != self._chain(second):
            return EscapeAdmission(False, "battle application/UI/ActionSelect chain is unstable", expected_index)
        if first.get("session_provenance") != second.get("session_provenance"):
            return EscapeAdmission(False, "Azahar window provenance is unstable", expected_index)
        if self._process_tuple(first.get("emulator_process")) != self._process_tuple(second.get("emulator_process")):
            return EscapeAdmission(False, "Azahar process provenance is unstable", expected_index)
        return EscapeAdmission(True, "fresh exact current-encounter identity and expected cursor verified", expected_index)
