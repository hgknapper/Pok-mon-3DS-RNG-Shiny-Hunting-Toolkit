"""Bounded, sequence-aware move-learning observation state machine.

This module deliberately does not read RAM or send input.  A live adapter must
provide a freshly validated process/child observation and (when an action is
requested) an independently verified cursor position.  The captured Bulbasaur
route reuses the same UI object for more than one visible prompt, so the route
position is part of the identity.
"""

from dataclasses import dataclass, field


def observe_dynamic(read, stage, cursor=None):
    """Build one observation from the existing dynamic process resolver.

    This is an adapter only: ``stage`` must come from a positively identified
    or supervised screen label. It never treats the shared vtable as text
    identification and never authorizes input by itself.
    """
    from .research.xy_registration_negative_control import resolve_process, u32

    chain, _context, _manager, _handle = resolve_process(read)
    process = chain["process"]
    process_raw = read(process, 0x40)
    child = u32(process_raw, 0x34)
    if not (0x08000000 <= child < 0x09000000 and child % 4 == 0):
        raise ValueError("move-learning child +0x34 is invalid")
    child_raw = read(child, 0x1C4)
    fields = tuple(u32(child_raw, off) for off in (0x08C, 0x094, 0x0A0, 0x138, 0x144, 0x1C0))
    return MoveLearningObservation(
        stage=stage,
        process=process,
        process_vtable=u32(read(process, 4)),
        child=child,
        child_vtable=u32(child_raw),
        fields=fields,
        fresh=True,
        cursor=cursor,
        provenance={"chain": {k: hex(v) for k, v in chain.items()}, "child_offset": "+0x34"},
    )


UNKNOWN = "UNKNOWN"

STAGES = (
    "OUTSIDE",
    "MOVE_LEARNING_INTRO",
    "FOUR_MOVES_INFORMATION_DIALOGUE",
    "SHOULD_DELETE_MOVE_CHOICE",
    "KEEP_OLD_MOVES_CONFIRMED",
    "GIVE_UP_LEARNING_PROMPT",
    "MOVE_LEARNING_COMPLETE",
)

_NEXT = {
    "OUTSIDE": {"MOVE_LEARNING_INTRO"},
    "MOVE_LEARNING_INTRO": {"FOUR_MOVES_INFORMATION_DIALOGUE"},
    "FOUR_MOVES_INFORMATION_DIALOGUE": {"SHOULD_DELETE_MOVE_CHOICE"},
    "SHOULD_DELETE_MOVE_CHOICE": {"KEEP_OLD_MOVES_CONFIRMED"},
    "KEEP_OLD_MOVES_CONFIRMED": {"GIVE_UP_LEARNING_PROMPT"},
    "GIVE_UP_LEARNING_PROMPT": {"MOVE_LEARNING_COMPLETE"},
}


@dataclass(frozen=True)
class MoveLearningObservation:
    """One already-validated sample supplied by the GDB adapter.

    ``signature`` is intentionally a small provenance record rather than a
    guessed text ID.  ``cursor`` may be ``None``; no action is then authorized.
    ``fresh`` must be false for cached/stale samples.
    """

    stage: str
    process: int
    process_vtable: int
    child: int
    child_vtable: int
    fields: tuple
    fresh: bool = True
    cursor: str | None = None
    provenance: dict = field(default_factory=dict)

    def valid_entry(self):
        return (
            self.fresh
            and self.process % 4 == 0
            and self.child % 4 == 0
            and self.process_vtable == 0x00783DD0
            and self.child_vtable == 0x0059BAE8
            and len(self.fields) == 6
            and all(isinstance(v, int) and 0 <= v <= 0xFFFFFFFF for v in self.fields)
        )


class MoveLearningStateMachine:
    """Fail-closed route tracker for the observed four-move path.

    Stage labels are supplied by an independently validated dialogue/menu
    observer during this research phase.  This prevents identical RAM objects
    at SHOULD_DELETE_MOVE_CHOICE and GIVE_UP_LEARNING_PROMPT from being
    confused.  A supervised adapter may record a manual label, but it must not
    silently turn an unexpected label into an input authorization.
    """

    def __init__(self):
        self.stage = "OUTSIDE"
        self.history = []
        self.error = None
        self._actions = set()

    @property
    def stopped(self):
        return self.error is not None

    def observe(self, observation: MoveLearningObservation):
        if self.stopped:
            return False
        if observation.stage not in STAGES or not observation.valid_entry():
            return self._fail("MOVE_LEARNING_OBSERVATION_INVALID")
        if observation.stage == self.stage:
            self.history.append(observation)
            return True
        if observation.stage not in _NEXT.get(self.stage, set()):
            return self._fail("MOVE_LEARNING_SEQUENCE_MISMATCH")
        self.stage = observation.stage
        self.history.append(observation)
        return True

    def _fail(self, code):
        self.error = code
        return False

    def action_authorization(self, observation: MoveLearningObservation):
        """Return ``A`` only for a verified cursor and once per route step.

        Directional navigation is intentionally not automated until a cursor
        reader is validated.  The live adapter can ask the operator to move to
        the named option, then provide ``KEEP_OLD`` or ``YES`` from that reader.
        """
        if self.stopped or observation.stage != self.stage or not observation.valid_entry():
            return None
        expected = {
            "SHOULD_DELETE_MOVE_CHOICE": "KEEP_OLD",
            "GIVE_UP_LEARNING_PROMPT": "YES",
        }.get(self.stage)
        if expected is None or observation.cursor != expected:
            return None
        if self.stage in self._actions:
            return None
        return "A"

    def record_action(self, action, accepted, next_observation=None):
        """Record one guarded action and require the expected next stage."""
        if self.stopped or action != "A" or not accepted:
            return self._fail("MOVE_LEARNING_ACTION_FAILED")
        if self.stage == "SHOULD_DELETE_MOVE_CHOICE":
            expected = "KEEP_OLD_MOVES_CONFIRMED"
        elif self.stage == "GIVE_UP_LEARNING_PROMPT":
            expected = "MOVE_LEARNING_COMPLETE"
        else:
            return self._fail("MOVE_LEARNING_ACTION_UNAUTHORIZED")
        self._actions.add(self.stage)
        if next_observation is None:
            return self._fail("MOVE_LEARNING_TRANSITION_UNOBSERVED")
        if next_observation.stage != expected or not self.observe(next_observation):
            return self._fail("MOVE_LEARNING_TRANSITION_MISMATCH")
        return True

    def result(self):
        return {
            "state": self.stage if not self.stopped else UNKNOWN,
            "error": self.error,
            "history": [o.stage for o in self.history],
            "actions": sorted(self._actions),
        }

    def handoff_ready(self):
        """Whether the caller may return to the normal post-capture handler."""
        return not self.stopped and self.stage == "MOVE_LEARNING_COMPLETE"

# Pokémon Y Europe 1.5 live move-learning route, captured 2026-10-06.
# These classify a bounded, validated UI-owner snapshot. They deliberately do
# not authorize input: the caller must also require the matching EXPH owner,
# a fresh stable pair, and the expected route position.
XY_Y15_MOVE_MENU_VTABLE = 0x007845B4


def classify_xy_y15_live_move_stage(*, runtime_message_id=None, message_kind,
                                     application_cursor=None, ui_state,
                                     menu_vtable=None,
                                     selected_row_index=None):
    """Classify the observed four-move route by UI topology, never by EXPH ID.

    ``runtime_message_id`` and ``application_cursor`` remain diagnostics for
    callers and run evidence.  They are deliberately not decision inputs:
    Bulbasaur and Pancham used different IDs for the same screens, and the old
    application byte changed while a visible selection remained stationary.

    The caller must separately prove the owned EXPH/application/UI chain and
    the move/party substitution tuple.  For choice screens it must also read
    the selected row through ``UI+0x23C -> menu+0xE4 -> row+0x14``.
    """
    if not isinstance(ui_state, dict):
        return UNKNOWN
    try:
        ui_3c = int(ui_state.get("ui_3c"))
        ui_246 = int(ui_state.get("ui_246"))
        ui_248 = int(ui_state.get("ui_248"))
    except (TypeError, ValueError):
        return UNKNOWN
    if message_kind == 0x00040003 and (ui_3c, ui_246, ui_248) == (4, 2, 0):
        return "MOVE_LEARNING_INFORMATION"
    if message_kind == 0x00040003 and (ui_3c, ui_246, ui_248) == (2, 0, 0):
        return "MOVE_LEARNING_COMPLETE"
    if message_kind != 0x00040004:
        return UNKNOWN
    if menu_vtable != XY_Y15_MOVE_MENU_VTABLE:
        return UNKNOWN
    try:
        selected = int(selected_row_index)
    except (TypeError, ValueError):
        return UNKNOWN
    if selected not in (0, 1):
        return UNKNOWN
    if ui_3c == 1 and ui_246 == 2 and ui_248 == 3:
        return ("SHOULD_DELETE_MOVE_CHOICE_FORGET" if selected == 0
                else "SHOULD_DELETE_MOVE_CHOICE_KEEP_OLD")
    if ui_3c == 1 and ui_246 == 1 and ui_248 == 0:
        return ("GIVE_UP_LEARNING_PROMPT_YES" if selected == 0
                else "GIVE_UP_LEARNING_PROMPT_NO")
    return UNKNOWN
