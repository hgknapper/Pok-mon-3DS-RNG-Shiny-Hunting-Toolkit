"""Input-free decision layer for the verified waiting-egg predictor."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Mapping


@dataclass(frozen=True)
class EggDecision:
    decision: str
    reason: str
    evidence: dict

    def as_dict(self):
        return asdict(self)


def evaluate_waiting_egg(prediction: Mapping, *, shiny_required: bool = True,
                     minimum_total_ivs: int | None = None,
                     minimum_perfect_ivs: int | None = None,
                     minimum_ivs: Mapping[str, int] | None = None,
                     nature: str | None = None,
                     context: Mapping | None = None) -> EggDecision:
    """Return KEEP, REJECT, or UNKNOWN; never sends input.

    If both IV filters are enabled, either IV condition may pass.  All other
    enabled criteria, including shiny, must pass.
    """
    if not isinstance(prediction, Mapping):
        return EggDecision("UNKNOWN", "prediction is unavailable", {})
    required = ('trainer_verified', 'modifiers_verified', 'seed_stable',
                'egg_ready', 'branch_supported')
    if not isinstance(context, Mapping):
        return EggDecision("UNKNOWN", "verified breeding context is required",
                           {"missing_or_false": list(required)})
    missing = [name for name in required if context.get(name) is not True]
    if missing:
        return EggDecision("UNKNOWN", "breeding evidence is incomplete",
                           {"missing_or_false": missing})
    ivs = prediction.get("ivs")
    if (not isinstance(ivs, (list, tuple)) or len(ivs) != 6 or
            any(type(value) is not int or not 0 <= value <= 31 for value in ivs)):
        return EggDecision("UNKNOWN", "six normalized IVs are unavailable", {})
    if shiny_required and prediction.get("shiny") is None:
        return EggDecision("UNKNOWN", "trainer-bound shiny status is unavailable", {})
    if nature is not None and not isinstance(prediction.get("nature"), str):
        return EggDecision("UNKNOWN", "nature is unavailable", {})
    if nature is not None and prediction.get("nature") != nature:
        return EggDecision("REJECT", "nature filter failed", {"nature": prediction.get("nature")})
    if shiny_required and prediction.get("shiny") is False:
        return EggDecision("REJECT", "shiny requirement failed", {"shiny": False})
    iv_checks = []
    if minimum_total_ivs is not None:
        if not isinstance(minimum_total_ivs, int) or minimum_total_ivs < 0 or minimum_total_ivs > 186:
            return EggDecision("UNKNOWN", "invalid total-IV threshold", {})
        iv_checks.append((sum(int(x) for x in ivs) >= minimum_total_ivs, "total IV minimum"))
    if minimum_ivs is not None:
        names = ("HP", "Attack", "Defense", "SpAttack", "SpDefense", "Speed")
        try:
            if any(type(minimum_ivs[name]) is not int or not 0 <= minimum_ivs[name] <= 31
                   for name in names):
                raise ValueError("per-stat threshold out of range")
            passed = all(ivs[i] >= minimum_ivs[name] for i, name in enumerate(names))
        except (KeyError, TypeError, ValueError):
            return EggDecision("UNKNOWN", "invalid per-stat IV thresholds", {})
        iv_checks.append((passed, "per-stat IV minimum"))
    if minimum_perfect_ivs is not None:
        if not isinstance(minimum_perfect_ivs, int) or not 0 <= minimum_perfect_ivs <= 6:
            return EggDecision("UNKNOWN", "invalid perfect-IV threshold", {})
        iv_checks.append((sum(value == 31 for value in ivs) >= minimum_perfect_ivs,
                          "perfect IV count minimum"))
    if iv_checks and not any(passed for passed, _ in iv_checks):
        return EggDecision("REJECT", "all enabled IV filters failed",
                           {"checks": [dict(name=name, passed=passed) for passed, name in iv_checks]})
    return EggDecision("KEEP", "all enabled criteria passed",
                       {"shiny": prediction.get("shiny"), "nature": prediction.get("nature"),
                        "iv_total": sum(int(x) for x in ivs),
                        "iv_checks": [dict(name=name, passed=passed) for passed, name in iv_checks]})
