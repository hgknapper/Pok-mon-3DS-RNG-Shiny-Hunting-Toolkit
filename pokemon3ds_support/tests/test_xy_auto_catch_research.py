import inspect
import unittest
from pathlib import Path

from pokemon3ds_support.research import xy_auto_catch_research as research


class XYAutoCatchResearchTests(unittest.TestCase):
    def test_capture_is_read_only_and_requires_explicit_label(self):
        source=inspect.getsource(research.capture)
        self.assertIn('WildGDBReadLock',source)
        self.assertIn('g.read(XY_ITEMS_BASE, XY_ITEMS_LENGTH)',source)
        self.assertNotIn('controller',source.lower())
        self.assertNotIn('press(',source)
        self.assertEqual(research.LABELS[:3],(
            'A_COMMAND_BAG_HIGHLIGHTED','B_BAG_OPEN','C_BALL_A'))

    def test_research_does_not_promote_candidates_to_backend(self):
        from pokemon3ds_support.encounter_catching import UnavailableXYCatchBackend
        capabilities=UnavailableXYCatchBackend().capabilities()
        self.assertFalse(capabilities['ready'])
        self.assertIn('ball_menu_cursor',capabilities['missing'])

    def test_gui_supervised_test_is_real_two_stage_and_not_production_backend(self):
        source=Path(__file__).resolve().parents[1].joinpath('gui.py').read_text()
        worker=source[source.index('    def _autocatch_test_worker'):source.index('    def test_wild_three_cycles')]
        self.assertIn('ActionSelectReader', worker)
        self.assertIn("press('A'", worker)
        self.assertGreaterEqual(worker.count("press('A'"), 3)  # BAG, select, throw
        self.assertIn('initial_cursor_basis', worker)
        self.assertNotIn('_autocatch_prompt', worker)
        self.assertIn('throw_sent', worker)
        self.assertNotIn('operator_outcome', worker)
        self.assertIn('parse_xy_items_pocket', worker)
        self.assertIn('classify_catch_outcome', worker)
        self.assertIn('post_throw_observation', worker)
        self.assertIn('same_target_identity_verified', worker)
        self.assertIn('selected_item_id', worker)
        self.assertIn('SELECTED_BALL_DEPLETED', worker)
        self.assertIn('RETRY_CURSOR_CHANGED', worker)
        self.assertIn('NO_ELIGIBLE_BALLS', worker)
        self.assertIn('BALL_SWITCH_CURSOR_UNVERIFIED', worker)
        self.assertNotIn('_autocatch_confirm_fallback', worker)
        self.assertNotIn('autocatch_confirmation_request', worker)
        self.assertIn('wild_retry_failed', source)
        self.assertIn('wild_max_throws', source)
        self.assertNotIn('operator_outcome=outcome', worker)
        # The production coordinator remains deliberately fail-closed.
        backend=Path(__file__).resolve().parents[1].joinpath('encounter_catching.py').read_text()
        self.assertIn('class UnavailableXYCatchBackend', backend)

    def test_input_profile_preflight_precedes_worker_and_never_uses_modal_confirmation(self):
        source=Path(__file__).resolve().parents[1].joinpath('gui.py').read_text()
        start=source[source.index('    def start_autocatch_test'):source.index('    def start_catch_all_test')]
        self.assertIn('_read_autocatch_input_profile()', start)
        self.assertIn("input_profile.get('state') != 'READY'", start)
        self.assertLess(start.index("input_profile.get('state') != 'READY'"),
                        start.index('threading.Thread'))
        self.assertNotIn('_autocatch_confirm_fallback', start)
        worker=source[source.index('    def _legacy_autocatch_test_worker'):source.index('    def _autocatch_test_worker')]
        self.assertIn('assert_input_profile', worker)
        self.assertIn('INPUT_PROFILE_CHANGED', worker)

    def test_catch_all_runtime_is_popup_free_and_unknowns_stop(self):
        source=Path(__file__).resolve().parents[1].joinpath('gui.py').read_text()
        runtime=source[source.index('    def _legacy_autocatch_test_worker'):source.index('    def _autocatch_test_worker')]
        self.assertNotIn('messagebox', runtime)
        self.assertNotIn('_autocatch_confirm_fallback', runtime)
        self.assertNotIn('autocatch_confirmation_request', runtime)
        for code in ('OUTCOME_UNKNOWN', 'ACTIVE_LEVEL_UNVERIFIED',
                     'MOVE_LEARNING_UNVERIFIED', 'BALL_THROW_UNVERIFIED',
                     'BALL_SWITCH_CURSOR_UNVERIFIED', 'REGISTRATION_UNVERIFIED',
                     'NICKNAME_PROMPT_UNVERIFIED', 'TRANSFER_MESSAGE_UNVERIFIED'):
            self.assertIn(code, runtime)


if __name__=='__main__': unittest.main()
