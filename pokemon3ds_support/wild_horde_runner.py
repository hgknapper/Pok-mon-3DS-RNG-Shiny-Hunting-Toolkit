"""Continuous isolated Horde-lab runner with live five-slot ownership decisions."""
from __future__ import annotations

import json
import os
import statistics
import time
import uuid
from pathlib import Path
from typing import Callable, Mapping

from pokemon3ds_bot import status
from .wild_horde_state import FiveSlotSnapshotTracker, HordeHistory, TemporarySlotSuppressor
from .encounter_catching import (AutoCatchController, CatchPolicy,
                                 TargetEvaluation, TargetHistory, UnavailableXYCatchBackend,
                                 WildTargetPolicy, evaluate_targets)
from .wild_encounter import WildEncounterConfig
from .wild_gui_test import prepare_repeating_hunt_session, run_repeating_hunt
from .wild_speed_adapter import parse_target, run_at_speed


def apply_target_policy(decision: Mapping, target_policy: WildTargetPolicy,
                        catch_policy: CatchPolicy) -> Mapping:
    """Attach the CPU-only target/action decision before any escape input."""
    predicate_started = time.monotonic()
    updated = dict(decision)
    if updated.get('status') not in {'NON_SHINY', 'SHINY_FOUND'}:
        return updated
    target = evaluate_targets(updated, target_policy)
    updated['target_decision'] = target.as_dict()
    if target.status == 'UNKNOWN':
        updated.update(status='UNKNOWN', escape_authorized=False, reason=target.reason)
    elif target.target:
        updated['escape_authorized'] = False
        # IV thresholds are explicit stop-and-preserve criteria.  They must
        # not enter the old catch path merely because the separate shiny Auto
        # Catch setting is enabled.  Shiny and the dedicated Catch Every test
        # mode retain their established catch behavior.
        catchable_reason = any(reason in {'SHINY', 'CATCH_EVERY_ENCOUNTER'}
                                for reason in target.reasons)
        updated['target_action'] = ('AUTO_CATCH' if
            target.classification == 'SINGLE' and catch_policy.auto_catch
            and catchable_reason else 'PRESERVE')
        if updated.get('status') != 'SHINY_FOUND':
            updated['status'] = 'TARGET_FOUND'
            updated['reason'] = 'target criteria passed: ' + ', '.join(target.reasons)
    else:
        updated['target_action'] = 'RUN'
    updated['target_predicate_seconds'] = time.monotonic() - predicate_started
    return updated


def horde_stop_reason(reason) -> str | None:
    """Expose an established startup refusal without disguising other errors."""
    if not isinstance(reason, str) or not reason:
        return reason
    labels = {
        "Game focus changed during walking": "FIRST_WALK_FOCUS_REACQUIRE_FAILED",
        "fresh owner sample is not verified DllField overworld": "PRE_WALK_FIELD_NOT_VERIFIED",
        "Wild session is not prepared": "GDB_OWNER_UNAVAILABLE",
        "Wild session preparation refused: Field/window ownership is not verified": "PRE_WALK_FIELD_NOT_VERIFIED",
    }
    label = labels.get(reason)
    return f"{label}: {reason}" if label else reason


def horde_sprint_admission(controller, *, requested: bool) -> Mapping:
    """Resolve the lab's keyboard-only sprint before Ctrl+Z and first walk."""
    if not requested:
        return {"enabled": False, "reason": "sprint not requested"}
    keys = getattr(controller, "keys", None)
    if not isinstance(keys, Mapping):
        return {"enabled": False, "reason": "sprint controller mapping is unavailable"}
    if "B" not in keys:
        return {"enabled": False,
                "reason": "current Azahar profile exposes B as non-keyboard input; walking without sprint"}
    return {"enabled": True, "reason": None}


def session_rate_summary(*, pokemon_inspected: int, verified_encounters: int,
                         elapsed_active_seconds: float) -> Mapping:
    """Rates for this live run only; retained RAM and retries are excluded."""
    elapsed = max(0.0, float(elapsed_active_seconds))
    pokemon = max(0, int(pokemon_inspected))
    encounters = max(0, int(verified_encounters))
    return {"elapsed_active_seconds": elapsed,
            "pokemon_per_hour": (pokemon * 3600.0 / elapsed) if pokemon and elapsed > 0 else None,
            "encounters_per_hour": (encounters * 3600.0 / elapsed) if encounters and elapsed > 0 else None}


def _timing_distribution(records, *, classification=None):
    """Compact timing statistics for completed cycle records.

    Records are immutable per-cycle summaries; missing stages remain excluded
    rather than being converted into zeroes.  This keeps failed recovery from
    distorting normal-cycle timing.
    """
    names = {
        "start_to_walk": "start_request_to_first_walking_keydown_seconds",
        "walk_to_encounter": "walking_to_encounter_seconds",
        "encounter_to_inspection": "encounter_to_inspection_seconds",
        "inspection_to_run": "inspection_to_first_down_seconds",
        "run_to_field": "a_to_verified_field_seconds",
        "field_to_next_walk": "verified_field_to_next_walking_keydown_seconds",
        "release_to_next_keydown": "inter_pulse_gap_seconds",
        "keydown_to_keydown": "keydown_interval_seconds",
        "cycle_total": "cycle_elapsed_seconds",
    }
    selected=[]
    for record in records:
        if not isinstance(record, Mapping):
            continue
        if classification is not None:
            decision=record.get("five_slot_decision")
            if not isinstance(decision, Mapping) or decision.get("classification") != classification:
                continue
        selected.append(record)
    result={"sample_count": len(selected), "stages": {}}
    totals=[]
    for label, key in names.items():
        values=[]
        for record in selected:
            timing=record.get("timing") if isinstance(record.get("timing"), Mapping) else {}
            value=timing.get(key, record.get(key))
            if isinstance(value, (list, tuple)):
                values.extend(float(item) for item in value
                              if isinstance(item,(int,float)) and not isinstance(item,bool) and item >= 0)
            elif isinstance(value, (int,float)) and not isinstance(value,bool) and value >= 0:
                values.append(float(value))
        if not values:
            result["stages"][label] = {"count": 0, "average": None, "median": None,
                                        "minimum": None, "maximum": None, "p95": None,
                                        "percent_of_total": None}
            continue
        total_values=[]
        for record in selected:
            timing=record.get("timing") if isinstance(record.get("timing"), Mapping) else {}
            value=timing.get("cycle_elapsed_seconds", record.get("cycle_elapsed_seconds"))
            if isinstance(value,(int,float)) and value > 0:
                total_values.append(float(value))
        p95=values[max(0, min(len(values)-1, int((len(values)-1)*.95 + .999999)))] if len(values) == 1 else statistics.quantiles(values,n=20,method="inclusive")[18]
        result["stages"][label] = {"count": len(values), "average": statistics.fmean(values),
                                    "median": statistics.median(values), "minimum": min(values),
                                    "maximum": max(values), "p95": p95,
                                    "percent_of_total": (statistics.fmean(values) / statistics.fmean(total_values) * 100.0
                                                          if total_values and label != "cycle_total" else (100.0 if label == "cycle_total" else None))}
    return result


def timing_report(records):
    """Return combined, SINGLE and HORDE timing distributions."""
    overhead_keys=("explicit_wait_seconds", "walking_key_hold_seconds", "inter_pulse_seconds",
                   "lightweight_observation_seconds", "sampling_pause_seconds")
    overhead={key: 0.0 for key in overhead_keys}
    owner={"samples": 0, "gdb_read_seconds": 0.0, "decode_seconds": 0.0,
           "persistence_seconds": 0.0, "owner_identity_seconds": 0.0,
           "owner_total_seconds": 0.0}
    for record in records:
        timing=record.get("timing") if isinstance(record, Mapping) else {}
        if not isinstance(timing, Mapping):
            continue
        for key in overhead:
            value=timing.get(key)
            if isinstance(value,(int,float)):
                overhead[key] += float(value)
        breakdown=timing.get("owner_observation_breakdown")
        if isinstance(breakdown, Mapping):
            for key in owner:
                value=breakdown.get(key)
                if isinstance(value,(int,float)):
                    owner[key] += float(value)
    return {"combined": _timing_distribution(records),
            "singles": _timing_distribution(records, classification="SINGLE"),
            "hordes": _timing_distribution(records, classification="HORDE"),
            "overhead_totals": overhead, "owner_observation_totals": owner}


def run_unified_wild_hunt(*, root: str | Path, route: str, sprint: bool, speed_target: str,
                           stop: Callable[[], bool], progress: Callable[[Mapping], None] = lambda x: None,
                           detailed_capture: bool = False, run_started: Callable[[Path], None] | None = None,
                           owner_sink: Callable[[object | None], None] = lambda owner: None,
                           max_encounters: int | None = None,
                           timing_context: dict | None = None,
                           fast_runtime=None,
                           catch_config: WildEncounterConfig | None = None) -> Mapping:
    """Run the main-toolbox unified Wild/Horde hunter.

    ``None`` means continuous hunting; the visible TEST control passes three.
    The owner retains bounded in-memory samples while immutable per-cycle files
    remain on disk.  The optional five-minute detailed-capture period is
    diagnostic metadata only and never stops the hunt.
    """
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    timing_context = timing_context if isinstance(timing_context, dict) else {}
    timing_context.setdefault('wild_start_requested_monotonic', time.monotonic())
    run_id = 'wild_horde_' + time.strftime('%Y%m%dT%H%M%S') + '_' + uuid.uuid4().hex[:8]
    capture = root / run_id; capture.mkdir()
    if run_started is not None:
        run_started(capture)
    # ``root`` is <support>/captures/wild_horde.  Keeping history underneath
    # the main support package makes this executable independently of the lab.
    history = HordeHistory(root.parents[1] / 'data' / 'wild_horde_shiny_history.json')
    target_history = TargetHistory(root.parents[1] / 'data' / 'wild_target_history.json')
    catch_config = catch_config if isinstance(catch_config, WildEncounterConfig) else WildEncounterConfig()
    target_policy = WildTargetPolicy(
        catch_every_encounter=catch_config.catch_every_encounter,
        minimum_iv_per_stat=catch_config.minimum_iv_per_stat,
        minimum_iv_total=catch_config.minimum_iv_total)
    catch_policy = CatchPolicy(
        auto_catch=catch_config.auto_catch,
        create_pre_catch_state=catch_config.create_pre_catch_state,
        save_after_catch=catch_config.save_after_catch,
        ball_priority=tuple(catch_config.ball_priority),
        prefer_quick_ball_first_turn=catch_config.prefer_quick_ball_first_turn,
        allow_master_ball=catch_config.allow_master_ball)
    def update_history(event_id, catch_status):
        try:
            return history.update_catch_status(event_id, catch_status)
        except KeyError:
            if target_history.update(event_id, catch_status):
                return True
            raise

    catch_controller = AutoCatchController(
        UnavailableXYCatchBackend(), stop=stop, history_updater=update_history)
    tracker, suppressor = FiveSlotSnapshotTracker(), TemporarySlotSuppressor()
    detail_deadline = time.monotonic() + 300 if detailed_capture else None
    detailed_closed = False
    baseline_report: Mapping | None = None
    run_started_monotonic = time.monotonic()
    run_stats = {'total_battles': 0, 'verified_encounters': 0, 'pokemon_inspected': 0,
                 'single_battles': 0, 'horde_battles': 0,
                 'unknown_battles': 0, 'last_new_slots': [], 'last_retained_slots': []}

    def cancelled():
        # Diagnostic-window expiry is explicitly not a hunt cancellation.
        return stop()

    def live_rates():
        return session_rate_summary(
            pokemon_inspected=run_stats["pokemon_inspected"],
            verified_encounters=run_stats["verified_encounters"],
            elapsed_active_seconds=time.monotonic() - run_started_monotonic)

    def persist_live_statistics(*, critical: bool = False):
        payload = {"updated_at": time.time(), "horde_statistics": dict(run_stats),
                   "live_rates": live_rates(), "history": history.summary(), "detailed_capture_active": bool(detail_deadline is not None and not detailed_closed)}
        path = capture / 'horde_live_stats.json'
        if fast_runtime is not None:
            fast_runtime.persist_json(path, payload, critical=critical)
        else:
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n')
            os.replace(temporary, path)

    def close_detail_window_if_needed():
        nonlocal detailed_closed
        if detail_deadline is not None and not detailed_closed and time.monotonic() >= detail_deadline:
            detailed_closed = True
            marker = {'closed_at': time.time(), 'reason': 'optional five-minute detailed capture window expired',
                      'hunt_continues': True}
            (capture / 'detailed_capture_window_closed.json').write_text(json.dumps(marker, indent=2, sort_keys=True) + '\n')
            progress({'stage': 'DETAILED_CAPTURE_SAVED', 'detail_capture_expired': True,
                      'horde_statistics': dict(run_stats)})

    def prepare():
        nonlocal baseline_report
        timing_context['wild_preparation_started_monotonic'] = time.monotonic()
        session = prepare_repeating_hunt_session(capture_root=capture, run_prefix=run_id,
                                                 cancel=cancelled, owner_sink=owner_sink,
                                                 continuous=max_encounters is None,
                                                 observer_interval=(fast_runtime.observer_interval
                                                                    if fast_runtime is not None else .20),
                                                 observation_sink=(fast_runtime.publisher.publish
                                                                   if fast_runtime is not None else None),
                                                 persist_continuous_manifest=fast_runtime is None,
                                                 continuous_sample_fn=(fast_runtime.watcher.sample
                                                                       if fast_runtime is not None else None))
        if fast_runtime is not None:
            fast_runtime.attach(session)
            # X has no static Field fingerprint profile.  Bind this FAST
            # watcher to the exact Field code bytes just admitted by the
            # session; any later mismatch stops walking for full observation.
            admitted = session.fresh_field_admission()
            if admitted.get('identity', {}).get('profile') == 'XY_X_1.5':
                fast_runtime.watcher.calibrate_experimental_field(admitted)
                session.bind_experimental_x_field(admitted)
        timing_context['wild_preparation_complete_monotonic'] = time.monotonic()
        try:
            controller = getattr(session, "controller", None)
            # Lightweight test doubles may model only the owner lifecycle.
            # A real prepared session always has the constructed controller.
            admission = (horde_sprint_admission(controller, requested=sprint)
                         if controller is not None else {"enabled": bool(sprint), "reason": None})
            run_stats["sprint_enabled"] = admission["enabled"]
            run_stats["sprint_note"] = admission["reason"]
            # Field is already freshly verified. This is the sole full resident
            # baseline before walking; ordinary walking stays lightweight.
            session.mode['name'] = 'HORDE_SLOT_BASELINE'
            first = session.owner.request_observation('HORDE_FIELD_BASELINE_FIRST', screenshot=False)
            second = session.owner.request_observation('HORDE_FIELD_BASELINE_SECOND', screenshot=False)
            baseline_report = dict(tracker.establish_baseline(first, second, encounter_id='FIELD_BASELINE'))
            baseline_report['samples'] = [first.get('sample'), second.get('sample')]
            baseline_report['purpose'] = 'RESIDENCY_ONLY'
            baseline_report['active_shiny_adjudication'] = 'NOT_PERFORMED'
            (capture / 'horde_field_baseline.json').write_text(json.dumps(baseline_report, indent=2, sort_keys=True) + '\n')
            if baseline_report.get('ready') is not True:
                raise RuntimeError(str(baseline_report.get('reason')))
            session.mode['name'] = 'OVERWORLD_LIGHTWEIGHT'
            if not run_stats["sprint_enabled"]:
                progress({"stage": "FIELD_READY", "startup_note": "SPRINT_UNAVAILABLE_WALKING_WITHOUT_SPRINT",
                          "detail": run_stats["sprint_note"], "horde_statistics": dict(run_stats)})
            return session
        except BaseException:
            session.close(complete=False)
            raise

    def live_decision(result: Mapping) -> Mapping:
        close_detail_window_if_needed()
        stable = result.get('stable_full_slot_observations') if isinstance(result, Mapping) else None
        if not isinstance(stable, list) or len(stable) != 2:
            decision = {'status': 'UNKNOWN', 'reason': 'two independent full five-slot observations are unavailable',
                        'classification': 'UNKNOWN', 'escape_authorized': False, 'inspected_new_count': 0,
                        'new_shiny_events': []}
        else:
            decision = tracker.decide({'slots': stable[0].get('slots', [])}, {'slots': stable[1].get('slots', [])},
                                      suppressor=suppressor, history=history,
                                      encounter_id=str(result.get('sample', 'UNKNOWN')), capture_dir=str(capture))
        decision = apply_target_policy(decision, target_policy, catch_policy)
        run_stats['total_battles'] += 1
        kind = decision.get('classification')
        if kind == 'SINGLE': run_stats['single_battles'] += 1
        elif kind == 'HORDE': run_stats['horde_battles'] += 1
        else: run_stats['unknown_battles'] += 1
        run_stats['last_new_slots'] = list(decision.get('new_slots') or [])
        run_stats['last_retained_slots'] = list(decision.get('retained_slots') or [])
        # Count only a fully resolved live opponent set. Retained resident
        # records and a retry of the same battle never enter this branch.
        if decision.get('status') in {'NON_SHINY', 'SHINY_FOUND', 'TARGET_FOUND'}:
            run_stats['verified_encounters'] += 1
            run_stats['pokemon_inspected'] += max(0, int(decision.get('inspected_new_count') or 0))
        decision = dict(decision); decision['horde_statistics'] = dict(run_stats)
        decision['live_rates'] = live_rates()
        critical_decision = decision.get('status') != 'NON_SHINY'
        persist_live_statistics(critical=critical_decision)
        # Shiny/UNKNOWN decisions are durable before returning. FAST may queue
        # a reconstructible non-shiny rollup because both full raw reads are
        # already immutable; writer failure fails the next control admission.
        decision_path = capture / f"live_decision_{result.get('sample', 'unknown')}.json"
        if fast_runtime is not None:
            fast_runtime.persist_json(decision_path, decision, critical=critical_decision)
        else:
            decision_path.write_text(json.dumps(decision, indent=2, sort_keys=True) + '\n')
        return decision

    def handle_target(result: Mapping, decision: Mapping) -> Mapping:
        evaluation = evaluate_targets(decision, target_policy)
        event_ids = [row.get('event_id') for row in decision.get('new_shiny_events', ())
                     if isinstance(row, Mapping) and isinstance(row.get('event_id'), str)]
        for target in evaluation.targets:
            # A shiny already owns its permanent discovery row. Non-shiny IV
            # and Catch-Every targets use the separate target history.
            if 'SHINY' not in target.get('reasons', ()):
                event_ids.append(target_history.record(
                    encounter_id=str(result.get('sample', 'UNKNOWN')),
                    capture_directory=str(capture), target=target))
        outcome = catch_controller.run(evaluation=evaluation, catch_policy=catch_policy,
                                       encounter=result, history_event_ids=event_ids)
        payload = {"created_at": time.time(), "target": evaluation.as_dict(),
                   "catch_policy": {"auto_catch": catch_policy.auto_catch,
                                    "ball_priority": list(catch_policy.ball_priority),
                                    "prefer_quick_ball_first_turn": catch_policy.prefer_quick_ball_first_turn,
                                    "allow_master_ball": catch_policy.allow_master_ball,
                                    "save_after_catch": catch_policy.save_after_catch},
                   "result": dict(outcome)}
        path = capture / f"catch_result_{result.get('sample', 'unknown')}.json"
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n')
        return outcome

    def publish(event: Mapping):
        close_detail_window_if_needed()
        item = dict(event or {})
        item['horde_statistics'] = dict(run_stats)
        item['live_rates'] = live_rates()
        item['detailed_capture_active'] = bool(detail_deadline is not None and not detailed_closed)
        progress(item)

    def cleanup(session):
        session.close(complete=False)
        owner_sink(None)

    def hunt(session):
        try:
            return run_repeating_hunt(capture_root=capture, run_prefix=run_id,
                                      sprint=bool(run_stats.get("sprint_enabled", sprint)), direction=route,
                                      cancel=cancelled, max_encounters=max_encounters,
                                      continuous=max_encounters is None,
                                      persistent_session=session, progress_sink=publish,
                                      inspection_decider=live_decision,
                                      target_handler=handle_target,
                                      # Keep the proven physical hold in both
                                      # profiles; cadence work targets only
                                      # release-to-next-keydown processing.
                                      walking_hold_seconds=.06,
                                      fast_runtime=fast_runtime)
        finally:
            session.close(complete=True)
            owner_sink(None)

    target = parse_target('Unthrottled (Experimental)' if str(speed_target).startswith('Unthrottled')
                          else 'Unchanged — existing speed (legacy working hunt)')
    try:
        result = run_at_speed(target, hunt, cancel=cancelled, title_id=status().get('title_id'),
                              timing_context=timing_context, prepare=prepare, prepared_cleanup=cleanup)
    except BaseException as exc:
        # Preparation can fail before a cycle exists (for example, a transient
        # host window-query failure).  Preserve a complete per-run report so
        # the GUI cannot display a stale terminal result from an earlier shiny
        # run, and never turn a failed Field admission into gameplay input.
        result = {'status': 'USER_STOPPED' if cancelled() else 'STOPPED_UNCERTAIN',
                  'reason': str(exc), 'records': [], 'completed_cycles': 0,
                  'encounters': 0, 'gameplay_input_sent': False}
    analyses = [record.get('five_slot_decision') for record in result.get('records', [])
                if isinstance(record, Mapping) and isinstance(record.get('five_slot_decision'), Mapping)]
    report = {'run_id': run_id, 'capture_directory': str(capture), 'result': result,
              'field_baseline': baseline_report, 'slot_analysis': analyses,
              'history': history.summary(), 'detailed_capture_requested': detailed_capture,
              'target_history': target_history.summary(),
              'detailed_capture_window_closed': detailed_closed, 'horde_statistics': run_stats, 'live_rates': live_rates(),
              'stop_reason': horde_stop_reason(result.get('reason'))}
    report['target_policy'] = {
        'catch_every_encounter': target_policy.catch_every_encounter,
        'minimum_iv_per_stat': target_policy.minimum_iv_per_stat,
        'minimum_iv_total': target_policy.minimum_iv_total,
    }
    report['catch_policy'] = {
        'auto_catch': catch_policy.auto_catch,
        'create_pre_catch_state': catch_policy.create_pre_catch_state,
        'save_after_catch': catch_policy.save_after_catch,
        'ball_priority': list(catch_policy.ball_priority),
        'prefer_quick_ball_first_turn': catch_policy.prefer_quick_ball_first_turn,
        'allow_master_ball': catch_policy.allow_master_ball,
        'live_backend': catch_controller.backend.capabilities(),
    }
    report['timing_report'] = timing_report(result.get('records', []))
    report['startup_timing'] = dict(timing_context)
    report['walking_profile'] = {
        'selected': ('FAST_BACKGROUND_60MS' if fast_runtime is not None else
                     'UNTHROTTLED_60MS' if str(speed_target).startswith('Unthrottled') else 'LEGACY_60MS'),
        'fallback_seconds': .06,
        'actual_speed_verification': 'UNAVAILABLE_FROM_SHORTCUT_ONLY',
    }
    if fast_runtime is not None:
        report['fast_engine'] = fast_runtime.report()
    (capture / 'horde_report.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
    return report


# Compatibility for existing lab-derived fixtures.  The main GUI uses the
# explicitly named entry point above and does not import the isolated lab.
run_horde_test = run_unified_wild_hunt
