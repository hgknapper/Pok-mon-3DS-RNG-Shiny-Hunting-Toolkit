"""Supervised first predictive Y 1.5 daycare rejection trigger.

This is a control experiment, not unattended breeding.  It searches a fresh
live MT state for a sufficiently distant non-shiny candidate, approaches the
provisional trigger position (candidate offset minus the measured 17-output
generation offset), sends exactly one guarded A/X pulse, and verifies the new
seed.  The operator must already have the final rejection message visible.
"""
from __future__ import annotations

import hashlib, json, sys, time, uuid
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pokemon3ds_support.breeding_live import predict_live_waiting_egg
from pokemon3ds_support.control import KeyboardController, window
from pokemon3ds_support.daycare_rng import search_future_egg_targets, find_adjacent_seed_candidates
from pokemon3ds_support.detection import detect_live, trainer_xy
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.research.xy_breeding_egg_model import normalize_pk6_ivs
from pokemon3ds_support.rng import MT19937, distance
from pokemon3ds_support.rng_prediction import _live_trainer
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.speed import UnthrottledShortcutSession
from pokemon3ds_support.verification import sample, validate_executable
from pokemon3ds_support.wild_gdb_lock import WildGDBReadLock

EGG_READY, EGG_SEED = 0x08C80124, 0x08C8012C
GENERATION_OFFSET = 17


def _save(folder, name, data):
    path = folder / (name + '.bin'); path.write_bytes(data)
    return {'file': path.name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def main(output: str, min_target: int = 200, max_search: int = 5000, hold: float = .10,
         target_mode: str = 'non_shiny', generation_offset: int = GENERATION_OFFSET,
         minimum_total_ivs: int | None = None, minimum_perfect_ivs: int | None = None):
    if type(generation_offset) is not int or not 1 <= generation_offset <= 64:
        raise ValueError('generation_offset must be between 1 and 64')
    # Keep legacy GUI/worker invocations valid: the search API requires the
    # upper bound to be strictly greater than the minimum lead and no larger
    # than one million outputs.
    max_search = max(int(min_target) + 1, min(1_000_000, int(max_search)))
    folder = Path(output).resolve(); folder.mkdir(parents=False, exist_ok=False)
    identity = detect_live()
    profile_id = identity.get('profile')
    if profile_id not in ('XY_Y_1.5', 'XY_X_1.5'):
        raise RuntimeError(f"expected Pokémon X/Y 1.5, got {profile_id!r}")
    if len(identity.get('save_candidates') or []) != 1:
        raise RuntimeError('player trainer source is not uniquely identified')
    trainer = identity.get('trainer') or trainer_xy(identity['save_candidates'][0])
    profile = load_profile(profile_id)
    controls = None
    speed = None
    speed_events = []
    report = {'profile': identity, 'trigger_context': f'{profile_id}_DAYCARE_REJECT_NEXT_EGG',
              'generation_offset_provisional': generation_offset,
              'target_mode': target_mode,
              'operator_state_assumption': 'FINAL_REJECTION_MESSAGE_VISIBLE',
              'gameplay_input_count': 0}
    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
        report['gdb'] = g.select(); validate_executable(g, profile)
        report['windows_before'] = window(focus=True)
        controls = KeyboardController(); controls.release_all()
        # Reuse the starter's verified Ctrl+Z host-speed session.  It is
        # entered only for a long approach and restored well before the final
        # calibrated trigger window.
        speed = UnthrottledShortcutSession(
            stop=lambda: False,
            title_id=identity.get('title_id') or profile.get('title_id'))
        # Validate the current waiting egg and modifiers before taking the origin.
        current = predict_live_waiting_egg(g, trainer)
        if current['prediction'].get('shiny') is True:
            raise RuntimeError('current waiting egg is shiny; refusing control rejection')
        mt_address, origin_state, origin_stable = sample(g, 'mt', profile)
        origin_done = time.monotonic()
        if target_mode not in ('non_shiny', 'shiny', 'shiny_filtered'):
            raise ValueError('target_mode must be non_shiny, shiny, or shiny_filtered')
        def target_predicate(result):
            if target_mode == 'non_shiny': return result.get('shiny') is False
            if result.get('shiny') is not True: return False
            if target_mode == 'shiny': return True
            ivs=result.get('ivs') or []
            enabled = []
            if minimum_total_ivs is not None:
                enabled.append(sum(ivs) >= minimum_total_ivs)
            if minimum_perfect_ivs is not None:
                enabled.append(sum(iv == 31 for iv in ivs) >= minimum_perfect_ivs)
            # Enabled IV conditions use OR semantics.  An unset condition is
            # omitted instead of becoming an automatic pass.
            return any(enabled) if enabled else True
        origins = []
        for replan in range(4):
            target = search_future_egg_targets(
                origin_state, normalize_pk6_ivs(current['male']['ivs']),
                normalize_pk6_ivs(current['female']['ivs']),
                start_advance=min_target, max_advance=max_search,
                masuda=current['masuda'], shiny_charm=current['shiny_charm'],
                destiny_knot=current['destiny_knot'], everstone=current['everstone'],
                tsv=trainer['tsv'], tid=trainer['tid'], sid=trainer['sid'],
                parity=generation_offset % 2, predicate=target_predicate,
                minimum_total_ivs=minimum_total_ivs,
                minimum_perfect_ivs=minimum_perfect_ivs,
                shiny_only_fast=(minimum_total_ivs is None and
                                 minimum_perfect_ivs is None),
            )
            if target is None:
                raise RuntimeError('no target in bounded search')
            target_offset = int(target['target_advance']); planned = target_offset - generation_offset
            if planned <= 0:
                raise RuntimeError('target is too close for provisional trigger')
            origin_row = {'mt_address': hex(mt_address), 'stable': origin_stable,
                          'captured_monotonic': origin_done, 'current_waiting_egg': current,
                          'target': target, 'planned_pre_trigger_offset': planned,
                          'replan': replan}
            origins.append(origin_row)
            # Human-readable, line-buffered progress for the live GUI.  The
            # complete structured report is still written at the end.
            print('TARGET_JSON ' + json.dumps({
                'target_advance': target.get('target_advance'),
                'seed_display': target.get('seed_display'),
                'prediction': target.get('prediction', {}),
                'planned_pre_trigger_offset': planned,
            }, default=str), flush=True)
            previous = origin_state; advance = 0; largest_gap = 0; skipped = False
            last_progress = -1
            stalled_since = None
            if planned > 10_000:
                event = speed.enter()
                speed_events.append(dict(action='ENTER_UNTHROTTLED',
                                         remaining=planned, event=event))
                print(f'SPEED UNTHROTTLED remaining={planned}', flush=True)
            while advance < planned:
                state = g.read(mt_address, 2500)
                gap = distance(previous, state, MT19937, limit=10_000)
                # A long six-IV search can leave the observer behind for a
                # larger single interval than the normal fast poll window.
                # Retry the exact full-state reconciliation with a wider
                # bounded window before declaring tracking lost; this still
                # never guesses an advance or sends input on uncertainty.
                if gap is None:
                    # Near the final trigger, avoid spending a long time
                    # searching a huge window: take a few fresh bounded
                    # observations first.  This also helps when one full MT
                    # read was torn while Azahar was changing speed.
                    if planned - advance <= 1_000:
                        for _ in range(3):
                            time.sleep(.01)
                            retry_state = g.read(mt_address, 2500)
                            gap = distance(previous, retry_state, MT19937,
                                           limit=10_000)
                            if gap is not None:
                                state = retry_state
                                break
                    if gap is None:
                        gap = distance(previous, state, MT19937, limit=100_000)
                if gap is None:
                    raise RuntimeError('live MT tracking lost exact state distance')
                if gap == 0:
                    # A paused/stale MT observation must never leave the
                    # targeting loop alive indefinitely.  In particular,
                    # do not let the outer worker interpret a stalled final
                    # approach as permission to start another rejection.
                    if stalled_since is None:
                        stalled_since = time.monotonic()
                    elif time.monotonic() - stalled_since >= 5.0:
                        raise RuntimeError(
                            f'live MT tracking stalled at {advance}/{planned}; no input sent')
                else:
                    stalled_since = None
                advance += gap; largest_gap = max(largest_gap, gap)
                remaining = planned - advance
                if speed.active and remaining <= 7_000:
                    event = speed.restore(release_all=controls.release_all)
                    speed_events.append(dict(action='RESTORE_NORMAL',
                                             remaining=max(0, remaining), event=event))
                    print(f'SPEED NORMAL remaining={max(0, remaining)}', flush=True)
                if advance > planned:
                    origin_row['skipped_at'] = advance; skipped = True
                    # Replan from the exact state just observed.  This is
                    # still the same waiting egg and sends no input.
                    origin_state = state; origin_done = time.monotonic(); origin_stable = True
                    break
                previous = state
                if advance // 100 != last_progress // 100:
                    last_progress = advance
                    print(f'PROGRESS {advance} {planned}', flush=True)
                if advance < planned:
                    # A full 2,500-byte MT read briefly pauses Azahar.  At
                    # the final few hundred outputs, polling every 5 ms can
                    # starve the emulator and make the observed state appear
                    # stuck (the 178/78 loop).  Back off while preserving the
                    # exact full-state reconciliation.
                    time.sleep(.02 if planned - advance <= 1_000 else .005)
            if not skipped:
                break
        else:
            raise RuntimeError('target skipped after bounded replans; no input sent')
        report['origins'] = origins
        pre_trigger_state = previous
        pre_trigger_done = time.monotonic()
        record = controls.press('A', hold=hold)
        report['gameplay_input_count'] = 1
        transition = False; transition_time = None; seed_now = g.read(EGG_SEED, 8)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            seed_now = g.read(EGG_SEED, 8)
            ready = g.read(EGG_READY, 1)[0]
            if ready != 1:
                transition = True; transition_time = time.monotonic(); break
            time.sleep(.01)
        post_address, post_state, post_stable = sample(g, 'mt', profile)
        report['post_egg_ready'] = int(ready)
        report['windows_after'] = window(focus=False)
    if speed is not None and speed.active:
        # Any tracking/transport failure must leave the emulator on the
        # normal side before the research process exits.
        try:
            event = speed.restore(release_all=(controls.release_all if controls else None))
            speed_events.append(dict(action='RESTORE_NORMAL_CLEANUP', event=event))
        except Exception as exc:
            speed_events.append(dict(action='RESTORE_NORMAL_FAILED', error=str(exc)))
            raise
    if controls: controls.close()
    # The target offset is measured from the origin snapshot.  The pair is
    # also expected near offset 17 from the pre-trigger state, but comparing
    # against the origin avoids confusing those two reference frames.
    candidates = find_adjacent_seed_candidates(origin_state, seed_now,
                                               limit=max(1000, int(target_offset) + 100)) if transition else []
    actual_distance = distance(pre_trigger_state, post_state, MT19937, limit=1000)
    actual_offset = candidates[0] if len(candidates) == 1 else None
    report.update({
        'input': record, 'transition_observed': transition,
        'actual': {'seed_hex': seed_now.hex(), 'seed_display': f"{int.from_bytes(seed_now[4:], 'little'):08X}{int.from_bytes(seed_now[:4], 'little'):08X}",
                   'mt_distance_from_pre_trigger': actual_distance, 'seed_pair_offsets': candidates,
                   'target_hit': actual_offset == target_offset if actual_offset is not None else False,
                   'signed_error': (actual_offset - target_offset) if actual_offset is not None else None},
        'timing': {'origin_to_pre_trigger_seconds': pre_trigger_done-origin_done,
                   'pre_trigger_monotonic': pre_trigger_done, 'transition_monotonic': transition_time,
                   'keydown_monotonic': record.get('pressed_monotonic'),
                   'keydown_to_transition_seconds': transition_time-record.get('pressed_monotonic') if transition_time else None,
                   'largest_tracking_gap': largest_gap},
        'speed_events': speed_events,
        'evidence': {'pre_origin_mt': _save(folder, 'origin_mt', origin_state),
                     'pre_trigger_mt': _save(folder, 'pre_trigger_mt', pre_trigger_state),
                     'post_mt': _save(folder, 'post_mt', post_state),
                     'post_seed': _save(folder, 'post_egg_seed', seed_now)},
    })
    (folder/'report.json').write_text(json.dumps(report, indent=2, sort_keys=True)+'\n')
    print(json.dumps({'target': target, 'actual': report['actual'], 'timing': report['timing']}, indent=2))


if __name__ == '__main__':
    if len(sys.argv) not in (2, 3, 4, 5, 6, 7, 8):
        raise SystemExit('usage: ... OUTPUT_DIR [MIN_TARGET] [MAX_SEARCH] [mode] [GENERATION_OFFSET] [MIN_TOTAL] [MIN_PERFECT]')
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 200,
         int(sys.argv[3]) if len(sys.argv) > 3 else 5000,
         target_mode=sys.argv[4] if len(sys.argv) > 4 else 'non_shiny',
         generation_offset=int(sys.argv[5]) if len(sys.argv) > 5 else GENERATION_OFFSET,
         minimum_total_ivs=int(sys.argv[6]) if len(sys.argv) > 6 and sys.argv[6] else None,
         minimum_perfect_ivs=int(sys.argv[7]) if len(sys.argv) > 7 and sys.argv[7] else None)
