"""Read-only V36 recheck of the V35 supervised Caterpie encounter.

It sends no game input.  The optional flag records an investigator's review of
the new screenshot as an ordinary single wild battle; it is deliberately a
supervised-only fact and cannot enable unattended hunting.
"""

import argparse
import hashlib
import json
import os
import time
from dataclasses import replace
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from pokemon3ds_bot import status
from pokemon3ds_support.rsp import GDB
from pokemon3ds_support.research.v34_phase_recorder import sample, verify_manifest_files, write_phase
from pokemon3ds_support.wild_lifecycle import ModuleGatedWildLifecycle


ROOT = Path(__file__).resolve().parents[1]
V35_RUN = ROOT / "captures" / "v34" / "20260926T060443_317031"
OUT = ROOT / "captures" / "v36"
EXPECTED_CATERPIE = {
    "species": 10,
    "ec": 0xBA05DBC1,
    "pid": 0xE1B56A2B,
    "checksum_valid": True,
    "shiny": False,
    "raw_sha256": "aebdc6422e393ad0b37b13865bbea1f4486ccd1abcff8de874bb2bda7a8d3e81",
}


def read(path):
    return json.loads(path.read_text())


def stable_window_provenance(value):
    if not isinstance(value, list) or len(value) != 1:
        return {"window_id": None, "reason": "expected exactly one recognised Pokemon Y Azahar window"}
    row = value[0]
    return {"window_id": row.get("id"), "caption": row.get("caption"),
            "resource_class": row.get("resourceClass"), "active": row.get("active")}


def valid_window_provenance(value):
    return (isinstance(value, dict) and isinstance(value.get("window_id"), str)
            and value.get("caption") == "Azahar 2126.1.1 | Pokémon Y"
            and value.get("resource_class") == "org.azahar_emu.Azahar"
            and value.get("active") is True)


def emulator_process_provenance(proc_root=Path("/proc")):
    """Identify one actual Azahar executable, excluding helpers and shells."""
    rows = []
    for entry in Path(proc_root).iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            executable = (entry / "exe").resolve()
            # Command-line substring matching admitted wrapper shells and
            # diagnostic tools. Only the emulator executable itself counts.
            if executable.name.lower() not in {"azahar", "azahar-emu"}:
                continue
            tail = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            # /proc/PID/stat field 22 is starttime.  The split tail starts at field 3.
            start_ticks = int(tail[19])
            metadata = (entry / "exe").stat()
            rows.append({"pid": int(entry.name), "start_ticks": start_ticks,
                         "cmdline_sha256": hashlib.sha256(cmdline.encode()).hexdigest(),
                         "exe_path": str(executable), "exe_device": metadata.st_dev,
                         "exe_inode": metadata.st_ino})
        except (FileNotFoundError, IndexError, ValueError, PermissionError, OSError):
            continue
    return tuple(sorted(rows, key=lambda row: row["pid"]))


def valid_emulator_process_provenance(rows):
    return (isinstance(rows, tuple) and len(rows) == 1
            and isinstance(rows[0], dict)
            and isinstance(rows[0].get("pid"), int)
            and isinstance(rows[0].get("start_ticks"), int)
            and isinstance(rows[0].get("cmdline_sha256"), str)
            and isinstance(rows[0].get("exe_path"), str)
            and isinstance(rows[0].get("exe_device"), int)
            and isinstance(rows[0].get("exe_inode"), int))


def slot_identity(sample):
    try:
        slot = sample["slots"][0]
        decoded = slot["decoded"]
        return {"species": decoded["species"], "ec": decoded["ec"], "pid": decoded["pid"],
                "checksum_valid": decoded["checksum_valid"], "shiny": decoded["shiny"],
                "raw_sha256": slot["raw_sha256"]}
    except (IndexError, KeyError, TypeError):
        return None


def chain(sample):
    return {key: sample.get(key) for key in ("session_root", "application", "ui_owner", "action_select", "navigation_child")}


def build_run_preconditions(*, expected, first, second, failures, process_before, process_after,
                            ordinary_single_reviewed, menu_visible_reviewed):
    first_provenance = first.get("session_provenance")
    # Stability is a property of the *current* two-read observation.  The
    # historical V35 chain/PK6 is a comparison fixture only: a newly generated
    # encounter is expected to have a different allocation and identity.
    same_current_chain = chain(first) == chain(second)
    same_current_slot = slot_identity(first) is not None and slot_identity(first) == slot_identity(second)
    stable = same_current_chain and same_current_slot
    same_chain = chain(first) == expected["chain"] and same_current_chain
    same_slot = (slot_identity(first) == EXPECTED_CATERPIE == expected["slot0"]
                 and same_current_slot)
    second_provenance = second.get("session_provenance")
    expected_session = (isinstance(first_provenance, dict) and isinstance(second_provenance, dict)
                        and first_provenance.get("window_id") == expected["provenance"].get("window_id")
                        and first_provenance.get("window_id") == second_provenance.get("window_id"))
    process_stable = (valid_emulator_process_provenance(process_before)
                      and process_before == process_after)
    capture_clean = not failures and not first.get("read_errors") and not second.get("read_errors")
    time_window = 0 <= second.get("ended", 0) - first.get("started", 0) <= 10
    identity_module = (first.get("game_identity", {}).get("status") == "GAME_IDENTITY_VERIFIED"
                       and second.get("game_identity", {}).get("status") == "GAME_IDENTITY_VERIFIED"
                       and first.get("battle_module", {}).get("status") == "BATTLE_MODULE_VERIFIED"
                       and second.get("battle_module", {}).get("status") == "BATTLE_MODULE_VERIFIED")
    menu_cursor = (first.get("cursor_valid") is True and second.get("cursor_valid") is True
                   and first.get("navigation_index") in range(4) and second.get("navigation_index") in range(4))
    return {
        "matches_v35_current_battle_identity": same_chain and same_slot and expected_session and identity_module,
        "current_encounter_identity_stable": stable and expected_session and identity_module and capture_clean,
        "stable_across_two_reads": stable,
        "manifest_hashes_verified": not failures,
        "read_errors_absent": capture_clean,
        "current_session_provenance_valid": (valid_window_provenance(first_provenance)
                                               and valid_window_provenance(second_provenance)
                                               and process_stable),
        "capture_time_window_valid": time_window,
        "ordinary_single_supervised_reviewed": ordinary_single_reviewed is True,
        # This is a separate fresh review, never implied by the battle-type flag.
        "active_command_menu_supervised_reviewed": menu_visible_reviewed is True and menu_cursor,
    }


def current_encounter_ready(prerequisites, first, second):
    """Mandatory current-session gates; historical V35 comparison is excluded."""
    if not isinstance(prerequisites, dict):
        return False
    required = ("current_encounter_identity_stable", "manifest_hashes_verified",
                "read_errors_absent", "current_session_provenance_valid",
                "capture_time_window_valid")
    if not all(prerequisites.get(key) is True for key in required):
        return False
    for row in (first, second):
        if row.get("game_identity", {}).get("status") != "GAME_IDENTITY_VERIFIED":
            return False
        if row.get("battle_module", {}).get("status") != "BATTLE_MODULE_VERIFIED":
            return False
        if row.get("cursor_valid") is not True or row.get("navigation_index") not in range(4):
            return False
        slot = slot_identity(row)
        if not slot or row.get("slots") is None or len(row.get("slots", ())) != 5:
            return False
        if row["slots"][0].get("decoded", {}).get("shiny") is not False:
            return False
        if any(_slot_has_valid_record(s) for s in row["slots"][1:]):
            return False
    return True


def _slot_has_valid_record(slot):
    try:
        decoded = slot.get("decoded", {})
        return (decoded.get("checksum_valid") is True and isinstance(decoded.get("species"), int)
                and decoded.get("species", 0) > 0 and isinstance(decoded.get("ec"), int)
                and isinstance(decoded.get("pid"), int) and isinstance(slot.get("raw_sha256"), str))
    except AttributeError:
        return False


def capture_live_recheck(*, output_root=OUT, ordinary_single_reviewed=False,
                         menu_visible_reviewed=False, capture_screenshots=True):
    """Persist a fresh, read-only V36-compatible Caterpie recheck.

    The GUI uses this helper only to form a new bounded-test proposal.  It
    records the two human-review flags as supplied facts; callers must not set
    either flag until the operator has explicitly reviewed that fresh screen.
    """
    out = Path(output_root).resolve()
    out.mkdir(parents=True, exist_ok=True)
    run_id = time.strftime("%Y%m%dT%H%M%S") + "_" + f"{time.time_ns() % 1000000:06d}"
    run = out / run_id
    run.mkdir()
    phase = "LIVE_BATTLE_RECHECK"
    prior_overworld = read(V35_RUN / "PHASE_C_OVERWORLD_BASELINE" / "manifest.json")["samples"][-1]
    prior_battle = read(V35_RUN / "PHASE_C_FINAL_RECHECK" / "manifest.json")["samples"][0]
    info = status()
    process_before = emulator_process_provenance()
    with GDB(timeout=3) as g:
        gdb_session = g.select()
        first = sample(g, info, run, phase, 0, screenshot=capture_screenshots, focus=capture_screenshots, storage_base=out)
        first["session_provenance"] = stable_window_provenance(first.get("active_windows"))
        time.sleep(.35)
        second = sample(g, info, run, phase, 1, screenshot=False, focus=False, storage_base=out)
        second["session_provenance"] = stable_window_provenance(second.get("active_windows"))
    process_after = emulator_process_provenance()
    manifest = write_phase(run, phase, [first, second], "COMPLETE")
    failures = verify_manifest_files(manifest, out)
    expected = {"chain": chain(prior_battle), "slot0": slot_identity(prior_battle),
                "provenance": stable_window_provenance(prior_battle.get("active_windows"))}
    observed = {"chain": chain(first), "slot0": slot_identity(first),
                "provenance": first["session_provenance"], "cursor": {"index": first.get("navigation_index"),
                "previous": first.get("navigation_previous"), "valid": first.get("cursor_valid")}}
    prerequisites = build_run_preconditions(
        expected=expected, first=first, second=second, failures=failures,
        process_before=process_before, process_after=process_after,
        ordinary_single_reviewed=ordinary_single_reviewed,
        menu_visible_reviewed=menu_visible_reviewed,
    )
    lifecycle = ModuleGatedWildLifecycle(prior_overworld, prior_battle).assess(
        first, supervised_single=ordinary_single_reviewed,
        supervised_menu_ready=menu_visible_reviewed,
    )
    # A new encounter is allowed to differ from the V35 regression fixture.
    # Visual review remains false here; the execution layer binds the reviewed
    # proposal screenshot before it can authorize input.
    run_eligible = (current_encounter_ready(prerequisites, first, second)
                    and prerequisites["ordinary_single_supervised_reviewed"]
                    and prerequisites["active_command_menu_supervised_reviewed"])
    if lifecycle.run_eligible != run_eligible:
        lifecycle = replace(lifecycle, run_eligible=False)
    report = {
        "run_id": run_id, "created": time.time(), "read_only": True, "gameplay_input_sent": False,
        "gdb_session": gdb_session, "expected_v35": expected, "observed": observed,
        "second_sample": {"chain": chain(second), "slot0": slot_identity(second),
                          "provenance": second["session_provenance"]},
        "stable_across_two_reads": prerequisites["stable_across_two_reads"],
        "current_encounter_identity": slot_identity(first),
        "current_encounter_identity_stable": prerequisites["current_encounter_identity_stable"],
        "current_encounter_ready": current_encounter_ready(prerequisites, first, second),
        "current_chain": chain(first),
        "current_provenance": first.get("session_provenance"),
        "matches_v35_current_battle_identity": prerequisites["matches_v35_current_battle_identity"],
        "run_preconditions": prerequisites, "run_eligible": run_eligible,
        "emulator_process_before": process_before, "emulator_process_after": process_after,
        "supervised_visual_ordinary_single": ordinary_single_reviewed,
        "supervised_visual_menu_visible": menu_visible_reviewed,
        "lifecycle": lifecycle.as_dict(), "raw_file_verification_failures": failures,
        "screenshot": first.get("screenshot") if capture_screenshots else None,
        "screenshot_sha256": first.get("screenshot_sha256") if capture_screenshots else None,
        "screenshot_capture": {"started": first.get("screenshot_started"),
                               "ended": first.get("screenshot_ended"),
                               "window": first.get("active_windows") or []},
        "notes": [
            "The PK6 ownership pointer and hardware-independent enemy-count observer remain unresolved.",
            "A supervised ordinary-single review is a bounded experiment guard, never unattended-hunt authority.",
            "No RUN, A, B, movement, save, reset, write, breakpoint, or speed change was sent.",
        ],
    }
    (run / "v36_live_recheck.json").write_text(json.dumps(report, indent=2) + "\n")
    return run, report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--supervised-ordinary-single", action="store_true",
                        help="record a human review of this run's screenshot only")
    parser.add_argument("--supervised-menu-visible", action="store_true",
                        help="record a separate human review of the active four-command menu")
    parser.add_argument("--output-root", type=Path, default=OUT,
                        help="immutable capture root; defaults to captures/v36")
    args = parser.parse_args()
    run, report = capture_live_recheck(
        output_root=args.output_root,
        ordinary_single_reviewed=args.supervised_ordinary_single,
        menu_visible_reviewed=args.supervised_menu_visible,
    )
    prerequisites = report["run_preconditions"]
    print(json.dumps({"run": str(run), "matches_v35": prerequisites["matches_v35_current_battle_identity"],
                      "stable": prerequisites["stable_across_two_reads"], "run_eligible": report["run_eligible"],
                      "lifecycle": report["lifecycle"], "preconditions": prerequisites,
                      "file_failures": report["raw_file_verification_failures"]}, indent=2))


if __name__ == "__main__":
    main()
