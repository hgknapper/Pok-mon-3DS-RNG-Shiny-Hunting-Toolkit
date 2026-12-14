"""Pure decision rules for verified Auto Catch dialogue observations."""


def decide_dialogue(observation):
    """Map verified active dialogue to an existing guarded handler."""
    if not observation or not observation.active or not observation.verified:
        return {"decision": "STOP_UNKNOWN", "reason": "dialogue is not verified and current"}
    decisions = {
        "POKEDEX_REGISTRATION": "HANDLE_REGISTRATION",
        "NICKNAME_PROMPT": "HANDLE_NICKNAME",
        "TRANSFER_TO_BOX": "DISMISS_TRANSFER",
        "GOTCHA": "CAPTURE_SUCCESS_CANDIDATE",
        "MOVE_LEARNING_INTRO": "HANDLE_MOVE_LEARNING",
        "FOUR_MOVES_INFORMATION_DIALOGUE": "HANDLE_MOVE_LEARNING",
        "SHOULD_DELETE_MOVE_CHOICE": "HANDLE_MOVE_LEARNING",
        "GIVE_UP_LEARNING_PROMPT": "HANDLE_MOVE_LEARNING",
        "MOVE_LEARNING_COMPLETE": "RESUME_POST_CAPTURE",
        "LEVEL_UP_DIALOGUE": "ADVANCE_LEVEL_UP",
    }
    decision = decisions.get(observation.message_id)
    if decision is None:
        return {"decision": "STOP_UNKNOWN", "reason": "dialogue has no authorized action"}
    return {"decision": decision, "reason": observation.reason,
            "message_id": observation.message_id, "evidence": observation.evidence}


def level_up_action_authorized(observation, *, actions_sent=0, maximum=6):
    """Authorize one A for one freshly verified level-up message."""
    return bool(observation and observation.active and observation.verified
                and observation.message_id == "LEVEL_UP_DIALOGUE"
                and 0 <= int(actions_sent) < int(maximum))


def classify_after_level_up(postcapture_state, experience_observation, *, gap_samples=0):
    """Classify a fresh state after a level-up A without guessing.

    The same level-up ID counts as a new page only after two intervening
    non-level samples. A read error alone therefore cannot authorize a second A.
    """
    if postcapture_state in ("POKEDEX_REGISTRATION", "NICKNAME_PROMPT", "TRANSFER"):
        return postcapture_state
    obs=experience_observation
    if obs and obs.active:
        if obs.message_id == "LEVEL_UP_DIALOGUE":
            return "NEXT_LEVEL_UP" if obs.verified and gap_samples >= 2 else "WAIT"
        if obs.message_id in ("MOVE_LEARNING_INFORMATION", "MOVE_LEARNING_CHOICE_AMBIGUOUS"):
            return obs.message_id
    return "WAIT"


def level_up_progression_gap(observation) -> bool:
    """Whether a read is positive evidence of a distinct live EXPH message.

    UNKNOWN/error observations are deliberately excluded.  They must never
    turn a repeated 0x625 into a new level-up page.
    """
    return bool(observation and observation.active
                and observation.runtime_message_id is not None
                and observation.message_id != "LEVEL_UP_DIALOGUE")


def level_up_page_advanced(previous, current, *, seen_fingerprints=()):
    """Return true only for a new, stable, verified level-up page.

    Y 1.5 can keep EXPH ID ``0x625`` while it moves from the level-up
    announcement to the stat-increase panel.  The ID alone is therefore not
    permission for another A.  A new page must have a separately stable
    structural fingerprint (with the volatile animation word removed) and
    must not be a page already handled in this interruption.
    """
    if not (previous and current and previous.active and current.active
            and previous.verified and current.verified
            and previous.message_id == current.message_id == "LEVEL_UP_DIALOGUE"):
        return False
    before = (previous.evidence or {}).get("page_fingerprint")
    after = (current.evidence or {}).get("page_fingerprint")
    return bool(before and after and before != after and after not in set(seen_fingerprints))


def active_level_two_a_authorized(*, first_input_accepted: bool,
                                  current_level_context: bool,
                                  move_learning_active: bool,
                                  active_battler_verified: bool = False,
                                  active_level_match: bool = False,
                                  operator_confirmed_active: bool = False,
                                  actions_sent: int = 1) -> bool:
    """Authorize only the supervised second A for an active-battler level-up.

    The Y 1.5 announcement and six-stat panel share one stable EXPH page.  This
    therefore deliberately does *not* use an unchanged EXPH hash as evidence
    of a new page.  A second A is allowed only after a successful first input,
    a fresh recheck of the same owned level-up context, no move-learning owner,
    and either a verified active-battler identity match or a one-time operator
    confirmation for supervised research.  It cannot authorize a third input.
    """
    identity_ok = bool(active_battler_verified and active_level_match)
    supervised_ok = bool(operator_confirmed_active)
    return bool(first_input_accepted and current_level_context
                and not move_learning_active and int(actions_sent) == 1
                and (identity_ok or supervised_ok))


def level_up_initial_action_authorized(observation, *,
                                        active_battler_verified: bool = False,
                                        active_level_match: bool = False,
                                        operator_confirmed_active: bool = False,
                                        actions_sent: int = 0) -> bool:
    """Authorize the first A only for the same verified/supervised policy."""
    return bool(level_up_action_authorized(observation, actions_sent=actions_sent,
                                           maximum=1)
                and (active_battler_verified and active_level_match
                     or operator_confirmed_active))


def move_learning_candidate_authorized(observation):
    """Legacy early checkpoint for previously mapped owned EXPH observations.

    It never authorizes input.  The live generic route now independently
    validates the EXPH/UI/menu/substitution topology; this helper remains only
    for existing pre-route observations that lack those bounded UI reads.
    """
    return bool(observation and observation.active
                and observation.message_id in (
                    "MOVE_LEARNING_INFORMATION", "MOVE_LEARNING_CHOICE_AMBIGUOUS"))
