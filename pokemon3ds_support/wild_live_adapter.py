"""Read-only live Wild Encounter adapter and preflight gates.

This module deliberately does not send gameplay input.  It binds a current
Azahar window, validates the installed executable fingerprint, records screen
evidence, and exposes only evidence needed by a later supervised route.
"""
from __future__ import annotations
import hashlib, json, subprocess, tempfile, time
from pathlib import Path

from .control import window
from .detection import detect_live
from .keyboard_mapping import active_keyboard_mapping
from .profiles import load_profile
from .rsp import GDB
from .verification import validate_executable


class LiveAdapterError(RuntimeError):
    pass


class LiveWildPreflight:
    """Bounded, read-only checks for the current Y 1.5 session."""
    def __init__(self, capture_root=None):
        self.capture_root = Path(capture_root or Path(__file__).parent / "captures" / "wild_live_preflight")

    def run(self):
        identity = detect_live()
        if identity.get("profile") != "XY_Y_1.5":
            raise LiveAdapterError("current live profile is not XY_Y_1.5")
        wins = window(focus=True, all_azahar=True)
        if len(wins) != 1 or not wins[0].get("active"):
            raise LiveAdapterError("Azahar focus could not be confirmed")
        profile = load_profile("XY_Y_1.5")
        with GDB() as gdb:
            gdb_info = gdb.select()
            validate_executable(gdb, profile)
            # Demonstrate a real, nonempty persisted PK6 candidate read.  It is
            # evidence of a resident buffer only; it is not battle ownership.
            region = profile["wild_encounter"]["candidates"][0]
            data = gdb.read(region["address"], region["size"])
        if not data or not any(data):
            raise LiveAdapterError("candidate RAM read was empty")
        mapping = active_keyboard_mapping(require_all=False)
        self.capture_root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%S")
        folder = self.capture_root / stamp
        folder.mkdir()
        (folder / "candidate_region.bin").write_bytes(data)
        screenshot = folder / "screen.png"
        subprocess.run(["spectacle", "-b", "-n", "-o", str(screenshot)], check=True,
                       timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        report = {
            "timestamp": time.time(), "identity": identity, "window": wins[0],
            "gdb": gdb_info, "fingerprint_gate": "PASS",
            "candidate_region": {"address": region["address"], "size": region["size"],
                                  "sha256": hashlib.sha256(data).hexdigest(),
                                  "interpretation": "resident candidate buffer; ownership unverified"},
            "screen": {"file": screenshot.name, "sha256": hashlib.sha256(screenshot.read_bytes()).hexdigest(),
                       "observer": "screenshot captured; menu classification not yet verified"},
            "mapping": mapping,
            "input_sent": False,
            "revision_note": "active_revision_verified=false means TMD signature unauthenticated; executable hash gate passed",
        }
        (folder / "preflight.json").write_text(json.dumps(report, indent=2))
        return report
