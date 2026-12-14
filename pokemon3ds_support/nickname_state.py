"""Read-only nickname-menu detector using the existing bounded context chain.

This is deliberately conservative. The chain was validated on the existing
Gen-6 dialogue evidence, but a result is labelled a candidate until a Y 1.5
capture proves it during a nickname stage.
"""
from __future__ import annotations

from .state_observer import inspect_xy_candidates
from types import SimpleNamespace


def observe_nickname_state(read) -> dict:
    """Return a candidate nickname state without authorizing any input."""
    try:
        # Accept either the project's GDB-like reader object or a plain
        # ``read(address, size)`` callable, which keeps this helper easy to
        # exercise against bounded replay fixtures.
        reader = read if hasattr(read, "read") else SimpleNamespace(read=read)
        observed = inspect_xy_candidates(reader)
    except Exception as exc:
        return {"state": "UNKNOWN", "confidence": "none", "reason": str(exc)}
    state = observed.get("candidate_state", "UNKNOWN")
    if state == "NICKNAME_MENU":
        menu = observed.get("menu_candidate", {})
        return {"state": state, "confidence": "candidate",
                "cursor": menu.get("cursor"), "count": menu.get("options"),
                "pointer": menu.get("address"), "evidence": observed}
    if state == "YES_NO_MENU":
        menu = observed.get("menu_candidate", {})
        return {"state": "NICKNAME_YES_NO", "confidence": "candidate",
                "cursor": menu.get("cursor"), "count": menu.get("options"),
                "pointer": menu.get("address"), "evidence": observed}
    return {"state": "UNKNOWN", "confidence": "none",
            "reason": "bounded context chain did not identify a nickname menu",
            "evidence": observed}
