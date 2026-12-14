"""Small persisted authoritative samples used only by FAST Wild.

The compact watcher supplies the transition trigger.  These helpers persist
only the RAM needed for the next consequential admission and deliberately do
not parse Azahar's complete loader log or repeat executable identity hashing.
"""
from __future__ import annotations
from .wild_module_state import _reference_matches

import time
from pathlib import Path
from typing import Mapping

from .action_cursor import ActionSelectReader
from .control import window
from .research.v34_phase_recorder import safe_read, save_read, u32
from .wild_module_state import (
    BATTLE_FILE, BATTLE_MODULE_UNLOADED_OR_REPLACED, BATTLE_MODULE_VERIFIED,
    BATTLE_POINTS, FIELD_FILE, GAME_IDENTITY_VERIFIED, MODULE_STATE_UNKNOWN,
    _source_hash,
)

_MODULE_START = min(BATTLE_POINTS)
_MODULE_END = max(BATTLE_POINTS) + 16
_MODULE_LENGTH = _MODULE_END - _MODULE_START
_BATTLE_BYTES = tuple(_source_hash(BATTLE_FILE, point) for point in BATTLE_POINTS)
_FIELD_BYTES = tuple(_source_hash(FIELD_FILE, point) for point in BATTLE_POINTS)


def _identity(info: Mapping) -> Mapping:
    cached = info.get("_wild_verified_identity") if isinstance(info, Mapping) else None
    result = cached.get("result") if isinstance(cached, Mapping) else None
    if not isinstance(result, Mapping) or result.get("status") != GAME_IDENTITY_VERIFIED:
        raise RuntimeError("FAST authoritative sample lacks owner-bound verified identity")
    value = dict(result)
    value["retained_for_owner"] = True
    value["reason"] = "owner-bound identity retained for FAST authoritative sample"
    # Carry only the bounded experimental X Field signature; it is a pair of
    # module-code digests, never private configuration or arbitrary RAM.
    if isinstance(info.get("_experimental_x_field_hex"), (tuple, list)):
        value["_experimental_x_field_hex"] = tuple(info["_experimental_x_field_hex"])
    return value


def _module(g, sample_dir: Path, rows: list, errors: list, metrics: dict,
            started: float, storage_base: Path, *, expected: str,
            info: Mapping | None = None) -> Mapping:
    raw = safe_read(g, _MODULE_START, _MODULE_LENGTH, errors,
                    "fast_module_signatures", metrics)
    actual = (tuple(raw[point - _MODULE_START:point - _MODULE_START + 16]
                    for point in BATTLE_POINTS) if raw is not None else ())
    if raw is not None:
        save_read(sample_dir, rows, "fast_module_signatures", _MODULE_START,
                  raw, started, storage_base, metrics)
    battle = tuple(_reference_matches(got, want) for got, want in zip(actual, _BATTLE_BYTES))
    experimental_field = None
    if isinstance(info, Mapping) and info.get('profile') == 'XY_X_1.5':
        encoded = info.get('_experimental_x_field_hex')
        if isinstance(encoded, (tuple, list)) and len(encoded) == len(BATTLE_POINTS):
            try:
                candidate = tuple(bytes.fromhex(value) for value in encoded)
            except (TypeError, ValueError):
                candidate = ()
            if all(len(value) == 16 for value in candidate):
                experimental_field = candidate
    field_expected = experimental_field or _FIELD_BYTES
    field = tuple(_reference_matches(got, want) for got, want in zip(actual, field_expected))
    if expected == "battle" and battle and all(battle):
        status = BATTLE_MODULE_VERIFIED
    elif expected == "field" and field and all(field):
        status = BATTLE_MODULE_UNLOADED_OR_REPLACED
    else:
        status = MODULE_STATE_UNKNOWN
        errors.append({"name": "fast_module_signatures",
                       "error": f"live module is not expected {expected}"})
    return {"status": status,
            "reason": (f"FAST run-local X Field signature" if expected == 'field' and experimental_field
                       else f"FAST exact live {expected} signatures"),
            "experimental_x_field_signature": bool(experimental_field),
            "points": [{"guest": hex(point), "battle_match": battle[i] if battle else False,
                        "field_match": field[i] if field else False}
                       for i, point in enumerate(BATTLE_POINTS)],
            "loader_events": []}


def sample_fast_battle_menu(g, info, run_dir, phase, index, *, screenshot=False,
                            focus=False, storage_base, **unused):
    """Persist exact battle signatures and one complete live menu chain."""
    sample_dir = run_dir / phase / f"{index:03d}"
    sample_dir.mkdir(parents=True, exist_ok=False)
    rows, errors, metrics = [], [], {}
    started = time.time()
    identity = _identity(info)
    module = _module(g, sample_dir, rows, errors, metrics, started,
                     Path(storage_base), expected="battle", info=info)
    root_raw = safe_read(g, 0x08156410, 0x20, errors, "root_global", metrics)
    if root_raw is not None:
        save_read(sample_dir, rows, "root_global", 0x08156410, root_raw,
                  started, storage_base, metrics)
    root = u32(root_raw) if root_raw else 0
    app_ptr = safe_read(g, root + 0x14, 4, errors, "application_pointer", metrics) if root else None
    if app_ptr is not None:
        save_read(sample_dir, rows, "application_pointer", root + 0x14,
                  app_ptr, started, storage_base, metrics)
    app = u32(app_ptr) if app_ptr else 0
    app_raw = safe_read(g, app, 0x194, errors, "battle_application", metrics)
    if app_raw is not None:
        save_read(sample_dir, rows, "battle_application", app, app_raw,
                  started, storage_base, metrics)
    ui = u32(app_raw, 0x190) if app_raw else 0
    ui_raw = safe_read(g, ui, 0x90, errors, "ui_owner", metrics)
    if ui_raw is not None:
        save_read(sample_dir, rows, "ui_owner", ui, ui_raw, started,
                  storage_base, metrics)
    action = u32(ui_raw, 0x7c) if ui_raw else 0
    action88 = u32(ui_raw, 0x88) if ui_raw else 0
    action_raw = safe_read(g, action, 0x120, errors, "action_select", metrics)
    if action_raw is not None:
        save_read(sample_dir, rows, "action_select", action, action_raw,
                  started, storage_base, metrics)
    child = u32(action_raw, 0x11c) if action_raw else 0
    child_raw = safe_read(g, child, 0x18, errors, "action_navigation", metrics)
    if child_raw is not None:
        save_read(sample_dir, rows, "action_navigation", child, child_raw,
                  started, storage_base, metrics)
    repeated = safe_read(g, child + 0x14, 2, errors,
                         "action_navigation_index", metrics) if child else None
    if repeated is not None:
        save_read(sample_dir, rows, "action_navigation_index", child + 0x14,
                  repeated, started, storage_base, metrics)
    cursor_valid = False
    nav_index = nav_previous = None
    try:
        nav_index, nav_previous = child_raw[0x14], child_raw[0x15]
        cursor_valid = (module["status"] == BATTLE_MODULE_VERIFIED
                        and u32(app_raw) == ActionSelectReader.APP_VPTR
                        and u32(app_raw, 0x0c) == root
                        and u32(ui_raw) == app and action and action == action88
                        and u32(action_raw) == ActionSelectReader.ACTION_VPTR
                        and nav_index <= 3 and nav_previous <= 3
                        and repeated == bytes((nav_index, nav_previous)))
    except (IndexError, TypeError, ValueError):
        cursor_valid = False
    if not cursor_valid:
        errors.append({"name": "fast_action_cursor",
                       "error": "authoritative menu chain/cursor validation failed"})
    ended = time.time()
    return {"sample": index, "started": started, "ended": ended,
            "observation_mode": "fast_authoritative_battle_menu",
            "observation_seconds": ended - started, "identity": info,
            "game_identity": identity, "battle_module": module,
            "session_root": hex(root), "application": hex(app),
            "application_readable": app_raw is not None, "ui_owner": hex(ui),
            "action_select": hex(action), "action_select_secondary": hex(action88),
            "owner_action_7c": hex(action), "owner_action_88": hex(action88),
            "navigation_child": hex(child), "navigation_index": nav_index if cursor_valid else None,
            "navigation_previous": nav_previous if cursor_valid else None,
            "cursor_valid": cursor_valid,
            "cursor_chain": ({"root": root, "application": app, "ui_owner": ui,
                              "action_select": action, "navigation_child": child}
                             if cursor_valid else {}),
            "active_windows": window(focus=focus, all_azahar=True),
            "slots": [], "reads": rows, "read_errors": errors, "timing": metrics}


def sample_fast_field(g, info, run_dir, phase, index, *, screenshot=False,
                      focus=False, storage_base, **unused):
    """Persist exact Field signatures and a fresh null battle root."""
    sample_dir = run_dir / phase / f"{index:03d}"
    sample_dir.mkdir(parents=True, exist_ok=False)
    rows, errors, metrics = [], [], {}
    started = time.time()
    identity = _identity(info)
    module = _module(g, sample_dir, rows, errors, metrics, started,
                     Path(storage_base), expected="field", info=info)
    root_raw = safe_read(g, 0x08156410, 0x20, errors, "root_global", metrics)
    if root_raw is not None:
        save_read(sample_dir, rows, "root_global", 0x08156410, root_raw,
                  started, storage_base, metrics)
    root = u32(root_raw) if root_raw else 0
    if root:
        errors.append({"name": "root_global", "error": "battle root remains non-null"})
    ended = time.time()
    return {"sample": index, "started": started, "ended": ended,
            "observation_mode": "fast_authoritative_field",
            "observation_seconds": ended - started, "identity": info,
            "game_identity": identity, "battle_module": module,
            "session_root": hex(root), "application": "0x0", "ui_owner": "0x0",
            "action_select": "0x0", "action_select_secondary": "0x0",
            "owner_action_7c": "0x0", "owner_action_88": "0x0",
            "navigation_child": "0x0", "navigation_index": None,
            "navigation_previous": None, "cursor_valid": False,
            "cursor_chain": {}, "active_windows": window(focus=focus, all_azahar=True),
            "slots": [], "reads": rows, "read_errors": errors, "timing": metrics}
