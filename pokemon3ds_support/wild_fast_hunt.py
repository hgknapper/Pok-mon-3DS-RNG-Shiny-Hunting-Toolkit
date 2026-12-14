"""Experimental concurrent-observer coordinator for FAST SHINY HUNT.

The standard Wild/Horde coordinator remains the fallback.  This module adds
only a fast orchestration policy: one existing GDB owner publishes lightweight
states while a single movement worker emits bounded 60 ms pulses.
"""
from __future__ import annotations

import json
import os
import queue
import statistics
import threading
import time
from collections import deque
from pathlib import Path
from typing import Callable, Mapping

from .control import active_keyboard_mapping
from .wild_gui_test import (
    _battle_menu_ready,
    _battle_transition_candidate,
    _field_sample,
    _valid_window_provenance,
    pattern,
)
from .wild_horde_runner import run_unified_wild_hunt
from .wild_supervised_sequence import RunRejectedMenuReady, settled_overworld
from .wild_fast_watch import (
    BATTLE_ENTRY_WATCH,
    BATTLE_READY_WATCH,
    FIELD_RETURN_WATCH,
    FULL_POKEMON_INSPECTION,
    TIER1_BATTLE_NOT_READY,
    TIER1_BATTLE_READY_CANDIDATE,
    TIER1_FIELD,
    TIER1_POSSIBLE_BATTLE,
    TIER1_UNKNOWN,
    WALK_FIELD_WATCH,
    FastWildStateWatcher,
)


# The live transport p95 was about 63 ms. A 10 ms non-busy backoff yields a
# sustainable roughly 13 Hz walking watch while keeping publications well
# inside the unchanged 200 ms fail-closed freshness guard.
FAST_OBSERVER_INTERVAL_SECONDS = .01
FAST_INTER_PULSE_TARGET_SECONDS = .005
FAST_WALKING_HOLD_SECONDS = .060
FAST_FOCUS_LEASE_SECONDS = .50
FAST_STATE_FRESHNESS_SECONDS = .20
# A state older than the 200 ms action guard never authorizes input.  Live
# WALK_FIELD_WATCH normally completes in ~56 ms but has demonstrated a rare
# 390 ms in-flight transport sample.  Await one newer publication rather than
# turning that healthy bounded delay into a terminal hunt failure.
FAST_STALE_PUBLICATION_WAIT_SECONDS = .60


def _distribution(values):
    rows = sorted(float(value) for value in values
                  if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0)
    if not rows:
        return {"count": 0, "average": None, "median": None, "minimum": None,
                "maximum": None, "p95": None}
    p95 = rows[0] if len(rows) == 1 else statistics.quantiles(rows, n=20, method="inclusive")[18]
    return {"count": len(rows), "average": statistics.fmean(rows),
            "median": statistics.median(rows), "minimum": rows[0],
            "maximum": rows[-1], "p95": p95}


def _menu_context(sample: Mapping):
    return (
        sample.get("game_identity", {}).get("status"),
        tuple(sample.get("battle_module", {}).get("points", ())[0:2]),
        sample.get("session_root"), sample.get("application"), sample.get("ui_owner"),
        sample.get("action_select"), sample.get("action_select_secondary"),
        sample.get("owner_action_7c"), sample.get("owner_action_88"),
        sample.get("navigation_child"), sample.get("navigation_index"),
        sample.get("navigation_previous"), sample.get("session_provenance"),
        sample.get("emulator_process"), sample.get("cursor_chain"),
    )


class FastObservationPublisher:
    """Thread-safe latest-state view fed by the sole GDB owner thread."""

    def __init__(self, *, freshness: float = FAST_STATE_FRESHNESS_SECONDS,
                 clock: Callable[[], float] = time.monotonic):
        self.freshness = float(freshness)
        self.clock = clock
        self.condition = threading.Condition(threading.RLock())
        self.records = deque(maxlen=256)
        self.sequence = 0
        self.latest = None
        self.battle_event = threading.Event()
        self.error_event = threading.Event()
        self.stale_count = 0
        self.delayed_publication_waits = 0
        self.delayed_publication_recoveries = 0
        self.publication_latencies = []
        self.poll_durations = []
        self.gdb_latencies = []
        self.started_at = self.clock()
        self.session = None

    def attach(self, session) -> None:
        self.session = session

    def _classify(self, sample: Mapping) -> str:
        if sample.get("fast_tier1") is True:
            state = sample.get("fast_tier1_state")
            return {
                TIER1_FIELD: "FIELD",
                TIER1_POSSIBLE_BATTLE: "ENCOUNTER_TRANSITION",
                TIER1_BATTLE_NOT_READY: "BATTLE_NOT_READY",
                TIER1_BATTLE_READY_CANDIDATE: "BATTLE_READY_CANDIDATE",
                TIER1_UNKNOWN: "UNKNOWN",
            }.get(state, "UNKNOWN")
        if _field_sample(sample):
            return "FIELD"
        if _battle_menu_ready(sample):
            return "BATTLE_READY"
        if _battle_transition_candidate(sample):
            return "ENCOUNTER_TRANSITION"
        module = sample.get("battle_module") if isinstance(sample, Mapping) else None
        if isinstance(module, Mapping) and module.get("status"):
            return "BATTLE_NOT_READY"
        return "UNKNOWN"

    def publish(self, sample: Mapping) -> None:
        published = self.clock()
        timing = sample.get("timing") if isinstance(sample.get("timing"), Mapping) else {}
        record = {"sequence": None, "state": self._classify(sample),
                  "published_monotonic": published, "sample": sample}
        with self.condition:
            self.sequence += 1
            record["sequence"] = self.sequence
            self.latest = record
            self.records.append(record)
            duration = timing.get("owner_total_seconds", timing.get("owner_sample_seconds"))
            if isinstance(duration, (int, float)):
                self.poll_durations.append(float(duration))
            gdb = timing.get("gdb_read_seconds")
            if isinstance(gdb, (int, float)):
                self.gdb_latencies.append(float(gdb))
            # The owner invokes the sink directly after completing the sample;
            # callback overhead is the publication latency we can measure.
            self.publication_latencies.append(self.clock() - published)
            walking_mode = sample.get("fast_watch_profile") == WALK_FIELD_WATCH
            if (record["state"] in {"ENCOUNTER_TRANSITION", "BATTLE_NOT_READY", "BATTLE_READY"}
                    or (walking_mode and record["state"] == "UNKNOWN")):
                self.battle_event.set()
            self.condition.notify_all()

    def fail(self) -> None:
        self.error_event.set()
        with self.condition:
            self.condition.notify_all()

    def current(self, *, require_fresh: bool = True):
        with self.condition:
            current = self.latest
            if current is None:
                raise RuntimeError("FAST observer has not published a state")
            age = self.clock() - current["published_monotonic"]
            if require_fresh and age > self.freshness:
                self.stale_count += 1
                raise RuntimeError(f"FAST observer state is stale ({age:.3f}s)")
            return current, age

    def fresh_or_wait(self, *, stop: Callable[[], bool],
                      timeout: float = FAST_STALE_PUBLICATION_WAIT_SECONDS):
        """Return fresh evidence, pausing input during one in-flight slow poll.

        The freshness threshold itself remains unchanged.  No stale record is
        actionable: if the current publication is old, wait for a strictly
        newer publication and fail closed if it does not arrive promptly.
        """
        current, age = self.current(require_fresh=False)
        if age <= self.freshness:
            return current, age
        self.delayed_publication_waits += 1
        sequence = current["sequence"]
        try:
            newer = self.wait_after(sequence, timeout=timeout, stop=stop)
        except TimeoutError as exc:
            self.stale_count += 1
            final_age = self.clock() - current["published_monotonic"]
            raise RuntimeError(
                f"FAST observer state remained stale ({final_age:.3f}s); "
                "no newer publication arrived") from exc
        new_age = self.clock() - newer["published_monotonic"]
        if new_age > self.freshness:
            self.stale_count += 1
            raise RuntimeError(f"FAST observer replacement state is stale ({new_age:.3f}s)")
        self.delayed_publication_recoveries += 1
        return newer, new_age

    def wait_after(self, sequence: int, *, timeout: float, stop: Callable[[], bool]):
        deadline = self.clock() + timeout
        with self.condition:
            while True:
                if stop():
                    raise RuntimeError("Wild Encounter STOP requested while awaiting FAST observer")
                owner = getattr(self.session, "owner", None)
                if owner is not None and (getattr(owner, "errors", None)
                                          or getattr(owner, "done", threading.Event()).is_set()):
                    self.error_event.set()
                if self.error_event.is_set():
                    raise RuntimeError("FAST observer failed")
                for record in self.records:
                    if record["sequence"] > sequence:
                        return record
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise TimeoutError("FAST observer did not publish a fresh state")
                self.condition.wait(min(.02, remaining))

    def begin_walking(self) -> int:
        current, _ = self.current()
        if current["state"] != "FIELD":
            raise RuntimeError(f"FAST walking requires fresh FIELD, got {current['state']}")
        self.battle_event.clear()
        return current["sequence"]

    def metrics(self) -> Mapping:
        elapsed = max(self.clock() - self.started_at, 1e-9)
        return {"poll_count": self.sequence, "polls_per_second": self.sequence / elapsed,
                "poll_duration": _distribution(self.poll_durations),
                "gdb_rsp_latency": _distribution(self.gdb_latencies),
                "publication_latency": _distribution(self.publication_latencies),
                "stale_count": self.stale_count,
                "delayed_publication_waits": self.delayed_publication_waits,
                "delayed_publication_recoveries": self.delayed_publication_recoveries,
                "error_count": 1 if self.error_event.is_set() else 0,
                "freshness_threshold_seconds": self.freshness,
                "configured_interval_seconds": FAST_OBSERVER_INTERVAL_SECONDS}


class BufferedMovementJournal:
    """Batch non-consequential walking records away from the keydown path."""

    def __init__(self, path: Path):
        self.path = path
        self.queue = queue.Queue(maxsize=4096)
        self.stop = threading.Event()
        self.flushed = threading.Event()
        self.error = None
        self.worker = threading.Thread(target=self._run, name="fast-wild-input-journal", daemon=True)
        self.worker.start()

    def __call__(self, status: str, **details) -> None:
        if self.error is not None:
            raise RuntimeError(f"FAST movement journal failed: {self.error}")
        self.queue.put_nowait({"status": status, "timestamp": time.time(),
                               "monotonic": time.monotonic(), "pid": os.getpid(), **details})

    def _run(self):
        pending = []
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            while not self.stop.is_set() or not self.queue.empty() or pending:
                try:
                    pending.append(self.queue.get(timeout=.05))
                except queue.Empty:
                    pass
                if pending and (len(pending) >= 32 or self.queue.empty() or self.stop.is_set()):
                    with self.path.open("a", encoding="utf-8") as handle:
                        for row in pending:
                            handle.write(json.dumps(row, sort_keys=True) + "\n")
                        handle.flush()
                        os.fsync(handle.fileno())
                    pending.clear()
                if self.queue.empty() and not pending:
                    self.flushed.set()
        except BaseException as exc:
            self.error = exc
            self.flushed.set()

    def flush(self, timeout: float = 2.0):
        self.flushed.clear()
        if self.queue.empty():
            self.flushed.set()
        if not self.flushed.wait(timeout):
            raise RuntimeError("FAST movement journal flush timed out")
        if self.error is not None:
            raise RuntimeError(f"FAST movement journal failed: {self.error}")

    def close(self):
        self.stop.set()
        self.worker.join(3)
        if self.worker.is_alive():
            raise RuntimeError("FAST movement journal worker did not stop")
        if self.error is not None:
            raise RuntimeError(f"FAST movement journal failed: {self.error}")


class DeferredJsonWriter:
    """Serialize non-critical rollups away from the input-critical thread."""

    def __init__(self):
        self.queue = queue.Queue(maxsize=256)
        self.stop = threading.Event()
        self.error = None
        self.worker = threading.Thread(target=self._run, name="fast-wild-json-writer", daemon=True)
        self.worker.start()

    @staticmethod
    def _write(path: Path, value: Mapping):
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, path)

    def submit(self, path: Path, value: Mapping):
        if self.error is not None:
            raise RuntimeError(f"FAST background persistence failed: {self.error}")
        self.queue.put_nowait((Path(path), dict(value)))

    def _run(self):
        try:
            while not self.stop.is_set() or not self.queue.empty():
                try:
                    path, value = self.queue.get(timeout=.05)
                except queue.Empty:
                    continue
                self._write(path, value)
                self.queue.task_done()
        except BaseException as exc:
            self.error = exc

    def flush(self, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        while self.queue.unfinished_tasks and time.monotonic() < deadline and self.error is None:
            time.sleep(.005)
        if self.error is not None:
            raise RuntimeError(f"FAST background persistence failed: {self.error}")
        if self.queue.unfinished_tasks:
            raise RuntimeError("FAST background persistence did not flush")

    def close(self):
        self.flush()
        self.stop.set()
        self.worker.join(2)
        if self.worker.is_alive():
            raise RuntimeError("FAST background persistence worker did not stop")


class FastWildRuntime:
    """Fast-only movement/menu/Field policy sharing one persistent owner."""

    def __init__(self, *, stop: Callable[[], bool], route: str,
                 hold_seconds: float = FAST_WALKING_HOLD_SECONDS,
                 gap_seconds: float = FAST_INTER_PULSE_TARGET_SECONDS):
        if hold_seconds != FAST_WALKING_HOLD_SECONDS:
            raise ValueError("FAST Wild walking hold is fixed at the proven 60 ms")
        self.stop = stop
        self.route = route
        self.hold_seconds = hold_seconds
        self.gap_seconds = gap_seconds
        self.observer_interval = FAST_OBSERVER_INTERVAL_SECONDS
        self.publisher = FastObservationPublisher()
        self.watcher = FastWildStateWatcher()
        self.writer = DeferredJsonWriter()
        self.session = None
        self.cycle_metrics = []
        self._movement_journal = None
        self._controller = None
        self._last_release = None
        self._last_press = None
        self._last_focus_check = None
        self._menu_sequence = 0
        self._cycle = {}
        self._last_rejected_menu_pair = None

    def attach(self, session):
        self.session = session
        self.publisher.attach(session)

    def _owner_health(self):
        if self.session is None:
            raise RuntimeError("FAST observer session is unavailable")
        owner = self.session.owner
        if owner.errors:
            self.publisher.fail()
            raise RuntimeError(str(owner.errors[-1].get("error")))
        if owner.done.is_set() or owner.connection_count != 1:
            self.publisher.fail()
            raise RuntimeError("FAST observer owner is not live and unique")
        if self.writer.error is not None:
            raise RuntimeError(f"FAST background persistence failed: {self.writer.error}")

    def persist_json(self, path: Path, value: Mapping, *, critical: bool = False) -> None:
        if critical:
            DeferredJsonWriter._write(Path(path), value)
        else:
            self.writer.submit(Path(path), value)

    def close(self) -> None:
        self.close_cycle()
        self.writer.close()

    def begin_cycle(self, controller, *, journal_path: Path) -> None:
        self._owner_health()
        # Establish current-cycle diagnostics before any admission that can
        # fail. A startup failure must not report the preceding cycle's
        # movement keydowns as inputs from the failed cycle.
        self._cycle = {"release_to_keydown": [], "keydown_to_keydown": [],
                       "battle_detection_to_release_seconds": None,
                       "battle_detection_monotonic": None,
                       "inspection_started_monotonic": None,
                       "movement_keydown_attempted": False,
                       "movement_keydown_count": 0}
        self.watcher.set_profile(WALK_FIELD_WATCH)
        # Authoritative Field confirmation temporarily disables compact idle
        # sampling.  Its last publication may therefore be older than the
        # 200 ms walking freshness guard even though Field was just proved by
        # two stronger observations.  Rearm the compact watcher and wait for
        # its first *new* FIELD publication; never reject or act on the stale
        # pre-confirmation record.
        with self.publisher.condition:
            sequence = self.publisher.sequence
            self.publisher.battle_event.clear()
        self.session.owner.set_continuous_sampling(True)
        first = self.publisher.wait_after(sequence, timeout=2.0, stop=self.stop)
        if first["state"] != "FIELD":
            raise RuntimeError(f"FAST first walking observation is {first['state']}")
        if active_keyboard_mapping(controller.config, require_all=False) != controller.mapping:
            raise RuntimeError("Active keyboard profile changed before FAST walking")
        for button in {"UP", "DOWN", "LEFT", "RIGHT"}:
            if button not in controller.keys:
                raise RuntimeError(f"FAST walking semantic mapping is unavailable: {button}")
        self._movement_journal = BufferedMovementJournal(
            Path(journal_path).with_name("fast_movement_input_events.jsonl"))
        self._controller = controller
        self._last_release = None
        self._last_press = None
        self._last_focus_check = time.monotonic()
        self._menu_sequence = self.publisher.sequence

    def press(self, controller, button: str) -> Mapping:
        if controller is not self._controller or self._movement_journal is None:
            raise RuntimeError("FAST movement cycle is not armed")
        if self.stop():
            raise RuntimeError("Wild Encounter STOP requested during FAST walking")
        self._owner_health()
        current, age = self.publisher.fresh_or_wait(stop=self.stop)
        if current["state"] != "FIELD" or self.publisher.battle_event.is_set():
            return {"button": button.upper(), "skipped_before_keydown": True,
                    "pressed_monotonic": None, "released_monotonic": self._last_release,
                    "hold_seconds": self.hold_seconds, "focus_seconds": 0.0}
        now = time.monotonic()
        if now - self._last_focus_check >= FAST_FOCUS_LEASE_SECONDS:
            controller._walking_focus()
            if active_keyboard_mapping(controller.config, require_all=False) != controller.mapping:
                raise RuntimeError("Active keyboard profile changed during FAST walking")
            self._last_focus_check = time.monotonic()
            current, age = self.publisher.fresh_or_wait(stop=self.stop)
            if current["state"] != "FIELD" or self.publisher.battle_event.is_set():
                return {"button": button.upper(), "skipped_before_keydown": True,
                        "pressed_monotonic": None, "released_monotonic": self._last_release,
                        "hold_seconds": self.hold_seconds, "focus_seconds": 0.0}
        button = button.upper()
        key = controller.keys[button]
        self._movement_journal("NO_INPUT_ATTEMPTED", button=button, hold_seconds=self.hold_seconds)
        with self.publisher.condition:
            current = self.publisher.latest
            if current is None:
                raise RuntimeError("FAST observer has no state at keydown admission")
            age = time.monotonic() - current["published_monotonic"]
            if age > self.publisher.freshness:
                self.publisher.stale_count += 1
                raise RuntimeError(f"FAST observer state is stale at keydown ({age:.3f}s)")
            if current["state"] != "FIELD" or self.publisher.battle_event.is_set():
                return {"button": button, "skipped_before_keydown": True,
                        "pressed_monotonic": None, "released_monotonic": self._last_release,
                        "hold_seconds": self.hold_seconds, "focus_seconds": 0.0}
            pressed = time.monotonic()
            controller.held.add(key)
            self._cycle["movement_keydown_attempted"] = True
            self._cycle["movement_keydown_count"] = int(
                self._cycle.get("movement_keydown_count", 0)) + 1
            self._movement_journal("KEYDOWN_ATTEMPTED", button=button,
                                   key=controller.mapping["buttons"][button])
            controller.device.write(controller.ecodes.EV_KEY, key, 1)
            controller.device.syn()
            self._movement_journal("KEYDOWN_WRITE_RETURNED", button=button,
                                   key=controller.mapping["buttons"][button])
        if self._last_release is not None:
            self._cycle["release_to_keydown"].append(pressed - self._last_release)
        if self._last_press is not None:
            self._cycle["keydown_to_keydown"].append(pressed - self._last_press)
        self._last_press = pressed
        deadline = pressed + self.hold_seconds
        while time.monotonic() < deadline and not self.stop() and not self.publisher.battle_event.is_set():
            self.publisher.battle_event.wait(min(.002, max(0.0, deadline - time.monotonic())))
        try:
            controller.device.write(controller.ecodes.EV_KEY, key, 0)
            controller.device.syn()
        finally:
            controller.held.discard(key)
        released = time.monotonic()
        self._movement_journal("KEY_RELEASED", button=button,
                               key=controller.mapping["buttons"][button])
        if self.publisher.battle_event.is_set():
            # An exact battle signature promotes the sole observer directly
            # to BATTLE_READY_WATCH. Do not make the movement thread downgrade
            # it while releasing the current key. UNKNOWN transitions still
            # use the entry profile until Tier 2 reconciles them.
            if self.watcher.profile == WALK_FIELD_WATCH:
                self.watcher.set_profile(BATTLE_ENTRY_WATCH)
            detected, _ = self.publisher.current(require_fresh=False)
            detected_at = detected["published_monotonic"]
            self._cycle["battle_detection_monotonic"] = detected_at
            self._cycle["battle_detection_to_release_seconds"] = max(0.0, released - detected_at)
        self._last_release = released
        return {"button": button, "pressed_monotonic": pressed,
                "released_monotonic": released, "hold_seconds": self.hold_seconds,
                "focus_seconds": 0.0, "walking_session": True,
                "observer_age_at_keydown_seconds": age}

    def walking_observation(self) -> Mapping:
        self._owner_health()
        if self._last_release is not None:
            remaining = self.gap_seconds - (time.monotonic() - self._last_release)
            if remaining > 0:
                self.publisher.battle_event.wait(remaining)
        current, _ = self.publisher.fresh_or_wait(stop=self.stop)
        if current["state"] != "FIELD" and self._movement_journal is not None:
            self._movement_journal.flush()
        return current["sample"]

    def resume_walking_watch(self) -> None:
        self.watcher.set_profile(WALK_FIELD_WATCH)
        self.publisher.battle_event.clear()
        self.session.owner.set_continuous_sampling(True)

    @staticmethod
    def walking_state(sample: Mapping) -> str | None:
        """Interpret only FAST Tier-1 trigger evidence.

        A Tier-1 FIELD is sufficient to continue an already admitted walking
        lease. It is never promoted to an authoritative Field admission.
        """
        if not isinstance(sample, Mapping) or sample.get("fast_tier1") is not True:
            return None
        return sample.get("fast_tier1_state")

    def next_menu_observation(self, *, timeout: float) -> Mapping:
        self._owner_health()
        deadline = time.monotonic() + timeout
        self.watcher.set_profile(BATTLE_READY_WATCH)
        self.session.owner.set_continuous_sampling(True)
        while time.monotonic() < deadline:
            record = self.publisher.wait_after(
                self._menu_sequence, timeout=max(.001, deadline - time.monotonic()), stop=self.stop)
            self._menu_sequence = record["sequence"]
            if record["state"] == "FIELD":
                # A compact Field trigger must be reconciled authoritatively.
                self.session.owner.set_continuous_sampling(False)
                return self.session.owner.request_observation(
                    "FAST_TIER2_TRANSITION_FIELD", screenshot=False,
                    timeout=max(.001, deadline - time.monotonic()))
            if record["state"] != "BATTLE_READY_CANDIDATE":
                continue
            self._cycle.setdefault("battle_ready_candidate_monotonic",
                                   record["published_monotonic"])
            self.session.owner.set_continuous_sampling(False)
            confirmation_started = time.monotonic()
            sample = self.session.owner.request_observation(
                "FAST_TIER2_BATTLE_MENU", screenshot=False,
                timeout=max(.001, deadline - time.monotonic()))
            confirmation_completed = time.monotonic()
            self._cycle.setdefault("battle_menu_confirmation_started_monotonic",
                                   confirmation_started)
            self._cycle["battle_menu_confirmation_completed_monotonic"] = confirmation_completed
            compact_chain = record["sample"].get("fast_battle_chain")
            if isinstance(compact_chain, Mapping) and _battle_menu_ready(sample):
                def number(value):
                    try:
                        return int(value, 0) if isinstance(value, str) else int(value)
                    except (TypeError, ValueError):
                        return None
                full_chain = {"root": number(sample.get("session_root")),
                              "application": number(sample.get("application")),
                              "ui_owner": number(sample.get("ui_owner")),
                              "action_select": number(sample.get("action_select")),
                              "child": number(sample.get("navigation_child"))}
                if full_chain == dict(compact_chain):
                    sample["fast_compact_ready_verified"] = True
                    sample["fast_compact_ready_sample"] = record["sample"].get("sample")
            self._menu_sequence = self.publisher.sequence
            if self._cycle.get("inspection_started_monotonic") is None and _battle_menu_ready(sample):
                self._cycle["inspection_started_monotonic"] = time.monotonic()
            return sample
        raise TimeoutError("FAST battle-ready watcher did not publish a candidate")

    def next_state_observation(self, *, timeout: float) -> Mapping:
        self._owner_health()
        self.session.owner.set_continuous_sampling(False)
        self.watcher.set_profile(FULL_POKEMON_INSPECTION)
        return self.session.owner.request_observation(
            "FAST_TIER2_FULL_STATE", screenshot=False, timeout=timeout)

    def begin_menu_wait(self) -> None:
        # Exact DllBattle detection promotes the sole observer internally, so
        # readiness polling can overlap movement release. Merely record the
        # publication boundary here; do not suspend/drain the owner and lose
        # the already-started readiness work.
        self._menu_sequence = self.publisher.sequence
        self.session.mode["name"] = "FAST_BATTLE_MENU_PROBE"
        if self.watcher.profile != BATTLE_READY_WATCH:
            self.watcher.set_profile(BATTLE_READY_WATCH)
        self.session.owner.set_continuous_sampling(True)

    def begin_inspection(self, authoritative_menu: Mapping) -> None:
        """Select the FAST-only two-read Pokémon acquisition path."""
        self.session.state["fast_inspection_context"] = dict(authoritative_menu)
        self.session.mode["name"] = "FAST_POKEMON_INSPECTION"
        self.watcher.set_profile(FULL_POKEMON_INSPECTION)
        self._cycle["authoritative_menu_completed_monotonic"] = time.monotonic()

    def cycle_timing(self) -> Mapping:
        detected = self._cycle.get("battle_detection_monotonic")
        inspection = self._cycle.get("inspection_started_monotonic")
        candidate = self._cycle.get("battle_ready_candidate_monotonic")
        confirmation_started = self._cycle.get("battle_menu_confirmation_started_monotonic")
        confirmation_completed = self._cycle.get("battle_menu_confirmation_completed_monotonic")
        return {"fast_release_to_next_keydown_seconds": list(self._cycle.get("release_to_keydown", ())),
                "fast_release_to_next_keydown_stats": _distribution(self._cycle.get("release_to_keydown", ())),
                "fast_keydown_to_keydown_seconds": list(self._cycle.get("keydown_to_keydown", ())),
                "fast_keydown_to_keydown_stats": _distribution(self._cycle.get("keydown_to_keydown", ())),
                "battle_detection_to_movement_release_seconds": self._cycle.get("battle_detection_to_release_seconds"),
                "battle_detection_to_inspection_start_seconds": (
                    inspection - detected if isinstance(inspection, (int, float))
                    and isinstance(detected, (int, float)) else None),
                "fast_battle_detection_to_ready_candidate_seconds": (
                    candidate - detected if isinstance(candidate, (int, float))
                    and isinstance(detected, (int, float)) else None),
                "fast_ready_candidate_to_authoritative_start_seconds": (
                    confirmation_started - candidate if isinstance(confirmation_started, (int, float))
                    and isinstance(candidate, (int, float)) else None),
                "fast_authoritative_menu_seconds": (
                    confirmation_completed - confirmation_started
                    if isinstance(confirmation_completed, (int, float))
                    and isinstance(confirmation_started, (int, float)) else None)}

    def movement_summary(self) -> Mapping:
        return {"keydown_attempted": bool(self._cycle.get("movement_keydown_attempted")),
                "keydown_count": int(self._cycle.get("movement_keydown_count", 0)),
                "status": ("KEY_RELEASED" if self._cycle.get("movement_keydown_attempted")
                           else "NO_INPUT_ATTEMPTED")}

    def close_cycle(self) -> None:
        journal = self._movement_journal
        self._movement_journal = None
        if journal is not None:
            journal.close()
        self._controller = None

    def movement(self, controller, *, journal_path: Path, sprint_held: bool) -> Mapping:
        self._owner_health()
        self.session.owner.set_continuous_sampling(True)
        start_sequence = self.publisher.begin_walking()
        # Require one sample in the actual background-walking mode before the
        # first fast keydown; the pre-walk Field admission alone is not reused.
        first = self.publisher.wait_after(start_sequence, timeout=2.0, stop=self.stop)
        if first["state"] != "FIELD":
            return {"observation": first["sample"], "transition_monotonic": first["published_monotonic"],
                    "movements": [], "pulse_records": [], "pulse_seconds": []}
        expected_mapping = active_keyboard_mapping(controller.config, require_all=False)
        if expected_mapping != controller.mapping:
            raise RuntimeError("Active keyboard profile changed before FAST walking")
        for button in {"UP", "DOWN", "LEFT", "RIGHT"}:
            if button not in controller.keys:
                raise RuntimeError(f"FAST walking semantic mapping is unavailable: {button}")

        movement_journal = BufferedMovementJournal(journal_path)
        movements = []
        pulse_records = []
        pulse_seconds = []
        gaps = []
        keydown_intervals = []
        battle_to_release = None
        last_release = None
        last_press = None
        last_focus_check = time.monotonic()
        route = pattern(self.route)
        index = 0
        try:
            while True:
                if self.stop():
                    raise RuntimeError("Wild Encounter STOP requested during FAST walking")
                self._owner_health()
                current, age = self.publisher.current()
                if current["state"] != "FIELD" or self.publisher.battle_event.is_set():
                    movement_journal.flush()
                    return {"observation": current["sample"],
                            "transition_monotonic": current["published_monotonic"],
                            "movements": movements, "pulse_records": pulse_records,
                            "pulse_seconds": pulse_seconds, "release_to_keydown": gaps,
                            "keydown_to_keydown": keydown_intervals,
                            "battle_detection_to_release_seconds": battle_to_release,
                            "observer_metrics": self.publisher.metrics()}
                now = time.monotonic()
                if now - last_focus_check >= FAST_FOCUS_LEASE_SECONDS:
                    controller._walking_focus()
                    if active_keyboard_mapping(controller.config, require_all=False) != controller.mapping:
                        raise RuntimeError("Active keyboard profile changed during FAST walking")
                    last_focus_check = time.monotonic()
                if last_release is not None:
                    remaining = self.gap_seconds - (time.monotonic() - last_release)
                    if remaining > 0:
                        self.publisher.battle_event.wait(remaining)
                    if self.publisher.battle_event.is_set():
                        continue
                button = route[index % len(route)]
                index += 1
                key = controller.keys[button]
                movement_journal("NO_INPUT_ATTEMPTED", button=button, hold_seconds=self.hold_seconds)
                # Serialize the final state check with publication. If a read
                # completed first, its battle state wins before this keydown.
                with self.publisher.condition:
                    current = self.publisher.latest
                    if current is None:
                        raise RuntimeError("FAST observer has no state at keydown admission")
                    age = time.monotonic() - current["published_monotonic"]
                    if age > self.publisher.freshness or current["state"] != "FIELD" or self.publisher.battle_event.is_set():
                        continue
                    pressed = time.monotonic()
                    controller.held.add(key)
                    movement_journal("KEYDOWN_ATTEMPTED", button=button,
                                     key=controller.mapping["buttons"][button])
                    controller.device.write(controller.ecodes.EV_KEY, key, 1)
                    controller.device.syn()
                    movement_journal("KEYDOWN_WRITE_RETURNED", button=button,
                                     key=controller.mapping["buttons"][button])
                if last_release is not None:
                    gaps.append(pressed - last_release)
                if last_press is not None:
                    keydown_intervals.append(pressed - last_press)
                last_press = pressed
                deadline = pressed + self.hold_seconds
                while time.monotonic() < deadline and not self.stop() and not self.publisher.battle_event.is_set():
                    self.publisher.battle_event.wait(min(.002, max(0.0, deadline - time.monotonic())))
                try:
                    controller.device.write(controller.ecodes.EV_KEY, key, 0)
                    controller.device.syn()
                finally:
                    controller.held.discard(key)
                released = time.monotonic()
                movement_journal("KEY_RELEASED", button=button,
                                 key=controller.mapping["buttons"][button])
                if self.publisher.battle_event.is_set():
                    if self.watcher.profile == WALK_FIELD_WATCH:
                        self.watcher.set_profile(BATTLE_ENTRY_WATCH)
                    detected, _ = self.publisher.current(require_fresh=False)
                    battle_to_release = max(0.0, released - detected["published_monotonic"])
                event = {"button": button, "pressed_monotonic": pressed,
                         "released_monotonic": released, "hold_seconds": self.hold_seconds,
                         "focus_seconds": 0.0, "walking_session": True,
                         "observer_age_at_keydown_seconds": age}
                movements.append(button)
                pulse_records.append(event)
                pulse_seconds.append(released - pressed)
                last_release = released
        finally:
            try:
                movement_journal.close()
            finally:
                controller.release_all()

    def wait_menu(self, *, timeout: float) -> Mapping:
        self._owner_health()
        sequence = self.publisher.sequence
        self.session.owner.set_continuous_sampling(True)
        previous = None
        first_ready = None
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            record = self.publisher.wait_after(
                sequence, timeout=max(.001, deadline - time.monotonic()), stop=self.stop)
            sequence = record["sequence"]
            sample = record["sample"]
            if _field_sample(sample):
                raise RuntimeError("TRANSITION_NOT_CONFIRMED: returned to Field")
            if _battle_menu_ready(sample):
                first_ready = first_ready or record["published_monotonic"]
                context = _menu_context(sample)
                if previous is not None and previous[0] == context:
                    self.session.owner.set_continuous_sampling(False)
                    return {"ready": sample, "first_ready_monotonic": first_ready,
                            "second_ready_monotonic": record["published_monotonic"]}
                previous = (context, sample)
            else:
                previous = None
        raise TimeoutError("FAST observer did not publish a stable battle menu")

    def wait_post_a(self, *, timeout: float) -> Mapping:
        self._owner_health()
        # A burst temporarily pauses the sole owner.  Make the post-A handoff
        # explicit here as well as in the escape coordinator so a recovery A
        # cannot spend its whole deadline with the compact watcher paused.
        self.session.owner.resume_sampling()
        self.watcher.set_profile(FIELD_RETURN_WATCH)
        self._last_rejected_menu_pair = None
        sequence = self.publisher.sequence
        self.session.owner.set_continuous_sampling(True)
        started = time.monotonic()
        saw_post_run_menu_unready = False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            record = self.publisher.wait_after(
                sequence, timeout=max(.001, deadline - time.monotonic()), stop=self.stop)
            sequence = record["sequence"]
            if (record["state"] in {"ENCOUNTER_TRANSITION", "BATTLE_NOT_READY"}
                    and time.monotonic() - started >= .35
                    and self.watcher.profile != BATTLE_READY_WATCH):
                # Normal successful Run gets the cheapest module-only return
                # watch. A battle that persists beyond the short transition
                # window changes the next question to whether the command
                # menu has returned, preserving bounded failed-Run recovery.
                self.watcher.set_profile(BATTLE_READY_WATCH)
                continue
            if record["state"] == "BATTLE_NOT_READY":
                # A returned command menu is actionable recovery evidence only
                # after the post-Run message/transition made the old menu
                # unavailable. This prevents the still-visible pre-Run cursor
                # from triggering two expensive recovery confirmations during
                # an otherwise successful escape.
                saw_post_run_menu_unready = True
                continue
            if record["state"] == "BATTLE_READY_CANDIDATE":
                # A refused Run can return to ActionSelect faster than the
                # compact watcher observes the intervening message/unready
                # state.  Do not wait out the Field timeout in that case.
                # The candidate never authorises input: two authoritative
                # menu probes, two fresh five-slot reads, and the normal final
                # pre-burst admission are still required before a retry.
                if (not saw_post_run_menu_unready
                        and time.monotonic() - started < .35):
                    continue
                self.session.owner.set_continuous_sampling(False)
                self.session.mode["name"] = "FAST_ESCAPE_PROBE"
                first = self.session.owner.request_observation(
                    "FAST_TIER2_POST_A_MENU_FIRST", screenshot=False,
                    timeout=max(.001, deadline - time.monotonic()))
                second = self.session.owner.request_observation(
                    "FAST_TIER2_POST_A_MENU_SECOND", screenshot=False,
                    timeout=max(.001, deadline - time.monotonic()))
                if (_battle_menu_ready(first) and _battle_menu_ready(second)
                        and _menu_context(first) == _menu_context(second)):
                    self._last_rejected_menu_pair = {
                        "first": first, "second": second,
                        "verified_monotonic": time.monotonic(),
                        "saw_intervening_unready": saw_post_run_menu_unready,
                    }
                    raise RunRejectedMenuReady(
                        "verified battle command menu returned after RUN")
                self.session.owner.set_continuous_sampling(True)
                continue
            if record["state"] != "FIELD":
                continue
            # The compact signature is only a trigger. Preserve the existing
            # two-positive authoritative Field requirement before walking.
            self.session.owner.set_continuous_sampling(False)
            self.session.mode["name"] = "FAST_FIELD_CONFIRMATION"
            first = self.session.owner.request_observation(
                "FAST_TIER2_POST_A_FIELD_FIRST", screenshot=False,
                timeout=max(.001, deadline - time.monotonic()))
            first_at = time.monotonic()
            second = self.session.owner.request_observation(
                "FAST_TIER2_POST_A_FIELD_SECOND", screenshot=False,
                timeout=max(.001, deadline - time.monotonic()))
            second_at = time.monotonic()
            if settled_overworld(first) and settled_overworld(second):
                self.session.cache_verified_field(second, second_at)
                return {"first": first, "second": second,
                        "first_monotonic": first_at,
                        "second_monotonic": second_at}
            self.session.owner.set_continuous_sampling(True)
        raise TimeoutError("FAST observer did not confirm Field or a returned battle menu")

    def rejected_menu_pair(self) -> Mapping | None:
        """Return the latest authoritative post-A menu pair for recovery."""
        return self._last_rejected_menu_pair

    def report(self) -> Mapping:
        return {"engine": "FAST_SHINY_HUNT", "observer": self.publisher.metrics(),
                "watch_profiles": self.watcher.metrics(),
                "walking_hold_seconds": self.hold_seconds,
                "inter_pulse_target_seconds": self.gap_seconds,
                "focus_lease_seconds": FAST_FOCUS_LEASE_SECONDS}


def run_fast_unified_wild_hunt(**kwargs) -> Mapping:
    """Run FAST through the verified unified inspection/escape coordinator."""
    runtime = FastWildRuntime(stop=kwargs["stop"], route=kwargs["route"])
    try:
        report = run_unified_wild_hunt(**kwargs, fast_runtime=runtime)
        report = dict(report)
        report["fast_engine"] = runtime.report()
        capture = report.get("capture_directory")
        if isinstance(capture, str):
            runtime.persist_json(Path(capture) / "fast_engine_report.json",
                                 report["fast_engine"], critical=True)
        return report
    finally:
        runtime.close()
