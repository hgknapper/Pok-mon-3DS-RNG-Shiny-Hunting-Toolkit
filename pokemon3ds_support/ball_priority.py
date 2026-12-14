"""Pure settings model for the Wild Auto Catch ball-priority widget.

The displayed order is a user preference only.  Live Bag navigation still
resolves a requested ball by its verified in-game item identity.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from .encounter_catching import DEFAULT_BALL_PRIORITY, XY_BALLS, ORAS_BALLS


BALLS_BY_GAME = {
    "XY": tuple(XY_BALLS),
    "ORAS": tuple(ORAS_BALLS),
    "Omega Ruby": tuple(ORAS_BALLS),
    "Alpha Sapphire": tuple(ORAS_BALLS),
}


def valid_balls(game: str = "XY") -> tuple[str, ...]:
    try:
        return BALLS_BY_GAME[game]
    except KeyError as exc:
        raise ValueError(f"unsupported ball-priority game: {game}") from exc


def normalize_order(saved: object = (), *, game: str = "XY") -> tuple[str, ...]:
    """Keep a saved valid order, remove duplicates, then append missing balls."""
    allowed = valid_balls(game)
    if isinstance(saved, str):
        saved = tuple(part.strip() for part in saved.split(","))
    if not isinstance(saved, Iterable):
        saved = ()
    result: list[str] = []
    for value in saved:
        name = str(value).strip()
        if name in allowed and name not in result:
            result.append(name)
    result.extend(name for name in allowed if name not in result)
    return tuple(result)


def normalize_enabled(saved: object, order: Iterable[str], *,
                      legacy_priority: object = ()) -> dict[str, bool]:
    """Restore flags without enabling newly appended balls by accident."""
    values = saved if isinstance(saved, Mapping) else {}
    if isinstance(legacy_priority, str):
        legacy_priority = tuple(part.strip() for part in legacy_priority.split(","))
    legacy_enabled = (set(str(name).strip() for name in legacy_priority)
                      if isinstance(legacy_priority, Iterable) else set(DEFAULT_BALL_PRIORITY))
    if not legacy_enabled:
        legacy_enabled = set(DEFAULT_BALL_PRIORITY)
    result: dict[str, bool] = {}
    for name in order:
        if name == "Master Ball":
            result[name] = bool(values.get(name, False))
        elif name in values:
            result[name] = bool(values[name])
        else:
            result[name] = name in legacy_enabled
    return result


def move(order: Iterable[str], name: str, direction: int) -> tuple[str, ...]:
    """Move one named ball exactly one displayed position, if possible."""
    values = list(order)
    try:
        index = values.index(name)
    except ValueError:
        return tuple(values)
    target = index + direction
    if not 0 <= target < len(values):
        return tuple(values)
    values[index], values[target] = values[target], values[index]
    return tuple(values)


def effective_priority(order: Iterable[str], enabled: Mapping[str, object], *,
                       allow_master_ball: bool) -> tuple[str, ...]:
    """Return only user-enabled choices, retaining Master Ball's second gate."""
    return tuple(name for name in order
                 if bool(enabled.get(name, False))
                 and (name != "Master Ball" or allow_master_ball))
