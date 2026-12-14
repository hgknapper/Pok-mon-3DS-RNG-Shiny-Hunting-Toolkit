"""Single-owner live breeding lane runner.

This is the small orchestration layer for the observed daycare route.  It
walks only while the egg-ready flag is zero, stops on a stable one, and then
returns to the attendant.  It never enters dialogue or accepts an egg.
"""
from __future__ import annotations

import hashlib
import json
import struct
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from .breeding_movement import BreedingLane, BreedingLaneController, BreedingMovementAdapter
from .control import KeyboardController
from .detection import detect_live
from .profiles import load_profile
from .rsp import GDB
from .verification import validate_executable
from .wild_gdb_lock import WildGDBReadLock
from .wild_movement import MovementSettings

FAST_WALKING_HOLD_SECONDS = 0.060
FAST_INTER_PULSE_TARGET_SECONDS = 0.005


class BreedingEggReadyWatcher:
    """Lightweight background publisher for lane position and egg readiness.

    The watcher is the sole RAM reader during movement.  Movement and input
    consume its latest publication, so no second GDB client or competing read
    loop is created.  A ready state is published only after two consecutive
    samples agree.
    """
    def __init__(self, *, read, profile, lane: BreedingLane, stop: Callable[[], bool],
                 player_base: int, interval: float = .01):
        self.read = read; self.profile = profile; self.lane = lane; self.stop = stop
        self.player_base = player_base; self.interval = interval
        self.latest: dict[str, Any] | None = None
        self.rows: list[dict[str, Any]] = []
        self.samples = 0; self.gaps = 0; self._ready_count = 0
        self._lock = threading.Lock(); self._wake = threading.Event()
        self._ready_event = threading.Event(); self._thread = None

    def _update_ready(self, ready_raw: int) -> int:
        if ready_raw == 1: self._ready_count += 1
        else: self._ready_count = 0
        stable = self._ready_count >= 2
        if stable:
            self._ready_event.set()
        else:
            self._ready_event.clear()
        return 1 if stable else 0

    def _sample(self, ready_raw: int | None = None) -> dict[str, Any]:
        raw = self.read(self.player_base, 0x30)
        if ready_raw is None: ready_raw = self.read(0x08C80124, 1)[0]
        seed = self.read(0x08C8012C, 8)
        xyz = struct.unpack_from('<fff', raw, 0x10); facing = raw[2]
        event = struct.unpack('<I', self.read(self.profile['event']['pointer_address'], 4))[0]
        flag = struct.unpack('<I', self.read(self.profile['event']['flag_address'], 4))[0]
        ready = self._update_ready(ready_raw)
        valid = self.lane.contains(xyz) and event == 0 and flag == 0
        return {'time': time.time(), 'position': list(xyz), 'facing': facing,
                'egg_ready': ready, 'egg_ready_raw': ready_raw,
                'egg_ready_stable_reads': self._ready_count,
                'seed_sha256': hashlib.sha256(seed).hexdigest(),
                'event_pointer': hex(event), 'event_flag': flag,
                'state': 'OVERWORLD' if valid else 'UNKNOWN',
                'location_valid': valid, 'position_valid': True}

    def _run(self):
        previous_time = None; last_full = 0.0
        while not self.stop():
            started = time.monotonic()
            try:
                ready_raw = self.read(0x08C80124, 1)[0]
                now = time.monotonic()
                if self.latest is None or now - last_full >= .10:
                    row = self._sample(ready_raw); last_full = now
                else:
                    ready = self._update_ready(ready_raw)
                    with self._lock: row = dict(self.latest)
                    row.update({'time': time.time(), 'egg_ready': ready,
                                'egg_ready_raw': ready_raw,
                                'egg_ready_stable_reads': self._ready_count,
                                'poll_kind': 'egg_flag'})
            except Exception as exc:
                row = {'time': time.time(), 'state': 'UNKNOWN', 'location_valid': False,
                       'position_valid': False, 'egg_ready': 0, 'error': str(exc)}
            now = time.monotonic()
            if previous_time is not None and now - previous_time > self.interval * 3:
                self.gaps += 1
            previous_time = now; self.samples += 1
            with self._lock:
                self.latest = dict(row); self.rows.append(dict(row))
            self._wake.set()
            self.stop() or time.sleep(max(0.0, self.interval - (time.monotonic() - started)))

    def start(self):
        self._thread = threading.Thread(target=self._run, name='breeding-egg-ready-watch', daemon=True)
        self._thread.start()
        self._wake.wait(1.0)

    def current(self) -> Mapping[str, Any]:
        with self._lock:
            return dict(self.latest) if self.latest is not None else {'state': 'UNKNOWN'}

    def stop_and_join(self):
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)

    def wait_for_settled_tile(self, timeout: float = .75) -> Mapping[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.stop():
            row = self.current()
            position = row.get('position')
            if (row.get('state') == 'OVERWORLD' and isinstance(position, list)
                    and self.lane.is_tile(tuple(position))):
                return row
            time.sleep(.01)
        return self.current()

    def wait_for_samples(self, count: int = 2, timeout: float = 1.0):
        deadline = time.monotonic() + timeout
        while self.samples < count and time.monotonic() < deadline and not self.stop():
            time.sleep(.01)

    def wait_for_ready(self, timeout: float = .15) -> bool:
        """Wait for the watcher's two-sample ready gate.

        The movement thread must not rely only on its immediately preceding
        publication: a fast pulse can finish before the observer thread has
        published its second stable flag sample.  This event closes that
        handoff race without creating another RAM reader.
        """
        return self._ready_event.wait(max(0.0, timeout))


def run_live_breeding_lane(*, output: str | Path, stop: Callable[[], bool],
                           max_steps: int | None = None,
                           status: Callable[[str], Any] | None = None) -> dict[str, Any]:
    """Generate an egg by the bounded lane cycle, then return to the NPC.

    ``stop`` is checked by the shared movement/input controller.  The caller
    owns the worker thread; this function owns exactly one GDB read lock and
    one KeyboardController for its lifetime.
    """
    out = Path(output).resolve()
    out.mkdir(parents=True, exist_ok=True)
    identity = detect_live()
    profile_id = identity.get("profile")
    if profile_id not in ("XY_Y_1.5", "XY_X_1.5"):
        raise RuntimeError(f"breeding lane requires XY X/Y 1.5, got {profile_id!r}")
    profile = load_profile(profile_id)
    lane = BreedingLane()
    sent: list[dict[str, Any]] = []
    report: dict[str, Any] = {
        "profile": profile_id, "mode": "BREEDING_EGG_GENERATE_AND_RETURN",
        "gameplay_input_authorized": True, "dialogue_input_sent": False,
        "identity": identity, "maximum_steps": max_steps,
        "lane": {"attendant": lane.attendant, "endpoint": lane.endpoint,
                  "tile_units": lane.tile_units}, "started_at": time.time(),
    }
    player_base = min(int(x) for x in profile["player"]["position_addresses"]) - 0x10

    def publish(text: str) -> None:
        if status:
            status(text)

    try:
      with WildGDBReadLock(timeout=5), GDB(timeout=3) as g, KeyboardController(stop=stop) as controls:
        report["gdb"] = g.select()
        validate_executable(g, profile)
        report["focus"] = controls.begin_walking()
        report["mapping"] = controls.mapping

        watcher = BreedingEggReadyWatcher(read=g.read, profile=profile, lane=lane,
                                           stop=stop, player_base=player_base)
        watcher.start()
        watcher.wait_for_samples(2)
        observer = watcher.current

        def send(direction: str) -> None:
            event = controls.fast_pulse(direction, hold=FAST_WALKING_HOLD_SECONDS,
                                        gap=FAST_INTER_PULSE_TARGET_SECONDS,
                                        abort=stop)
            sent.append({"direction": direction, "result": event})

        def return_send(direction: str) -> None:
            event = controls.press(direction, hold=FAST_WALKING_HOLD_SECONDS,
                                   walking_session=True, abort=stop)
            sent.append({"direction": direction, "result": event, "phase": "RETURN"})

        def sprint_control(held: bool) -> None:
            if held:
                event = controls.hold("B", walking_session=True)
                sent.append({"direction": "SPRINT_DOWN", "result": event})
            else:
                controls.release_all()
                sent.append({"direction": "SPRINT_UP"})

        try:
            adapter = BreedingMovementAdapter(
                settings=MovementSettings(sprint=True, direction='Horizontal — 1 Left → 1 Right'),
                observer=observer, send=send, sprint_control=sprint_control,
                stop=stop, max_no_effects=(max_steps * 2 + 4 if max_steps is not None else 10**9),
                allowed_area=((lane.attendant[0], lane.endpoint[0]),
                                         (lane.attendant[2], lane.attendant[2])),
                target_position=lane.attendant, target_facing=2, max_cycles=1)
            controller = BreedingLaneController(adapter, lane, ready_waiter=watcher.wait_for_ready)
            publish("BREEDING — watching egg-ready in background")
            initial = observer(); report["initial"] = dict(initial)
            if initial["state"] != "OVERWORLD":
                result = {"status": "UNKNOWN", "reason": "safe lane/location evidence missing"}
            elif initial["egg_ready"] == 1:
                adapter.set_sprint(False)
                adapter.set_send(return_send)
                watcher.wait_for_settled_tile(timeout=2.0)
                result = controller.return_to_attendant().__dict__
            elif initial["egg_ready"] == 0:
                result = controller.run_until_egg(max_steps=max_steps).__dict__
                if result["status"] == "EGG_READY":
                    publish("BREEDING — egg ready; returning to attendant")
                    adapter.set_sprint(False)
                    adapter.set_send(return_send)
                    settled = watcher.wait_for_settled_tile(timeout=2.0)
                    if settled.get('state') != 'OVERWORLD':
                        result["return_result"] = {"status": "UNKNOWN", "reason": "settled lane position was not verified"}
                        result["status"] = "UNKNOWN"
                        continue_return = False
                    else:
                        continue_return = True
                    if continue_return:
                        result["return_result"] = controller.return_to_attendant().__dict__
                    if result["return_result"]["status"] == "AT_ATTENDANT":
                        result["status"] = "AT_ATTENDANT"
            else:
                result = {"status": "UNKNOWN", "reason": "egg-ready value is invalid"}
        finally:
            watcher.stop_and_join()
            controls.release_all()
        report["watcher"] = {"samples": watcher.samples, "gaps": watcher.gaps,
                              "interval_seconds": watcher.interval,
                              "stable_ready_samples": watcher._ready_count}
        rows = watcher.rows
        report["result"] = result
        report["inputs"] = sent
        report["observations"] = rows
        report["gameplay_input_count"] = len(sent)
        report["completed_at"] = time.time()
    except Exception as exc:
        # Preserve a durable diagnostic even when GDB/emulator disappears.
        # The context managers above still release the shared lock and keys.
        report["result"] = {"status": "UNKNOWN", "reason": str(exc)}
        report["error"] = {"type": type(exc).__name__, "message": str(exc)}
        report["inputs"] = sent
        report["gameplay_input_count"] = len(sent)
        report["completed_at"] = time.time()
    (out / "report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    return report
