"""Persistent guarded shiny-egg worker."""
from __future__ import annotations
import json, subprocess, sys, time
from pathlib import Path
from .detection import detect_live, trainer_xy
from .profiles import load_profile
from .rsp import GDB
from .verification import validate_executable
from .wild_gdb_lock import WildGDBReadLock
from .breeding_live import read_live_breeding_setup, predict_live_waiting_egg
from .breeding_lane_runner import run_live_breeding_lane
from .daycare_actions import reject_to_final, reject_verified_final_message, accept_shiny
from .control import window
from .breeding_decision import evaluate_waiting_egg


def _transport_error(exc: BaseException) -> bool:
    """Return true for a transient Azahar/GDB transport failure.

    Azahar closes the read-only RSP socket briefly when a movement watcher
    hands ownership back to the worker.  Treating only ConnectionRefusedError
    as retryable made an otherwise safe run stop with generic errno 111/104
    errors.  This helper deliberately excludes validation and game-state
    errors, which must still fail closed.
    """
    if isinstance(exc, (ConnectionRefusedError, ConnectionResetError,
                        BrokenPipeError, TimeoutError, ConnectionError)):
        return True
    return isinstance(exc, OSError) and getattr(exc, "errno", None) in (9, 32, 54, 104, 111)


def _lane_with_reconnect(*, output, stop, status, name, attempts=3):
    """Run the lane, retrying only a transient GDB handoff failure."""
    last = None
    for retry in range(attempts):
        if retry:
            status(f"RECONNECTING — read-only game connection ({retry + 1}/{attempts})")
            time.sleep(1.0)
        result = run_live_breeding_lane(output=Path(output) / f"{name}_{retry + 1}",
                                        stop=stop, max_steps=None, status=status)
        if result.get('result', {}).get('status') == 'AT_ATTENDANT':
            return result
        reason = str(result.get('error') or result.get('result', {}).get('reason') or '')
        if not any(token in reason.lower() for token in
                   ('connection', 'gdb', 'refused', 'reset', 'broken pipe',
                    'bad file descriptor', 'errno 9', 'errno 111')):
            return result
        last = result
    return last


def _read_setup_with_reconnect(*, profile, trainer, stop, status,
                               require_position=True):
    """Read setup after a lane handoff, retrying transient transport refusal."""
    retry = 0
    max_reconnects = 10
    while not stop() and retry < max_reconnects:
        try:
            with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
                g.select(); validate_executable(g, profile)
                ctx = read_live_breeding_setup(g, trainer, profile,
                                               require_position=require_position)
                current = (predict_live_waiting_egg(g, trainer)
                           if ctx['egg_ready'] == 1 and
                           (not require_position or ctx.get('position_verified'))
                           else None)
            return ctx, current
        except Exception as exc:
            if not _transport_error(exc):
                raise
            retry += 1
            status(f'RECONNECTING — post-movement reader (attempt {retry}): {exc}')
            time.sleep(1.0 + 0.35 * min(retry, 12))
    if stop():
        raise RuntimeError('STOP requested while reconnecting the breeding reader')
    raise RuntimeError(
        f'GDB_UNAVAILABLE after {retry} post-movement reconnect attempts')

def run_worker(*, output, stop, status=lambda s:None, max_attempts=None,
               shiny_required=True, minimum_total_ivs=None, minimum_perfect_ivs=None,
               max_search=200000):
    out=Path(output); out.mkdir(parents=True, exist_ok=True); attempts=[]
    last_prediction = None
    # Daycare trigger calibration is separate from the starter calibration.
    # The first supervised Y 1.5 path uses generation offset 16; each
    # uniquely reconstructed signed targeting error adjusts this run-local
    # value for the next rejection.
    generation_offset = 16
    try:
        n = 1
        while max_attempts is None or n <= max_attempts:
            if stop(): return {'status':'STOPPED','attempts':attempts}
            info=detect_live(); profile=load_profile(info.get('profile')); trainer=info.get('trainer') or trainer_xy(info['save_candidates'][0])
            setup_error = None
            # Azahar may keep the RSP listener unavailable for several
            # seconds after the predictive rejection process resumes the
            # game.  This is a transport handoff, not a breeding-state
            # failure; give it a bounded recovery window before stopping.
            # A successful predictive subprocess closes its RSP session and
            # resumes Azahar before this worker opens the next read session.
            # The emulator can keep the listener unavailable for an
            # unpredictable interval.  Transport refusal is recoverable, so
            # wait for it until STOP rather than turning a temporary handoff
            # gap into a breeding failure.  Validation/game-state exceptions
            # still escape immediately below.
            connect_try = 0
            # A missing RSP listener is recoverable briefly after a lane or
            # targeting subprocess closes, but an indefinitely reconnecting
            # startup hides a real emulator/configuration failure.  Bound the
            # startup handoff and fail with a useful status instead.
            max_startup_reconnects = 10
            while not stop() and connect_try < max_startup_reconnects:
                try:
                    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
                        g.select(); validate_executable(g,profile); ctx=read_live_breeding_setup(g,trainer,profile, require_position=False)
                        current = predict_live_waiting_egg(g, trainer) if ctx['egg_ready'] == 1 and ctx['position_verified'] else None
                    setup_error = None
                    break
                except Exception as exc:
                    if not _transport_error(exc):
                        raise
                    setup_error = exc
                    connect_try += 1
                    status(f"RECONNECTING — RNG reader (attempt {connect_try}): {exc}")
                    time.sleep(1.0 + 0.35 * min(connect_try, 12))
            if setup_error is not None:
                if stop():
                    return {'status':'STOPPED','attempts':attempts}
                raise RuntimeError(
                    f'GDB_UNAVAILABLE after {connect_try} startup reconnect attempts: '
                    f'{setup_error}') from setup_error
            # A lane position is safe for walking; a ready egg additionally
            # requires the exact attendant tile and LEFT facing before any
            # dialogue or RNG rejection attempt.
            needs_attendant = (ctx['egg_ready'] == 1 and
                               not ctx.get('attendant_position_verified', False))
            if needs_attendant or not ctx['position_verified']:
                status('POSITIONING — returning to the verified daycare lane')
                lane=_lane_with_reconnect(output=out, stop=stop, status=status,
                                          name=f'position_{n}')
                if lane.get('result',{}).get('status')!='AT_ATTENDANT':
                    raise RuntimeError('player position could not be verified or recovered')
                # The lane owns the RSP socket while its watcher and input
                # controller are active.  Give Azahar time to finish the
                # resume/close handshake before opening the prediction read.
                time.sleep(3.5)
                ctx, current = _read_setup_with_reconnect(
                    profile=profile, trainer=trainer, stop=stop, status=status)
                # Re-read after the lane owner has released its controls.  A
                # final held-key release can leave the avatar one tile away
                # even when the lane report itself saw the target.  Never
                # start dialogue from that stale report; perform one bounded
                # settling return and verify the exact attendant tile again.
                if ctx['egg_ready'] == 1 and not ctx.get('attendant_position_verified', False):
                    status('POSITIONING — settling at the exact attendant tile')
                    settle = _lane_with_reconnect(output=out, stop=stop, status=status,
                                                  name=f'position_{n}_settle', attempts=2)
                    if settle.get('result', {}).get('status') != 'AT_ATTENDANT':
                        raise RuntimeError('attendant position was lost after lane return')
                    time.sleep(1.5)
                    ctx, current = _read_setup_with_reconnect(
                        profile=profile, trainer=trainer, stop=stop, status=status)
                    if not ctx.get('attendant_position_verified', False):
                        raise RuntimeError('exact attendant position could not be reverified')
            if ctx['egg_ready']==0:
                status('WALKING — generating egg')
                # Breeding generation has no fixed step budget.  Continue the
                # bounded lane cycle until the stable egg-ready watcher fires;
                # operator STOP and safety/location failures remain exits.
                lane=_lane_with_reconnect(output=out, stop=stop, status=status,
                                          name=f'lane_{n}')
                if lane.get('result',{}).get('status')!='AT_ATTENDANT': raise RuntimeError('egg generation/return unverified')
                time.sleep(3.5)
                # Confirm the live position after the lane connection closes;
                # the report's last sample is not authoritative once input
                # release has completed.
                post_lane, _ = _read_setup_with_reconnect(
                    profile=profile, trainer=trainer, stop=stop, status=status)
                if not post_lane.get('attendant_position_verified', False):
                    status('POSITIONING — post-lane attendant check failed; settling again')
                    settle = _lane_with_reconnect(output=out, stop=stop, status=status,
                                                  name=f'lane_{n}_settle', attempts=2)
                    if settle.get('result', {}).get('status') != 'AT_ATTENDANT':
                        raise RuntimeError('attendant position was not verified after egg generation')
                    time.sleep(1.5)
            if current is None:
                _, current = _read_setup_with_reconnect(
                    profile=profile, trainer=trainer, stop=stop, status=status)
            pred=current['prediction']; last_prediction=pred
            row={'attempt':n,'seed':current['seed_display'],'prediction':pred}; attempts.append(row)
            decision=evaluate_waiting_egg(pred, shiny_required=shiny_required,
                minimum_total_ivs=minimum_total_ivs, minimum_perfect_ivs=minimum_perfect_ivs,
                context={'trainer_verified':True,'modifiers_verified':True,'seed_stable':True,
                         'egg_ready':True,'branch_supported':True})
            row['decision']=decision.as_dict()
            if decision.decision == 'KEEP':
                status('COLLECTING — verified shiny waiting egg')
                got = None
                last_exc = None
                for reconnect in range(3):
                    try:
                        time.sleep(1.0 if reconnect else 0.25)
                        with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
                            g.select(); validate_executable(g,profile); got=accept_shiny(g,trainer,profile, stop=stop)
                        break
                    except Exception as exc:
                        if not _transport_error(exc):
                            raise
                        last_exc = exc
                if got is None:
                    raise last_exc or RuntimeError('shiny acceptance connection failed')
                row['collected']=got; row['status']='SHINY_SUCCESS'
                report={'status':'SHINY_SUCCESS','attempts':attempts}; break
            status(f'REJECTING — attempt {n}')
            time.sleep(0.75)
            with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
                g.select(); validate_executable(g,profile); reject_to_final(g,trainer,profile, stop=stop)
            status('RNG TARGETING — calibrated rejection')
            time.sleep(0.75)
            focused = window(focus=True)
            if len(focused) != 1 or not focused[0].get('active'):
                raise RuntimeError('Game focus not confirmed before RNG targeting')
            target_dir=out/f'rejection_{n}'
            filtered = minimum_total_ivs is not None or minimum_perfect_ivs is not None
            mode = 'shiny_filtered' if filtered else 'shiny'
            # Full 2,500-byte MT reads can consume a few hundred outputs on
            # this emulator.  A 200-output lead is therefore too close for
            # filtered targets (especially shiny + six-IV searches).
            cmd=[sys.executable,str(Path(__file__).parent/'research/xy_daycare_predictive_rejection_once.py'),str(target_dir),'1000',str(max_search),mode,str(generation_offset),
                 '' if minimum_total_ivs is None else str(minimum_total_ivs),
                 '' if minimum_perfect_ivs is None else str(minimum_perfect_ivs)]
            # A target can be skipped without any input when the observer's
            # next full-state read jumps past it.  Re-run the search from the
            # still-visible final rejection message; do not re-enter the
            # dialogue or press A a second time.
            # The predictor requires max_advance > the 1,000-output minimum
            # lead.  Clamp malformed/legacy GUI values before launching it.
            search_limit = max(int(max_search), 2_000)
            # Six-perfect-IV + shiny targets are rarer than the ordinary
            # shiny search.  Extend a user/default bound progressively while
            # the egg remains waiting; no gameplay input is sent during this
            # search expansion.
            max_search_limit = max(search_limit, 1_000_000)
            max_search_limit = min(max_search_limit, 1_000_000)
            # Keep replanning while the same waiting egg remains at the
            # final rejection message.  A skipped target sends no input and
            # does not consume an egg, so there is no gameplay reason to
            # impose an arbitrary retry count here.  STOP and genuine
            # transport/state errors remain the only exits.
            replan = 0
            while True:
                run_dir = target_dir if replan == 0 else out/f'rejection_{n}_replan{replan}'
                run_cmd = list(cmd); run_cmd[2] = str(run_dir)
                # argv: script, output, MIN_TARGET, MAX_SEARCH, mode, ...
                run_cmd[4] = str(search_limit)
                log_path = out / (f'rejection_{n}' +
                                  ('' if replan == 0 else f'_replan{replan}') + '.log')
                with log_path.open('w') as log:
                    proc = subprocess.Popen(run_cmd, stdout=log, stderr=subprocess.STDOUT, text=True)
                    seen_progress = None
                    while proc.poll() is None:
                        if stop():
                            proc.terminate()
                            try: proc.wait(timeout=3)
                            except subprocess.TimeoutExpired: proc.kill()
                            return {'status':'STOPPED','attempts':attempts}
                        # The predictor emits compact TARGET_JSON/PROGRESS
                        # lines.  Relay them without making the GUI parse the
                        # raw subprocess log.
                        try:
                            lines = log_path.read_text(errors='replace').splitlines()
                            for line in reversed(lines[-12:]):
                                if line.startswith('TARGET_JSON '):
                                    target_info = json.loads(line[12:])
                                    p = target_info.get('prediction') or {}
                                    ivs = '/'.join(map(str, p.get('ivs', []))) or '?'
                                    ability = p.get('ability', '?')
                                    shiny = p.get('shiny')
                                    shiny_text = 'SHINY' if shiny is True else ('not shiny' if shiny is False else 'UNKNOWN')
                                    status('RNG TARGET — advance '
                                           f"{target_info.get('target_advance', '?')} | "
                                           f"{shiny_text} | "
                                           f"IVs {ivs} | {p.get('nature', '?')} | "
                                           f"Ability {ability} | PID {int(p.get('pid', 0)):08X} | "
                                           f"EC {int(p.get('ec', 0)):08X}")
                                    break
                                if line.startswith('PROGRESS '):
                                    parts = line.split()
                                    if len(parts) == 3 and parts[1:] != seen_progress:
                                        seen_progress = parts[1:]
                                        current_advance, target_advance = int(parts[1]), int(parts[2])
                                        status(f'RNG APPROACH — {max(0, target_advance-current_advance)} advances '
                                               f'remaining (target {target_advance})')
                                        break
                        except (OSError, ValueError, TypeError):
                            pass
                        time.sleep(.05)
                if proc.returncode == 0:
                    try:
                        trigger_report = json.loads((run_dir / 'report.json').read_text())
                        actual = trigger_report.get('actual') or {}
                        signed_error = actual.get('signed_error')
                        if isinstance(signed_error, int):
                            old_offset = generation_offset
                            # A positive error means generation happened late
                            # relative to the target; moving the reference
                            # offset by that signed amount compensates the
                            # next attempt.  Keep the supported range.
                            generation_offset = max(1, min(64, generation_offset + signed_error))
                            status(f'RNG CALIBRATION — measured error {signed_error:+d}; '
                                   f'offset {old_offset} → {generation_offset}')
                    except (OSError, ValueError, TypeError):
                        # A missing/partial report cannot justify changing
                        # calibration; the completed run remains recorded.
                        pass
                    break
                detail=log_path.read_text(errors='replace')[-4000:]
                if 'target skipped after bounded replans; no input sent' in detail:
                    status(f'RNG TARGET SKIPPED — replanning ({replan + 1})')
                    replan += 1
                    time.sleep(.5)
                    continue
                if 'no target in bounded search' in detail and search_limit < max_search_limit:
                    old_limit = search_limit
                    search_limit = min(max_search_limit, search_limit * 2)
                    status(f'RNG SEARCH EXTENDED — {old_limit:,} → {search_limit:,} advances')
                    # The predictor creates its output directory itself.
                    # Every expanded search therefore needs a fresh directory,
                    # even though no gameplay input has been sent.
                    replan += 1
                    time.sleep(.5)
                    continue
                if 'no target in bounded search' in detail:
                    # There is no qualifying target in the complete search
                    # horizon.  The current egg is already known non-shiny
                    # and the worker is holding the verified final rejection
                    # message, so safely decline it once and begin a fresh
                    # cycle.  This consumes one ordinary egg generation but
                    # never rejects an unknown or shiny egg.
                    status('RNG SEARCH — no qualifying egg in range; declining current non-shiny egg')
                    with WildGDBReadLock(timeout=5), GDB(timeout=3) as g:
                        g.select(); validate_executable(g, profile)
                        fallback = reject_verified_final_message(g, profile, stop=stop)
                    attempts[-1]['fallback_rejection'] = fallback
                    attempts[-1]['status'] = 'FALLBACK_REJECTED_NO_TARGET'
                    break
                raise RuntimeError(f'calibrated targeting exited with status {proc.returncode}: {detail}')
            # Let the emulator finish closing the predictive subprocess's
            # RSP session before the next loop opens its own read-only
            # connection.  The next iteration re-reads the actual seed and
            # therefore remains safe after a timing miss.
            time.sleep(2.0)
            n += 1
        else:
            report={'status':'MAX_ATTEMPTS','attempts':attempts}
    except Exception as exc:
        if stop():
            status('STOPPED — input released safely')
            report={'status':'STOPPED','error':'STOP requested','detail':str(exc),
                    'attempts':attempts}
        elif isinstance(last_prediction, dict) and last_prediction.get('shiny') is True:
            last_decision = (attempts[-1].get('decision', {}) if attempts else {})
            reason = str(last_decision.get('reason', ''))
            if 'IV' in reason or 'iv' in reason:
                status('SHINY WAITING — IV filter failed; preserved safely')
                report={'status':'SHINY_WAITING_FILTER_MISMATCH',
                        'error':'verified shiny does not satisfy the enabled IV filter; no rejection sent',
                        'prediction':last_prediction,'attempts':attempts}
            else:
                status('SHINY WAITING — reconnect required before collection')
                report={'status':'SHINY_WAITING_RECONNECT','error':str(exc),
                        'prediction':last_prediction,'attempts':attempts}
        else:
            report={'status':'ERROR_OR_UNCERTAIN','error':str(exc),'attempts':attempts}
    (out/'worker_report.json').write_text(json.dumps(report,indent=2,default=str)+'\n'); return report
