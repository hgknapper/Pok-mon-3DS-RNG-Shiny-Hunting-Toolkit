"""Evidence-gated Auto Catch compatibility by game/revision profile.

Game-family similarity is not sufficient to reuse live battle RAM chains.
This registry records the separately validated Pokémon X and Y 1.5 routes.
Callers must use this module before any Auto Catch input is admitted.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class AutoCatchProfileCapability:
    profile: str
    state: str
    reason: str
    evidence: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return self.state == "READY"

    def as_dict(self) -> dict:
        return asdict(self)


_CAPABILITIES = {
    "XY_Y_1.5": AutoCatchProfileCapability(
        profile="XY_Y_1.5",
        state="READY",
        reason="Pokémon Y Europe 1.5 Auto Catch route is live-validated.",
        evidence=(
            "validated command menu, wild target, Items pocket, battle dialogue,",
            "post-capture, Field return, and guarded input profile route",
        ),
    ),
    "XY_X_1.5": AutoCatchProfileCapability(
        profile="XY_X_1.5",
        state="READY",
        reason=(
            "Pokémon X Europe 1.5 Auto Catch route is live-validated."
        ),
        evidence=(
            "validated executable identity, command menu, wild target, Items pocket,",
            "battle dialogue, post-capture registration, Field return, and guarded input route",
        ),
    ),
}


def capability_for(profile: str | None) -> AutoCatchProfileCapability:
    """Return the immutable Auto Catch capability for a detected profile."""
    if profile in _CAPABILITIES:
        return _CAPABILITIES[profile]
    return AutoCatchProfileCapability(
        profile=str(profile or "UNKNOWN"),
        state="UNSUPPORTED",
        reason="No Auto Catch compatibility profile exists for this game/revision.",
    )


def require_ready_profile(identity: dict | None) -> AutoCatchProfileCapability:
    """Fail before input when the detected title lacks a validated route."""
    capability = capability_for((identity or {}).get("profile"))
    if not capability.ready:
        raise RuntimeError(
            f"AUTO_CATCH_PROFILE_{capability.state} — {capability.reason}"
        )
    return capability


def require_manual_test_profile(identity: dict | None) -> AutoCatchProfileCapability:
    """Backward-compatible alias for the validated profile admission helper."""
    capability = capability_for((identity or {}).get("profile"))
    if capability.ready:
        return capability
    raise RuntimeError(
        f"AUTO_CATCH_PROFILE_{capability.state} — {capability.reason}"
    )
