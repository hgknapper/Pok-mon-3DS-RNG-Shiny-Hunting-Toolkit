"""Bounded daycare walking adapter built on the Wild movement controller.

This module deliberately does not create a second input or GDB system.  The
caller supplies the existing observation owner and directional input callback.
The adapter converts the existing three-axis player sample to the two-axis
view expected by :class:`wild_movement.MovementController`, while checking the
daycare egg-ready flag before and after every pulse.
"""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from typing import Callable, Mapping, Any

from .wild_movement import MovementController, MovementSettings, pattern


@dataclass(frozen=True)
class BreedingPosition:
    xyz: tuple[float, float, float]
    facing: int
    stable: bool
    profile: str
    evidence_status: str


@dataclass(frozen=True)
class BreedingMovementResult:
    status: str
    reason: str = ""
    position: tuple[float, float, float] | None = None
    egg_ready: bool | None = None
    steps: int = 0


def read_profile_position(read: Callable[[int, int], bytes], profile: Mapping[str, Any]) -> BreedingPosition:
    """Read and double-check the configured profile XYZ/facing fields.

    This is a bounded data read only.  It does not claim that a coordinate is
    safe for breeding; the profile's evidence status is returned to the caller
    for an area-specific gate.
    """
    player = profile.get("player") or {}
    addresses = tuple(int(v) for v in player.get("position_addresses", ()))
    direction_address = player.get("direction_address")
    if len(addresses) != 3 or not isinstance(direction_address, int):
        raise ValueError("profile has no three-axis position/facing reader")

    def sample():
        import struct
        xyz = tuple(struct.unpack("<f", read(address, 4))[0] for address in addresses)
        facing_raw = read(direction_address, 1)
        if len(facing_raw) != 1:
            raise ValueError("short facing read")
        return xyz, facing_raw[0]

    first = sample()
    second = sample()
    if first != second:
        raise ValueError("position/facing observation is unstable")
    return BreedingPosition(first[0], first[1], True, str(profile.get("id", "UNKNOWN")),
                            str(player.get("position_status", "UNKNOWN")))


class BreedingMovementAdapter:
    """Egg-ready-aware wrapper around the proven Wild movement controller.

    ``observer`` must return a mapping with ``state``, ``position`` (XYZ),
    ``facing`` and ``egg_ready``.  It must also provide a verified
    ``location_valid`` flag before movement is enabled.  Unknown or stale
    observations stop without sending a pulse.
    """
    def __init__(self, *, settings: MovementSettings, observer: Callable[[], Mapping[str, Any]],
                 send: Callable[[str], Any] | None = None,
                 sprint_control: Callable[[bool], Any] | None = None,
                 stop: Callable[[], bool] = lambda: False,
                 allowed_area: tuple[tuple[float, float], tuple[float, float]] | None = None,
                 max_cycles: int = 1, max_no_effects: int = 4,
                 target_position: tuple[float, float, float] | None = None,
                 target_facing: int | None = None):
        self.observer = observer
        self.stop = stop
        self._last_raw = None
        self.start_position = None
        self.target_position = tuple(target_position) if target_position is not None else None
        self.target_facing = target_facing
        self.steps = 0
        self._movement = MovementController(
            settings, self._view, send=send, sprint_control=sprint_control,
            stop=stop, hunting_area=allowed_area, max_cycles=max_cycles,
            max_no_effects=max_no_effects)

    def _view(self):
        raw = self.observer()
        self._last_raw = raw
        if not isinstance(raw, Mapping):
            return {"state": "UNKNOWN"}
        position = raw.get("position")
        if not (isinstance(position, (tuple, list)) and len(position) == 3):
            return {"state": "UNKNOWN"}
        if raw.get("state") != "OVERWORLD" or raw.get("location_valid") is not True:
            return {"state": raw.get("state", "UNKNOWN")}
        # Wild movement's area contract is 2-D; retain X/Z as the map plane.
        return {"state": "OVERWORLD", "position": (position[0], position[2]),
                "facing": raw.get("facing"),
                "position_valid": raw.get("position_valid") is True}

    def _raw_verified(self, raw):
        if not isinstance(raw, Mapping):
            return False
        p = raw.get("position")
        return (raw.get("state") == "OVERWORLD" and raw.get("location_valid") is True
                and raw.get("position_valid") is True
                and isinstance(p, (tuple, list)) and len(p) == 3)

    def begin(self) -> BreedingMovementResult:
        if self.stop():
            return BreedingMovementResult("STOPPED", "STOP requested before breeding movement")
        raw = self.observer()
        self._last_raw = raw
        if not self._raw_verified(raw):
            return BreedingMovementResult("UNKNOWN", "safe overworld/location/position evidence missing")
        if raw.get("egg_ready") == 1:
            self.start_position = tuple(raw["position"])
            return BreedingMovementResult("EGG_READY", "egg already ready", self.start_position, 1)
        if raw.get("egg_ready") not in (0, False):
            return BreedingMovementResult("UNKNOWN", "egg-ready value is not verified", tuple(raw["position"]), raw.get("egg_ready"))
        self.start_position = tuple(raw["position"])
        return BreedingMovementResult("READY", "bounded breeding area accepted", self.start_position, 0)

    def step(self, direction: str, *, allow_ready: bool = False) -> BreedingMovementResult:
        if self.stop():
            self._movement.release()
            return BreedingMovementResult("STOPPED", "STOP requested", self.start_position, 0, self.steps)
        before = self.observer()
        if not self._raw_verified(before):
            self._movement.release()
            return BreedingMovementResult("UNKNOWN", "pre-step position/location is unverified", self.start_position, None, self.steps)
        before_ready = before.get("egg_ready")
        if before_ready == 1 and not allow_ready:
            self._movement.release()
            return BreedingMovementResult("EGG_READY", "egg became ready before pulse", tuple(before["position"]), 1, self.steps)
        if before_ready not in (0, 1, False, True):
            self._movement.release()
            return BreedingMovementResult("UNKNOWN", "pre-step egg-ready value is invalid", tuple(before["position"]), before_ready, self.steps)
        result = self._movement.step(direction)
        after = self._last_raw if isinstance(self._last_raw, Mapping) else self.observer()
        if not self._raw_verified(after):
            self._movement.release()
            return BreedingMovementResult("UNKNOWN", "post-step position/location is unverified", self.start_position, None, self.steps)
        self.steps += 1
        after_ready = after.get("egg_ready")
        if after_ready == 1 and not allow_ready:
            self._movement.release()
            return BreedingMovementResult("EGG_READY", "egg-ready flag interrupted walking", tuple(after["position"]), 1, self.steps)
        if after_ready not in (0, 1, False, True):
            self._movement.release()
            return BreedingMovementResult("UNKNOWN", "post-step egg-ready value is invalid", tuple(after["position"]), after_ready, self.steps)
        if result in ("STOPPED", "UNEXPECTED_STATE", "UNSUPPORTED_SPRINT", "DISABLED", "STALL", "BATTLE"):
            return BreedingMovementResult("STOPPED" if result == "STOPPED" else "UNKNOWN",
                                          f"wild movement result: {result}", tuple(after["position"]), 0, self.steps)
        return BreedingMovementResult("MOVED" if result == "MOVED" else "TURNED",
                                      "bounded pulse observed", tuple(after["position"]), 0, self.steps)

    def begin_continuous(self):
        self._movement.begin_session()

    def end_continuous(self):
        self._movement.end_session()

    def set_sprint(self, enabled: bool):
        self._movement.settings = replace(self._movement.settings, sprint=bool(enabled))

    def set_send(self, send):
        """Replace the pulse function at a guarded phase boundary."""
        self._movement.send = send

    def run_cycle(self) -> BreedingMovementResult:
        ready = self.begin()
        if ready.status != "READY":
            return ready
        for direction in pattern(self._movement.settings.direction):
            result = self.step(direction)
            if result.status not in ("MOVED", "TURNED"):
                return result
        self._movement.release()
        return BreedingMovementResult("CYCLE_COMPLETE", "bounded cycle completed; no egg yet", self._last_raw.get("position"), 0, self.steps)

    def return_to_start(self) -> BreedingMovementResult:
        """Refuse unplanned return routing until a daycare route is verified."""
        raw = self.observer()
        if self.start_position is not None and self._raw_verified(raw) and tuple(raw["position"]) == self.start_position:
            return BreedingMovementResult("AT_START", "already at recorded start position", self.start_position, raw.get("egg_ready"), self.steps)
        return BreedingMovementResult("UNKNOWN", "no verified daycare return route is configured", self.start_position,
                                      raw.get("egg_ready") if isinstance(raw, Mapping) else None, self.steps)

    def at_target(self) -> BreedingMovementResult:
        """Verify the supervised attendant anchor without sending input."""
        raw = self.observer()
        if not self._raw_verified(raw):
            return BreedingMovementResult("UNKNOWN", "attendant position evidence is unverified", self.target_position,
                                          raw.get("egg_ready") if isinstance(raw, Mapping) else None, self.steps)
        if self.target_position is None:
            return BreedingMovementResult("UNKNOWN", "no supervised attendant target is configured", tuple(raw["position"]),
                                          raw.get("egg_ready"), self.steps)
        position = tuple(raw["position"])
        if any(abs(position[i] - self.target_position[i]) > 0.01 for i in range(3)):
            return BreedingMovementResult("WRONG_POSITION", "not at the supervised attendant tile", position,
                                          raw.get("egg_ready"), self.steps)
        if self.target_facing is not None and raw.get("facing") != self.target_facing:
            return BreedingMovementResult("WRONG_FACING", "at attendant tile but facing is not verified", position,
                                          raw.get("egg_ready"), self.steps)
        return BreedingMovementResult("AT_TARGET", "supervised attendant position and facing verified", position,
                                      raw.get("egg_ready"), self.steps)


@dataclass(frozen=True)
class BreedingLane:
    """Observed straight daycare lane, expressed as absolute XYZ bounds."""
    attendant: tuple[float, float, float] = (10359.0, 2.0, 9171.0)
    endpoint: tuple[float, float, float] = (10467.0, 2.0, 9171.0)
    tile_units: float = 18.0

    @property
    def tile_count(self) -> int:
        distance = self.endpoint[0] - self.attendant[0]
        count = round(distance / self.tile_units)
        if count <= 0 or abs(distance - count * self.tile_units) > 0.01:
            raise ValueError("lane endpoints are not an integral observed tile distance")
        return count

    def contains(self, position: tuple[float, float, float]) -> bool:
        return (abs(position[1] - self.attendant[1]) <= 0.01
                and abs(position[2] - self.attendant[2]) <= 0.01
                and self.attendant[0] - 0.01 <= position[0] <= self.endpoint[0] + 0.01)

    def is_tile(self, position: tuple[float, float, float]) -> bool:
        """Return true only for a settled tile, not an in-motion coordinate."""
        return (self.contains(position)
                and abs((position[0] - self.attendant[0]) / self.tile_units
                        - round((position[0] - self.attendant[0]) / self.tile_units)) <= 0.01)


class BreedingLaneController:
    """Bounded daycare return route with one-owner egg-ready observation.

    This class does not start a thread or open GDB.  The supplied observer is
    the existing owner's current publication, so the egg watcher and movement
    use one coherent observation source.  Production movement is only the
    return from a positively generated egg to the attendant; it does not
    generate eggs itself.
    """
    def __init__(self, adapter: BreedingMovementAdapter, lane: BreedingLane | None = None,
                 ready_waiter: Callable[[float], bool] | None = None):
        self.adapter = adapter
        self.lane = lane or BreedingLane()
        self.direction = "RIGHT"
        self.ready_waiter = ready_waiter

    def _position(self, raw):
        p = raw.get("position") if isinstance(raw, Mapping) else None
        return tuple(p) if isinstance(p, (tuple, list)) and len(p) == 3 else None

    def _valid_lane_state(self, raw):
        return (self.adapter._raw_verified(raw) and self.lane.contains(self._position(raw))
                and raw.get("egg_ready") in (0, 1, False, True))

    def run_until_egg(self, *, max_steps: int | None = None) -> BreedingMovementResult:
        """Research-only lane exercise; production must not use this to make eggs.

        Egg generation is an external/daycare process.  The production route
        starts only after a separate observer has positively reported
        ``egg_ready == 1`` and calls :meth:`return_to_attendant`.
        """
        raw = self.adapter.observer()
        if not self._valid_lane_state(raw):
            return BreedingMovementResult("UNKNOWN", "lane start is not verified", self._position(raw), None, self.adapter.steps)
        if raw.get("egg_ready") == 1:
            return BreedingMovementResult("EGG_READY", "egg already ready", self._position(raw), 1, self.adapter.steps)
        position = self._position(raw)
        if not self.lane.is_tile(position):
            return BreedingMovementResult("UNKNOWN", "lane start is not a verified tile", position, 0, self.adapter.steps)
        self.direction = "RIGHT"
        self.adapter.begin_continuous()
        try:
            step_index = 0
            while max_steps is None or step_index < max_steps:
                step_index += 1
                result = self.adapter.step(self.direction)
                if result.status == "EGG_READY":
                    return result
                if result.status not in ("MOVED", "TURNED"):
                    return result
                # The background watcher may have observed the second stable
                # ready sample just after the pulse returned.  Give that
                # single owner a short publication window before another
                # pulse is authorized.
                if self.ready_waiter is not None and self.ready_waiter(0.15):
                    raw_ready = self.adapter.observer()
                    position = self._position(raw_ready)
                    return BreedingMovementResult("EGG_READY",
                        "background watcher reported two stable ready samples",
                        position, 1, self.adapter.steps)
                raw = self.adapter._last_raw
                p = self._position(raw)
                if not self.lane.contains(p):
                    return BreedingMovementResult("UNKNOWN", "pulse left the observed breeding lane", p, 0, self.adapter.steps)
                self.direction = "LEFT" if self.direction == "RIGHT" else "RIGHT"
            return BreedingMovementResult("TIMEOUT", "lane step limit reached before egg-ready", self._position(self.adapter._last_raw), 0, self.adapter.steps)
        finally:
            self.adapter.end_continuous()

    def return_to_attendant(self, *, max_steps: int | None = None) -> BreedingMovementResult:
        """Return left while allowing egg-ready to remain asserted."""
        raw = self.adapter.observer()
        if not self._valid_lane_state(raw):
            return BreedingMovementResult("UNKNOWN", "lane return start is not verified", self._position(raw), None, self.adapter.steps)
        if raw.get("egg_ready") != 1:
            return BreedingMovementResult("UNKNOWN", "return route requires positively verified egg-ready=1",
                                          self._position(raw), raw.get("egg_ready"), self.adapter.steps)
        p = self._position(raw)
        distance = round((p[0] - self.lane.attendant[0]) / self.lane.tile_units)
        # Egg-ready can interrupt a pulse between tiles.  An in-lane,
        # position-valid coordinate is recoverable; keep pulsing left until a
        # settled attendant tile is observed instead of failing closed here.
        if distance < 0 or not self.lane.contains(p):
            return BreedingMovementResult("UNKNOWN", "return start is outside the observed lane", p, raw.get("egg_ready"), self.adapter.steps)
        # A directional pulse may only turn the player before the first
        # translation (the live lane endpoint was observed facing right while
        # returning left).  Allow a bounded turn plus one pulse per tile; the
        # target check below remains authoritative.
        # A pulse may only turn, or may end while the character is between
        # tiles.  Allow bounded recovery pulses for those observed cases while
        # retaining a finite route guard.
        # A ready transition can interrupt a pulse at a fractional tile and
        # the first recovery pulse may only turn the avatar.  The previous
        # 4x allowance could therefore stop around x=10369 even though the
        # attendant tile was directly reachable.  Keep the route bounded but
        # allow enough guarded pulses to settle the fractional remainder.
        safe_limit = distance * 8 + 8
        limit = safe_limit if max_steps is None else min(safe_limit, max_steps)
        for _ in range(limit):
            result = self.adapter.step("LEFT", allow_ready=True)
            if result.status not in ("MOVED", "TURNED"):
                return result
            reached = self.adapter.at_target()
            if reached.status == "AT_TARGET":
                return BreedingMovementResult("AT_ATTENDANT", "verified attendant target reached",
                                              reached.position, reached.egg_ready, self.adapter.steps)
        final = self.adapter.at_target()
        if final.status != "AT_TARGET":
            return BreedingMovementResult("UNKNOWN", "attendant target was not reached", final.position,
                                          final.egg_ready, self.adapter.steps)
        return BreedingMovementResult("AT_ATTENDANT", "verified attendant target reached", final.position,
                                      final.egg_ready, self.adapter.steps)
