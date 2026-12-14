import inspect
import unittest

from pokemon3ds_support.research import xy_nickname_research as research


class XYNicknameResearchTests(unittest.TestCase):
    def test_stage_labels_are_operator_stepped(self):
        self.assertEqual(research.STAGES, (
            'BATTLE_MENU', 'BALL_THROW', 'CAPTURE_SUCCESS',
            'NICKNAME_PROMPT', 'NICKNAME_PROMPT_YES', 'NICKNAME_PROMPT_NO',
            'NICKNAME_ENTRY', 'POKEDEX_NICKNAME_PROMPT',
            'POKEDEX_NICKNAME_YES', 'POKEDEX_NICKNAME_NO',
            'POKEDEX_REGISTRATION', 'OVERWORLD'))

    def test_capture_is_read_only_and_bounded(self):
        source = inspect.getsource(research.capture)
        self.assertIn('WildGDBReadLock', source)
        self.assertIn('ActionSelectReader', source)
        self.assertIn('g.read(cursor.application, 0x800)', source)
        self.assertIn('g.read(cursor.ui_owner, 0x400)', source)
        self.assertNotIn('KeyboardController', source)
        self.assertNotIn('.press(', source)
        self.assertNotIn('scan', source.lower())

    def test_pointer_validation_is_strict(self):
        self.assertTrue(research._valid_pointer(0x08100000))
        self.assertFalse(research._valid_pointer(0x09000000))
        self.assertFalse(research._valid_pointer(0x08100002))


if __name__ == '__main__':
    unittest.main()
