"""No-image Ctrl+Z session tests for active Starter/RNG paths."""
import unittest

from pokemon3ds_support.speed import UnthrottledShortcutSession


class _Control:
    def __init__(self, **kwargs):
        self.calls=[]
        self.last_control={}
        self.read_called=False
        self.capture_called=False
    def _verify_unthrottled_setup(self):
        self.calls.append(('setup',))
        return {'hotkey':'Ctrl+Z'}
    def _toggle_per_application_speed(self, restoring=False):
        self.calls.append(('toggle',restoring))
        self.last_control={'keys_released':True,'window_id':'azahar'}
    def read(self):
        self.read_called=True
        raise AssertionError('active shortcut session must not OCR/read speed')
    def capture(self):
        self.capture_called=True
        raise AssertionError('active shortcut session must not capture an image')


class ShortcutSessionTests(unittest.TestCase):
    def test_entry_and_restore_are_tracked_without_readback_or_images(self):
        control=_Control()
        session=UnthrottledShortcutSession(title_id='0004000000055E00',control_factory=lambda **_:control)
        entry=session.enter()
        self.assertTrue(entry['shortcut_delivery_confirmed'])
        self.assertEqual(entry['runtime_speed_readback'],'UNAVAILABLE_NO_SCREENSHOT_OCR')
        self.assertTrue(session.active)
        restore=session.restore(release_all=lambda: control.calls.append(('release_all',)))
        self.assertTrue(restore['shortcut_delivery_confirmed'])
        self.assertFalse(session.active)
        self.assertEqual(control.calls,[('setup',),('toggle',False),('release_all',),('toggle',True)])
        self.assertFalse(control.read_called);self.assertFalse(control.capture_called)

    def test_stop_blocks_entry_but_never_blocks_restore(self):
        control=_Control()
        session=UnthrottledShortcutSession(stop=lambda:True,title_id='0004000000055E00',control_factory=lambda **_:control)
        with self.assertRaisesRegex(RuntimeError,'Stop before'):
            session.enter()
        # Model an already-entered session whose STOP arrived before cleanup.
        session.stop=lambda:True;session.active=True;session.entered=True
        record=session.restore()
        self.assertTrue(record['shortcut_delivery_confirmed'])
        self.assertFalse(session.active)

    def test_restore_failure_is_prominently_unverified(self):
        class Bad(_Control):
            def _toggle_per_application_speed(self, restoring=False):
                if restoring: raise RuntimeError('focus lost')
                super()._toggle_per_application_speed(restoring)
        session=UnthrottledShortcutSession(title_id='0004000000055E00',control_factory=lambda **_:Bad())
        session.enter()
        with self.assertRaisesRegex(RuntimeError,'UNTHROTTLED RESTORE UNVERIFIED'):
            session.restore()

    def test_uncertain_entry_never_sends_a_compensating_toggle(self):
        class BadEntry(_Control):
            def _toggle_per_application_speed(self, restoring=False):
                if not restoring:
                    raise RuntimeError('host key write interrupted')
                super()._toggle_per_application_speed(restoring)
        control=BadEntry()
        session=UnthrottledShortcutSession(title_id='0004000000055E00',control_factory=lambda **_:control)
        with self.assertRaisesRegex(RuntimeError,'UNTHROTTLED ENTRY UNVERIFIED'):
            session.enter()
        self.assertTrue(session.entry_uncertain)
        with self.assertRaisesRegex(RuntimeError,'UNTHROTTLED RESTORE UNVERIFIED'):
            session.restore()
        self.assertEqual(control.calls,[('setup',)])

    def test_successful_reset_invalidates_only_the_current_attempt(self):
        control=_Control()
        session=UnthrottledShortcutSession(title_id='0004000000055E00',control_factory=lambda **_:control)
        session.enter()
        reset=session.invalidate_after_reset()
        self.assertTrue(reset['was_attempt_unthrottled'])
        self.assertFalse(session.active);self.assertFalse(session.entered)
        # A STOP after F6 must not inverse-toggle into Unthrottled.
        self.assertEqual(session.restore()['phase'],'normal_already_tracked')
        session.enter()
        self.assertEqual(control.calls,[('setup',),('toggle',False),('setup',),('toggle',False)])


if __name__=='__main__':
    unittest.main()
