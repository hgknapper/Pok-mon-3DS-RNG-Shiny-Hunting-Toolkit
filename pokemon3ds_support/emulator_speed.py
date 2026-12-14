"""Reusable, host-side Azahar speed-control contract.

This module deliberately has no Pokémon, GDB, Wild Encounter, or Starter
imports.  A runtime bridge must provide both a setter and an independent live
readback.  Persisted INI values and a successfully delivered hotkey are not
valid readback, so they are intentionally not implemented as bridges here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Protocol


SUPPORTED_SPEEDS = frozenset({100, 200, 300, 400})


class SpeedError(RuntimeError):
    """A speed operation could not be proven safe."""


class RuntimeSpeedBridge(Protocol):
    """Native host adapter contract; values are live configured limits."""

    def read_speed(self) -> Mapping: ...
    def set_speed(self, target_percent: int) -> Mapping: ...


@dataclass(frozen=True)
class SpeedReading:
    percent: int
    process: Mapping | None
    window: Mapping | None
    source: str
    raw: Mapping


def _reading(value: Mapping) -> SpeedReading:
    if not isinstance(value, Mapping):
        raise SpeedError("runtime speed bridge returned no mapping")
    percent = value.get("percent")
    if percent not in SUPPORTED_SPEEDS:
        raise SpeedError(f"runtime speed bridge returned unsupported limit {percent!r}")
    if value.get("runtime_verified") is not True:
        raise SpeedError("runtime speed readback is not independently verified")
    source = value.get("source")
    if not isinstance(source, str) or not source:
        raise SpeedError("runtime speed readback has no source")
    return SpeedReading(percent, value.get("process"), value.get("window"), source, dict(value))


class Azahar212611RuntimeBridge:
    """Fail-closed bridge for the installed Azahar build.

    The inspected 2126.1.1 AppImage contains ``AdjustSpeedLimit`` as a Qt
    Main Window action. It exposes no public speed-control/readback DBus API.
    A scoped AT-SPI launch did expose the General-settings frame-limit slider
    and its configured-percent label, but two isolated AppImage runs did not
    remain available long enough for a stable live ``Value`` readback; the
    first ended with SIGSEGV and the second disconnected before any setting
    read or write.  We therefore refuse control until a stable native bridge
    exists; this prevents the old Starter OCR implementation, config-file
    writes, or the achieved-speed status label from being mistaken for runtime
    verification.
    """

    reason = (
        "Azahar 2126.1.1 has no stable verified runtime speed readback: its "
        "speed action is in-process Qt, no public speed DBus endpoint was "
        "found, and the isolated AT-SPI frame-limit control disconnected "
        "before a safe live readback."
    )

    def read_speed(self) -> Mapping:
        raise SpeedError(self.reason)

    def set_speed(self, target_percent: int) -> Mapping:
        if target_percent not in SUPPORTED_SPEEDS:
            raise SpeedError(f"unsupported speed target {target_percent!r}")
        raise SpeedError(self.reason)


class SpeedController:
    """Stateful verified speed controller around an injected host bridge."""

    def __init__(self, bridge: RuntimeSpeedBridge):
        self.bridge = bridge
        self.original: SpeedReading | None = None
        self.current: SpeedReading | None = None
        self.bound_process = None
        self.bound_window = None

    def read_current_speed(self) -> SpeedReading:
        reading = _reading(self.bridge.read_speed())
        self.current = reading
        return reading

    def set_speed(self, target_percent: int) -> SpeedReading:
        if target_percent not in SUPPORTED_SPEEDS:
            raise SpeedError(f"unsupported speed target {target_percent!r}")
        _reading(self.bridge.set_speed(target_percent))
        return self.verify_speed(target_percent)

    def verify_speed(self, target_percent: int) -> SpeedReading:
        if target_percent not in SUPPORTED_SPEEDS:
            raise SpeedError(f"unsupported speed target {target_percent!r}")
        reading = self.read_current_speed()
        if self.bound_process is not None and reading.process != self.bound_process:
            raise SpeedError("Azahar process provenance changed during speed session")
        if self.bound_window is not None and reading.window != self.bound_window:
            raise SpeedError("Azahar window provenance changed during speed session")
        if reading.percent != target_percent:
            raise SpeedError(f"runtime speed mismatch: wanted {target_percent}%, got {reading.percent}%")
        return reading

    def restore_original_speed(self) -> SpeedReading:
        if self.original is None:
            raise SpeedError("cannot restore speed before session entry")
        # Do not restore into a replacement Azahar process/window. This is a
        # live read before the write, not an assumption from the entry record.
        current = self.read_current_speed()
        if self.bound_process is not None and current.process != self.bound_process:
            raise SpeedError("cannot restore speed: Azahar process provenance changed")
        if self.bound_window is not None and current.window != self.bound_window:
            raise SpeedError("cannot restore speed: Azahar window provenance changed")
        return self.set_speed(self.original.percent)


class SpeedSession:
    """Capture, verify target, then restore the captured original on every exit."""

    def __init__(self, controller: SpeedController, target_percent: int):
        self.controller = controller
        self.target_percent = target_percent
        self.original: SpeedReading | None = None
        self.target: SpeedReading | None = None
        self.restored: SpeedReading | None = None

    def __enter__(self) -> "SpeedSession":
        self.original = self.controller.read_current_speed()
        self.controller.original = self.original
        self.controller.bound_process = self.original.process
        self.controller.bound_window = self.original.window
        # __exit__ is never called when __enter__ raises. Once the original
        # value is known, explicitly restore it if setting or readback fails.
        try:
            self.target = self.controller.set_speed(self.target_percent)
        except BaseException as setup_error:
            try:
                self.restored = self.controller.restore_original_speed()
            except BaseException as restore_error:
                raise SpeedError(
                    f"speed setup failed and original speed restoration failed: {restore_error}"
                ) from setup_error
            raise
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        try:
            self.restored = self.controller.restore_original_speed()
        except BaseException as restore_error:
            if exc is not None:
                raise SpeedError(f"operation failed and original speed restoration failed: {restore_error}") from exc
            raise
        return False
