import unittest

from pokemon3ds_support.move_learning import (
    MoveLearningObservation,
    MoveLearningStateMachine,
    UNKNOWN,
    XY_Y15_MOVE_MENU_VTABLE,
    classify_xy_y15_live_move_stage,
)


def obs(stage, cursor=None, fresh=True, process=0x08C61BF8, child=0x083E5FE4):
    return MoveLearningObservation(
        stage, process, 0x00783DD0, child, 0x0059BAE8,
        (0, 1, child, 0x145BFCA4, 0x14979E8C, 0x101), fresh, cursor,
        {"source": "supervised-test"},
    )


class MoveLearningTests(unittest.TestCase):
    def test_route_is_sequence_aware(self):
        m = MoveLearningStateMachine()
        for stage in ("MOVE_LEARNING_INTRO", "FOUR_MOVES_INFORMATION_DIALOGUE",
                      "SHOULD_DELETE_MOVE_CHOICE"):
            self.assertTrue(m.observe(obs(stage)))
        # Same validated object is not enough to skip the route step.
        self.assertFalse(m.observe(obs("GIVE_UP_LEARNING_PROMPT")))
        self.assertEqual(m.result()["state"], UNKNOWN)

    def test_bad_identity_and_stale_sample_fail_closed(self):
        for sample in (obs("MOVE_LEARNING_INTRO", fresh=False),
                       obs("MOVE_LEARNING_INTRO", process=0x08C61BF8 + 2),
                       obs("MOVE_LEARNING_INTRO", child=0x083E5FE4, fresh=True)):
            m = MoveLearningStateMachine()
            if sample.child % 4 == 0 and sample.process % 4 == 0 and sample.fresh:
                # Explicitly corrupt the vtable for this case.
                sample = MoveLearningObservation(sample.stage, sample.process,
                    0x1234, sample.child, sample.child_vtable, sample.fields,
                    sample.fresh, sample.cursor, sample.provenance)
            self.assertFalse(m.observe(sample))
            self.assertEqual(m.result()["state"], UNKNOWN)

    def test_cursor_is_required_and_action_is_once(self):
        m = MoveLearningStateMachine()
        for stage in ("MOVE_LEARNING_INTRO", "FOUR_MOVES_INFORMATION_DIALOGUE",
                      "SHOULD_DELETE_MOVE_CHOICE"):
            self.assertTrue(m.observe(obs(stage)))
        self.assertIsNone(m.action_authorization(obs("SHOULD_DELETE_MOVE_CHOICE")))
        current = obs("SHOULD_DELETE_MOVE_CHOICE", cursor="KEEP_OLD")
        self.assertEqual(m.action_authorization(current), "A")
        nxt = obs("KEEP_OLD_MOVES_CONFIRMED")
        self.assertTrue(m.record_action("A", True, nxt))
        self.assertIsNone(m.action_authorization(nxt))

    def test_give_up_requires_yes_and_expected_transition(self):
        m = MoveLearningStateMachine()
        for stage in ("MOVE_LEARNING_INTRO", "FOUR_MOVES_INFORMATION_DIALOGUE",
                      "SHOULD_DELETE_MOVE_CHOICE", "KEEP_OLD_MOVES_CONFIRMED",
                      "GIVE_UP_LEARNING_PROMPT"):
            self.assertTrue(m.observe(obs(stage)))
        self.assertIsNone(m.action_authorization(obs("GIVE_UP_LEARNING_PROMPT", cursor="NO")))
        self.assertEqual(m.action_authorization(obs("GIVE_UP_LEARNING_PROMPT", cursor="YES")), "A")
        self.assertTrue(m.record_action("A", True, obs("MOVE_LEARNING_COMPLETE")))
        self.assertEqual(m.result()["state"], "MOVE_LEARNING_COMPLETE")
        self.assertTrue(m.handoff_ready())

    def test_live_xy_y15_stage_classifier_uses_structure_not_runtime_id(self):
        info = dict(runtime_message_id=0x61A, message_kind=0x00040003,
                    application_cursor=0, ui_state={"ui_3c": 4, "ui_246": 2, "ui_248": 0})
        self.assertEqual(classify_xy_y15_live_move_stage(**info), "MOVE_LEARNING_INFORMATION")
        # Pancham’s new live capture used a third ID, yet has the same
        # information topology and must classify identically.
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(info, runtime_message_id=0x5C4)),
                         "MOVE_LEARNING_INFORMATION")
        complete = dict(info, runtime_message_id=0x5C4,
                        ui_state={"ui_3c": 2, "ui_246": 0, "ui_248": 0})
        self.assertEqual(classify_xy_y15_live_move_stage(**complete), "MOVE_LEARNING_COMPLETE")
        first = dict(runtime_message_id=0x61C, message_kind=0x00040004,
                     application_cursor=1, ui_state={"ui_3c": 1, "ui_246": 2, "ui_248": 3},
                     menu_vtable=XY_Y15_MOVE_MENU_VTABLE, selected_row_index=0)
        self.assertEqual(classify_xy_y15_live_move_stage(**first), "SHOULD_DELETE_MOVE_CHOICE_FORGET")
        # The row index, not the transient application byte, describes the
        # highlighted option.  Pancham’s separate runtime ID follows it too.
        keep = dict(first, runtime_message_id=0x5C6, application_cursor=0,
                    selected_row_index=1)
        self.assertEqual(classify_xy_y15_live_move_stage(**keep), "SHOULD_DELETE_MOVE_CHOICE_KEEP_OLD")
        give_up = dict(first, runtime_message_id=0x5C6,
                       ui_state={"ui_3c": 1, "ui_246": 1, "ui_248": 0})
        self.assertEqual(classify_xy_y15_live_move_stage(**give_up), "GIVE_UP_LEARNING_PROMPT_YES")
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(give_up, selected_row_index=1)),
                         "GIVE_UP_LEARNING_PROMPT_NO")
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(first, menu_vtable=0)), UNKNOWN)
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(first, selected_row_index=2)), UNKNOWN)
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(first, selected_row_index=None)), UNKNOWN)
        self.assertEqual(classify_xy_y15_live_move_stage(**dict(
            info, ui_state={"ui_3c": 4, "ui_246": 2, "ui_248": 1})), UNKNOWN)

    def test_failed_input_does_not_advance(self):
        m = MoveLearningStateMachine()
        for stage in ("MOVE_LEARNING_INTRO", "FOUR_MOVES_INFORMATION_DIALOGUE",
                      "SHOULD_DELETE_MOVE_CHOICE"):
            m.observe(obs(stage))
        self.assertFalse(m.record_action("A", False, obs("KEEP_OLD_MOVES_CONFIRMED")))
        self.assertEqual(m.result()["state"], UNKNOWN)


if __name__ == "__main__":
    unittest.main()
