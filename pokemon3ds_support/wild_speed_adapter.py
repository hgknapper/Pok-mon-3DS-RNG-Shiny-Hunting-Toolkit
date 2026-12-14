"""Narrow Wild Encounter adapter for the reusable host speed contract."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable, Mapping

from .emulator_speed import Azahar212611RuntimeBridge, SpeedController, SpeedError, SpeedSession
from .speed import SpeedControl, UNTHROTTLED


def parse_target(label: str) -> int | str | None:
    values = {"Unchanged — existing speed (legacy working hunt)": None,
              "100%": 100, "200%": 200, "300%": 300, "400%": 400,
              "Unthrottled (Experimental)": UNTHROTTLED}
    try:
        return values[label]
    except KeyError as exc:
        raise SpeedError(f"unsupported Wild Encounter speed selection {label!r}") from exc


def _run_unthrottled(run: Callable[[], Mapping], *, title_id: str | None,
                     cancel: Callable[[], bool], speed_factory=SpeedControl,
                     timing_context: dict | None = None,
                     prepare: Callable[[], object] | None = None,
                     prepared_cleanup: Callable[[object], None] | None = None) -> Mapping:
    """Wrap Wild with one bounded Ctrl+Z entry and one bounded cleanup toggle.

    This is deliberately host-control-only: it checks the persisted shortcut,
    Turbo conflict, title configuration, window focus, and released keys, but
    does not invoke the retired percentage/OCR verification path.  It therefore
    records shortcut delivery rather than claiming a measured configured speed.
    """
    if not title_id:
        raise SpeedError("Wild Unthrottled requires a verified current title ID")
    if cancel():
        raise SpeedError("Wild Encounter STOP requested before Unthrottled setup")
    speed = speed_factory(stop=cancel, title_id=title_id)
    result = None
    operation_error = None
    entered = False
    prepared = None
    entry_control = None
    restore_control = None
    restore_error = None
    try:
        # GDB/controller/profile/Field preparation is inert and must complete
        # before the speed shortcut. A failed preparation cannot leave Azahar
        # accelerated because Ctrl+Z has not yet been sent.
        if prepare is not None:
            if timing_context is not None:
                timing_context["wild_preparation_started_monotonic"] = time.monotonic()
            prepared = prepare()
            if timing_context is not None:
                timing_context["wild_preparation_complete_monotonic"] = time.monotonic()
        if timing_context is not None:
            timing_context["speed_control_entry_started_monotonic"] = time.monotonic()
        speed._verify_unthrottled_setup()
        if timing_context is not None:
            timing_context["ctrl_z_operation_started_monotonic"] = time.monotonic()
        speed._toggle_per_application_speed()
        if timing_context is not None:
            # The existing controller returns only after Ctrl and Z have both
            # been released. This is delivery acknowledgement, not a claim
            # about Azahar's live configured speed.
            timing_context["ctrl_z_release_acknowledged_monotonic"] = time.monotonic()
        entered = True
        entry_control = dict(getattr(speed, "last_control", {}) or {})
        if cancel():
            raise SpeedError("Wild Encounter STOP requested after Unthrottled entry")
        result = dict(run(prepared) if prepare is not None else run())
    except BaseException as exc:
        operation_error = exc
    finally:
        if entered:
            try:
                # ``restoring=True`` ignores STOP but still verifies focus and
                # always releases Ctrl/Z through the existing controller.
                speed._toggle_per_application_speed(restoring=True)
                restore_control = dict(getattr(speed, "last_control", {}) or {})
            except BaseException as exc:
                restore_error = exc
        if prepared is not None and (operation_error is not None or restore_error is not None) and prepared_cleanup is not None:
            prepared_cleanup(prepared)
    if restore_error is not None:
        raise SpeedError(f"UNTHROTTLED RESTORE UNVERIFIED: {restore_error}") from restore_error
    if operation_error is not None:
        raise operation_error
    result["speed"] = {
        "status": "UNTHROTTLED_SHORTCUT_SESSION_RESTORED",
        "target_percent": UNTHROTTLED,
        "entry_control": entry_control,
        "restore_control": restore_control,
        "configured_state_readback": "NOT_REQUESTED",
        "source": "existing SpeedControl Ctrl+Z with shortcut/focus/key-release safeguards",
    }
    if timing_context:
        result["speed"]["startup_timing"] = dict(timing_context)
    return result


def run_at_speed(target_percent: int | str | None, run: Callable[[], Mapping], *, bridge=None,
                 cancel: Callable[[], bool] = lambda: False, title_id: str | None = None,
                 speed_factory=SpeedControl, timing_context: dict | None = None,
                 prepare: Callable[[], object] | None = None,
                 prepared_cleanup: Callable[[object], None] | None = None) -> Mapping:
    """Run an already-authorized Wild action only after verified speed setup."""
    if cancel():
        raise SpeedError("Wild Encounter STOP requested before speed setup")
    if target_percent is None:
        prepared = prepare() if prepare is not None else None
        try:
            result = dict(run(prepared) if prepare is not None else run())
        except BaseException:
            if prepared is not None and prepared_cleanup is not None:
                prepared_cleanup(prepared)
            raise
        result["speed"] = {"status": "UNMANAGED_UNCHANGED", "target_percent": None,
                           "source": "legacy Wild Encounter path; no host speed read/set attempted"}
        return result
    if target_percent == UNTHROTTLED:
        return _run_unthrottled(run, title_id=title_id, cancel=cancel, speed_factory=speed_factory,
                                timing_context=timing_context, prepare=prepare,
                                prepared_cleanup=prepared_cleanup)
    controller = SpeedController(bridge or Azahar212611RuntimeBridge())
    with SpeedSession(controller, target_percent) as session:
        if cancel():
            raise SpeedError("Wild Encounter STOP requested after speed setup")
        result = dict(run())
    result["speed"] = {
        "target_percent": target_percent,
        "original_percent": session.original.percent if session.original else None,
        "verified_percent": session.target.percent if session.target else None,
        "restored_percent": session.restored.percent if session.restored else None,
        "source": session.target.source if session.target else None,
    }
    return result


def speed_test(target_percent: int | str | None, *, bridge=None, cancel: Callable[[], bool] = lambda: False,
               title_id: str | None = None, speed_factory=SpeedControl) -> Mapping:
    """Set and restore a target without any gameplay or GDB activity."""
    if target_percent is None:
        return {"status": "UNMANAGED_UNCHANGED", "reason": "No speed test requested; existing emulator speed was untouched."}
    return run_at_speed(target_percent, lambda: {"status": "SPEED_TEST_VERIFIED"}, bridge=bridge,
                        cancel=cancel, title_id=title_id, speed_factory=speed_factory)


def persist_encounter_summaries(result: Mapping, capture_root: str | Path) -> list[Path]:
    """Write compact immutable timing summaries beside completed cycle evidence."""
    root = Path(capture_root)
    records = result.get("records") if isinstance(result.get("records"), list) else [result]
    created = []
    for record in records:
        if not isinstance(record, Mapping) or not isinstance(record.get("run"), str):
            continue
        timing = record.get("timing") if isinstance(record.get("timing"), Mapping) else {}
        total = record.get("cycle_elapsed_seconds")
        completed = record.get("status") == "ESCAPE_TRANSITION_VERIFIED"
        payload = {
            "selected_speed_target_percent": result.get("speed", {}).get("target_percent"),
            "runtime_speed_verification": result.get("speed"),
            "walking_seconds": timing.get("walking_seconds"),
            "start_to_first_walking_keydown_seconds": timing.get("start_to_first_walking_keydown_seconds"),
            "walking_to_encounter_seconds": timing.get("walking_to_encounter_seconds"),
            "pulse_count": timing.get("pulse_count"),
            "walking_hold_seconds": timing.get("walking_hold_seconds"),
            "walking_inter_pulse_seconds": timing.get("inter_pulse_seconds"),
            "release_to_next_keydown_seconds": timing.get("inter_pulse_gap_seconds"),
            "release_to_next_keydown_stats": timing.get("inter_pulse_gap_stats"),
            "keydown_interval_seconds": timing.get("keydown_interval_seconds"),
            "keydown_interval_stats": timing.get("keydown_interval_stats"),
            "inter_pulse_gap_breakdown": timing.get("inter_pulse_gap_breakdown"),
            "pulse_timings_seconds": record.get("pulse_seconds"),
            "battle_signal_to_stable_menu_seconds": timing.get("battle_transition_seconds"),
            "stable_menu_to_inspected_seconds": timing.get("inspection_seconds"),
            "encounter_to_inspection_seconds": timing.get("encounter_to_inspection_seconds"),
            "inspected_to_first_down_seconds": timing.get("inspection_to_first_down_seconds"),
            "down_right_a_seconds": timing.get("down_right_a_seconds"),
            "a_to_verified_field_seconds": timing.get("field_teardown_seconds"),
            "a_to_first_positive_field_seconds": timing.get("a_to_first_positive_field_seconds"),
            "a_to_second_positive_field_seconds": timing.get("a_to_second_positive_field_seconds"),
            "verified_field_to_next_walking_keydown_seconds": timing.get("verified_field_to_next_walking_keydown_seconds"),
            "ctrl_z_release_to_first_walking_keydown_seconds": timing.get("ctrl_z_release_to_first_walking_keydown_seconds"),
            "start_request_to_speed_entry_seconds": timing.get("start_request_to_speed_entry_seconds"),
            "start_request_to_first_walking_keydown_seconds": timing.get("start_request_to_first_walking_keydown_seconds"),
            "ctrl_z_release_to_coordinator_start_seconds": timing.get("ctrl_z_release_to_coordinator_start_seconds"),
            "coordinator_start_to_owner_ready_seconds": timing.get("coordinator_start_to_owner_ready_seconds"),
            "owner_ready_to_field_checks_seconds": timing.get("owner_ready_to_field_checks_seconds"),
            "field_checks_to_controller_ready_seconds": timing.get("field_checks_to_controller_ready_seconds"),
            "controller_ready_to_first_walking_keydown_seconds": timing.get("controller_ready_to_first_walking_keydown_seconds"),
            "startup_timing": timing.get("startup_timing"),
            "inspection_to_final_preflight_seconds": timing.get("inspection_to_final_preflight_seconds"),
            "sampling_pause_seconds": timing.get("sampling_pause_seconds"),
            "owner_observation_breakdown": timing.get("owner_observation_breakdown"),
            "explicit_wait_seconds": timing.get("explicit_wait_seconds"),
            "state_timeline": timing.get("state_timeline"),
            "emulated_frame_counter": "UNAVAILABLE_NO_VERIFIED_Y15_READ_ONLY_COUNTER",
            "total_duration_seconds": total,
            "encounters_per_hour": (3600.0 / total) if completed and isinstance(total, (int, float)) and total > 0 else None,
        }
        path = root / record["run"] / "speed_timing_summary.json"
        if path.parent.is_dir():
            path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
            created.append(path)
    return created
