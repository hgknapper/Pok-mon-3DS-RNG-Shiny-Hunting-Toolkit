import unittest

from pokemon3ds_support.daycare_dialogue import (
    DaycareState, DaycareDialogueObservation, DaycareRejectSequence,
    classify_daycare_observation, read_daycare_dialogue,
)


class DaycareDialogueTests(unittest.TestCase):
    def test_egg_ready_alone_is_unknown(self):
        result = classify_daycare_observation({'profile': 'XY_Y_1.5', 'egg_ready': 1})
        self.assertEqual(result.state, DaycareState.UNKNOWN)
        self.assertFalse(result.verified)

    def test_unverified_cursor_is_unknown(self):
        result = classify_daycare_observation({
            'profile': 'XY_Y_1.5', 'owner_verified': True,
            'semantic': 'YES_SELECTED', 'menu_verified': False,
            'option_count': 2, 'selected_index': 0,
        })
        self.assertEqual(result.state, DaycareState.UNKNOWN)

    def test_verified_yes_and_no_selection(self):
        common = {'profile': 'XY_Y_1.5', 'owner_verified': True,
                  'menu_verified': True, 'option_count': 2,
                  'owner': 'validated-daycare-menu'}
        yes = classify_daycare_observation({**common, 'semantic': 'YES_SELECTED', 'selected_index': 0}, _internal=True)
        no = classify_daycare_observation({**common, 'semantic': 'NO_SELECTED', 'selected_index': 1}, _internal=True)
        self.assertEqual(yes.state, DaycareState.YES_SELECTED)
        self.assertEqual(no.state, DaycareState.NO_SELECTED)

    def test_reader_does_not_open_or_write(self):
        result = read_daycare_dialogue(lambda *_: b'', samples=2)
        self.assertEqual(result.state, DaycareState.UNKNOWN)

    def test_ram_adapter_reads_real_state_reader_but_requires_daycare_owner(self):
        class O:
            state = 'NICKNAME_YES_NO'
            verified = True
            evidence = {'generic_menu': {'pointer': 0x09000000, 'cursor': 0}}
        reads = []
        result = read_daycare_dialogue(lambda a, n: reads.append((a, n)) or b'\x01',
                                       samples=2, state_reader=lambda: O(),
                                       egg_ready_address=0x08C80124)
        self.assertEqual(result.state, DaycareState.UNKNOWN)
        self.assertIn('candidate_menu', result.evidence)
        self.assertEqual(len(reads), 1)

    def test_reject_route_requires_two_distinct_confirmations(self):
        route = DaycareRejectSequence()
        stages = [DaycareState.EGG_OFFER, DaycareState.FIRST_YES_NO,
                  DaycareState.FIRST_NO_CONFIRMED, DaycareState.SECOND_CONFIRMATION,
                  DaycareState.SECOND_NO_CONFIRMED, DaycareState.REJECTION_FINAL_DIALOGUE,
                  DaycareState.FIELD]
        for state in stages:
            self.assertNotEqual(route.observe(DaycareDialogueObservation(state, True)), "UNKNOWN")
        self.assertTrue(route.complete)
        self.assertEqual(route.stage, "FIELD_AFTER_REJECTION")

    def test_reject_route_stops_on_interchangeable_yes_no(self):
        route = DaycareRejectSequence()
        route.observe(DaycareDialogueObservation(DaycareState.EGG_OFFER, True))
        self.assertEqual(route.observe(DaycareDialogueObservation(DaycareState.SECOND_CONFIRMATION, True)), "UNKNOWN")
        self.assertIn("unexpected", route.error)

    def test_selection_candidate_is_diagnostic_until_owner_verified(self):
        class O:
            state = 'DIALOGUE_BUSY'
            verified = False
            evidence = {'event': 0x08803BA4}
        objects = {
            0x08803BA4 + 0x5C: (0x08804738).to_bytes(4, 'little'),
            0x08803BA4 + 0x60: (0x08804774).to_bytes(4, 'little'),
            0x08804738: (0x0059BC48).to_bytes(4, 'little'),
            0x08804738 + 0xBC: (0).to_bytes(4, 'little'),
            0x08804774 + 0x80: (0).to_bytes(4, 'little'),
        }
        def read(address, size):
            return objects.get(address, b'\0' * size)
        result = read_daycare_dialogue(read, samples=2, state_reader=lambda: O())
        self.assertIn('selection_candidate', result.evidence)
        self.assertFalse(result.verified)


if __name__ == '__main__':
    unittest.main()
