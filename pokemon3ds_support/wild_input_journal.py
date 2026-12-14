"""Durable, append-only input-event evidence for supervised Wild controls.

This module records what the host attempted.  It deliberately does not infer
that the emulated game accepted an event.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Mapping


NO_INPUT_ATTEMPTED = "NO_INPUT_ATTEMPTED"
KEYDOWN_ATTEMPTED = "KEYDOWN_ATTEMPTED"
KEYDOWN_WRITE_RETURNED = "KEYDOWN_WRITE_RETURNED"
KEY_RELEASED = "KEY_RELEASED"
INPUT_OUTCOME_UNKNOWN = "INPUT_OUTCOME_UNKNOWN"


class DurableInputJournal:
    """Append and fsync each event before control returns to the caller."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def __call__(self, status: str, **details) -> Mapping:
        row = {"status": status, "timestamp": time.time(), "pid": os.getpid(), **details}
        encoded = json.dumps(row, sort_keys=True) + "\n"
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        return row
