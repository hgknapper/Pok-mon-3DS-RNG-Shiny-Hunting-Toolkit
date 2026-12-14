"""Bounded host-only Azahar speed-shortcut delivery.

This module deliberately has no GDB, Pokémon, screenshot, OCR, or settings
file readback. It proves only that the configured host shortcut was written and
released while one exact Azahar window retained focus. The operator remains the
authority for configured-speed confirmation until a runtime readback exists.
"""
from __future__ import annotations

import os
import time
from typing import Callable, Mapping

from .control import window


class SpeedHotkeyError(RuntimeError):
    """A bounded host speed shortcut could not be delivered safely."""


SUPPORTED_MANUAL_LIMITS = frozenset({100, 200, 300, 400})
STEP_PERCENT = 5


def requested_steps(current_percent: int, target_percent: int) -> tuple[str, int]:
    """Return the verified relative-key plan; never infer a live current value."""
    if current_percent not in SUPPORTED_MANUAL_LIMITS:
        raise SpeedHotkeyError(f"manual initial speed is unsupported: {current_percent!r}")
    if target_percent not in SUPPORTED_MANUAL_LIMITS:
        raise SpeedHotkeyError(f"manual target speed is unsupported: {target_percent!r}")
    delta = target_percent - current_percent
    return ("increase" if delta >= 0 else "decrease", abs(delta) // STEP_PERCENT)


def azahar_process_identity(proc_root: str = "/proc") -> Mapping:
    """Return one stable AppImage process identity, or fail closed."""
    matches = []
    for name in os.listdir(proc_root):
        if not name.isdigit():
            continue
        try:
            base = os.path.join(proc_root, name)
            command = open(os.path.join(base, "cmdline"), "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
            # KWin's system-Python helper contains ``all_azahar`` in its
            # command line.  It is not the emulator.  Identify the actual
            # AppImage executable, rather than every helper whose command
            # merely happens to mention Azahar.
            executable = os.readlink(os.path.join(base, "exe"))
            if "azahar" not in os.path.basename(executable).lower():
                continue
            raw_stat = open(os.path.join(base, "stat"), encoding="utf-8").read()
            # Field 22 is starttime. Split after the potentially spaced comm.
            start_ticks = raw_stat.rsplit(") ", 1)[1].split()[19]
            matches.append({"pid": int(name), "start_ticks": int(start_ticks),
                            "command": command, "executable": executable})
        except (FileNotFoundError, IndexError, OSError, ValueError):
            continue
    if not matches:
        raise SpeedHotkeyError("expected an Azahar process, found 0")
    # Azahar can briefly expose a second matching helper/child process while
    # the focused emulator window remains unique.  Use the newest matching
    # executable and retain the count for diagnostics; the save/speed helpers
    # still perform their independent focused-window and before/after checks.
    selected=max(matches, key=lambda row: row.get('start_ticks', -1))
    if len(matches) > 1:
        selected=dict(selected, ambiguous_process_count=len(matches))
    return selected


class AzaharSpeedHotkeys:
    """One focus-checked `+` or `-` host shortcut at a time.

    The separate virtual keyboard is intentionally not the semantic Pokémon
    controller. It declares only the two Azahar host shortcut keys.
    """

    def __init__(self, *, stop: Callable[[], bool] = lambda: False,
                 window_query: Callable[..., list[Mapping]] = window,
                 process_query: Callable[[], Mapping] = azahar_process_identity,
                 uinput_factory=None, sleep: Callable[[float], None] = time.sleep):
        self.stop = stop
        self.window_query = window_query
        self.process_query = process_query
        self.uinput_factory = uinput_factory
        self.sleep = sleep

    def _focused_window(self) -> Mapping:
        rows = self.window_query(focus=True, all_azahar=True)
        if len(rows) != 1:
            raise SpeedHotkeyError("expected exactly one Azahar window")
        target = rows[0]
        if target.get("resourceClass") != "org.azahar_emu.Azahar":
            raise SpeedHotkeyError("unexpected Azahar resource class")
        self.sleep(0.05)
        active = [row for row in self.window_query(all_azahar=True) if row.get("active")]
        if len(active) != 1 or active[0].get("id") != target.get("id"):
            raise SpeedHotkeyError("Azahar focus was not confirmed")
        return active[0]

    def _identity(self) -> Mapping:
        return {"window": dict(self._focused_window()), "process": dict(self.process_query())}

    @staticmethod
    def _same_identity(expected: Mapping, actual: Mapping) -> bool:
        return (expected.get("window", {}).get("id") == actual.get("window", {}).get("id")
                and expected.get("process") == actual.get("process"))

    def pulse(self, action: str, *, hold_seconds: float = 0.08) -> Mapping:
        if action not in ("increase", "decrease"):
            raise SpeedHotkeyError(f"unsupported speed action {action!r}")
        if not 0.02 <= hold_seconds <= 0.2:
            raise SpeedHotkeyError("host shortcut hold must be 20–200 ms")
        if self.stop():
            raise SpeedHotkeyError("STOP requested before host speed shortcut")
        try:
            from evdev import UInput, ecodes
        except ImportError as exc:
            raise SpeedHotkeyError("uinput dependency unavailable") from exc
        identity = self._identity()
        keys = ([ecodes.KEY_LEFTSHIFT, ecodes.KEY_EQUAL]
                if action == "increase" else [ecodes.KEY_MINUS])
        factory = self.uinput_factory or UInput
        started = time.monotonic()
        keydown_written = False
        with factory({ecodes.EV_KEY: keys}, name="Pokemon3DS Azahar Speed") as device:
            try:
                if self.stop():
                    raise SpeedHotkeyError("STOP requested before host speed key-down")
                for key in keys:
                    device.write(ecodes.EV_KEY, key, 1)
                device.syn()
                keydown_written = True
                deadline = time.monotonic() + hold_seconds
                while time.monotonic() < deadline:
                    if self.stop():
                        raise SpeedHotkeyError("STOP requested during host speed shortcut")
                    self.sleep(min(0.005, max(0, deadline - time.monotonic())))
            finally:
                # Explicitly release every declared host key even if a write,
                # focus check, or STOP condition interrupts the pulse.
                for key in keys:
                    device.write(ecodes.EV_KEY, key, 0)
                device.syn()
        # A fresh focus check makes a delivered shortcut unusable if the host
        # window changed during the pulse.
        active_identity = self._identity()
        if not self._same_identity(identity, active_identity):
            raise SpeedHotkeyError("Azahar window or process identity changed during host speed shortcut")
        return {
            "status": "HOST_SHORTCUT_DELIVERED_UNVERIFIED",
            "action": action,
            "keys": ("Shift+Equal" if action == "increase" else "Minus"),
            "keydown_written": keydown_written,
            "released": True,
            "hold_seconds": hold_seconds,
            "window": dict(active_identity["window"]),
            "process": dict(active_identity["process"]),
            "elapsed_seconds": time.monotonic() - started,
            "automatic_speed_readback": False,
            "manual_confirmation_required": True,
        }

    def transition(self, current_percent: int, target_percent: int, *, hold_seconds: float = 0.08,
                   gap_seconds: float = 0.03) -> Mapping:
        """Deliver a finite relative preset transition without assuming readback.

        Each shortcut rechecks the same KWin window and `/proc` start-tick
        identity. Any uncertainty aborts immediately without a compensating
        shortcut; the operator must inspect Azahar before taking another step.
        """
        action, count = requested_steps(current_percent, target_percent)
        if count == 0:
            return {"status": "UNCHANGED_MANUAL_CONFIRMATION_REQUIRED", "initial_percent": current_percent,
                    "requested_percent": target_percent, "events": [], "automatic_speed_readback": False}
        if not 0.02 <= hold_seconds <= 0.2 or not 0 <= gap_seconds <= 0.2:
            raise SpeedHotkeyError("invalid bounded preset timing")
        if self.stop():
            raise SpeedHotkeyError("STOP requested before speed preset")
        identity = self._identity()
        events = []
        for step in range(count):
            if self.stop():
                raise SpeedHotkeyError(f"STOP requested before preset step {step + 1}/{count}")
            if not self._same_identity(identity, self._identity()):
                raise SpeedHotkeyError(f"Azahar identity changed before preset step {step + 1}/{count}")
            try:
                event = self.pulse(action, hold_seconds=hold_seconds)
            except Exception as exc:
                raise SpeedHotkeyError(f"preset aborted at step {step + 1}/{count}: {exc}") from exc
            events.append(event)
            if not self._same_identity(identity, self._identity()):
                raise SpeedHotkeyError(f"Azahar identity changed after preset step {step + 1}/{count}")
            if step + 1 < count:
                self.sleep(gap_seconds)
        return {"status": "PRESET_REQUESTED_MANUAL_TARGET_CONFIRMATION_REQUIRED",
                "initial_percent": current_percent, "requested_percent": target_percent,
                "action": action, "steps": count, "events": events,
                "identity": identity, "automatic_speed_readback": False,
                "manual_confirmation_required": True}
