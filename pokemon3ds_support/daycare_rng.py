"""Daycare-specific RNG calibration primitives.

This module deliberately does not send input or open GDB.  It separates the
daycare trigger contexts from the ordinary starter calibration and stores the
full evidence needed to learn the Main-MT -> next-egg-seed relationship.
Target execution remains unavailable until a validated seed mapper is supplied.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping

from .rng import MT19937, distance as mt_distance

ACCEPT_CONTEXT = "XY_Y15_DAYCARE_ACCEPT_NEXT_EGG"
REJECT_CONTEXT = "XY_Y15_DAYCARE_REJECT_NEXT_EGG"
X_ACCEPT_CONTEXT = "XY_X15_DAYCARE_ACCEPT_NEXT_EGG"
X_REJECT_CONTEXT = "XY_X15_DAYCARE_REJECT_NEXT_EGG"
SUPPORTED_CONTEXTS = frozenset((ACCEPT_CONTEXT, REJECT_CONTEXT,
                                X_ACCEPT_CONTEXT, X_REJECT_CONTEXT))


class DaycareRNGError(RuntimeError):
    pass


class DaycareMappingUnavailable(DaycareRNGError):
    pass


@dataclass(frozen=True)
class DaycareCalibrationKey:
    game: str = "Y"
    revision: str = "1.5"
    profile: str = "XY_Y_1.5"
    trigger_context: str = ACCEPT_CONTEXT
    speed: str = "100"
    rng_engine: str = "MAIN_MT19937_ROLLING_V1"
    schema: int = 1

    def __post_init__(self) -> None:
        if self.trigger_context not in SUPPORTED_CONTEXTS:
            raise ValueError("unsupported daycare trigger context")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class DaycareCalibrationSample:
    key: DaycareCalibrationKey
    session_id: str
    pre_mt: bytes
    post_mt: bytes
    pre_seed: str
    post_seed: str
    generated_seed: str
    trigger_reference: str
    input_timestamp: float
    generated_timestamp: float
    exact_generation_advance: int | None = None
    valid: bool = False
    evidence: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if len(self.pre_mt) != 2500 or len(self.post_mt) != 2500:
            raise ValueError("daycare samples require complete 2500-byte MT states")
        if not self.session_id or not self.trigger_reference:
            raise ValueError("daycare sample lacks session/reference identity")
        if self.exact_generation_advance is not None and self.exact_generation_advance < 0:
            raise ValueError("invalid generation advance")

    def mt_advance(self, limit: int = 100_000) -> int | None:
        return mt_distance(self.pre_mt, self.post_mt, MT19937, limit=limit)

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["key"] = self.key.to_dict()
        result["pre_mt_sha256"] = hashlib.sha256(self.pre_mt).hexdigest()
        result["post_mt_sha256"] = hashlib.sha256(self.post_mt).hexdigest()
        result.pop("pre_mt")
        result.pop("post_mt")
        return result


class DaycareCalibrationStore:
    """Append-only evidence store with separate accept/reject histories."""

    def __init__(self, root: str | Path, *, maximum_samples: int = 10):
        if not 1 <= maximum_samples <= 20:
            raise ValueError("maximum_samples must be between 1 and 20")
        self.root = Path(root)
        self.maximum_samples = maximum_samples

    def _folder(self, key: DaycareCalibrationKey) -> Path:
        return self.root / key.digest

    def append(self, sample: DaycareCalibrationSample) -> Path:
        if not sample.valid:
            raise DaycareRNGError("only validated daycare evidence may train calibration")
        folder = self._folder(sample.key)
        folder.mkdir(parents=True, exist_ok=True)
        rows = sorted(folder.glob("sample_*.json"))
        if len(rows) >= self.maximum_samples:
            raise DaycareRNGError("daycare calibration sample limit reached")
        token = f"sample_{len(rows):02d}"
        (folder / f"{token}_pre_mt.bin").write_bytes(sample.pre_mt)
        (folder / f"{token}_post_mt.bin").write_bytes(sample.post_mt)
        row = sample.to_dict()
        row.update(pre_mt_file=f"{token}_pre_mt.bin", post_mt_file=f"{token}_post_mt.bin")
        path = folder / f"{token}.json"
        path.write_text(json.dumps(row, indent=2, sort_keys=True) + "\n")
        return path

    def samples(self, key: DaycareCalibrationKey) -> list[dict[str, Any]]:
        folder = self._folder(key)
        result = []
        for path in sorted(folder.glob("sample_*.json")):
            try:
                row = json.loads(path.read_text())
                if row.get("key") != key.to_dict():
                    continue
                pre = folder / row["pre_mt_file"]
                post = folder / row["post_mt_file"]
                if hashlib.sha256(pre.read_bytes()).hexdigest() != row.get("pre_mt_sha256"):
                    continue
                if hashlib.sha256(post.read_bytes()).hexdigest() != row.get("post_mt_sha256"):
                    continue
                result.append(row)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return result


def require_seed_mapper(mapper: Callable[..., str] | None) -> Callable[..., str]:
    """Return a mapper or fail closed; no guessed frame/offset is accepted."""
    if not callable(mapper):
        raise DaycareMappingUnavailable(
            "Main-MT to future daycare-seed mapping is not calibrated; no target input authorized")
    return mapper


def seed_from_main_mt_outputs(state: bytes, first_output_advance: int) -> bytes:
    """Build a daycare seed from two adjacent Main-MT outputs.

    ``first_output_advance`` is zero-based relative to the supplied complete
    state.  The low word is consumed first, followed by the high word, matching
    the live Y 1.5 sample.  This is a research candidate until independently
    repeated by another trigger sample.
    """
    if len(state) != 2500 or type(first_output_advance) is not int or first_output_advance < 0:
        raise ValueError("invalid MT state or output offset")
    rng = MT19937.from_bytes(state)
    for _ in range(first_output_advance):
        rng.next()
    low = rng.next()
    high = rng.next()
    return low.to_bytes(4, 'little') + high.to_bytes(4, 'little')


def find_adjacent_seed_candidates(state: bytes, seed: bytes, *, limit: int = 100_000) -> list[int]:
    """Return offsets where two adjacent MT outputs equal a stored seed."""
    if len(seed) != 8 or not isinstance(limit, int) or limit < 1:
        raise ValueError("invalid seed/search limit")
    low = int.from_bytes(seed[:4], 'little')
    high = int.from_bytes(seed[4:], 'little')
    rng = MT19937.from_bytes(state); result = []
    first = rng.next()
    for offset in range(limit):
        second = rng.next()
        if first == low and second == high:
            result.append(offset)
        first = second
    return result


def search_future_egg_targets(
    state: bytes,
    male_ivs: list[int] | tuple[int, ...],
    female_ivs: list[int] | tuple[int, ...],
    *,
    max_advance: int = 100_000,
    start_advance: int = 0,
    masuda: bool = True,
    shiny_charm: bool = True,
    destiny_knot: bool = True,
    everstone: bool = False,
    power_items: bool = False,
    tsv: int | None = None,
    tid: int | None = None,
    sid: int | None = None,
    parity: int | None = None,
    predicate: Callable[[Mapping[str, Any]], bool] | None = None,
    minimum_total_ivs: int | None = None,
    minimum_perfect_ivs: int | None = None,
    shiny_only_fast: bool = False,
    stop: Callable[[], bool] | None = None,
) -> dict[str, Any] | None:
    """Find the first predicted egg made by an adjacent Main-MT pair.

    This is deliberately read-only: it searches candidate future seed pairs in
    memory and never claims that a candidate is executable.  ``target_advance``
    is the first output offset in the supplied snapshot; a trigger adapter must
    still apply its measured daycare timing and parity rules before sending an
    input.  Trainer IDs are required whenever shiny status is requested by the
    predicate (the default predicate searches for a verified shiny).
    """
    if len(state) != 2500:
        raise ValueError("complete 2500-byte Main MT state required")
    if type(max_advance) is not int or not 1 <= max_advance <= 1_000_000:
        raise ValueError("max_advance must be between 1 and 1000000")
    if type(start_advance) is not int or not 0 <= start_advance < max_advance:
        raise ValueError("start_advance must be within the search bound")
    if parity is not None and parity not in (0, 1):
        raise ValueError("parity must be 0, 1 or None")
    if not (masuda or shiny_charm):
        raise ValueError("no-Masuda/no-Charm future PID branch is separate research")
    if (tid is None) != (sid is None):
        raise ValueError("tid and sid must be supplied together")
    if tid is not None and tsv is None:
        raise ValueError("tsv is required with tid/sid")
    if minimum_total_ivs is not None and (
            type(minimum_total_ivs) is not int or not 0 <= minimum_total_ivs <= 186):
        raise ValueError("minimum_total_ivs is outside its valid range")
    if minimum_perfect_ivs is not None and (
            type(minimum_perfect_ivs) is not int or not 0 <= minimum_perfect_ivs <= 6):
        raise ValueError("minimum_perfect_ivs is outside its valid range")
    # Import lazily to keep the calibration primitives independent of the Egg6
    # implementation and avoid an import cycle during low-level tests.
    from .research.xy_breeding_egg_rng_compare import predict_waiting_egg

    if predicate is None and (tid is None or sid is None or tsv is None):
        raise ValueError("validated trainer TID/SID/TSV required for shiny search")
    check = predicate or (lambda result: result.get("shiny") is True)
    rng = MT19937.from_bytes(state)
    first = rng.next()
    for _ in range(start_advance):
        first = rng.next()
    for offset in range(start_advance, max_advance):
        if stop is not None and offset % 128 == 0 and stop():
            raise DaycareRNGError("future egg search stopped")
        second = rng.next()
        seed = first.to_bytes(4, "little") + second.to_bytes(4, "little")
        # IV filters are an inexpensive first gate.  The full Egg6 path is
        # still used for the surviving candidates, preserving exact PID and
        # shiny semantics without calculating those fields for every frame.
        if minimum_total_ivs is not None or minimum_perfect_ivs is not None:
            iv_result = predict_waiting_egg(
                seed, male_ivs, female_ivs, masuda=masuda,
                shiny_charm=shiny_charm, destiny_knot=destiny_knot,
                everstone=everstone, power_items=power_items,
                tsv=tsv, tid=tid, sid=sid, iv_only=True,
            )
            iv_passes = []
            if minimum_total_ivs is not None:
                iv_passes.append(sum(iv_result['ivs']) >= minimum_total_ivs)
            if minimum_perfect_ivs is not None:
                iv_passes.append(sum(iv == 31 for iv in iv_result['ivs']) >= minimum_perfect_ivs)
            if not any(iv_passes):
                first = second
                continue
        if shiny_only_fast:
            fast_result = predict_waiting_egg(
                seed, male_ivs, female_ivs, masuda=masuda,
                shiny_charm=shiny_charm, destiny_knot=destiny_knot,
                everstone=everstone, power_items=power_items,
                tsv=tsv, tid=tid, sid=sid, pid_only=True,
            )
            if not (parity is None or offset % 2 == parity) or not check(fast_result):
                first = second
                continue
            # Return complete target details for the one surviving frame.
            result = predict_waiting_egg(
                seed, male_ivs, female_ivs, masuda=masuda,
                shiny_charm=shiny_charm, destiny_knot=destiny_knot,
                everstone=everstone, power_items=power_items,
                tsv=tsv, tid=tid, sid=sid,
            )
            return {
                "target_advance": offset,
                "seed_bytes_hex": seed.hex(),
                "seed_display": f"{int.from_bytes(seed[4:], 'little'):08X}{int.from_bytes(seed[:4], 'little'):08X}",
                "prediction": result, "search_bound": max_advance,
                "parity": parity, "attainability": "PREDICTED_ONLY",
            }
        result = predict_waiting_egg(
            seed, male_ivs, female_ivs, masuda=masuda,
            shiny_charm=shiny_charm, destiny_knot=destiny_knot,
            everstone=everstone, power_items=power_items,
            tsv=tsv, tid=tid, sid=sid,
        )
        if (parity is None or offset % 2 == parity) and check(result):
            return {
                "target_advance": offset,
                "seed_bytes_hex": seed.hex(),
                "seed_display": f"{int.from_bytes(seed[4:], 'little'):08X}{int.from_bytes(seed[:4], 'little'):08X}",
                "prediction": result,
                "search_bound": max_advance,
                "parity": parity,
                "attainability": "PREDICTED_ONLY",
            }
        first = second
    return None


def attainable_advance(current: int, target: int, *, parity: int | None = None) -> bool:
    """Check a target against an explicitly known parity constraint."""
    if type(current) is not int or type(target) is not int or target < current:
        return False
    if parity is None:
        return True
    if parity not in (0, 1):
        raise ValueError("parity must be 0 or 1")
    return (target - current) % 2 == parity
