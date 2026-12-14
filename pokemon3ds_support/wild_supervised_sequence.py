"""One-owner, bounded DOWN → RIGHT → A supervised Wild escape sequence.

The class is deliberately separate from unattended hunting.  It sends at most
one pulse for each requested button, never retries A, and leaves the evidence
owner connected until a repeated DllField/teardown observation is captured.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Mapping

from .wild_module_state import BATTLE_MODULE_UNLOADED_OR_REPLACED, GAME_IDENTITY_VERIFIED
from .wild_supervised_escape import BAG, FIGHT, RUN


class CursorMismatch(RuntimeError):
    pass


class TransitionNotSettled(RuntimeError):
    pass


class RunRejectedMenuReady(RuntimeError):
    """A post-A probe proved the same battle command menu returned."""
    pass


def input_journal_summary(path: str | Path, *, start_at: int = 0) -> Mapping:
    """Describe physical host-event evidence without inferring game acceptance."""
    rows = []
    try:
        for line in Path(path).read_text().splitlines():
            row = json.loads(line)
            if isinstance(row, Mapping):
                rows.append(row)
    except FileNotFoundError:
        return {"status": "NO_INPUT_ATTEMPTED", "events": [], "keydown_attempted": False,
                "keydown_write_returned": False, "keys_released": False, "attempted_buttons": []}
    except (OSError, ValueError) as exc:
        return {"status": "INPUT_OUTCOME_UNKNOWN", "error": str(exc), "events": rows,
                "keydown_attempted": False, "keydown_write_returned": False,
                "keys_released": False}
    rows = rows[start_at:]
    statuses = [row.get("status") for row in rows]
    attempted = "KEYDOWN_ATTEMPTED" in statuses
    write_returned = "KEYDOWN_WRITE_RETURNED" in statuses
    released = "KEY_RELEASED" in statuses
    uncertain = "INPUT_OUTCOME_UNKNOWN" in statuses
    if not attempted:
        status = "NO_INPUT_ATTEMPTED"
    elif uncertain or not released:
        status = "INPUT_OUTCOME_UNKNOWN"
    elif write_returned:
        status = "KEY_RELEASED"
    else:
        status = "INPUT_OUTCOME_UNKNOWN"
    return {"status": status, "events": rows, "keydown_attempted": attempted,
            "keydown_write_returned": write_returned, "keys_released": released,
            "attempted_buttons": [row.get("button") for row in rows
                                  if row.get("status") == "KEYDOWN_ATTEMPTED"]}


def settled_overworld(sample: Mapping) -> bool:
    """Independent Field/module and battle-teardown guard for the final state."""
    points = sample.get("battle_module", {}).get("points", ())
    field_live = len(points) >= 2 and all(row.get("field_match") is True for row in points[:2])
    reads = sample.get("reads") or ()
    root_ok = any(isinstance(row, Mapping) and row.get("name") == "root_global"
                  and row.get("persisted_verified") is True for row in reads)
    identity = sample.get("game_identity", {})
    experimental_x = (identity.get("profile") == "XY_X_1.5"
                      or str(identity.get("reason", "")).startswith("live X 1.5 identity"))
    # X 1.5 has no static DllField reference.  Its pre-walk admission binds a
    # run-local signature; older authoritative samples may retain only the
    # diagnostic module-read error.  In that case a null root/UI chain, a
    # persisted root read, and no errors except that expected module warning
    # are the narrow safe fallback.  This never authorizes an input.
    x_null_field = experimental_x and all(sample.get(field) == "0x0" for field in
                                           ("session_root", "application", "ui_owner",
                                            "action_select", "navigation_child")) and root_ok and \
                   isinstance(sample.get("session_provenance"), Mapping) and bool(sample.get("emulator_process")) and \
                   all(isinstance(error, Mapping) and error.get("name") == "fast_module_signatures"
                       for error in (sample.get("read_errors") or ()))
    return (
        sample.get("game_identity", {}).get("status") == GAME_IDENTITY_VERIFIED
        and (field_live or x_null_field)
        and root_ok
        and isinstance(sample.get("session_provenance"), Mapping)
        and sample.get("emulator_process")
        and all(sample.get(field) == "0x0" for field in
                ("session_root", "application", "ui_owner", "action_select", "navigation_child"))
        and sample.get("cursor_valid") is False
    )


class SingleSessionSupervisedEscape:
    """Coordinates all guarded pulses through one already-persistent GDB owner."""

    def __init__(self, *, owner, gate, controller_factory, journal, sleep: Callable = time.sleep,
                 settle_timeout: float = 25.0, stop: Callable[[], bool] = lambda: False,
                 after_input: Callable[[str], None] | None = None,
                 before_input: Callable[[str], None] | None = None,
                 fast: bool = False,
                 fast_burst: bool = False,
                 owner_already_started: bool = False,
                 keep_owner_open: bool = False,
                 stage_timeline: list | None = None,
                 escape_plan: tuple[str, ...] | None = None,
                 initial_cursor_index: int = FIGHT,
                 post_a_menu_ready: Callable[[Mapping, Mapping], bool] | None = None,
                 post_a_observer: Callable[..., Mapping] | None = None):
        self.owner = owner
        self.gate = gate
        self.controller_factory = controller_factory
        self.journal = journal
        self.sleep = sleep
        self.settle_timeout = settle_timeout
        self.stop = stop
        self.after_input = after_input
        self.before_input = before_input
        self.fast = fast
        self.fast_burst = fast_burst
        self._burst_admitted = False
        self.waits = []
        self.owner_already_started = owner_already_started
        # A bounded repeating Wild hunt owns one recorder across its cycles.
        # This escape still performs the full post-A verification, but leaves
        # recorder finalization to that enclosing Wild-only session.
        self.keep_owner_open = keep_owner_open
        self.a_attempted = False
        # The ordinary fast path begins at FIGHT.  Recovery callers pass a
        # plan derived from a freshly observed live cursor, never a blind
        # replay of the original DOWN/RIGHT/A sequence.
        self.escape_plan = tuple(escape_plan or ("DOWN", "RIGHT", "A"))
        self.initial_cursor_index = initial_cursor_index
        self.post_a_menu_ready = post_a_menu_ready
        self.post_a_observer = post_a_observer
        if not self.escape_plan or self.escape_plan[-1] != "A":
            raise ValueError("an escape plan must end in exactly one A")
        self.stage_timeline = stage_timeline if stage_timeline is not None else []
        self._escape_event_start = 0
        try:
            self._escape_event_start = len(self.journal.path.read_text().splitlines())
        except (FileNotFoundError, OSError):
            self._escape_event_start = 0
        self.report = {"read_only_recorder": True, "steps": [], "gameplay_input_sent": False,
                       "input_status": "NO_INPUT_ATTEMPTED", "status": "NOT_STARTED"}

    def _mark_stage(self, stage: str, **details) -> float:
        """Append host-monotonic state timing without inventing a game frame.

        No verified Y 1.5 read-only emulated-frame counter is available in the
        Wild observer. Keeping that absence explicit prevents a host timestamp
        from being misrepresented as emulated progress.
        """
        at = time.monotonic()
        self.stage_timeline.append({"stage": stage, "monotonic": at,
                                    "emulated_frame": None,
                                    "emulated_frame_reason": "no verified Y 1.5 frame counter",
                                    **details})
        return at

    def _wait(self, seconds: float, reason: str) -> None:
        started = time.monotonic()
        self.sleep(seconds)
        self.waits.append({"reason": reason, "requested_seconds": seconds,
                           "actual_seconds": time.monotonic() - started})

    def start(self):
        self.owner.start()
        first = self.owner.wait_first()
        self.report["first_sample"] = first.get("sample")
        self.report["gdb_connection_count_at_start"] = self.owner.connection_count
        return first

    def _pair(self, label: str, *, screenshot: bool = True):
        first = self.owner.request_observation(f"{label}_FIRST", screenshot=(screenshot and not self.fast))
        first_completed = time.monotonic()
        # A sequential persisted GDB observation already separates the two
        # readings.  Fast mode needs no additional blind sleep before asking
        # the owner for the second one.
        if not self.fast:
            self._wait(.25, f"{label}: separate non-fast stability reads")
        second = self.owner.request_observation(f"{label}_SECOND")
        self._last_pair_timing = {"label": label, "first_completed_monotonic": first_completed,
                                  "second_completed_monotonic": time.monotonic()}
        return first, second

    def _admit(self, label: str, expected_index: int):
        if self.stop():
            raise RuntimeError("Wild Encounter STOP requested before input admission")
        first, second = self._pair(label)
        admission = self.gate.admit(first, second, expected_index, recorder=self.owner.live_status())
        self.report.setdefault("admissions", []).append({"label": label, "allowed": admission.allowed,
                                                          "reason": admission.reason,
                                                          "expected_index": expected_index})
        if not admission.allowed:
            raise RuntimeError(admission.reason)
        admitted_at = time.monotonic()
        self.report["admissions"][-1]["admitted_monotonic"] = admitted_at
        if label == "PRE_BURST":
            self.report["final_preflight_admitted_monotonic"] = admitted_at
        return first, second

    def _step(self, controller, button: str, expected_before: int, expected_after: int | None):
        if self.stop():
            raise RuntimeError("Wild Encounter STOP requested before input")
        # In the calibrated burst the one final preflight admits the complete
        # DOWN -> RIGHT -> A sequence.  No guest-RAM request is made between
        # those physical events; host focus/release checks remain in the
        # controller for every button.
        if not (self.fast_burst and self._burst_admitted):
            self._admit(f"PRE_{button}", expected_before)
            if self.fast_burst:
                self._burst_admitted = True
        if self.before_input is not None:
            self.before_input(button)
        def before_keydown():
            if not (self.fast_burst and self._burst_admitted):
                self._admit(f"KEYDOWN_{button}", expected_before)
        if button == "A":
            # The durable intent entry is made by KeyboardController before the
            # host write. This flag prevents any automatic A retry afterwards.
            self.a_attempted = True
            self._mark_stage("ESCAPE_COMMAND_ISSUED", button=button)
        elif button == "DOWN":
            self._mark_stage("ESCAPE_NAVIGATION_ISSUED", button=button)
        event = controller.press(button, hold=.10, before_keydown=before_keydown, journal=self.journal,
                                 reuse_confirmed_focus=(self.fast_burst and button != "DOWN"))
        if button == "DOWN":
            self.report["first_down_monotonic"] = event.get("pressed_monotonic")
        if button == "A":
            self.report["a_released_monotonic"] = event.get("released_monotonic")
            self._mark_stage("ESCAPE_COMMAND_ACKNOWLEDGED", button=button,
                             released_monotonic=event.get("released_monotonic"))
        step = {"button": button, "input_event": event}
        self.report["steps"].append(step)
        if self.after_input is not None:
            self.after_input(button)
        if self.fast_burst:
            # Deliberately do not call _pair, wait_for_continuous_after, or any
            # other owner/GDB method in the burst.  The next read is the
            # lightweight teardown observation after A.
            self._wait(.10 if self.fast else .15, f"{button}: calibrated burst inter-button delay")
            step["ram_reads_between_burst_buttons"] = 0
            return None, None
        self._wait(.05 if self.fast else .30, f"{button}: wait before post-input cursor pair")
        first, second = self._pair(f"POST_{button}")
        step["post_samples"] = [first.get("sample"), second.get("sample")]
        if expected_after is not None:
            expected = all(row.get("cursor_valid") is True and row.get("navigation_index") == expected_after
                           for row in (first, second))
            step["cursor_verified"] = expected
            if not expected:
                raise CursorMismatch(f"{button} did not produce expected cursor index {expected_after}")
        # Do not queue the next directional input immediately behind the post
        # read. A genuine idle recorder sample proves the same owner remains
        # healthy between DOWN, RIGHT, and A.
        resumed = self.owner.wait_for_continuous_after(len(self.owner.samples), timeout=5.0)
        step["continuous_after"] = resumed.get("sample")
        return first, second

    def _wait_for_overworld(self):
        if self.post_a_observer is not None:
            observed = self.post_a_observer(timeout=self.settle_timeout)
            first, second = observed["first"], observed["second"]
            first_at = observed.get("first_monotonic")
            second_at = observed.get("second_monotonic")
            released_at = self.report.get("a_released_monotonic")
            if not (settled_overworld(first) and settled_overworld(second)):
                raise TransitionNotSettled("FAST observer did not publish two positive Field observations")
            self.report["settled_overworld_samples"] = [first.get("sample"), second.get("sample")]
            self.report["first_positive_field_monotonic"] = first_at
            self.report["field_verified_monotonic"] = second_at
            self._mark_stage("BATTLE_STATE_CLEARED", sample=first.get("sample"),
                             observed_monotonic=first_at)
            self._mark_stage("OVERWORLD_CONTROL_CONFIRMED",
                             samples=[first.get("sample"), second.get("sample")],
                             observed_monotonic=second_at)
            if isinstance(released_at, (int, float)) and isinstance(first_at, (int, float)):
                self.report["a_to_first_positive_field_seconds"] = first_at - released_at
            if isinstance(released_at, (int, float)) and isinstance(second_at, (int, float)):
                self.report["a_to_second_positive_field_seconds"] = second_at - released_at
                self.report["field_teardown_seconds"] = second_at - released_at
            return first, second
        deadline = time.monotonic() + self.settle_timeout
        while time.monotonic() < deadline:
            if self.stop():
                raise RuntimeError("Wild Encounter STOP requested while awaiting overworld")
            first, second = self._pair("POST_A_OVERWORLD", screenshot=False)
            pair_timing = getattr(self, "_last_pair_timing", {})
            released_at = self.report.get("a_released_monotonic")
            # Each persisted post-A sample gets its own timestamp. A positive
            # second sample from one pair is still the earliest verified Field
            # evidence and must not be lost merely because the first was a
            # teardown/loading observation.
            positives = ((first, pair_timing.get("first_completed_monotonic")),
                         (second, pair_timing.get("second_completed_monotonic")))
            for candidate, observed_at in positives:
                if settled_overworld(candidate) and isinstance(observed_at, (int, float)):
                    if "first_positive_field_monotonic" not in self.report:
                        self.report["first_positive_field_monotonic"] = observed_at
                        self._mark_stage("BATTLE_STATE_CLEARED", sample=candidate.get("sample"),
                                         observed_monotonic=observed_at)
                    if isinstance(released_at, (int, float)):
                        self.report["a_to_first_positive_field_seconds"] = (
                            self.report["first_positive_field_monotonic"] - released_at)
            if settled_overworld(first) and settled_overworld(second):
                self.report["settled_overworld_samples"] = [first.get("sample"), second.get("sample")]
                verified_at = time.monotonic()
                self.report["field_verified_monotonic"] = verified_at
                self._mark_stage("OVERWORLD_CONTROL_CONFIRMED",
                                 samples=[first.get("sample"), second.get("sample")],
                                 observed_monotonic=verified_at)
                if isinstance(released_at, (int, float)):
                    self.report["field_teardown_seconds"] = verified_at - released_at
                    second_at = pair_timing.get("second_completed_monotonic")
                    if isinstance(second_at, (int, float)):
                        self.report["a_to_second_positive_field_seconds"] = second_at - released_at
                return first, second
            # A returned ActionSelect command menu is stronger evidence of a
            # rejected RUN than waiting out the whole Field deadline. It is
            # only a recovery handoff: no input is sent here, and the caller
            # still re-establishes full current-opponent identity before retry.
            if self.post_a_menu_ready is not None and self.post_a_menu_ready(first, second):
                detected = time.monotonic()
                self.report["post_a_battle_menu_ready_samples"] = [first.get("sample"), second.get("sample")]
                self.report["post_a_battle_menu_ready_monotonic"] = detected
                if isinstance(released_at, (int, float)):
                    self.report["a_to_rejected_menu_ready_seconds"] = detected - released_at
                self._mark_stage("RUN_REJECTED_MENU_READY",
                                 samples=[first.get("sample"), second.get("sample")],
                                 observed_monotonic=detected)
                raise RunRejectedMenuReady("verified battle command menu returned after RUN")
            # A failed Field pair is a real state observation, so re-poll
            # promptly in fast mode. The two-positive-pair requirement still
            # guards the transition; this only removes idle host waiting.
            self._wait(.05 if self.fast else .30, "post-A: wait before next Field teardown pair")
        raise TransitionNotSettled("DllField/battle-teardown overworld state was not stably observed after A")

    def _finalize_input_status(self):
        summary = input_journal_summary(self.journal.path, start_at=self._escape_event_start)
        self.report["input_journal"] = summary
        self.report["gameplay_input_sent"] = summary["keydown_attempted"]
        self.report["input_status"] = summary["status"]
        return summary

    def run(self):
        """Run the entire sequence once. No retry occurs in any failure path."""
        if not self.owner_already_started:
            self.start()
        error = None
        completed = False
        burst_paused = False
        try:
            with self.controller_factory() as controller:
                if self.fast_burst:
                    # One fresh final admission before the no-read burst.
                    self._admit("PRE_BURST", self.initial_cursor_index)
                    self._burst_admitted = True
                    pause_started = time.monotonic()
                    self.owner.suspend_sampling()
                    self.report["sampling_pause_seconds"] = time.monotonic() - pause_started
                    burst_paused = True
                    self.report["burst_started_monotonic"] = time.monotonic()
                # There are intentionally no guest reads inside this burst.
                # `escape_plan` is admitted from an actual ready menu before
                # suspension; it can be shorter than the normal route when a
                # refused Run returned the cursor at BAG or RUN.
                expected = self.initial_cursor_index
                for button in self.escape_plan:
                    expected_after = BAG if button == "DOWN" else (RUN if button == "RIGHT" else None)
                    self._step(controller, button, expected, expected_after)
                    if button == "DOWN":
                        expected = BAG
                    elif button == "RIGHT":
                        expected = RUN
                if self.fast_burst:
                    self.report["burst_seconds"] = time.monotonic() - self.report["burst_started_monotonic"]
            if burst_paused:
                # Sampling is suppressed only for the physical burst; resume
                # before the first post-A Field teardown observation.
                self.owner.resume_sampling()
                burst_paused = False
                if self.post_a_observer is not None:
                    self.owner.set_continuous_sampling(True)
            self._wait_for_overworld()
            completed = True
            self.report["status"] = "ESCAPE_TRANSITION_VERIFIED"
        except BaseException as exc:
            error = exc
            self._finalize_input_status()
            self.report["error"] = str(exc)
            # A post-A failure cannot be recast as a no-input failure merely
            # because capture did not finish after the host write.
            if isinstance(exc, RunRejectedMenuReady):
                self.report["status"] = "RUN_REJECTED_MENU_READY"
            else:
                self.report["status"] = ("INPUT_SENT_RESULT_UNKNOWN" if self.a_attempted and self.report["input_journal"]["keydown_attempted"]
                                         else "STOPPED_UNCERTAIN")
        finally:
            if burst_paused:
                self.owner.resume_sampling()
            summary = self._finalize_input_status()
            self.report["gdb_connection_count_final"] = self.owner.connection_count
            self.report["continuous_recording_kept"] = self.owner.connection_count == 1
            self.report["explicit_waits"] = list(self.waits)
            self.report["explicit_wait_seconds"] = sum(row["actual_seconds"] for row in self.waits)
            if not self.keep_owner_open:
                if completed:
                    self.owner.finish("COMPLETE", observed_transition=True)
                else:
                    self.owner.cancel("ABORTED")
            self.report["recorder_status"] = self.owner.live_status()
            if error is None and summary["status"] != "KEY_RELEASED":
                self.report["status"] = "INPUT_SENT_RESULT_UNKNOWN"
        return self.report
