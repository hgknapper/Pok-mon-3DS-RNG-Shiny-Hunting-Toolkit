from pathlib import Path
from .speed import format_limit
BASE=Path(__file__).resolve().parent

def summary(r):
    p=r.get('pokemon') or {};ivs=p.get('ivs',{})
    elapsed=r.get('elapsed_seconds',0) or 0
    completed=r.get('completed_generated_pokemon',r.get('completed_attempts',0)) or 0
    rate=r.get('pokemon_per_hour')
    if rate is None:rate=completed*3600/elapsed if completed and elapsed>0 else 0
    navigation=r.get('starter_navigation') or {}
    calibration=r.get('rng_calibration') or {};stats=r.get('calibration_summary') or calibration.get('statistics') or {}
    auto=r.get('auto_rng') or {};intrinsic=auto.get('intrinsic') or {};execution=auto.get('execution') or {}
    anchor_records=(r.get('dialogue_edge') or {}).get('anchor_resolution') or []
    anchor=anchor_records[-1] if anchor_records else {}
    steps=', '.join(f"LEFT #{step.get('number')} {step.get('result')}"
                    for step in navigation.get('steps',[])) or 'none'
    return '\n'.join([
        f"Pokémon 3DS Bot: {r.get('status','IDLE')}",
        f"Game/profile: {r.get('game','unknown')} {r.get('revision','')} / {r.get('profile','unknown')}",
        f"Target: {r.get('starter')} | {r.get('method')} | Speed: {r.get('speed')}",
        f"Pokémon: {completed} generated / {r.get('attempt',0)} attempts started | Elapsed: {elapsed:.1f}s | Rate: {rate:.0f}/hr",
        f"Last state: {r.get('last_state',r.get('last_successful_state','none'))} | Failure: {r.get('failure') or 'none'}",
        f"Configured limit: {format_limit(r.get('current_speed')) if r.get('current_speed') is not None else '?'} | Measured: {r.get('measured_speed_percent','?')}% | Pulse: {r.get('scaled_hold_seconds','?')}s",
        f"Speed runtime readback: {r.get('speed_runtime_readback',r.get('speed_verification'))}",
        f"Speed normalization: {r.get('speed_normalization','none')}",
        f"Coordinates: {r.get('last_coordinates')} | Facing: {r.get('last_facing')} | Intended input: {r.get('last_intended_input')}",
        f"Stop requested: {r.get('stop_requested',False)} | Controls released: {r.get('controls_released','unknown')}",
        f"Initial speed: {r.get('original_speed')} | Hunt speed: {r.get('effective_speed_percent','?')} | "
        f"Cleanup target: {r.get('speed_cleanup_target',100)}% | Final speed: {r.get('speed_after_cleanup',r.get('current_speed','?'))} | "
        f"Verified: {r.get('speed_cleanup_verified','?')}",
        f"Dialogue edges: {(r.get('dialogue_edge') or {}).get('edges')} | Error: {(r.get('dialogue_edge') or {}).get('error')} | Last direct samples: {(r.get('dialogue_edge') or {}).get('direct_samples',[])[-12:]}",
        (f"Dialogue anchor: {anchor.get('change')} | Resolution: {anchor.get('result')} "
         f"{anchor.get('state','')} | Reason: {anchor.get('error','none')} | Replacement is NOT an edge") if anchor else 'Dialogue anchor: unchanged',
        (f"Starter navigation: start={navigation.get('start_position')} facing={navigation.get('start_facing')} "
         f"supported_area={'YES' if navigation.get('supported_area') else 'NO'} | LEFT inputs={navigation.get('left_inputs',0)} | {steps} | "
         f"final={navigation.get('final_position')} facing={navigation.get('final_facing')} event_triggered={'YES' if navigation.get('event_triggered') else 'NO'}"),
        (f"RNG calibration: {calibration.get('status','NOT RUN')} | Confirm -> EC: "
         f"{('+'+str(calibration.get('ec_advance'))+' advances') if calibration.get('ec_advance') is not None else 'unknown'} | "
         f"Actual EC/PID: {calibration.get('actual_ec',0):08X}/{calibration.get('actual_pid',0):08X} | "
         f"Predicted EC/PID: {calibration.get('predicted_ec',0):08X}/{calibration.get('predicted_pid',0):08X} | "
         f"Exact reconstruction: {'YES' if calibration.get('exact_match') else 'NO'} | Samples: {stats.get('sample_count',0)} | "
         f"Observed range: {stats.get('minimum')}..{stats.get('maximum')}") if calibration else
        (f"RNG calibration: NOT RUN | Samples: {stats.get('sample_count',0)} | Target execution: DISABLED"),
        (f"Species {p.get('species')} EC {p.get('ec',0):08X} PID {p.get('pid',0):08X} {p.get('nature')} "
         f"IVs {'/'.join(str(ivs.get(k,'?')) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed'))} "
         f"XOR {p.get('shiny_xor')} SHINY {'YES' if p.get('shiny') else 'NO'}") if p else 'No generated Pokémon recorded.',
        f"Speed cleanup: {r.get('speed_cleanup',r.get('speed_restoration','pending'))}",
        f"Verified actions: {r.get('verified_action_retries',[]) or 'none'}",
        (f"Automatic RNG: {auto.get('status')} | Calibration key: {auto.get('calibration_key')}\n"
         f"Fresh calibration forced: {'YES' if auto.get('force_fresh') else 'NO'} | Epoch: {auto.get('epoch')}\n"
         f"Intrinsic: {intrinsic.get('status')} | Samples: {intrinsic.get('sample_count',0)} | Values: {intrinsic.get('values')} | "
         f"Mode/median/range: {intrinsic.get('mode')} / {intrinsic.get('median')} / {intrinsic.get('minimum')}..{intrinsic.get('maximum')}\n"
         f"Selected intrinsic: {intrinsic.get('selected_intrinsic_delay')} | Reconstruction: {intrinsic.get('model_reconstruction')} | Targetability: {intrinsic.get('targetability')}\n"
         f"Execution: {execution.get('sample_count',0)} samples | Bias: {execution.get('estimate')} | Update: {auto.get('bias_update')}\n"
         f"Target EC: {auto.get('target_advance')} | Planned A: {auto.get('planned_trigger')} | "
         f"Trigger remaining: {auto.get('trigger_remaining',auto.get('remaining_advances'))} | "
         f"Target EC remaining: {auto.get('target_remaining')} | Trigger state: {auto.get('trigger_state')} | "
         f"Actual advance: {auto.get('actual_advance')} | Advance error: {auto.get('advance_error')}\n"
         f"Fast approach: {'YES' if auto.get('fast_approach_used') else 'NO'} | "
         f"allowed: {auto.get('fast_approach_allowed')} | reason: {auto.get('fast_approach_reason')} | "
         f"thresholds >{auto.get('fast_enter_threshold',20000)} / <={auto.get('fast_exit_threshold',5000)} MT advances | "
         f"entry distance: {auto.get('distance_at_fast_entry')} | observations: {auto.get('fast_observation_count',0)} | "
         f"largest gap: {auto.get('largest_fast_observed_gap',0)} | exit distance: {auto.get('distance_when_exit_requested')} | "
         f"Normal restore live-verified: {auto.get('normal_restore_verified')} | shortcut delivered: {auto.get('normal_restore_shortcut_delivered')} | resync distance: {auto.get('post_restore_resync_distance')} | "
         f"result: {auto.get('fast_approach_result')}\n"
         f"Near-trigger diagnostics: {auto.get('near_trigger_trace')}\n"
         f"Predicted Pokémon: {auto.get('predicted')}\nActual Pokémon: {auto.get('actual')}") if auto else 'Automatic RNG: not run',
        'Logs: '+str(BASE/'latest_run.log')])
