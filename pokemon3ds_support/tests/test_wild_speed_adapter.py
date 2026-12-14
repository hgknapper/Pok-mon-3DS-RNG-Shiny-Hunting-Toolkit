"""Wild-only Ctrl+Z session preparation contracts."""

import unittest

from pokemon3ds_support.speed import UNTHROTTLED
from pokemon3ds_support.wild_speed_adapter import run_at_speed


class WildSpeedAdapterTests(unittest.TestCase):
    def test_prepares_inert_session_before_ctrl_z_then_runs_it(self):
        events = []
        class LegacySpeed:
            def __init__(self, **_): self.last_control = {}
            def _verify_unthrottled_setup(self): events.append('verify')
            def _toggle_per_application_speed(self, restoring=False): events.append('restore' if restoring else 'ctrl-z')
        prepared = object()
        result = run_at_speed(
            UNTHROTTLED, lambda session: events.append(('run', session)) or {'status': 'DONE'},
            title_id='0004000000055E00', speed_factory=LegacySpeed,
            prepare=lambda: events.append('prepare') or prepared,
        )
        self.assertEqual(events, ['prepare', 'verify', 'ctrl-z', ('run', prepared), 'restore'])
        self.assertEqual(result['status'], 'DONE')

    def test_failed_prepared_session_is_closed_without_sending_ctrl_z(self):
        events = []
        class LegacySpeed:
            def __init__(self, **_): self.last_control = {}
            def _verify_unthrottled_setup(self): events.append('verify'); raise RuntimeError('bad shortcut setup')
            def _toggle_per_application_speed(self, restoring=False): events.append('ctrl-z')
        prepared = object()
        with self.assertRaisesRegex(RuntimeError, 'bad shortcut setup'):
            run_at_speed(UNTHROTTLED, lambda session: events.append('run') or {},
                         title_id='0004000000055E00', speed_factory=LegacySpeed,
                         prepare=lambda: events.append('prepare') or prepared,
                         prepared_cleanup=lambda session: events.append(('close', session)))
        self.assertEqual(events, ['prepare', 'verify', ('close', prepared)])
