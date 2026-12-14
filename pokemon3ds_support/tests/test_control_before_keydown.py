"""Regression for the Wild diagnostic/escape pre-keydown guard contract."""

import types
import unittest
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from pokemon3ds_support.control import KeyboardController
from pokemon3ds_support.wild_input_journal import DurableInputJournal


class _Device:
    def __init__(self):
        self.events = []
    def write(self, event_type, key, value):
        self.events.append((event_type, key, value))
        if getattr(self, 'raise_on_down', False) and value == 1:
            raise OSError('simulated key-down write failure')
        if hasattr(self, 'order'):
            self.order.append(('key', key, value))
    def syn(self):
        self.events.append(('syn',))


def controller():
    value = KeyboardController.__new__(KeyboardController)
    value.stop = lambda: False
    value.config = object()
    value.mapping = {'name': 'test', 'buttons': {'DOWN': 'S'}}
    value.ecodes = types.SimpleNamespace(EV_KEY=1)
    value.keys = {'DOWN': 44}
    value.device = _Device()
    value.held = set()
    value.closed = False
    return value


class BeforeKeydownTests(unittest.TestCase):
    window = {'id': 'azahar', 'active': True}

    def test_callback_runs_after_focus_check_and_before_keydown_then_releases(self):
        value = controller(); order = []
        value.device.order = order
        def hook(): order.append('hook')
        def mapping(*args, **kwargs): return value.mapping
        def windows(**kwargs):
            order.append('focus' if kwargs.get('focus') else 'active')
            return [self.window]
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', windows), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            value.press('DOWN', hold=.02, before_keydown=hook)
        keydown = order.index(('key', 44, 1))
        self.assertLess(order.index('focus'), order.index('hook'))
        self.assertLess(order.index('hook'), keydown)
        self.assertIn((1, 44, 0), value.device.events)
        self.assertFalse(value.held)

    def test_pre_keydown_exception_releases_all_declared_keys(self):
        value = controller()
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            with self.assertRaisesRegex(RuntimeError, 'gate refused'):
                value.press('DOWN', hold=.02, before_keydown=lambda: (_ for _ in ()).throw(RuntimeError('gate refused')))
        self.assertIn((1, 44, 0), value.device.events)
        self.assertNotIn((1, 44, 1), value.device.events)
        self.assertFalse(value.held)

    def _run_with_journal(self, value, *, hook=None, sleep=lambda _: None):
        rows = []
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', sleep):
            value.press('DOWN', hold=.02, before_keydown=hook, journal=lambda status, **row: rows.append(status))
        return rows

    def test_journal_records_no_attempt_when_pre_keydown_gate_fails(self):
        value = controller(); rows = []
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            with self.assertRaisesRegex(RuntimeError, 'gate refused'):
                value.press('DOWN', hold=.02,
                            before_keydown=lambda: (_ for _ in ()).throw(RuntimeError('gate refused')),
                            journal=lambda status, **row: rows.append(status))
        self.assertEqual(rows, ['NO_INPUT_ATTEMPTED', 'KEY_RELEASED'])

    def test_journal_marks_unknown_when_keydown_write_raises(self):
        value = controller(); value.device.raise_on_down = True
        rows = []
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            with self.assertRaisesRegex(OSError, 'key-down write'):
                value.press('DOWN', hold=.02, journal=lambda status, **row: rows.append(status))
        self.assertEqual(rows, ['NO_INPUT_ATTEMPTED', 'KEYDOWN_ATTEMPTED', 'INPUT_OUTCOME_UNKNOWN', 'KEY_RELEASED'])

    def test_journal_marks_unknown_when_an_exception_follows_keydown(self):
        value = controller(); rows = []; calls = []
        def sleep(_):
            calls.append(1)
            if len(calls) > 1:
                raise RuntimeError('simulated post-keydown failure')
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', sleep):
            with self.assertRaisesRegex(RuntimeError, 'post-keydown'):
                value.press('DOWN', hold=.02, journal=lambda status, **row: rows.append(status))
        self.assertEqual(rows, ['NO_INPUT_ATTEMPTED', 'KEYDOWN_ATTEMPTED', 'KEYDOWN_WRITE_RETURNED',
                                'INPUT_OUTCOME_UNKNOWN', 'KEY_RELEASED'])

    def test_journal_marks_unknown_when_release_fails(self):
        value = controller(); rows = []
        value.release_all = lambda: (_ for _ in ()).throw(OSError('simulated release failure'))
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            with self.assertRaisesRegex(OSError, 'release failure'):
                value.press('DOWN', hold=.02, journal=lambda status, **row: rows.append(status))
        self.assertEqual(rows, ['NO_INPUT_ATTEMPTED', 'KEYDOWN_ATTEMPTED', 'KEYDOWN_WRITE_RETURNED',
                                'INPUT_OUTCOME_UNKNOWN'])

    def test_durable_journal_persists_each_event(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'events.jsonl'
            journal = DurableInputJournal(path)
            journal('NO_INPUT_ATTEMPTED', button='DOWN')
            journal('KEY_RELEASED', button='DOWN')
            rows = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertEqual([row['status'] for row in rows], ['NO_INPUT_ATTEMPTED', 'KEY_RELEASED'])

    def test_wild_hold_and_release_are_additive_and_release_the_sprint_key(self):
        value = controller()
        value.mapping = {'name': 'test', 'buttons': {'B': 'Z'}}
        value.keys = {'B': 45}
        rows = []
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            value.hold('B', journal=lambda status, **row: rows.append(status))
            self.assertIn(45, value.held)
            value.release('B', journal=lambda status, **row: rows.append(status))
        self.assertIn((1, 45, 1), value.device.events)
        self.assertIn((1, 45, 0), value.device.events)
        self.assertFalse(value.held)
        self.assertEqual(rows, ['KEYDOWN_ATTEMPTED', 'KEYDOWN_WRITE_RETURNED', 'KEY_RELEASED'])

    def test_walking_pulse_preserves_an_existing_sprint_hold(self):
        value = controller()
        value.mapping = {'name': 'test', 'buttons': {'B': 'Z', 'DOWN': 'S'}}
        value.keys = {'B': 45, 'DOWN': 44}
        def mapping(*args, **kwargs): return value.mapping
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', lambda **kwargs: [self.window]), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            value.hold('B')
            value.press('DOWN', hold=.02, preserve_held=True)
        self.assertIn(45, value.held)
        self.assertNotIn(44, value.held)
        self.assertIn((1, 44, 0), value.device.events)
        self.assertNotIn((1, 45, 0), value.device.events)

    def test_walking_session_focuses_once_then_checks_the_cached_window(self):
        value = controller()
        value.mapping = {'name': 'test', 'buttons': {'B': 'Z', 'DOWN': 'S'}}
        value.keys = {'B': 45, 'DOWN': 44}
        focus_calls = []
        def mapping(*args, **kwargs): return value.mapping
        def windows(**kwargs):
            focus_calls.append(kwargs)
            return [self.window]
        with patch('pokemon3ds_support.control.active_keyboard_mapping', mapping), \
             patch('pokemon3ds_support.control.window', windows), \
             patch('pokemon3ds_support.control.time.sleep', lambda _: None):
            value.begin_walking()
            value.hold('B', walking_session=True)
            event = value.press('DOWN', hold=.02, preserve_held=True, walking_session=True)
        self.assertEqual(sum(bool(call.get('focus')) for call in focus_calls), 1)
        self.assertTrue(event['walking_session'])
        self.assertGreaterEqual(event['focus_seconds'], 0)
        self.assertIn(45, value.held)
