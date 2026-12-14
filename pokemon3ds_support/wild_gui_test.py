"""Bounded, GUI-launched Wild Encounter test coordinators.

These coordinators are intentionally separate from the disabled unattended
hunter.  They own no Tk state: callers provide cancellation and receive plain
mapping reports for delivery through the GUI's main-thread queue.
"""

from __future__ import annotations

import json
import hashlib
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Mapping

from pokemon3ds_bot import status

from .control import KeyboardController
from .detection import live_window_identity
from .research.v34_phase_recorder import sample, sample_lightweight, sample_menu_probe, sample_horde_resident_slots, verify_manifest_files, verify_sample_files
from .research.v36_live_recheck import (
    capture_live_recheck,
    emulator_process_provenance,
    stable_window_provenance,
)
from .wild_gdb_owner import GDBObservationOwner
from .wild_fast_samples import sample_fast_battle_menu, sample_fast_field
from .wild_input_journal import DurableInputJournal
from .wild_module_state import (
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
    BATTLE_MODULE_VERIFIED,
    GAME_IDENTITY_VERIFIED,
)
from .wild_movement import pattern
from .wild_supervised_escape import SupervisedEscapeGate
from .wild_supervised_sequence import SingleSessionSupervisedEscape, input_journal_summary, settled_overworld


BATTLE_ESCAPE = "SUPERVISED_BATTLE_ESCAPE"
OVERWORLD_ENCOUNTER = "SINGLE_ENCOUNTER_GENERATION"
READ_ONLY_ONLY = "READ_ONLY_ONLY"
BATTLE_TRANSITION_CANDIDATE = "BATTLE_TRANSITION_CANDIDATE"
BATTLE_MENU_READY = "BATTLE_MENU_READY"
# Total verified Run attempts permitted for one ordinary non-shiny encounter.
# The initial escape sequence is attempt 1; recovery retries use 2..20.
MAX_ESCAPE_ATTEMPTS = 20


def _mark_stage(timeline: list, stage: str, **details) -> float:
    """Record an execution stage using monotonic host time only.

    The current verified Y 1.5 observer has no read-only emulated frame
    counter. The explicit null preserves that fact in every timing artifact.
    """
    at = time.monotonic()
    timeline.append({"stage": stage, "monotonic": at,
                     "emulated_frame": None,
                     "emulated_frame_reason": "no verified Y 1.5 frame counter",
                     **details})
    return at


def _stage_deltas(timeline: list) -> list[Mapping]:
    previous = None
    rows = []
    for item in timeline:
        if not isinstance(item, Mapping):
            continue
        current = item.get("monotonic")
        row = dict(item)
        row["elapsed_since_previous_seconds"] = (
            current - previous if isinstance(current, (int, float)) and isinstance(previous, (int, float)) else None)
        rows.append(row)
        if isinstance(current, (int, float)):
            previous = current
    return rows


def _pulse_gap_stats(values):
    """Summarise measured movement gaps without inventing missing samples."""
    numbers=sorted(float(value) for value in values
                   if isinstance(value,(int,float)) and not isinstance(value,bool) and value >= 0)
    if not numbers:
        return {"count": 0, "average": None, "median": None, "maximum": None, "p95": None}
    p95=numbers[0] if len(numbers) == 1 else statistics.quantiles(numbers,n=20,method="inclusive")[18]
    return {"count": len(numbers), "average": statistics.fmean(numbers),
            "median": statistics.median(numbers), "maximum": max(numbers), "p95": p95}


class _WildControllerLease:
    """Wild-only context wrapper: release each cycle, close once after the run."""

    def __init__(self, controller):
        self.controller = controller

    def __enter__(self):
        return self.controller

    def __exit__(self, *unused):
        self.controller.release_all()
        return False


def _number(value):
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError:
            return None
    return value if isinstance(value, int) else None


def _valid_window_provenance(value: Mapping | None) -> bool:
    return (isinstance(value, Mapping) and isinstance(value.get("window_id"), str)
            and value.get("window_id")
            and value.get("caption") in {"Azahar 2126.1.1 | Pokémon X", "Azahar 2126.1.1 | Pokémon Y"}
            and value.get("resource_class") == "org.azahar_emu.Azahar")


def _species_label(species):
    names = {16: "Pidgey", 659: "Bunnelby", 661: "Fletchling", 664: "Scatterbug"}
    return names.get(species, f"Species {species}")


def _merge_escape_observations(full: Mapping, probe: Mapping) -> Mapping:
    """Merge full PK6 and menu evidence while retaining both error lists."""
    merged = dict(full)
    for key in ("session_root", "application", "ui_owner", "action_select",
                "action_select_secondary", "owner_action_7c", "owner_action_88",
                "navigation_child", "navigation_index", "navigation_previous",
                "cursor_valid", "cursor_chain", "game_identity", "battle_module",
                "session_provenance", "emulator_process"):
        if key in probe:
            merged[key] = probe[key]
    merged["reads"] = list(full.get("reads") or ()) + list(probe.get("reads") or ())
    merged["read_errors"] = list(full.get("read_errors") or ()) + list(probe.get("read_errors") or ())
    return merged


def _stable_inspection_matches_fresh_menu(full: Mapping, probe: Mapping) -> tuple[bool, str]:
    """Allow PK6 reuse only inside the exact live battle context."""
    fields = ("session_root", "application", "ui_owner", "action_select",
              "action_select_secondary", "owner_action_7c", "owner_action_88",
              "navigation_child")
    changed = [field for field in fields if full.get(field) != probe.get(field)]
    if changed:
        return False, "fresh menu context changed: " + ", ".join(changed)
    for field in ("session_provenance", "emulator_process", "gdb_owner_binding"):
        if full.get(field) != probe.get(field):
            return False, "fresh menu " + field + " changed"
    return True, "same inspected battle context"


@dataclass(frozen=True)
class GuiTestPlan:
    mode: str
    state: str
    reason: str
    requires_confirmation: bool
    screenshot: str | None
    current_species: int | None
    shiny: bool | None
    previous_identity: Mapping | None = None
    screenshot_sha256: str | None = None
    review_context: Mapping | None = None
    combined_cycle: bool = False

    def as_dict(self):
        return asdict(self)


def _slot0_identity(report: Mapping):
    try:
        return report["observed"]["slot0"]
    except (KeyError, TypeError):
        return None


def plan_from_recheck(report: Mapping) -> GuiTestPlan:
    """Choose a bounded test from a fresh read-only report, never old state."""
    lifecycle = report.get("lifecycle") if isinstance(report, Mapping) else {}
    lifecycle = lifecycle if isinstance(lifecycle, Mapping) else {}
    module = lifecycle.get("module_state")
    identity = _slot0_identity(report)
    species = identity.get("species") if isinstance(identity, Mapping) else None
    shiny = identity.get("shiny") if isinstance(identity, Mapping) else None
    screenshot = report.get("screenshot") if isinstance(report, Mapping) else None
    screenshot_sha256 = report.get("screenshot_sha256") if isinstance(report, Mapping) else None
    review_context = {
        "chain": report.get("current_chain"),
        "provenance": report.get("current_provenance"),
        "process": report.get("emulator_process_after"),
    } if isinstance(report, Mapping) else None
    current_stable = report.get("current_encounter_identity_stable") is True
    # Keep the old fixture-compatible path for historical/replay reports that
    # predate current_encounter_identity_stable.  Live reports use the current
    # encounter identity and do not require matching V35's Caterpie.
    historical_stable = (report.get("matches_v35_current_battle_identity") is True
                          and report.get("stable_across_two_reads") is True)
    if (module == BATTLE_MODULE_VERIFIED
            and (current_stable or historical_stable)
            and shiny is False
            and report.get("observed", {}).get("cursor", {}).get("index") == 0):
        identity_label = "current encounter" if current_stable and not historical_stable else "supervised V35 identity"
        return GuiTestPlan(
            BATTLE_ESCAPE, "ACTIVE WILD BATTLE",
            f"Fresh FIGHT-index {identity_label} evidence is stable. "
            "Confirmation will take a new reviewed preflight, then run DOWN → RIGHT → A once.",
            True, screenshot, species, shiny if isinstance(shiny, bool) else None,
            identity, screenshot_sha256, review_context,
        )
    if module == BATTLE_MODULE_VERIFIED and shiny is not False:
        return GuiTestPlan(
            READ_ONLY_ONLY, "SHINY/UNKNOWN — PRESERVE BATTLE",
            "The current encounter is shiny or its shiny result is not an explicit Boolean False. "
            "Escape confirmation is disabled and the battle will be preserved.",
            False, screenshot, species, shiny if isinstance(shiny, bool) else None,
            identity, screenshot_sha256, review_context,
        )
    if module == BATTLE_MODULE_UNLOADED_OR_REPLACED:
        return GuiTestPlan(
            OVERWORLD_ENCOUNTER, "OVERWORLD",
            "DllField is current. A visible grass confirmation is required before one bounded "
            "4 LEFT → 4 RIGHT encounter-generation test; it stops in the first battle and never runs.",
            True, screenshot, species, shiny if isinstance(shiny, bool) else None,
            identity, screenshot_sha256, review_context,
            True,
        )
    return GuiTestPlan(
        READ_ONLY_ONLY, "UNKNOWN",
        "Fresh game/module observations do not support either bounded gameplay test. No input is available.",
        False, screenshot, species, shiny if isinstance(shiny, bool) else None,
        identity, screenshot_sha256, review_context,
    )


def capture_gui_test_recheck(capture_root: str | Path):
    """Create a RAM-only no-input proposal for the bounded GUI test."""
    return capture_live_recheck(output_root=Path(capture_root) / "proposal", ordinary_single_reviewed=False,
                                menu_visible_reviewed=False, capture_screenshots=False)


def _enrich(observation):
    # Menu probes already request an active-window list for the fresh
    # provenance contract. Re-querying KDE here duplicated a costly host-side
    # round trip on every transition/admission sample. Lightweight walking
    # observations intentionally have no window list and remain without a
    # provenance claim; final escape probes still request and validate it.
    windows = observation.get("active_windows")
    observation["session_provenance"] = (stable_window_provenance(windows)
                                          if isinstance(windows, list) and windows else None)
    observation["emulator_process"] = emulator_process_provenance()
    return observation


def _fresh_window_provenance_required(mode: str, phase: str) -> bool:
    """Request host provenance only at Field-to-input ownership boundaries."""
    return (mode == "OVERWORLD_LIGHTWEIGHT"
            and (phase.startswith("POST_A_OVERWORLD")
                 or phase in {"SESSION_PREPARE_FIELD", "PRE_WALK_FIELD"}))


def _field_input_ready(sample: Mapping) -> bool:
    """A Field record suitable for a new walking pulse, never a cached hint."""
    return (_field_sample(sample)
            and _valid_window_provenance(sample.get("session_provenance"))
            and bool(sample.get("emulator_process")))


def _reacquire_prepared_walking_focus(controller, fresh_field: Callable[[], Mapping], cancel: Callable[[], bool]):
    """Repair only a transient post-shortcut focus loss before any movement.

    The controller itself verifies the exact Azahar window after activation.
    The supplied Field callback then proves the persistent owner still sees
    Field. Window replacement and every non-focus controller error remain a
    refusal rather than an opportunity to activate another application.
    """
    refresh = getattr(controller, "_walking_focus", None)
    begin = getattr(controller, "begin_walking", None)
    if not callable(refresh) or not callable(begin):
        raise RuntimeError("prepared Wild walking focus cannot be revalidated")
    try:
        refresh()
        return None
    except RuntimeError as exc:
        if str(exc) != "Game focus changed during walking":
            raise
    begin(abort=cancel)
    row = fresh_field()
    if not _field_sample(row):
        raise RuntimeError("Field state changed while reacquiring Wild walking focus")
    return row


def _adaptive_wild_sample(owner, state: Mapping, g, info, run_dir, phase, index, *, fast: bool,
                          **kwargs):
    """Use one owner while switching only the Wild observation mode."""
    mode = state["mode"]
    inspected_full = state["inspected_full"]
    if mode["name"] == "HORDE_SLOT_BASELINE":
        return sample_horde_resident_slots(g, info, run_dir, phase, index, fast_battle=fast, **kwargs)
    if mode["name"] == "FAST_POKEMON_INSPECTION":
        # The immediately preceding authoritative menu observation supplies
        # the verified battle ownership/provenance. Each independent opponent
        # observation then performs exactly one contiguous five-slot read and
        # the established PK6 decoder, rather than repeating the universal
        # root/UI/menu sampler around the same immutable context.
        context = state.get("fast_inspection_context")
        if not isinstance(context, Mapping) or not _battle_menu_ready(context):
            raise RuntimeError("FAST Pokémon inspection lacks authoritative battle context")
        row = sample_horde_resident_slots(
            g, info, run_dir, phase, index, fast_battle=True, **kwargs)
        row["observation_mode"] = "fast_authoritative_pokemon_inspection"
        for key in ("game_identity", "battle_module", "session_root", "application",
                    "ui_owner", "action_select", "action_select_secondary",
                    "owner_action_7c", "owner_action_88", "navigation_child",
                    "navigation_index", "navigation_previous", "cursor_valid",
                    "cursor_chain", "active_windows", "session_provenance",
                    "emulator_process"):
            if key in context:
                row[key] = context[key]
        row["fast_authoritative_menu_sample"] = context.get("sample")
        row["fast_authoritative_menu_observed_monotonic"] = time.monotonic()
        return row
    if mode["name"] == "FULL_BATTLE":
        return sample(g, info, run_dir, phase, index, fast_battle=fast, **kwargs)
    if mode["name"] in {"ESCAPE_PROBE", "FAST_ESCAPE_PROBE"}:
        probe = (sample_fast_battle_menu(
                    g, info, run_dir, phase, index + 100000, **kwargs)
                 if mode["name"] == "FAST_ESCAPE_PROBE" else
                 sample_menu_probe(g, info, run_dir, phase, index + 100000, fast=fast,
                                   provenance=True, **kwargs))
        probe = _enrich(probe)
        probe["gdb_owner_binding"] = {
            "owner": {"pid": owner._owner_pid, "start_ticks": owner._owner_start_ticks},
            "selection": owner.gdb_session, "connection_count": owner.connection_count,
        }
        full = inspected_full["row"]
        if not isinstance(full, Mapping):
            probe.setdefault("read_errors", []).append({"name": "stable_pk6", "error": "missing stable inspection"})
            return probe
        matches, reason = _stable_inspection_matches_fresh_menu(full, probe)
        if not matches:
            probe.setdefault("read_errors", []).append({"name": "stable_pk6_context", "error": reason})
            return probe
        merged = _merge_escape_observations(full, probe)
        merged.update({
            "stable_pk6_sample": full.get("sample"), "fresh_menu_sample": probe.get("sample"),
            "fresh_menu_observation_seconds": probe.get("observation_seconds"),
            "sample": probe.get("sample"), "started": probe.get("started"), "ended": probe.get("ended"),
            "observation_seconds": probe.get("observation_seconds"), "observation_mode": probe.get("observation_mode"),
        })
        return merged
    if mode["name"] == "BATTLE_MENU_PROBE":
        return sample_menu_probe(g, info, run_dir, phase, index, fast=fast, **kwargs)
    if mode["name"] == "FAST_BATTLE_MENU_PROBE":
        # FAST still needs authoritative host/window provenance before it can
        # bind the ensuing two slot reads to this battle. The owner-bound game
        # identity is reused, while the live window/process evidence is fresh.
        return sample_fast_battle_menu(g, info, run_dir, phase, index, **kwargs)
    if mode["name"] == "FAST_FIELD_CONFIRMATION":
        return sample_fast_field(g, info, run_dir, phase, index, **kwargs)
    if mode["name"] == "POST_A_RECOVERY_PROBE":
        # During post-A teardown, a lightweight menu probe can establish a
        # returned command menu early while still yielding a valid null-pointer
        # Field observation if escape succeeded. No PK6 is read in this mode.
        return sample_menu_probe(g, info, run_dir, phase, index, fast=fast, provenance=True, **kwargs)
    if mode["name"] in {"FAST_WALK", "FAST_BACKGROUND_WALK"}:
        return sample_lightweight(g, info, run_dir, phase, index, fast_walk=True, **kwargs)
    observation_label = info.get("_wild_observation_label", phase)
    return sample_lightweight(
        g, info, run_dir, phase, index,
        provenance=_fresh_window_provenance_required(mode["name"], observation_label),
        **kwargs,
    )


def _owner_timing_summary(samples) -> Mapping:
    """Compact wall-clock accounting from immutable observation records."""
    totals = {"samples": 0, "gdb_read_count": 0, "rsp_memory_requests": 0,
              "gdb_read_seconds": 0.0, "decode_seconds": 0.0,
              "persistence_seconds": 0.0, "owner_sample_seconds": 0.0,
              "owner_identity_seconds": 0.0, "owner_enrich_seconds": 0.0,
              "owner_manifest_persistence_seconds": 0.0,
              "owner_total_seconds": 0.0}
    for sample in samples or ():
        if not isinstance(sample, Mapping):
            continue
        totals["samples"] += 1
        timing = sample.get("timing") if isinstance(sample.get("timing"), Mapping) else {}
        for key in tuple(totals):
            if key == "samples":
                continue
            value = timing.get(key)
            if isinstance(value, (int, float)):
                totals[key] += value
    totals["useful_observation_seconds"] = (totals["gdb_read_seconds"] + totals["decode_seconds"])
    return totals


class _WildFastWalkingIdentity:
    """Avoid rehashing unchanged installed content on every Wild walking pulse.

    Full ``status()`` still runs for preparation, pre-walk and battle phases.
    FAST_WALK retains those installed-build/save facts only for this owner;
    every observation rechecks the live title/window, while the GDB owner
    separately binds the originally verified code identity to its live process
    and selected connection.  Controller focus is rechecked before each input.
    """

    def __init__(self, mode: Mapping, *, enabled: bool):
        self.mode = mode
        self.enabled = enabled
        self._baseline = None
        self._experimental_x_field_hex = None

    def bind_experimental_x_field(self, observation: Mapping) -> None:
        """Keep the run-local X Field signature with the owner identity."""
        if observation.get("identity", {}).get("profile") != "XY_X_1.5":
            return
        points = observation.get("battle_module", {}).get("points", ())
        values = [row.get("actual") for row in points if isinstance(row, Mapping)]
        if len(values) < 2 or not all(isinstance(value, str) and len(value) == 32
                                      for value in values[:2]):
            raise RuntimeError("experimental X Field signature is incomplete")
        self._experimental_x_field_hex = tuple(values[:2])

    def __call__(self):
        if (self.enabled and self.mode.get("name") in {
                "FAST_BACKGROUND_WALK", "FAST_BATTLE_MENU_PROBE",
                "FAST_POKEMON_INSPECTION", "FAST_ESCAPE_PROBE",
                "FAST_FIELD_CONFIRMATION"}
                and self._baseline is not None):
            # The FAST controller holds a short, periodically revalidated
            # exact-window focus lease.  The owner still rechecks emulator
            # process provenance on every sample; repeating KDE discovery and
            # executable hashing at 20 Hz would defeat the lightweight loop.
            current = dict(self._baseline)
            current["identity_source"] = "session-bound FAST background observer"
            return current
        if not (self.enabled and self.mode.get("name") == "FAST_WALK"
                and self._baseline is not None):
            fresh = status()
            self._baseline = (dict(fresh) if fresh.get("profile") in {"XY_Y_1.5", "XY_X_1.5"}
                              and fresh.get("live_identity_verified") is True else None)
            return fresh

        # Never trust a cached game-window identity: title and uniqueness are
        # observed afresh, before the owner performs its normal RAM checks.
        live = live_window_identity()
        if (live.get("title_id") != self._baseline.get("title_id")
                or live.get("game") != self._baseline.get("game")):
            raise RuntimeError("Wild fast walking refused: live game title changed")
        current = dict(self._baseline)
        current["live_window"] = live["window"]
        current["live_identity_verified"] = True
        current["identity_source"] = live["source"]
        if self._experimental_x_field_hex is not None:
            current["_experimental_x_field_hex"] = self._experimental_x_field_hex
        return current


class WildHuntSession:
    """One Wild-only GDB/controller session for a repeating hunt.

    It performs all non-gameplay setup before the optional Ctrl+Z wrapper,
    then retains the selected GDB connection and virtual controller through
    every verified Field → battle → Field cycle.  Each cycle still writes its
    own result report; immutable raw observations live in this session root.
    """
    def __init__(self, *, capture_root: str | Path, run_prefix: str, cancel: Callable[[], bool],
                 owner_sink: Callable = lambda owner: None, fast: bool = True,
                 timing: dict | None = None, continuous: bool = False,
                 observer_interval: float = .20,
                 observation_sink: Callable[[Mapping], None] | None = None,
                 persist_continuous_manifest: bool = True,
                 continuous_sample_fn: Callable | None = None):
        self.base = Path(capture_root)
        self.base.mkdir(parents=True, exist_ok=True)
        self.run = self.base / f"{run_prefix}_session"
        if self.run.exists():
            raise RuntimeError(f"refusing to overwrite Wild session {self.run}")
        self.run.mkdir()
        self.cancel = cancel
        self.owner_sink = owner_sink
        self.fast = fast
        self.continuous = continuous
        self.timing = timing if timing is not None else {}
        self.mode = {"name": "OVERWORLD_LIGHTWEIGHT"}
        self.inspected_full = {"row": None}
        self.state = {"mode": self.mode, "inspected_full": self.inspected_full}
        self.state["fast_inspection_context"] = None
        self.controller = None
        self.prepared = False
        self.focus_prepared = False
        self.closed = False
        self._recent_verified_field = None
        self.observed_transition = False
        self._wild_identity = _WildFastWalkingIdentity(self.mode, enabled=fast)
        self.owner = GDBObservationOwner(
            run_dir=self.run, phase="CONTINUOUS_WILD_SESSION", sample_fn=self._sample,
            identity_fn=self._wild_identity, storage_base=self.base,
            # The diagnostic three-cycle mode remains bounded. A user-started
            # shiny hunt has no elapsed-time termination; its owner keeps a
            # compact rolling sample window and stops safely on transport or
            # persistence failure.
            timeout=None if continuous else 600.0,
            max_in_memory_samples=512 if continuous else None,
            verify_fn=verify_manifest_files, incremental_verify_fn=verify_sample_files,
            enrich_fn=_enrich, interval=observer_interval,
            sample_sink=observation_sink,
            persist_continuous_manifest=persist_continuous_manifest,
            continuous_sample_fn=continuous_sample_fn,
        )

    def _sample(self, g, info, run_dir, phase, index, **kwargs):
        return _adaptive_wild_sample(self.owner, self.state, g, info, run_dir, phase, index,
                                     fast=self.fast, **kwargs)

    def prepare(self):
        """Construct and validate inert infrastructure before Ctrl+Z."""
        if self.prepared:
            return self
        if self.cancel():
            raise RuntimeError("Wild Encounter STOP requested during session preparation")
        self.timing["wild_session_owner_constructed_monotonic"] = time.monotonic()
        self.owner_sink(self.owner)
        self.owner.start()
        self.owner.wait_first()
        self.timing["wild_session_owner_ready_monotonic"] = time.monotonic()
        # This is a fresh, persisted Field+window/process ownership baseline.
        field = self.owner.request_observation("SESSION_PREPARE_FIELD")
        if not _field_input_ready(field):
            raise RuntimeError("Wild session preparation refused: Field/window ownership is not verified")
        self.timing["wild_session_initial_field_ready_monotonic"] = time.monotonic()
        self.controller = KeyboardController(stop=self.cancel)
        self.timing["wild_session_controller_constructed_monotonic"] = time.monotonic()
        # Focus infrastructure is host-side and emits no game key.  It moves
        # the controller's one-time device/focus settle before Ctrl+Z; every
        # later walking start still rechecks the exact active window identity.
        self.controller.begin_walking(abort=self.cancel)
        self.focus_prepared = True
        self.timing["wild_session_initial_focus_ready_monotonic"] = time.monotonic()
        self.prepared = True
        return self

    def bind_cycle(self):
        if not self.prepared or self.closed:
            raise RuntimeError("Wild session is not prepared")
        self.mode["name"] = "OVERWORLD_LIGHTWEIGHT"
        self.inspected_full["row"] = None
        self.state["fast_inspection_context"] = None

    def fresh_field_admission(self):
        """Read a current Field record; never carry Field state across inputs."""
        if self.cancel():
            raise RuntimeError("Wild Encounter STOP requested before walking admission")
        recent = self._recent_verified_field
        self._recent_verified_field = None
        if isinstance(recent, Mapping):
            row = recent.get("sample")
            observed = recent.get("monotonic")
            if (isinstance(observed, (int, float))
                    and time.monotonic() - observed <= 3.0
                    and isinstance(row, Mapping) and _field_input_ready(row)):
                return row
        row = self.owner.request_observation("PRE_WALK_FIELD")
        if not _field_input_ready(row):
            raise RuntimeError("fresh owner sample is not verified DllField overworld")
        return row

    def cache_verified_field(self, row: Mapping, observed_monotonic: float) -> None:
        """Offer the second positive post-A Field sample to the next cycle."""
        if not _field_input_ready(row):
            raise RuntimeError("FAST recent Field cache rejected an invalid sample")
        self._recent_verified_field = {"sample": row,
                                       "monotonic": observed_monotonic}

    def bind_experimental_x_field(self, row: Mapping) -> None:
        self._wild_identity.bind_experimental_x_field(row)

    def controller_context(self):
        if self.controller is None:
            raise RuntimeError("Wild controller is unavailable")
        return _WildControllerLease(self.controller)

    def finish_cycle(self, result: Mapping):
        if result.get("status") == "ESCAPE_TRANSITION_VERIFIED":
            self.observed_transition = True

    def close(self, *, complete: bool = False):
        if self.closed:
            return self.owner.live_status()
        self.closed = True
        try:
            if self.controller is not None:
                self.controller.release_all()
                self.controller.close()
            if complete and self.observed_transition:
                result = self.owner.finish("COMPLETE", observed_transition=True)
            else:
                result = self.owner.cancel("ABORTED")
            self.timing["wild_session_closed_monotonic"] = time.monotonic()
            return result
        finally:
            self.owner_sink(None)


def prepare_repeating_hunt_session(*, capture_root: str | Path, run_prefix: str,
                                   cancel: Callable[[], bool], owner_sink: Callable = lambda owner: None,
                                   startup_timing: dict | None = None,
                                   continuous: bool = False,
                                   observer_interval: float = .20,
                                   observation_sink: Callable[[Mapping], None] | None = None,
                                   persist_continuous_manifest: bool = True,
                                   continuous_sample_fn: Callable | None = None) -> WildHuntSession:
    """Prepare inert Wild infrastructure before an optional speed shortcut."""
    session = WildHuntSession(capture_root=capture_root, run_prefix=run_prefix, cancel=cancel,
                              owner_sink=owner_sink, fast=True, timing=startup_timing,
                              continuous=continuous, observer_interval=observer_interval,
                              observation_sink=observation_sink,
                              persist_continuous_manifest=persist_continuous_manifest,
                              continuous_sample_fn=continuous_sample_fn)
    try:
        return session.prepare()
    except BaseException:
        session.close(complete=False)
        raise


def _write_report(path: Path, value: Mapping):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def _review_context_matches(reviewed_plan: Mapping | None, preflight: Mapping, *, ram_only: bool = False):
    """Require an immutable RAM context before input."""
    if not isinstance(reviewed_plan, Mapping):
        return False, "reviewed proposal is missing"
    context = reviewed_plan.get("review_context")
    if not isinstance(context, Mapping):
        return False, "reviewed screenshot context is missing"
    required = ("chain", "provenance", "process")
    if any(context.get(key) is None for key in required):
        return False, "reviewed screenshot context is incomplete"
    def canonical(value):
        if isinstance(value, Mapping):
            return {key: canonical(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return tuple(canonical(item) for item in value)
        return value
    if (canonical(context.get("chain")) != canonical(preflight.get("current_chain"))
            or canonical(context.get("provenance")) != canonical(preflight.get("current_provenance"))
            or canonical(context.get("process")) != canonical(preflight.get("emulator_process_after"))):
        return False, "reviewed screenshot context changed"
    if ram_only:
        return True, "RAM context verified"
    screenshot_hash = reviewed_plan.get("screenshot_sha256")
    screenshot_path = reviewed_plan.get("screenshot_path")
    if not isinstance(screenshot_hash, str) or len(screenshot_hash) != 64:
        return False, "reviewed screenshot hash is missing"
    if not isinstance(screenshot_path, str) or not Path(screenshot_path).is_file():
        return False, "reviewed screenshot file is missing"
    try:
        actual = hashlib.sha256(Path(screenshot_path).read_bytes()).hexdigest()
    except OSError:
        return False, "reviewed screenshot cannot be read"
    if actual != screenshot_hash:
        return False, "reviewed screenshot hash changed"
    if reviewed_plan.get("preview_loaded") is not True:
        return False, "reviewed screenshot was not loaded for operator review"
    return True, "review context verified"


def run_supervised_battle_escape(*, capture_root: str | Path, run_id: str,
                                 cancel: Callable[[], bool], owner_sink: Callable = lambda owner: None,
                                 reviewed_plan: Mapping | None = None):
    """Take a fresh reviewed preflight and execute one full same-owner escape.

    This function is entered only after the GUI's single confirmation.  It
    remains fail-closed: any failed recheck produces a report and emits no
    gameplay input.
    """
    base = Path(capture_root)
    base.mkdir(parents=True, exist_ok=True)
    run = base / run_id
    if run.exists():
        raise RuntimeError(f"refusing to overwrite GUI test run {run}")
    run.mkdir()
    preflight_dir, preflight = capture_live_recheck(
        output_root=run / "fresh_preflight", ordinary_single_reviewed=False,
        menu_visible_reviewed=False, capture_screenshots=False,
    )
    # The GUI confirmation reviews the proposal screenshot, not this newly
    # captured unseen screenshot. Bind that review explicitly to the exact
    # current identity before allowing the runner to proceed.
    reviewed_identity = reviewed_plan.get("previous_identity") if isinstance(reviewed_plan, Mapping) else None
    context_matches, context_reason = _review_context_matches(reviewed_plan, preflight, ram_only=True)
    screenshot_hash = reviewed_plan.get("screenshot_sha256") if isinstance(reviewed_plan, Mapping) else None
    reviewed_context = reviewed_plan.get("review_context") if isinstance(reviewed_plan, Mapping) else {}
    if (isinstance(reviewed_identity, Mapping)
            and reviewed_identity == preflight.get("current_encounter_identity")
            and context_matches):
        preflight["review_binding"] = {
            "ordinary_single": True, "menu_visible": True,
            "screenshot": reviewed_plan.get("screenshot"),
            "screenshot_sha256": screenshot_hash,
            "review_context": dict(reviewed_context or {}),
            "identity": dict(reviewed_identity),
        }
        preflight["run_eligible"] = bool(preflight.get("current_encounter_ready"))
    if preflight.get("run_eligible") is not True:
        result = {"status": "PRECHECK_REFUSED", "gameplay_input_sent": False,
                  "preflight": str(preflight_dir), "reason": context_reason if not context_matches
                  else "fresh supervised preflight is not eligible"}
        _write_report(run / "gui_test_manifest.json", result)
        return result
    mode = {"name": "FULL_BATTLE"}
    def adaptive_escape_sample(g, info, run_dir, phase, index, **kwargs):
        if mode["name"] == "OVERWORLD_LIGHTWEIGHT":
            return sample_lightweight(g, info, run_dir, phase, index, **kwargs)
        return sample(g, info, run_dir, phase, index, fast_battle=fast, **kwargs)
    owner = GDBObservationOwner(
        run_dir=run, phase="ESCAPE_TRANSITION", sample_fn=adaptive_escape_sample, identity_fn=status,
        storage_base=base, timeout=120.0, verify_fn=verify_manifest_files,
        incremental_verify_fn=verify_sample_files, enrich_fn=_enrich,
    )
    owner_sink(owner)
    journal = DurableInputJournal(run / "input_events.jsonl")
    try:
        runner = SingleSessionSupervisedEscape(
            owner=owner, gate=SupervisedEscapeGate(preflight),
            controller_factory=lambda: KeyboardController(stop=cancel), journal=journal,
            settle_timeout=25.0, stop=cancel,
            fast=True,
            after_input=lambda button: mode.__setitem__("name", "OVERWORLD_LIGHTWEIGHT") if button == "A" else None,
        )
        result = dict(runner.run())
    finally:
        owner_sink(None)
    result.update({"preflight": str(preflight_dir), "run": run_id,
                   "input_journal": input_journal_summary(journal.path)})
    _write_report(run / "gui_test_manifest.json", result)
    return result


def run_single_encounter_generation(*, capture_root: str | Path, run_id: str,
                                    sprint: bool, direction: str, grass_confirmed: bool,
                                    cancel: Callable[[], bool], previous_identity: Mapping | None = None,
                                    owner_sink: Callable = lambda owner: None, fast: bool = False):
    """Record one confirmed grass route and stop in its first fresh battle."""
    base = Path(capture_root)
    base.mkdir(parents=True, exist_ok=True)
    run = base / run_id
    if run.exists():
        raise RuntimeError(f"refusing to overwrite GUI test run {run}")
    run.mkdir()
    mode = {"name": "OVERWORLD_LIGHTWEIGHT"}
    def adaptive_sample(g, info, run_dir, phase, index, **kwargs):
        if mode["name"] == "FULL_BATTLE":
            return sample(g, info, run_dir, phase, index, fast_battle=fast, **kwargs)
        if mode["name"] == "BATTLE_MENU_PROBE":
            return sample_menu_probe(g, info, run_dir, phase, index, fast=fast, **kwargs)
        if mode["name"] == "FAST_WALK":
            return sample_lightweight(g, info, run_dir, phase, index, fast_walk=True, **kwargs)
        return sample_lightweight(g, info, run_dir, phase, index, **kwargs)
    owner = GDBObservationOwner(
        run_dir=run, phase="ONE_ENCOUNTER_TRANSITION", sample_fn=adaptive_sample, identity_fn=status,
        storage_base=base, timeout=120.0, verify_fn=verify_manifest_files,
        incremental_verify_fn=verify_sample_files, enrich_fn=_enrich,
    )
    owner_sink(owner)
    journal = DurableInputJournal(run / "input_events.jsonl")
    try:
        runner = SingleEncounterGenerationTest(
            owner=owner, controller_factory=lambda: KeyboardController(stop=cancel), journal=journal,
            sprint=sprint, direction=direction, grass_confirmed=grass_confirmed, cancel=cancel,
            previous_identity=previous_identity, mode_switch=lambda: mode.__setitem__("name", "FULL_BATTLE"),
            menu_probe_switch=lambda: mode.__setitem__("name", "BATTLE_MENU_PROBE"),
            walking_probe_switch=lambda: mode.__setitem__("name", "FAST_WALK"),
            fast=fast,
        )
        result = dict(runner.run())
    finally:
        owner_sink(None)
    result.update({"run": run_id, "input_journal": input_journal_summary(journal.path)})
    _write_report(run / "gui_test_manifest.json", result)
    return result


def run_combined_cycle(*, capture_root: str | Path, run_id: str, sprint: bool,
                       direction: str, grass_confirmed: bool,
                       cancel: Callable[[], bool], visual_review: Callable[[Mapping], bool] | None = None,
                       previous_identity: Mapping | None = None,
                       owner_sink: Callable = lambda owner: None,
                       progress_sink: Callable[[Mapping], None] | None = None,
                       fast: bool = False,
                       startup_timing: dict | None = None,
                       controller_context_factory: Callable[[], object] | None = None,
                       persistent_session: WildHuntSession | None = None,
                       inspection_decider: Callable[[Mapping], Mapping] | None = None,
                       target_handler: Callable[[Mapping, Mapping], Mapping] | None = None,
                       walking_hold_seconds: float | None = None,
                       fast_runtime=None):
    """Run one owner-backed walk → inspect → escape → Field teardown cycle.

    The callback is invoked after the stable menu/full-battle observation and
    must represent review of that exact live menu screenshot.  A false result
    preserves the battle and finishes read-only; it never falls back to an
    unreviewed RUN decision.
    """
    cycle_started_monotonic = time.monotonic()
    base = Path(capture_root); base.mkdir(parents=True, exist_ok=True)
    run = base / run_id
    if run.exists(): raise RuntimeError(f"refusing to overwrite GUI test run {run}")
    run.mkdir(); mode = {"name": "OVERWORLD_LIGHTWEIGHT"}; inspected_full = {"row": None}
    stage_timeline = []
    walking_controller = {"value": None}
    if progress_sink is not None:
        progress_sink({"stage": "WALKING", "name": "UNKNOWN", "species": "UNKNOWN",
                       "shiny": "UNKNOWN", "encounters": 0})
    owns_owner = persistent_session is None
    if persistent_session is None:
        state = {"mode": mode, "inspected_full": inspected_full}
        owner = GDBObservationOwner(
            run_dir=run, phase="COMBINED_CYCLE",
            sample_fn=lambda g, info, run_dir, phase, index, **kwargs: _adaptive_wild_sample(
                owner, state, g, info, run_dir, phase, index, fast=fast, **kwargs),
            identity_fn=status, storage_base=base, timeout=180.0, verify_fn=verify_manifest_files,
            incremental_verify_fn=verify_sample_files, enrich_fn=_enrich)
        owner_sink(owner)
        owner_already_started = False
        initial_field = None
    else:
        persistent_session.bind_cycle()
        mode = persistent_session.mode
        inspected_full = persistent_session.inspected_full
        owner = persistent_session.owner
        owner_already_started = True
        initial_field = persistent_session.fresh_field_admission()
        startup_timing = startup_timing if startup_timing is not None else {}
        startup_timing.setdefault("gdb_owner_ready_monotonic", time.monotonic())
        startup_timing["initial_field_checks_complete_monotonic"] = time.monotonic()
    journal = DurableInputJournal(run / "input_events.jsonl")
    def finish_read_only(status="ABORTED"):
        """Finalize without allowing recorder cleanup to mask the real result."""
        if persistent_session is not None:
            # Repeating-hunt cleanup owns this persistent recorder, including
            # shiny/UNKNOWN preservation and all fail-closed exits.
            return owner.live_status()
        try:
            return owner.finish(status)
        except Exception as exc:
            live = owner.live_status()
            live = dict(live) if isinstance(live, Mapping) else {"status": status}
            live.setdefault("finalization_error", str(exc))
            return live
    def after_inspection(settled, slot, result):
        inspection_complete_at = time.monotonic()
        inspected_full["row"] = settled
        decoded = slot.get("decoded") if isinstance(slot, Mapping) else {}
        decision = inspection_decider(result) if inspection_decider is not None else None
        if isinstance(decision, Mapping):
            decision = dict(decision)
            result["five_slot_decision"] = decision
        shiny = decoded.get("shiny") if isinstance(decoded, Mapping) else None
        decision_shiny = decision.get("status") if isinstance(decision, Mapping) else None
        _mark_stage(stage_timeline, "SHINY_CLASSIFICATION_COMPLETED",
                    sample=settled.get("sample"), species=decoded.get("species"), shiny=shiny,
                    five_slot_status=decision_shiny)
        decision_complete_at = time.monotonic()
        if fast_runtime is not None:
            reads = result.get("timing", {}).get("full_pk6_reads") or ()
            first = reads[0] if len(reads) > 0 else {}
            second = reads[1] if len(reads) > 1 else {}
            result.setdefault("timing", {}).update({
                "fast_first_opponent_read_seconds": first.get("request_wall_seconds"),
                "fast_first_to_second_read_seconds": (
                    second.get("read_started_monotonic") - first.get("read_completed_monotonic")
                    if isinstance(second.get("read_started_monotonic"), (int, float))
                    and isinstance(first.get("read_completed_monotonic"), (int, float)) else None),
                "fast_second_opponent_read_seconds": second.get("request_wall_seconds"),
                "fast_second_read_to_decision_seconds": (
                    decision_complete_at - second.get("read_completed_monotonic")
                    if isinstance(second.get("read_completed_monotonic"), (int, float)) else None),
                "fast_shiny_decision_completed_monotonic": decision_complete_at,
            })
        encounter_identity = {"species": decoded.get("species"), "ec": decoded.get("ec"),
                              "pid": decoded.get("pid"),
                              "raw_sha256": slot.get("raw_sha256") if isinstance(slot, Mapping) else None}
        if progress_sink is not None:
            progress_sink({"stage": "INSPECTED", "species": decoded.get("species"),
                           "name": _species_label(decoded.get("species")),
                           "shiny": shiny if isinstance(shiny, bool) else "UNKNOWN",
                           "pokemon": dict(decoded) if isinstance(decoded, Mapping) else {},
                           "encounter_identity": encounter_identity,
                           "pokemon_found": (decision.get("inspected_new_count", 1) if isinstance(decision, Mapping) else 1),
                           "five_slot_decision": decision,
                           "completed_cycles": 0,
                           "elapsed_active_seconds": time.monotonic() - cycle_started_monotonic})
        if isinstance(decision, Mapping):
            target = decision.get("target_decision")
            if isinstance(target, Mapping) and target.get("target") is True:
                catch_result = None
                if decision.get("target_action") == "AUTO_CATCH":
                    catch_result = (target_handler(result, decision) if target_handler is not None else
                                    {"status": "AUTO_CATCH_UNAVAILABLE",
                                     "reason": "no verified live catch handler is installed",
                                     "gameplay_input_sent": False})
                    result["catch_result"] = dict(catch_result)
                    if catch_result.get("status") == "CAUGHT_VERIFIED":
                        final = finish_read_only()
                        return {"status": "CATCH_VERIFIED", "combined_status": "TARGET_CAUGHT_VERIFIED",
                                "recording": final, "catch_result": dict(catch_result),
                                "encounter_identity": encounter_identity, "pokemon": dict(decoded),
                                "inspection_count": decision.get("inspected_new_count", 0)}
                final = finish_read_only()
                shiny_target = decision.get("status") == "SHINY_FOUND"
                return {"status": "SHINY_FOUND" if shiny_target else "TARGET_FOUND",
                        "combined_status": ("FIVE_SLOT_SHINY_PRESERVED" if shiny_target
                                            else "TARGET_PRESERVED"),
                        "recording": final,
                        "reason": ((catch_result or {}).get("reason")
                                   or decision.get("reason") or "target encounter preserved"),
                        "terminal_preservation": True, "target_decision": dict(target),
                        "catch_result": dict(catch_result) if isinstance(catch_result, Mapping) else None,
                        "encounter_identity": encounter_identity, "pokemon": dict(decoded),
                        "new_shiny_count": len(decision.get("new_shiny_events") or ()),
                        "inspection_count": decision.get("inspected_new_count", 0)}
            if decision.get("status") == "SHINY_FOUND":
                final = finish_read_only()
                return {"status": "SHINY_FOUND", "combined_status": "FIVE_SLOT_SHINY_PRESERVED",
                        "recording": final, "reason": decision.get("reason"), "terminal_preservation": True,
                        "encounter_identity": encounter_identity, "pokemon": dict(decoded),
                        "new_shiny_count": len(decision.get("new_shiny_events") or ()),
                        "inspection_count": decision.get("inspected_new_count", 0)}
            if decision.get("status") != "NON_SHINY" or decision.get("escape_authorized") is not True:
                final = finish_read_only()
                return {"status": "STOPPED_UNCERTAIN", "combined_status": "FIVE_SLOT_OWNERSHIP_UNKNOWN",
                        "recording": final, "reason": decision.get("reason", "five-slot ownership is unresolved"),
                        "terminal_preservation": True, "encounter_identity": encounter_identity,
                        "pokemon": dict(decoded), "inspection_count": decision.get("inspected_new_count", 0)}
        elif shiny is not False:
            final = finish_read_only()
            # Default normal-Wild behaviour remains fail-closed.
            return {"status": "SHINY_FOUND" if shiny is True else "STOPPED_UNCERTAIN",
                    "combined_status": "SHINY_OR_UNKNOWN_PRESERVED", "recording": final,
                    "reason": "shiny encounter preserved" if shiny is True else "shiny status is UNKNOWN; battle preserved",
                    "terminal_preservation": True,
                    "encounter_identity": encounter_identity,
                    "pokemon": dict(decoded) if isinstance(decoded, Mapping) else {}}
        if visual_review is None or visual_review(result) is not True:
            final = finish_read_only()
            return {"combined_status": "VISUAL_REVIEW_REQUIRED", "recording": final,
                    "gameplay_input_sent": False}
        identity = {"species": slot["decoded"]["species"], "ec": slot["decoded"]["ec"],
                    "pid": slot["decoded"]["pid"], "checksum_valid": slot["decoded"]["checksum_valid"],
                    "shiny": False, "raw_sha256": slot["raw_sha256"]}
        menu_ready = getattr(runner, "last_menu_ready", None) or settled
        # A menu screenshot/focus probe can transiently return a diagnostic
        # "window not found" record even while the same emulator process and
        # window are present in the adjacent persisted sample. Use the latest
        # valid provenance for the immutable context; never synthesize it.
        context = menu_ready if _valid_window_provenance(menu_ready.get("session_provenance")) else settled
        chain = {key: menu_ready.get(key) for key in ("session_root", "application", "ui_owner", "action_select", "navigation_child")}
        process = context.get("emulator_process")
        reads_ok = bool(settled.get("reads")) and all(
            isinstance(row, Mapping) and row.get("persisted_verified") is True
            for row in settled.get("reads", ()))
        chain_ok = all(value not in (None, "0x0", 0) for value in chain.values())
        identity_ok = (settled.get("game_identity", {}).get("status") == GAME_IDENTITY_VERIFIED
                       and (_live_battle_signatures(menu_ready)
                            or menu_ready.get("battle_module", {}).get("status") == BATTLE_MODULE_VERIFIED))
        cursor_ok = menu_ready.get("cursor_valid") is True and menu_ready.get("navigation_index") in range(4)
        process_ok = bool(process) and _valid_window_provenance(context.get("session_provenance"))
        real_preconditions = {
            "current_encounter_identity_stable": identity_ok and cursor_ok and not settled.get("read_errors"),
            "manifest_hashes_verified": reads_ok,
            "read_errors_absent": not settled.get("read_errors"),
            "current_session_provenance_valid": process_ok,
            "capture_time_window_valid": isinstance(menu_ready.get("ended"), (int, float)),
        }
        ready = all(real_preconditions.values()) and chain_ok
        resolved_opponents = decision.get("current_opponents", []) if isinstance(decision, Mapping) else []
        resolved_multi = isinstance(decision, Mapping) and decision.get("classification") == "HORDE"
        preflight = {"current_encounter_identity": identity, "current_encounter_ready": ready,
                     "run_eligible": ready, "current_chain": chain,
                     "current_provenance": context.get("session_provenance"),
                     "emulator_process_after": process,
                     "run_preconditions": real_preconditions,
                     "resolved_current_opponents": resolved_opponents,
                     "allow_resolved_multi_opponent_escape": resolved_multi,
                     "review_binding": {"ordinary_single": not resolved_multi, "resolved_current_opponents": resolved_multi,
                                        "menu_visible": True}}
        gate = SupervisedEscapeGate(preflight)
        escaping_reported = {"value": False}
        def before_input(button):
            if not escaping_reported["value"] and progress_sink is not None:
                progress_sink({"stage": "ESCAPING", "species": identity["species"],
                               "name": _species_label(identity["species"]), "shiny": False,
                               "encounters": 1})
                escaping_reported["value"] = True
        mode["name"] = ("FAST_ESCAPE_PROBE" if fast_runtime is not None
                        else "ESCAPE_PROBE")
        # Queue the two final fresh menu requests directly. Leaving idle
        # sampling enabled here allowed several redundant expensive probes to
        # get ahead of PRE_BURST before the pause acknowledgement.
        owner.set_continuous_sampling(False)
        sequence_factory = (controller_context_factory if (walking_controller["value"] is not None
                                                            and controller_context_factory is not None)
                            else lambda: (walking_controller["value"] or KeyboardController(stop=cancel)))
        sequence = SingleSessionSupervisedEscape(
            owner=owner, gate=gate,
            controller_factory=sequence_factory, journal=journal,
            stop=cancel, owner_already_started=True,
            keep_owner_open=not owns_owner,
            fast=fast,
            fast_burst=fast,
            stage_timeline=stage_timeline,
            before_input=before_input,
            after_input=lambda button: mode.__setitem__("name", "POST_A_RECOVERY_PROBE") if button == "A" else None,
            post_a_menu_ready=_same_ready_battle_menu_pair,
            post_a_observer=(fast_runtime.wait_post_a if fast_runtime is not None else None))
        report = sequence.run()
        # A delivered A is never replayed blindly.  The historical twelfth
        # cycle kept exact live DllBattle/application/UI evidence after the
        # post-A Field deadline.  Only in that narrow case we first ask the
        # same owner whether Field has appeared, then require a fresh full
        # same-encounter/menu admission before at most two live-menu-derived
        # retries.
        recovery_attempts = []
        if (report.get("status") in {"INPUT_SENT_RESULT_UNKNOWN", "RUN_REJECTED_MENU_READY"}
                and report.get("input_status") == "KEY_RELEASED"
                and not cancel()):
            recovery_status_report = report
            for retry_number in range(2, MAX_ESCAPE_ATTEMPTS + 1):
                fast_menu_pair = None
                early_menu = recovery_status_report.get("status") == "RUN_REJECTED_MENU_READY"
                if early_menu:
                    fast_menu_pair = (fast_runtime.rejected_menu_pair()
                                      if fast_runtime is not None else None)
                    # The just-captured two-menu pair proves battle is still
                    # live. Skipping redundant Field reads is safe here; the
                    # upcoming two full samples must still re-establish every
                    # current opponent before any retry input.
                    field_state = {"skipped_after_verified_menu_return": True,
                                   "menu_samples": ([fast_menu_pair["first"].get("sample"),
                                                     fast_menu_pair["second"].get("sample")]
                                                    if isinstance(fast_menu_pair, Mapping) else
                                                    report.get("post_a_battle_menu_ready_samples", []))}
                else:
                    mode["name"] = ("FAST_FIELD_CONFIRMATION" if fast_runtime is not None
                                    else "OVERWORLD_LIGHTWEIGHT")
                    field_first = owner.request_observation("ESCAPE_RECOVERY_FIELD_FIRST", screenshot=False)
                    field_second = owner.request_observation("ESCAPE_RECOVERY_FIELD_SECOND", screenshot=False)
                    field_state = {"first_sample": field_first.get("sample"),
                                   "second_sample": field_second.get("sample"),
                                   "first_positive": settled_overworld(field_first),
                                   "second_positive": settled_overworld(field_second)}
                if (not early_menu and field_state["first_positive"] and field_state["second_positive"]):
                    report["status"] = "ESCAPE_TRANSITION_VERIFIED"
                    report["recovery"] = {"outcome": "FIELD_CONFIRMED_AFTER_INITIAL_TIMEOUT",
                                          "attempts": recovery_attempts, "field": field_state}
                    break
                # One positive Field record is enough to prohibit a second A,
                # but not enough to authorize resumed walking.
                if (not early_menu and (field_state["first_positive"] or field_state["second_positive"])):
                    report["recovery"] = {"outcome": "FIELD_TRANSITION_UNCERTAIN_NO_RETRY",
                                          "attempts": recovery_attempts, "field": field_state}
                    report["error"] = "Field evidence appeared after A but did not satisfy two-positive confirmation"
                    break
                if fast_runtime is not None and not early_menu:
                    # The compact watcher may fail before classifying the
                    # outcome. Resolve battle versus Field with compact,
                    # authoritative reads rather than falling back to the
                    # multi-second generic sampler.
                    mode["name"] = "FAST_BATTLE_MENU_PROBE"
                    returned_first = owner.request_observation(
                        "ESCAPE_RECOVERY_RETURNED_MENU_FIRST", screenshot=False)
                    returned_second = owner.request_observation(
                        "ESCAPE_RECOVERY_RETURNED_MENU_SECOND", screenshot=False)
                    if not _same_ready_battle_menu_pair(returned_first, returned_second):
                        report["recovery"] = {"outcome": "RECOVERY_STATE_UNRESOLVED_NO_RETRY",
                                              "attempts": recovery_attempts, "field": field_state}
                        report["error"] = "post-A state was neither verified Field nor a stable returned menu"
                        break
                    fast_menu_pair = {"first": returned_first, "second": returned_second,
                                      "verified_monotonic": time.monotonic(),
                                      "saw_intervening_unready": False}
                if fast_runtime is not None:
                    # Recovery still takes two independent live five-slot
                    # observations, but it does not need the generic full
                    # state sampler. Bind the slot-only reads to the already
                    # authoritative returned-menu context.
                    recovery_context = (fast_menu_pair.get("second")
                                        if isinstance(fast_menu_pair, Mapping) else None)
                    if not isinstance(recovery_context, Mapping):
                        report["recovery"] = {"outcome": "RECOVERY_MENU_CONTEXT_UNAVAILABLE",
                                              "attempts": recovery_attempts, "field": field_state}
                        report["error"] = "authoritative returned-menu context was unavailable; no retry sent"
                        break
                    fast_runtime.session.state["fast_inspection_context"] = dict(recovery_context)
                    mode["name"] = "FAST_POKEMON_INSPECTION"
                else:
                    mode["name"] = "FULL_BATTLE"
                full_first = owner.request_observation("ESCAPE_RECOVERY_FULL_FIRST", screenshot=False)
                full_second = owner.request_observation("ESCAPE_RECOVERY_FULL_SECOND", screenshot=False)
                first_slot = _valid_slot0(full_first)
                second_slot = _valid_slot0(full_second)
                # A rejected RUN can update mutable encrypted PK6 bytes and
                # its checksum even though this is still the same battle
                # resident. Preserve the original digest, but require a new
                # digest to be independently stable across both recovery
                # reads alongside immutable EC/PID/species and every live
                # battle/provenance chain field.
                recovery_raw = second_slot.get("raw_sha256") if second_slot is not None else None
                same_chain = all(full_first.get(field) == full_second.get(field) for field in
                                 ("session_root", "application", "ui_owner", "action_select", "navigation_child"))
                same_provenance = (full_first.get("session_provenance") == full_second.get("session_provenance")
                                   and full_first.get("emulator_process") == full_second.get("emulator_process"))
                stable_same = (first_slot is not None and second_slot is not None
                               and _battle_sample(full_first) and _battle_sample(full_second)
                               and first_slot.get("raw_sha256") == recovery_raw
                               and isinstance(recovery_raw, str) and len(recovery_raw) == 64
                               and first_slot.get("decoded", {}).get("species") == identity["species"]
                               and second_slot.get("decoded", {}).get("species") == identity["species"]
                               and first_slot.get("decoded", {}).get("ec") == identity["ec"]
                               and second_slot.get("decoded", {}).get("ec") == identity["ec"]
                               and first_slot.get("decoded", {}).get("pid") == identity["pid"]
                               and second_slot.get("decoded", {}).get("pid") == identity["pid"]
                               and first_slot.get("decoded", {}).get("shiny") is False
                               and second_slot.get("decoded", {}).get("shiny") is False
                               and same_chain and same_provenance)
                # Recheck every resolved Horde opponent, not merely slot 0,
                # before admitting a recovery attempt.
                recovery_opponents_stable = _recovery_all_current_opponents_stable(
                    full_first, full_second, resolved_opponents, multi=resolved_multi)
                stable_same = stable_same and recovery_opponents_stable
                attempt = {"attempt": retry_number, "field": field_state,
                           "full_samples": [full_first.get("sample"), full_second.get("sample")],
                           "same_non_shiny_encounter": stable_same,
                           "all_current_opponents_stable": recovery_opponents_stable,
                           "original_raw_sha256": identity["raw_sha256"],
                           "recovery_raw_sha256": recovery_raw,
                           "raw_sha256_changed_after_a": recovery_raw != identity["raw_sha256"]}
                if not stable_same or cancel():
                    attempt["outcome"] = "RECOVERY_BATTLE_IDENTITY_UNCERTAIN"
                    recovery_attempts.append(attempt)
                    report["recovery"] = {"outcome": attempt["outcome"], "attempts": recovery_attempts}
                    report["error"] = "same non-shiny battle was not independently re-established after A"
                    break
                inspected_full["row"] = full_second
                if fast_runtime is not None:
                    # The post-A pair already established the live cursor.
                    # SingleSessionSupervisedEscape will still take its own
                    # two fresh FAST_ESCAPE_PROBE samples immediately before
                    # the no-read burst, so another duplicate pair here only
                    # adds latency and no safety evidence.
                    menu_first = fast_menu_pair["first"]
                    menu_second = fast_menu_pair["second"]
                    mode["name"] = "FAST_ESCAPE_PROBE"
                else:
                    mode["name"] = "ESCAPE_PROBE"
                    menu_first = owner.request_observation("ESCAPE_RECOVERY_MENU_FIRST", screenshot=False)
                    menu_second = owner.request_observation("ESCAPE_RECOVERY_MENU_SECOND", screenshot=False)
                menu_ready = (_battle_menu_ready(menu_first) and _battle_menu_ready(menu_second)
                              and menu_first.get("navigation_index") == menu_second.get("navigation_index")
                              and _stable_inspection_matches_fresh_menu(full_second, menu_first)[0]
                              and _stable_inspection_matches_fresh_menu(full_second, menu_second)[0])
                index = menu_second.get("navigation_index") if menu_ready else None
                plan = _escape_plan_from_live_cursor(index) if isinstance(index, int) else None
                attempt.update({"menu_samples": [menu_first.get("sample"), menu_second.get("sample")],
                                "menu_ready": menu_ready, "cursor_index": index, "plan": plan})
                if not menu_ready or plan is None or cancel():
                    attempt["outcome"] = "RECOVERY_MENU_NOT_READY"
                    recovery_attempts.append(attempt)
                    report["recovery"] = {"outcome": attempt["outcome"], "attempts": recovery_attempts}
                    report["error"] = "same battle did not return to a verified command menu; no retry sent"
                    break
                recovery_preflight = dict(preflight)
                recovery_identity = dict(identity)
                recovery_identity["raw_sha256"] = recovery_raw
                recovery_preflight["current_encounter_identity"] = recovery_identity
                # A refused Run can alter encrypted raw bytes. Bind the retry
                # to the two-read stable recovery evidence, retaining immutable
                # PID/EC/species for all resolved opponents.
                if resolved_multi:
                    recovery_preflight["resolved_current_opponents"] = [
                        {**row, "raw_sha256": full_second["slots"][index].get("raw_sha256")}
                        for index, row in enumerate(resolved_opponents)]
                recovery_gate = SupervisedEscapeGate(recovery_preflight)
                retry_sequence = SingleSessionSupervisedEscape(
                    owner=owner, gate=recovery_gate, controller_factory=sequence_factory, journal=journal,
                    stop=cancel, owner_already_started=True, keep_owner_open=not owns_owner,
                    fast=fast, fast_burst=fast, stage_timeline=stage_timeline,
                    before_input=before_input,
                    after_input=lambda button: mode.__setitem__("name", "POST_A_RECOVERY_PROBE") if button == "A" else None,
                    post_a_menu_ready=_same_ready_battle_menu_pair,
                    post_a_observer=(fast_runtime.wait_post_a if fast_runtime is not None else None),
                    escape_plan=plan, initial_cursor_index=index)
                retry_report = retry_sequence.run()
                attempt["escape"] = retry_report
                attempt["outcome"] = retry_report.get("status")
                recovery_attempts.append(attempt)
                if retry_report.get("status") == "ESCAPE_TRANSITION_VERIFIED":
                    report["status"] = "ESCAPE_TRANSITION_VERIFIED"
                    report["recovery"] = {"outcome": "RECOVERY_ESCAPE_TRANSITION_VERIFIED",
                                          "attempts": recovery_attempts}
                    # The recovery A is the decisive teardown timing.
                    for key in ("a_released_monotonic", "field_teardown_seconds",
                                "a_to_first_positive_field_seconds", "a_to_second_positive_field_seconds",
                                "settled_overworld_samples"):
                        if key in retry_report:
                            report[key] = retry_report[key]
                    break
                if retry_report.get("input_status") != "KEY_RELEASED" or cancel():
                    report["recovery"] = {"outcome": "RECOVERY_INPUT_OR_STOP_UNCERTAIN",
                                          "attempts": recovery_attempts}
                    report["error"] = retry_report.get("error", "recovery input outcome is uncertain")
                    break
                recovery_status_report = retry_report
            else:
                report["recovery"] = {"outcome": f"ESCAPE_FAILED_AFTER_{MAX_ESCAPE_ATTEMPTS}_ATTEMPTS",
                                      "attempts": recovery_attempts}
                report["error"] = f"ESCAPE_FAILED_AFTER_{MAX_ESCAPE_ATTEMPTS}_ATTEMPTS"
        observed_transition = report.get("status") == "ESCAPE_TRANSITION_VERIFIED"
        if persistent_session is not None:
            # The enclosing bounded hunt owns recorder finalization.  Keep the
            # same selected connection ready for the next verified Field walk.
            persistent_session.finish_cycle(report)
            final = owner.live_status()
        else:
            final = (owner.finish("COMPLETE", observed_transition=True)
                     if observed_transition else finish_read_only())
        if observed_transition and progress_sink is not None:
            progress_sink({"stage": "OVERWORLD", "species": identity["species"],
                           "name": _species_label(identity["species"]), "shiny": False,
                           "pokemon_found": 1, "completed_cycles": 1,
                           "elapsed_active_seconds": time.monotonic() - cycle_started_monotonic})
        outcome = report.get("status")
        return {"status": outcome if observed_transition else "STOPPED_UNCERTAIN",
                "reason": None if observed_transition else report.get("error", outcome),
                "combined_status": outcome, "escape": report, "recording": final,
                "escape_timing": {"sampling_pause_seconds": report.get("sampling_pause_seconds"),
                                   "down_right_a_seconds": report.get("burst_seconds"),
                                   "a_to_verified_field_seconds": report.get("field_teardown_seconds"),
                                   "field_teardown_seconds": report.get("field_teardown_seconds"),
                                   "a_to_first_positive_field_seconds": report.get("a_to_first_positive_field_seconds"),
                                   "a_to_second_positive_field_seconds": report.get("a_to_second_positive_field_seconds"),
                                   "inspection_to_final_preflight_seconds": (
                                       None if report.get("final_preflight_admitted_monotonic") is None
                                       else report["final_preflight_admitted_monotonic"] - inspection_complete_at),
                                   "inspection_to_first_down_seconds": (
                                       None if report.get("first_down_monotonic") is None
                                       else report["first_down_monotonic"] - inspection_complete_at)}}
    try:
        runner = SingleEncounterGenerationTest(
            owner=owner,
            controller_factory=(controller_context_factory or (lambda: KeyboardController(stop=cancel))), journal=journal,
            sprint=sprint, direction=direction, grass_confirmed=grass_confirmed, cancel=cancel,
            previous_identity=previous_identity, mode_switch=lambda: mode.__setitem__("name", "FULL_BATTLE"),
            menu_probe_switch=lambda: mode.__setitem__("name", "BATTLE_MENU_PROBE"),
            walking_probe_switch=lambda: mode.__setitem__(
                "name", "FAST_BACKGROUND_WALK" if fast_runtime is not None else "FAST_WALK"),
            fast=fast,
            after_inspection=after_inspection,
            controller_sink=lambda value: walking_controller.__setitem__("value", value),
            startup_timing=startup_timing,
            stage_timeline=stage_timeline,
            owner_already_started=owner_already_started,
            initial_field=initial_field,
            keep_owner_open=not owns_owner,
            prepared_walking_focus=(persistent_session.focus_prepared if persistent_session is not None else False),
            walking_hold_seconds=walking_hold_seconds,
            fast_runtime=fast_runtime)
        cycle_started = time.monotonic()
        result = dict(runner.run())
        result["cycle_elapsed_seconds"] = time.monotonic() - cycle_started
        result.setdefault("timing", {})["cycle_elapsed_seconds"] = result["cycle_elapsed_seconds"]
        if isinstance(result.get("escape_timing"), Mapping):
            result.setdefault("timing", {}).update(result["escape_timing"])
        if fast_runtime is not None:
            timing = result.setdefault("timing", {})
            detected = timing.get("encounter_transition_detected_monotonic")
            decision_at = timing.get("fast_shiny_decision_completed_monotonic")
            first_down = (result.get("escape") or {}).get("first_down_monotonic")
            timing["fast_battle_detected_to_decision_seconds"] = (
                decision_at - detected if isinstance(decision_at, (int, float))
                and isinstance(detected, (int, float)) else None)
            timing["fast_decision_to_first_run_input_seconds"] = (
                first_down - decision_at if isinstance(first_down, (int, float))
                and isinstance(decision_at, (int, float)) else None)
        result.setdefault("timing", {})["owner_observation_breakdown"] = _owner_timing_summary(owner.samples)
        result.setdefault("timing", {})["state_timeline"] = _stage_deltas(stage_timeline)
        if persistent_session is not None:
            result["timing"].update({
                "owner_creation_count": 1,
                "controller_creation_count": 1,
                "persistent_session_run": persistent_session.run.name,
            })
        if fast_runtime is not None:
            result["fast_movement_input"] = fast_runtime.movement_summary()
    finally:
        if owns_owner:
            owner_sink(None)
    result.update({"run": run_id, "input_journal": input_journal_summary(journal.path)})
    _write_report(run / "combined_cycle_manifest.json", result)
    return result


def run_repeating_hunt(*, capture_root: str | Path, run_prefix: str, sprint: bool,
                       direction: str, cancel: Callable[[], bool], max_encounters: int | None = 3,
                       continuous: bool = False,
                       horde_conservative: bool = False,
                       inspection_decider: Callable[[Mapping], Mapping] | None = None,
                       target_handler: Callable[[Mapping, Mapping], Mapping] | None = None,
                       owner_sink: Callable = lambda owner: None,
                       progress_sink: Callable[[Mapping], None] | None = None,
                       startup_timing: dict | None = None,
                       persistent_session: WildHuntSession | None = None,
                       walking_hold_seconds: float | None = None,
                       fast_runtime=None):
    """Run the proven cycle coordinator until its bounded or terminal outcome.

    ``continuous=True`` deliberately has no encounter or elapsed-time limit.
    It ends only on confirmed shiny, STOP, or a fail-closed error. The three
    cycle diagnostic keeps its existing ``max_encounters=3`` contract.
    """
    if continuous and max_encounters is not None:
        raise ValueError("continuous Wild hunt cannot have an encounter limit")
    started = time.time()
    started_monotonic = time.monotonic()
    completed = found = shinies = 0
    records: list[Mapping] = []
    retained_limit = 128 if continuous else None
    archived_records = 0
    previous_field_verified = None
    shared = {"controller": None}
    last_cycle: Mapping = {}
    last_pokemon: Mapping | None = None
    terminal_status = None
    root = Path(capture_root)
    root.mkdir(parents=True, exist_ok=True)
    stats_path = root / f"{run_prefix}_hunt_stats.json"

    def session_stats():
        if persistent_session is None:
            return {}
        run = getattr(persistent_session, "run", None)
        timing = getattr(persistent_session, "timing", {})
        return {"owner_creation_count": 1, "controller_creation_count": 1,
                "persistent_session_run": getattr(run, "name", None),
                "session_timing": dict(timing) if isinstance(timing, Mapping) else {}}

    def result_snapshot(status: str, *, reason=None, timing=None, input_journal=None):
        elapsed = time.time() - started
        return {"status": status, "reason": reason, "encounters": completed,
                "completed_cycles": completed, "pokemon_found": found,
                "shinies_found": shinies, "records": list(records),
                "records_retained": len(records), "archived_cycle_count": archived_records,
                "elapsed_seconds": elapsed, "last_cycle": last_cycle,
                "slot0": last_cycle.get("slot0") if isinstance(last_cycle, Mapping) else None,
                "pokemon": last_pokemon, "shiny": (last_pokemon or {}).get("shiny"),
                "timing": timing if isinstance(timing, Mapping) else (
                    last_cycle.get("timing") if isinstance(last_cycle, Mapping) else None),
                "input_journal": input_journal if isinstance(input_journal, Mapping) else (
                    last_cycle.get("input_journal", {}) if isinstance(last_cycle, Mapping) else {}),
                "continuous": continuous, **session_stats()}

    def persist_stats(status: str, *, reason=None):
        # A short atomic rollup survives a long run without retaining all
        # records in memory. Immutable per-cycle evidence remains in each
        # cycle directory; a write failure raises and safely stops the hunt.
        snapshot = result_snapshot(status, reason=reason)
        temporary = stats_path.with_name(stats_path.name + ".tmp")
        try:
            temporary.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n")
            temporary.replace(stats_path)
        except OSError as exc:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise RuntimeError("Wild hunt statistics persistence failed: " + str(exc)) from exc

    def wild_controller_context():
        if shared["controller"] is None:
            shared["controller"] = KeyboardController(stop=cancel)
        return _WildControllerLease(shared["controller"])

    number = 1
    try:
        while continuous or (max_encounters is not None and number <= max_encounters):
            if cancel():
                terminal_status = "USER_STOPPED"
                return result_snapshot(terminal_status, reason="Wild Encounter STOP requested")
            inspection_counted = False

            def review(result):
                if not (isinstance(result, Mapping) and result.get("shiny") is False and not cancel()):
                    return False
                if inspection_decider is not None:
                    decision = result.get("five_slot_decision")
                    return bool(isinstance(decision, Mapping) and decision.get("escape_authorized") is True)
                if not horde_conservative:
                    return True
                # The lab has no independently verified active-opponent mask.
                # Reuse the existing bounded ordinary-single evidence only
                # when each extra resident record is explicitly decoded as
                # invalid/corrupt retained data. A valid or unreadable extra
                # record can be a current opponent, so preserves battle.
                slots = result.get("all_slots") or ()
                if len(slots) != 5:
                    return False
                for slot in slots[1:]:
                    decoded = slot.get("decoded") if isinstance(slot, Mapping) else None
                    if not (isinstance(decoded, Mapping)
                            and (decoded.get("error") or decoded.get("checksum_valid") is False)):
                        return False
                return True

            def progress(event):
                nonlocal found, inspection_counted, last_pokemon
                item = dict(event or {})
                if item.get("stage") == "INSPECTED" and not inspection_counted:
                    identity = item.get("encounter_identity")
                    # Counting is lifecycle-scoped, never globally deduped by
                    # PK6 identity: a later legitimate encounter can match an
                    # earlier EC/PID/hash only by extraordinary coincidence.
                    if isinstance(identity, Mapping) and all(identity.get(field) is not None
                                                                 for field in ("species", "ec", "pid", "raw_sha256")):
                        increment = item.get("pokemon_found")
                        increment = increment if isinstance(increment, int) and increment > 0 else 1
                        found += increment
                        inspection_counted = True
                        pokemon = item.get("pokemon")
                        if isinstance(pokemon, Mapping):
                            last_pokemon = dict(pokemon)
                        else:
                            last_pokemon = {"species": identity.get("species"),
                                            "ec": identity.get("ec"), "pid": identity.get("pid"),
                                            "shiny": item.get("shiny")}
                        persist_stats("RUNNING")
                item["pokemon_found"] = found
                item["completed_cycles"] = completed
                item["shinies_found"] = shinies
                item["encounters"] = completed  # completed-cycle compatibility field
                item["encounter_number"] = number
                item["elapsed_active_seconds"] = time.monotonic() - started_monotonic
                if progress_sink is not None:
                    progress_sink(item)

            cycle_startup_timing = startup_timing if number == 1 and startup_timing is not None else {}
            if isinstance(previous_field_verified, (int, float)):
                cycle_startup_timing["previous_field_verified_monotonic"] = previous_field_verified
                cycle_startup_timing["next_cycle_coordinator_started_monotonic"] = time.monotonic()
            result = run_combined_cycle(
                capture_root=capture_root, run_id=f"{run_prefix}_{number:03d}",
                sprint=sprint, direction=direction, grass_confirmed=True, cancel=cancel,
                visual_review=review, owner_sink=owner_sink,
                progress_sink=progress, fast=True, startup_timing=cycle_startup_timing,
                controller_context_factory=(persistent_session.controller_context if persistent_session is not None
                                            else wild_controller_context),
                persistent_session=persistent_session, inspection_decider=inspection_decider,
                target_handler=target_handler,
                walking_hold_seconds=walking_hold_seconds,
                fast_runtime=fast_runtime)
            last_cycle = result
            records.append(result)
            if retained_limit is not None and len(records) > retained_limit:
                del records[:len(records) - retained_limit]
                archived_records += 1

            status = result.get("status")
            slot = result.get("slot0") if isinstance(result.get("slot0"), Mapping) else {}
            decoded = slot.get("decoded") if isinstance(slot.get("decoded"), Mapping) else {}
            if isinstance(decoded, Mapping) and inspection_counted and last_pokemon is None:
                last_pokemon = dict(decoded)

            if status == "SHINY_FOUND":
                shiny_increment = result.get("new_shiny_count")
                shinies += shiny_increment if isinstance(shiny_increment, int) and shiny_increment > 0 else 1
                terminal_status = "SHINY_FOUND"
                if progress_sink is not None:
                    progress_sink({"stage": "SHINY_FOUND", "pokemon_found": found,
                                   "completed_cycles": completed, "shinies_found": shinies,
                                   "pokemon": last_pokemon or dict(decoded),
                                   "species": (last_pokemon or decoded).get("species"),
                                   "name": _species_label((last_pokemon or decoded).get("species")), "shiny": True,
                                   "encounter_number": number,
                                   "elapsed_active_seconds": time.monotonic() - started_monotonic})
                persist_stats(terminal_status, reason=result.get("reason"))
                return result_snapshot(terminal_status, reason=result.get("reason"),
                                       timing=result.get("timing"), input_journal=result.get("input_journal"))
            if status != "ESCAPE_TRANSITION_VERIFIED":
                terminal_status = "USER_STOPPED" if cancel() else status or "STOPPED_UNCERTAIN"
                persist_stats(terminal_status, reason=result.get("reason"))
                return result_snapshot(terminal_status, reason=result.get("reason"),
                                       timing=result.get("timing"), input_journal=result.get("input_journal"))

            completed += 1
            escape = result.get("escape")
            previous_field_verified = (escape.get("field_verified_monotonic")
                                       if isinstance(escape, Mapping) else None)
            if progress_sink is not None:
                progress_sink({"stage": "OVERWORLD", "encounters": completed,
                               "completed_cycles": completed, "pokemon_found": found,
                               "shinies_found": shinies, "pokemon": last_pokemon,
                               "shiny": False, "encounter_number": number,
                               "elapsed_active_seconds": time.monotonic() - started_monotonic,
                               "timing": result.get("timing")})
            persist_stats("RUNNING")
            number += 1

        terminal_status = "BOUNDED_COMPLETE"
        persist_stats(terminal_status)
        return result_snapshot(terminal_status)
    except BaseException as exc:
        terminal_status = "USER_STOPPED" if cancel() else "STOPPED_UNCERTAIN"
        try:
            persist_stats(terminal_status, reason=str(exc))
        except RuntimeError:
            pass
        return result_snapshot(terminal_status, reason=str(exc))
    finally:
        if persistent_session is not None:
            persistent_session.close(complete=(terminal_status in {"BOUNDED_COMPLETE", "SHINY_FOUND"}
                                               and bool(getattr(persistent_session, "observed_transition", completed))))
        else:
            controller = shared["controller"]
            if controller is not None:
                controller.release_all()
                controller.close()


def _field_sample(sample: Mapping) -> bool:
    """Accept only a complete, read-successful Field sample.

    A NULL application is normal outside battle, but a failed pointer read is
    not.  The sampler records that distinction in ``read_errors``.
    """
    if sample.get("game_identity", {}).get("status") != GAME_IDENTITY_VERIFIED:
        return False
    profile = sample.get("identity", {}).get("profile")
    # Pokémon X 1.5 is admitted only as an explicitly experimental walk
    # profile.  Its DllField fingerprints and battle-root mapping have not
    # been established, so applying the verified Y addresses would reject
    # every harmless null-battle state before movement begins.  This narrow
    # admission still requires a stable executable identity, a persisted
    # successful read, no read errors, and no live battle/UI pointers.
    experimental_x_null_field = profile == "XY_X_1.5"

    # Loader events can be stale or malformed across a long-running CRO
    # sequence. Exact current DllField bytes at both independently traced
    # code points are stronger Field evidence than that diagnostic classifier.
    # Do not accept MODULE_STATE_UNKNOWN by itself.
    points = sample.get("battle_module", {}).get("points", ())
    live_field = len(points) >= 2 and all(row.get("field_match") is True for row in points[:2])
    if (not experimental_x_null_field
            and sample.get("battle_module", {}).get("status") != BATTLE_MODULE_UNLOADED_OR_REPLACED
            and not live_field):
        return False
    root = _number(sample.get("session_root"))
    if root is None:
        return False
    if sample.get("read_errors"):
        return False
    reads = sample.get("reads")
    root_reads = [row for row in reads or () if isinstance(row, Mapping) and row.get("name") == "root_global"]
    if not root_reads or not all(row.get("persisted_verified") is True for row in root_reads):
        return False
    # A successfully read NULL application is the expected overworld case.
    # Any non-NULL application must have yielded a readable header/object.
    app = sample.get("application")
    if root == 0 and app not in (None, "0x0", 0):
        return False
    if app not in (None, "0x0", 0):
        if sample.get("application_readable") is not True:
            return False
        if not any(isinstance(row, Mapping) and row.get("name") == "battle_application_header"
                   and row.get("persisted_verified") is True for row in reads or ()):
            return False
    return all(sample.get(field) in (None, "0x0", 0) for field in
               ("application", "ui_owner", "action_select", "navigation_child"))


def _battle_transition_candidate(sample: Mapping) -> bool:
    """Recognize a candidate transition without calling it a battle yet."""
    if sample.get("game_identity", {}).get("status") != GAME_IDENTITY_VERIFIED:
        return False
    if sample.get("read_errors"):
        return False
    points = sample.get("battle_module", {}).get("points", ())
    return (sample.get("battle_module", {}).get("status") != BATTLE_MODULE_UNLOADED_OR_REPLACED
            and len(points) >= 2 and all(row.get("battle_match") is True for row in points[:2]))


def _live_battle_signatures(sample: Mapping) -> bool:
    points = sample.get("battle_module", {}).get("points", ())
    return len(points) >= 2 and all(row.get("battle_match") is True for row in points[:2])


def _battle_menu_ready(sample: Mapping) -> bool:
    """Live settled-menu gate; loader-log disagreement is diagnostic only."""
    if sample.get("game_identity", {}).get("status") != GAME_IDENTITY_VERIFIED:
        return False
    if sample.get("read_errors") or not _live_battle_signatures(sample):
        return False
    if not all(_number(sample.get(field)) not in (None, 0) for field in
               ("application", "ui_owner", "action_select", "navigation_child")):
        return False
    action = _number(sample.get("action_select"))
    secondary = _number(sample.get("action_select_secondary"))
    owner_7c = _number(sample.get("owner_action_7c"))
    owner_88 = _number(sample.get("owner_action_88"))
    if not action or secondary != action or owner_7c != action or owner_88 != action:
        return False
    reader_chain = sample.get("cursor_chain")
    if reader_chain:
        expected_chain = {"root": _number(sample.get("session_root")),
                          "application": _number(sample.get("application")),
                          "ui_owner": _number(sample.get("ui_owner")),
                          "action_select": action,
                          "navigation_child": _number(sample.get("navigation_child"))}
        if reader_chain != expected_chain:
            return False
    return (sample.get("cursor_valid") is True
            and sample.get("navigation_index") in range(4)
            and isinstance(sample.get("navigation_previous"), int))


def _battle_sample(sample: Mapping) -> bool:
    reads = sample.get("reads") or ()
    return (sample.get("game_identity", {}).get("status") == GAME_IDENTITY_VERIFIED
            and (sample.get("battle_module", {}).get("status") == BATTLE_MODULE_VERIFIED
                 or _live_battle_signatures(sample))
            and not sample.get("read_errors")
            and bool(reads) and all(row.get("persisted_verified") is True for row in reads if isinstance(row, Mapping))
            and bool(_number(sample.get("session_root")))
            and all(sample.get(field) not in (None, "0x0") for field in
                    ("application", "ui_owner", "action_select", "navigation_child")))


def _valid_slot0(sample: Mapping, *, require_explicit_shiny: bool = True):
    try:
        slot = sample["slots"][0]
        decoded = slot["decoded"]
        digest = slot.get("raw_sha256")
        if (decoded.get("checksum_valid") is not True
                or not isinstance(decoded.get("species"), int) or decoded.get("species", 0) <= 0
                or not isinstance(decoded.get("ec"), int)
                or not isinstance(decoded.get("pid"), int)
                or not isinstance(digest, str) or len(digest) != 64
                or any(ch not in "0123456789abcdef" for ch in digest.lower())):
            return None
        if require_explicit_shiny and not isinstance(decoded.get("shiny"), bool):
            return None
        return slot
    except (IndexError, KeyError, TypeError):
        return None


def _same_ready_battle_menu_pair(first: Mapping, second: Mapping) -> bool:
    """Require the returned post-A menu to be one fresh, stable live context."""
    return (_battle_menu_ready(first) and _battle_menu_ready(second)
            and first.get("navigation_index") == second.get("navigation_index")
            and all(first.get(key) == second.get(key) for key in
                    ("session_root", "application", "ui_owner", "action_select", "navigation_child",
                     "session_provenance", "emulator_process")))


def _recovery_all_current_opponents_stable(first: Mapping, second: Mapping,
                                            expected: list[Mapping], *, multi: bool) -> bool:
    """Re-establish every resolved current opponent before a recovery retry."""
    if not (_battle_sample(first) and _battle_sample(second)):
        return False
    if any(first.get(field) != second.get(field) for field in
           ("session_root", "application", "ui_owner", "action_select", "navigation_child",
            "session_provenance", "emulator_process")):
        return False
    if not isinstance(expected, list) or not expected:
        return False
    if multi and len(expected) != 5:
        return False
    expected_by_slot = {row.get("slot"): row for row in expected if isinstance(row, Mapping)}
    if multi and set(expected_by_slot) != set(range(5)):
        return False
    slots_first, slots_second = first.get("slots") or (), second.get("slots") or ()
    indexes = range(5) if multi else (0,)
    for index in indexes:
        if index >= len(slots_first) or index >= len(slots_second):
            return False
        one, two = slots_first[index], slots_second[index]
        left = one.get("decoded") if isinstance(one, Mapping) else None
        right = two.get("decoded") if isinstance(two, Mapping) else None
        wanted = expected_by_slot.get(index)
        pokemon = wanted.get("pokemon") if isinstance(wanted, Mapping) else None
        if not all(isinstance(row, Mapping) for row in (left, right, pokemon)):
            return False
        if (left.get("checksum_valid") is not True or right.get("checksum_valid") is not True
                or left.get("shiny") is not False or right.get("shiny") is not False
                or one.get("raw_sha256") != two.get("raw_sha256")):
            return False
        if any(left.get(key) != right.get(key) or left.get(key) != pokemon.get(key)
               for key in ("species", "ec", "pid")):
            return False
    return True


def _escape_plan_from_live_cursor(index: int) -> tuple[str, ...] | None:
    """Return only the known command-menu route to RUN for a live cursor.

    This is used solely after a prior A was sent and fresh evidence proves the
    same battle has returned to its command menu.  It deliberately derives the
    route from the observed index rather than replaying DOWN/RIGHT/A.
    """
    return {
        0: ("DOWN", "RIGHT", "A"),   # FIGHT -> BAG -> RUN
        1: ("RIGHT", "A"),           # BAG -> RUN
        2: ("RIGHT", "A"),           # POKEMON -> RUN
        3: ("A",),                    # RUN is already selected
    }.get(index)


def _slot_observation(slot: Mapping | None) -> Mapping:
    """Classify one captured opposing slot without treating decode failure as empty."""
    if not isinstance(slot, Mapping):
        return {"status": "UNRESOLVED", "reason": "slot record missing"}
    decoded = slot.get("decoded")
    if not isinstance(decoded, Mapping):
        return {"status": "UNRESOLVED", "reason": "decoder returned no record"}
    if decoded.get("error") or decoded.get("checksum_valid") is False:
        return {"status": "INVALID_RETAINED_OR_CORRUPT", "reason": decoded.get("error", "checksum invalid")}
    if _valid_slot0({"slots": [slot]}) is None:
        return {"status": "UNRESOLVED", "reason": "required PK6 fields are incomplete"}
    return {"status": "VALID_POKEMON", "species": decoded["species"],
            "ec": decoded["ec"], "pid": decoded["pid"], "shiny": decoded["shiny"],
            "raw_sha256": slot["raw_sha256"]}


class SingleEncounterGenerationTest:
    """One bounded grass route; it stops at the first independently stable battle.

    It never selects RUN. ``grass_confirmed`` is an explicit operator review
    of the fresh screen because a RAM grass-position observer is still not
    established for Y 1.5.
    """

    def __init__(self, *, owner, controller_factory, journal, sprint: bool,
                 direction: str, grass_confirmed: bool, cancel: Callable[[], bool],
                 previous_identity: Mapping | None = None,
                 menu_probe_switch: Callable[[], None] = lambda: None,
                 walking_probe_switch: Callable[[], None] = lambda: None,
                 mode_switch: Callable[[], None] = lambda: None,
                 after_inspection: Callable[[Mapping, Mapping, Mapping], Mapping | None] | None = None,
                 controller_sink: Callable[[object | None], None] = lambda value: None,
                 max_cycles: int | None = None, settle_timeout: float = 20.0, fast: bool = False,
                 startup_timing: dict | None = None, stage_timeline: list | None = None,
                 owner_already_started: bool = False, initial_field: Mapping | None = None,
                 keep_owner_open: bool = False, prepared_walking_focus: bool = False,
                 walking_hold_seconds: float | None = None,
                 fast_runtime=None):
        self.owner = owner
        self.controller_factory = controller_factory
        self.journal = journal
        self.sprint = sprint
        self.direction = direction
        self.grass_confirmed = grass_confirmed
        self.cancel = cancel
        self.previous_identity = previous_identity
        self.menu_probe_switch = menu_probe_switch
        self.walking_probe_switch = walking_probe_switch
        self.mode_switch = mode_switch
        self.after_inspection = after_inspection
        self.controller_sink = controller_sink
        self.max_cycles = max_cycles
        self.settle_timeout = settle_timeout
        self.fast = fast
        self.stable_battle_observations = ()
        self.last_menu_ready = None
        self.full_read_timing = []
        self.explicit_waits = []
        self.startup_timing = startup_timing if startup_timing is not None else {}
        self.stage_timeline = stage_timeline if stage_timeline is not None else []
        self.owner_already_started = owner_already_started
        self.initial_field = initial_field
        self.keep_owner_open = keep_owner_open
        self.prepared_walking_focus = prepared_walking_focus
        self.fast_runtime = fast_runtime
        # The established fast pulse remains the default.  Wild's
        # Unthrottled profile may supply a separately benchmarked hold without
        # changing ordinary-speed callers or the shared controller.
        self.walking_hold_seconds = (float(walking_hold_seconds)
                                     if walking_hold_seconds is not None else (.06 if fast else .10))
        if not .02 <= self.walking_hold_seconds <= .2:
            raise ValueError("walking hold must be 20–200 ms")

    def _mark_stage(self, stage: str, **details) -> float:
        return _mark_stage(self.stage_timeline, stage, **details)

    def _wait(self, seconds: float, reason: str) -> None:
        started = time.monotonic()
        time.sleep(seconds)
        self.explicit_waits.append({"reason": reason, "requested_seconds": seconds,
                                    "actual_seconds": time.monotonic() - started})

    def _fresh(self, label: str, screenshot: bool = False):
        if self.cancel():
            raise RuntimeError("Wild Encounter STOP requested")
        if self.fast_runtime is not None:
            if label.startswith("WALK_TRANSITION_"):
                return self.fast_runtime.walking_observation()
            if label == BATTLE_MENU_READY:
                return self.fast_runtime.next_menu_observation(timeout=self.settle_timeout)
            if label == "FIELD_EXIT_OR_UNRESOLVED":
                return self.fast_runtime.next_state_observation(timeout=self.settle_timeout)
        # Walking transition samples retain their immutable raw reads but defer
        # the expensive rolling owner-manifest rewrite until the next persisted
        # admission/final audit. Other phases keep the original persistence
        # contract. A small fallback keeps synthetic owners compatible.
        persist_manifest = not label.startswith("WALK_TRANSITION_")
        try:
            return self.owner.request_observation(label, screenshot=screenshot,
                                                  persist_manifest=persist_manifest)
        except TypeError as exc:
            if "persist_manifest" not in str(exc):
                raise
            return self.owner.request_observation(label, screenshot=screenshot)

    @staticmethod
    def _menu_context(sample: Mapping):
        return (
            sample.get("game_identity", {}).get("status"),
            tuple(sample.get("battle_module", {}).get("points", ())[0:2]),
            sample.get("session_root"), sample.get("application"), sample.get("ui_owner"),
            sample.get("action_select"), sample.get("action_select_secondary"),
            sample.get("owner_action_7c"), sample.get("owner_action_88"),
            sample.get("navigation_child"), sample.get("navigation_index"),
            sample.get("navigation_previous"), sample.get("session_provenance"),
            sample.get("emulator_process"), sample.get("cursor_chain"),
        )

    def _await_first_battle(self):
        deadline = time.monotonic() + self.settle_timeout
        previous = None
        while time.monotonic() < deadline:
            observed_at = time.monotonic()
            read_started = observed_at
            row = self._fresh("POST_MOVEMENT_BATTLE", screenshot=False)
            read_completed = time.monotonic()
            slot = _valid_slot0(row, require_explicit_shiny=False)
            previous_hash = self.previous_identity.get("raw_sha256") if isinstance(self.previous_identity, Mapping) else None
            if _battle_sample(row) and slot and (previous_hash is None or slot.get("raw_sha256") != previous_hash):
                if not any(item.get("stage") == "POKEMON_RAM_VALID" for item in self.stage_timeline):
                    self._mark_stage("POKEMON_RAM_VALID", sample=row.get("sample"),
                                     species=slot.get("decoded", {}).get("species"),
                                     raw_sha256=slot.get("raw_sha256"))
                self.full_read_timing.append({"sample": row.get("sample"), "observed_monotonic": observed_at,
                                              "read_started_monotonic": read_started,
                                              "read_completed_monotonic": read_completed,
                                              "request_wall_seconds": read_completed - read_started,
                                              "observation_seconds": row.get("observation_seconds"),
                                              "observation_mode": row.get("observation_mode"),
                                              "timing": dict(row.get("timing") or {})})
                identity = (slot.get("raw_sha256"), slot.get("decoded", {}).get("ec"),
                            slot.get("decoded", {}).get("pid"), row.get("application"), row.get("ui_owner"),
                            row.get("action_select"), row.get("navigation_child"))
                if previous is not None and previous[0] == identity:
                    # Return the newest observation; both records remain in
                    # the owner's immutable manifest and are exposed here as
                    # evidence for the stability decision.
                    self.stable_battle_observations = (previous[1], row)
                    return row, slot
                previous = (identity, row, slot)
            else:
                previous = None
            # Sequential owner requests are independently persisted reads; a
            # fast run needs no blind gap before the second PK6 confirmation.
            if not self.fast:
                self._wait(.25, "full PK6: await another stable observation")
        raise RuntimeError("first battle did not produce two stable fresh PK6 observations")

    def _await_transition_grace(self):
        """Resolve a Field-exit gap without issuing another movement pulse."""
        deadline = time.monotonic() + self.settle_timeout
        stable_field = None
        self.transition_grace_samples = []
        while time.monotonic() < deadline:
            row = self._fresh("FIELD_EXIT_OR_UNRESOLVED", screenshot=False)
            self.transition_grace_samples.append(row)
            if row.get("game_identity", {}).get("status") != GAME_IDENTITY_VERIFIED:
                raise RuntimeError("FIELD_EXIT_OR_UNRESOLVED: game identity changed")
            if _battle_transition_candidate(row):
                return "CREDIBLE_BATTLE", row
            if _field_sample(row):
                context = (row.get("session_root"), row.get("application"),
                           row.get("battle_module", {}).get("status"))
                if stable_field == context:
                    return "VERIFIED_FIELD", row
                stable_field = context
            else:
                stable_field = None
            if self.fast_runtime is None:
                self._wait(.02 if self.fast else .25,
                           "Field-exit grace: await another state observation")
        last = self.transition_grace_samples[-1] if self.transition_grace_samples else {}
        module = last.get("battle_module", {}) if isinstance(last, Mapping) else {}
        raise RuntimeError("FIELD_EXIT_OR_UNRESOLVED timed out: " +
                           str(module.get("reason", "no valid Field or battle evidence")))

    def run(self):
        if not self.grass_confirmed:
            return {"status": "PRECHECK_REFUSED", "reason": "fresh grass screenshot was not confirmed",
                    "gameplay_input_sent": False}
        owner_started = False
        cycle_started_monotonic = time.monotonic()
        walking_started = None
        try:
            self.startup_timing.setdefault("wild_coordinator_started_monotonic", time.monotonic())
            owner_started = not self.owner_already_started
            if self.owner_already_started:
                first = self.initial_field or self._fresh("PRE_WALK_FIELD", screenshot=False)
            else:
                self.startup_timing["gdb_owner_start_requested_monotonic"] = time.monotonic()
                self.owner.start()
                first = self.owner.wait_first()
                self.startup_timing["gdb_owner_ready_monotonic"] = time.monotonic()
            if not _field_sample(first):
                return {"status": "PRECHECK_REFUSED", "reason": "fresh owner sample is not verified DllField overworld",
                        "gameplay_input_sent": False}
            self.startup_timing["initial_field_checks_complete_monotonic"] = time.monotonic()
            self._mark_stage("OVERWORLD_CONTROL_CONFIRMED", sample=first.get("sample"))
            self.walking_probe_switch()
            # Requests below are the sole minimal walking observations.  Keep
            # the persistent connection but avoid duplicate idle captures.
            toggle_continuous = getattr(self.owner, "set_continuous_sampling", None)
            if callable(toggle_continuous):
                toggle_continuous(self.fast_runtime is not None)
            walking_started = time.monotonic()
            movements = []
            pulse_seconds = []
            pulse_records = []
            lightweight_seconds = []
            inter_pulse_seconds = []
            inter_pulse_gap_records = []
            keydown_intervals = []
            last_release = None
            last_pressed = None
            last_observation_timing = None
            entered_battle = False
            first_live_battle_at = None
            with self.controller_factory() as controller:
                self.controller_sink(controller)
                begin_walking = getattr(controller, "begin_walking", None)
                if callable(begin_walking):
                    if self.prepared_walking_focus:
                        # The persistent Wild session focused before Ctrl+Z.
                        # Recheck that exact live window without another
                        # activate-and-sleep cycle; any focus change refuses
                        # movement before its first keydown.
                        # Ctrl+Z can leave the toolkit window active for the
                        # first cycle. Reacquire only that exact transient
                        # focus loss before any directional key; a new Field
                        # read then prevents stale-session movement.
                        refocused_field = _reacquire_prepared_walking_focus(
                            controller,
                            lambda: self._fresh("PRE_WALK_FIELD_REFOCUS", screenshot=False),
                            self.cancel)
                        if refocused_field is not None:
                            self._mark_stage("WILD_FOCUS_REACQUIRED", sample=refocused_field.get("sample"))
                    else:
                        begin_walking(abort=self.cancel)
                self.startup_timing["controller_focus_ready_monotonic"] = time.monotonic()
                if self.sprint:
                    controller.hold("B", abort=self.cancel, journal=self.journal,
                                    walking_session=callable(begin_walking))
                if self.fast_runtime is not None:
                    self.fast_runtime.begin_cycle(controller, journal_path=self.journal.path)
                # Route patterns repeat continuously. The bounded GDB-owner
                # deadline, STOP, verified Field/battle transitions, and
                # input/state failures remain the guardrails; one-step routes
                # must not end merely because one LEFT/RIGHT pair completed.
                pattern_cycles = 0
                while self.max_cycles is None or pattern_cycles < self.max_cycles:
                    for button in pattern(self.direction):
                        # The initial Field sample is the expensive identity
                        # gate.  While walking, use one lightweight transition
                        # read between pulses; no PK6/full-menu work occurs.
                        pulse_started = time.monotonic()
                        self._mark_stage("MOVEMENT_COMMAND_ISSUED", button=button,
                                         pulse=len(movements) + 1)
                        if self.fast_runtime is not None:
                            event = self.fast_runtime.press(controller, button)
                        else:
                            event = controller.press(button, hold=self.walking_hold_seconds,
                                                     abort=self.cancel, journal=self.journal,
                                                     preserve_held=self.sprint,
                                                     walking_session=callable(begin_walking))
                        skipped_fast = bool(isinstance(event, Mapping)
                                            and event.get("skipped_before_keydown"))
                        if not skipped_fast:
                            pulse_seconds.append(time.monotonic() - pulse_started)
                            pulse_records.append(event if isinstance(event, Mapping) else {})
                            self._mark_stage("MOVEMENT_INPUT_ACKNOWLEDGED", button=button,
                                             pulse=len(movements) + 1,
                                             released_monotonic=(event.get("released_monotonic")
                                                                 if isinstance(event, Mapping) else None))
                        if not skipped_fast and "first_walking_keydown_monotonic" not in self.startup_timing:
                            pressed = event.get("pressed_monotonic") if isinstance(event, Mapping) else None
                            self.startup_timing["first_walking_keydown_monotonic"] = (
                                pressed if isinstance(pressed, (int, float)) else time.monotonic())
                        if last_release is not None:
                            pressed = event.get("pressed_monotonic") if isinstance(event, Mapping) else None
                            if isinstance(pressed, (int, float)):
                                gap = pressed - last_release
                                inter_pulse_seconds.append(gap)
                                record = {"release_to_next_keydown_seconds": gap,
                                          "previous_release_monotonic": last_release,
                                          "next_keydown_monotonic": pressed,
                                          "next_focus_seconds": event.get("focus_seconds") if isinstance(event, Mapping) else None}
                                if isinstance(last_observation_timing, Mapping):
                                    record["previous_observation_seconds"] = last_observation_timing.get("owner_total_seconds", last_observation_timing.get("owner_sample_seconds"))
                                    record["previous_gdb_read_seconds"] = last_observation_timing.get("gdb_read_seconds")
                                    record["previous_decode_seconds"] = last_observation_timing.get("decode_seconds")
                                    record["previous_manifest_persistence_seconds"] = last_observation_timing.get("owner_manifest_persistence_seconds")
                                inter_pulse_gap_records.append(record)
                        pressed = event.get("pressed_monotonic") if isinstance(event, Mapping) else None
                        if isinstance(last_pressed, (int, float)) and isinstance(pressed, (int, float)):
                            keydown_intervals.append(pressed - last_pressed)
                        if isinstance(pressed, (int, float)):
                            last_pressed = pressed
                        if not skipped_fast:
                            last_release = event.get("released_monotonic") if isinstance(event, Mapping) else None
                            movements.append(button)
                        transition_detected = None
                        observation_started = time.monotonic()
                        after = self._fresh(f"WALK_TRANSITION_{button}", screenshot=False)
                        observation_finished = time.monotonic()
                        observation_timing = dict(after.get("timing") or {}) if isinstance(after, Mapping) else {}
                        observation_timing.setdefault("host_request_seconds", observation_finished - observation_started)
                        last_observation_timing = observation_timing
                        if isinstance(after.get("observation_seconds"), (int, float)):
                            lightweight_seconds.append(after["observation_seconds"])
                        tier1_state = (self.fast_runtime.walking_state(after)
                                       if self.fast_runtime is not None else None)
                        field_observed = (_field_sample(after)
                                          if tier1_state is None else tier1_state == "FIELD")
                        battle_observed = (_battle_transition_candidate(after)
                                           if tier1_state is None else tier1_state == "POSSIBLE_BATTLE")
                        if not battle_observed and not field_observed:
                            # A short/empty module response can occur while
                            # Azahar swaps Field for Battle. Stop movement at
                            # once, then observe read-only until the state is
                            # actually resolved.
                            transition_detected = time.monotonic()
                            controller.release_all()
                            if callable(toggle_continuous):
                                toggle_continuous(True)
                            transition_state, resolved = self._await_transition_grace()
                            if transition_state == "VERIFIED_FIELD":
                                if self.fast_runtime is not None:
                                    self.fast_runtime.resume_walking_watch()
                                elif callable(toggle_continuous):
                                    toggle_continuous(False)
                                if self.sprint:
                                    controller.hold("B", abort=self.cancel, journal=self.journal,
                                                    walking_session=callable(begin_walking))
                                continue
                            after = resolved
                            tier1_state = None
                            battle_observed = _battle_transition_candidate(after)
                        if battle_observed:
                            if first_live_battle_at is None:
                                first_live_battle_at = time.monotonic()
                            if transition_detected is None:
                                transition_detected = time.monotonic()
                            self._mark_stage("ENCOUNTER_TRANSITION_DETECTED", sample=after.get("sample"),
                                             button=button)
                            controller.release_all()
                            if callable(toggle_continuous):
                                toggle_continuous(True)
                            entered_battle = True
                            # Switch immediately to the bounded menu probe.
                            # It reads only code/application/UI/ActionSelect
                            # state; PK6 remains deferred until menu ready.
                            self.menu_probe_switch()
                            if self.fast_runtime is not None:
                                self.fast_runtime.begin_menu_wait()
                            transition_deadline = time.monotonic() + self.settle_timeout
                            ready = None
                            menu_previous = None
                            first_menu_ready_at = None
                            second_menu_ready_at = None
                            while time.monotonic() < transition_deadline:
                                candidate = self._fresh(BATTLE_MENU_READY, screenshot=False)
                                if _field_sample(candidate):
                                    raise RuntimeError("TRANSITION_NOT_CONFIRMED: returned to Field")
                                if _battle_menu_ready(candidate):
                                    if first_menu_ready_at is None:
                                        first_menu_ready_at = time.monotonic()
                                    if (self.fast_runtime is not None
                                            and candidate.get("fast_compact_ready_verified") is True):
                                        # The compact watcher independently
                                        # validated this exact chain/cursor;
                                        # this persisted full menu sample then
                                        # matched every pointer. Inspection is
                                        # read-only, while escape retains its
                                        # separate fresh two-probe admission.
                                        second_menu_ready_at = time.monotonic()
                                        ready = candidate
                                        break
                                    context = self._menu_context(candidate)
                                    if menu_previous is not None and menu_previous[0] == context:
                                        second_menu_ready_at = time.monotonic()
                                        # These are already two fresh,
                                        # immutable, matching menu-probe
                                        # observations. The former third
                                        # "screened" read was only a legacy
                                        # screenshot-context guard; Wild is
                                        # RAM-only and the third pointer walk
                                        # delayed PK6 inspection without
                                        # adding independent evidence.
                                        ready = candidate
                                        break
                                    menu_previous = (context, candidate)
                                else:
                                    menu_previous = None
                                # The completed GDB request already yields to
                                # the emulator. A short fast-mode backoff
                                # prevents a busy loop without adding a
                                # material blind settle period.
                                if self.fast_runtime is None:
                                    self._wait(.02 if self.fast else .25,
                                               "battle menu: await another stable menu observation")
                            if ready is None:
                                raise RuntimeError("BATTLE_TRANSITION_CANDIDATE did not reconcile to verified DllBattle")
                            self.last_menu_ready = ready
                            menu_ready_at = time.monotonic()
                            self._mark_stage("BATTLE_STATE_CONFIRMED", sample=ready.get("sample"),
                                             cursor=ready.get("navigation_index"))
                            # A ready ActionSelect menu is the settle signal.
                            # The loader log is retained in the sample for
                            # diagnostics but is not a stronger gate than the
                            # live code/application/UI evidence.
                            if ready.get("battle_module", {}).get("status") != BATTLE_MODULE_VERIFIED:
                                ready["loader_disagreement"] = True
                            # Only now enable the full PK6 reader.
                            if self.fast_runtime is not None and callable(toggle_continuous):
                                toggle_continuous(False)
                            if self.fast_runtime is not None:
                                self.fast_runtime.begin_inspection(ready)
                            else:
                                self.mode_switch()
                            settled, slot = self._await_first_battle()
                            inspected_at = time.monotonic()
                            self._mark_stage("POKEMON_STABLE", sample=settled.get("sample"),
                                             species=slot.get("decoded", {}).get("species"),
                                             raw_sha256=slot.get("raw_sha256"))
                            slots = settled.get("slots") or []
                            slot_by_index = {row.get("slot"): row for row in slots if isinstance(row, Mapping)}
                            stable_evidence = [
                                {"sample": item.get("sample"), "application": item.get("application"),
                                 "ui_owner": item.get("ui_owner"), "raw_sha256": item.get("slots", [{}])[0].get("raw_sha256")}
                                for item in self.stable_battle_observations
                            ]
                            result = {"status": "FIRST_ENCOUNTER_INSPECTED", "gameplay_input_sent": True,
                                      "movements": movements, "pulse_seconds": pulse_seconds, "slot0": slot,
                                      "shiny": slot["decoded"]["shiny"], "sample": settled.get("sample"),
                                      "screenshot": None,
                                      "screenshot_sha256": None,
                                      "all_slots": slots,
                                      "slot_observations": {str(i): _slot_observation(slot_by_index.get(i)) for i in range(5)},
                                      "stable_battle_observations": stable_evidence}
                            # Horde lab consumes these two independently
                            # persisted full five-slot observations. The
                            # normal project does not import this copied file.
                            result["stable_full_slot_observations"] = [
                                {"sample": item.get("sample"), "slots": item.get("slots", [])}
                                for item in self.stable_battle_observations
                            ]
                            result["timing"] = {
                                "cycle_started_monotonic": cycle_started_monotonic,
                                "first_walking_keydown_monotonic": (pulse_records[0].get("pressed_monotonic")
                                                                      if pulse_records else None),
                                "encounter_transition_detected_monotonic": transition_detected,
                                "inspection_completed_monotonic": inspected_at,
                                "walking_seconds": None if walking_started is None else transition_detected - walking_started,
                                "pulse_count": len(pulse_seconds),
                                "average_pulse_seconds": (sum(pulse_seconds) / len(pulse_seconds)) if pulse_seconds else None,
                                "battle_transition_seconds": menu_ready_at - transition_detected,
                                "inspection_seconds": inspected_at - menu_ready_at,
                                "first_live_battle_seconds": (None if first_live_battle_at is None else first_live_battle_at - walking_started),
                                "first_menu_ready_seconds": (None if first_menu_ready_at is None else first_menu_ready_at - transition_detected),
                                "second_menu_ready_seconds": (None if second_menu_ready_at is None else second_menu_ready_at - transition_detected),
                                "full_pk6_reads": list(self.full_read_timing),
                                "walking_focus_seconds": sum(item.get("focus_seconds") or 0 for item in pulse_records),
                                "walking_key_hold_seconds": sum((item.get("released_monotonic") or 0) - (item.get("pressed_monotonic") or 0) for item in pulse_records),
                                "walking_hold_seconds": self.walking_hold_seconds,
                                "lightweight_observation_seconds": sum(lightweight_seconds),
                                "inter_pulse_seconds": sum(inter_pulse_seconds),
                                "inter_pulse_gap_seconds": list(inter_pulse_seconds),
                                "inter_pulse_gap_stats": _pulse_gap_stats(inter_pulse_seconds),
                                "keydown_interval_seconds": list(keydown_intervals),
                                "keydown_interval_stats": _pulse_gap_stats(keydown_intervals),
                                "inter_pulse_gap_breakdown": inter_pulse_gap_records,
                                "explicit_waits": list(self.explicit_waits),
                                "explicit_wait_seconds": sum(item["actual_seconds"] for item in self.explicit_waits),
                            }
                            if self.fast_runtime is not None:
                                result["timing"]["fast_observer"] = self.fast_runtime.publisher.metrics()
                                result["timing"].update(self.fast_runtime.cycle_timing())
                            timing = result["timing"]
                            timing["startup_timing"] = dict(self.startup_timing)
                            def startup_elapsed(start, end):
                                first = self.startup_timing.get(start)
                                second = self.startup_timing.get(end)
                                return (second - first if isinstance(first, (int, float))
                                        and isinstance(second, (int, float)) else None)
                            timing["start_request_to_speed_entry_seconds"] = startup_elapsed(
                                "wild_start_requested_monotonic", "speed_control_entry_started_monotonic")
                            timing["ctrl_z_release_to_coordinator_start_seconds"] = startup_elapsed(
                                "ctrl_z_release_acknowledged_monotonic", "wild_coordinator_started_monotonic")
                            timing["coordinator_start_to_owner_ready_seconds"] = startup_elapsed(
                                "wild_coordinator_started_monotonic", "gdb_owner_ready_monotonic")
                            timing["owner_ready_to_field_checks_seconds"] = startup_elapsed(
                                "gdb_owner_ready_monotonic", "initial_field_checks_complete_monotonic")
                            timing["field_checks_to_controller_ready_seconds"] = startup_elapsed(
                                "initial_field_checks_complete_monotonic", "controller_focus_ready_monotonic")
                            timing["controller_ready_to_first_walking_keydown_seconds"] = startup_elapsed(
                                "controller_focus_ready_monotonic", "first_walking_keydown_monotonic")
                            release = self.startup_timing.get("ctrl_z_release_acknowledged_monotonic")
                            first_walk = self.startup_timing.get("first_walking_keydown_monotonic")
                            if isinstance(release, (int, float)) and isinstance(first_walk, (int, float)):
                                timing["ctrl_z_release_to_first_walking_keydown_seconds"] = first_walk - release
                            prior_field = self.startup_timing.get("previous_field_verified_monotonic")
                            if isinstance(prior_field, (int, float)) and isinstance(first_walk, (int, float)):
                                timing["verified_field_to_next_walking_keydown_seconds"] = first_walk - prior_field
                            first_keydown = timing.get("first_walking_keydown_monotonic")
                            timing["start_to_first_walking_keydown_seconds"] = (
                                first_keydown - cycle_started_monotonic
                                if isinstance(first_keydown, (int, float)) else None)
                            request_started = self.startup_timing.get("wild_start_requested_monotonic")
                            if isinstance(request_started, (int, float)) and isinstance(first_keydown, (int, float)):
                                timing["start_request_to_first_walking_keydown_seconds"] = first_keydown - request_started
                            timing["walking_to_encounter_seconds"] = timing.get("walking_seconds")
                            timing["encounter_to_inspection_seconds"] = (
                                inspected_at - transition_detected
                                if isinstance(transition_detected, (int, float)) else None)
                            if self.after_inspection is not None:
                                # Once the two persisted PK6 records are
                                # stable, pending idle full-battle samples can
                                # only delay final admission. Fresh probe reads
                                # remain available through the same owner.
                                if callable(toggle_continuous):
                                    toggle_continuous(False)
                                combined = self.after_inspection(settled, slot, result)
                                if isinstance(combined, Mapping):
                                    result.update(combined)
                                    return result
                            final_recording = self.owner.finish("COMPLETE", observed_transition=True)
                            result["recording"] = final_recording
                            if final_recording.get("status") != "COMPLETE":
                                raise RuntimeError("recorder final status is not COMPLETE")
                            return result
                        # FAST Tier-1 records intentionally contain only the
                        # two module signatures.  ``field_observed`` above is
                        # the authoritative result for that compact trigger;
                        # reapplying the full Field predicate here rejects a
                        # valid Tier-1 FIELD solely because ownership/window
                        # fields are absent.  Full Field admission already
                        # occurred before walking and remains required again
                        # at consequential handoffs.
                        if not field_observed:
                            raise RuntimeError("state is neither verified Field nor credible DllBattle transition")
                    pattern_cycles += 1
                raise RuntimeError("movement limit reached before an encounter")
        except BaseException as exc:
            durable_input = input_journal_summary(self.journal.path)
            fast_input = (self.fast_runtime.movement_summary()
                          if self.fast_runtime is not None else {})
            return {"status": "STOPPED_UNCERTAIN", "reason": str(exc), "movements": locals().get("movements", []),
                    "entered_battle": locals().get("entered_battle", False),
                    "pulse_seconds": locals().get("pulse_seconds", []),
                    "gameplay_input_sent": bool(durable_input["keydown_attempted"]
                                                or fast_input.get("keydown_attempted")),
                    "fast_movement_input": fast_input}
        finally:
            if self.fast_runtime is not None:
                self.fast_runtime.close_cycle()
            self.controller_sink(None)
            # Preserve INVALID_TIMEOUT/INVALID_INTERRUPTED_ERROR.  Cleanup must
            # never rewrite a fatal recorder result as ordinary ABORTED.
            if owner_started and not self.keep_owner_open and not self.owner.done.is_set():
                if self.owner.final_status in {"INVALID_TIMEOUT", "INVALID_INTERRUPTED_ERROR"}:
                    self.owner.stop_event.set()
                    if self.owner.thread is not None:
                        self.owner.thread.join(timeout=10)
                else:
                    self.owner.cancel("ABORTED")
