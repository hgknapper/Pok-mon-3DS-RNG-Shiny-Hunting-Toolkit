import copy
import struct
import unittest
from unittest.mock import Mock

from pokemon3ds_support.bounded_xy import OneRoute
from pokemon3ds_support.hunt_runtime_summary import summary
from pokemon3ds_support.state_observer import ManualMode, Observation
from pokemon3ds_support.tests.test_final_yes import PROFILE, TRAINER


def overworld(position=(8253.0, 147.0, 9891.0), facing=2):
    return Observation('OVERWORLD', 'replay', {
        'position': position, 'direction': facing, 'event': 0, 'event_flag': 0})


def event(state='DIALOGUE_BUSY'):
    return Observation(state, 'replay', {'event': 0x08808000, 'event_flag': 1})


class Scenario:
    def __init__(self, start, outcomes=()):
        self.current = start
        self.outcomes = list(outcomes)
        self.sent = []
        self.reader = Mock(side_effect=lambda: self.current)
        self.reader.profile = copy.deepcopy(PROFILE)
        self.reader.trainer = TRAINER
        self.controls = Mock()
        self.controls.press.side_effect = self.press

    def press(self, button, hold):
        self.sent.append((button, hold))
        if self.outcomes:
            self.current = self.outcomes.pop(0)
        return {'button': button, 'hold': hold}

    def route(self, **kwargs):
        return OneRoute(self.reader, self.controls, sleep=lambda _: None, **kwargs)


class StarterNavigationTests(unittest.TestCase):
    def test_known_supported_positions_are_accepted(self):
        for z in (9837.0, 9855.0, 9873.0, 9891.0):
            for facing in (0, 2):
                with self.subTest(z=z, facing=facing):
                    scenario = Scenario(overworld((8253.0, 147.0, z), facing))
                    self.assertTrue(scenario.route().supported_starter_area(scenario.current))

    def test_unsupported_position_refused_without_movement(self):
        scenario = Scenario(overworld((8271.0, 147.0, 9891.0), 2))
        with self.assertRaisesRegex(ManualMode, 'Move the player into the Aquacorde starter approach area'):
            scenario.route().navigate_starter_event()
        self.assertEqual(scenario.sent, [])

    def test_turn_only_then_event_and_diagnostics(self):
        logs = []
        scenario = Scenario(overworld(facing=0), [overworld(facing=2), event()])
        # This is the exact live failure shape: generic verified actions are
        # enabled, but the first LEFT changes only facing and must remain a
        # navigator-owned TURN_ONLY outcome.
        result = scenario.route(log=lambda kind, data: logs.append((kind, data)),
                                verified_actions=True).navigate_starter_event()
        self.assertEqual(result.state, 'DIALOGUE_BUSY')
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT', 'LEFT'])
        final = [data for kind, data in logs if kind == 'starter_navigation'][-1]
        self.assertEqual([step['result'] for step in final['steps']], ['TURN_ONLY', 'EVENT_TRIGGERED'])
        self.assertTrue(final['event_triggered'])

    def test_already_facing_left_triggers_first_input_and_stops(self):
        scenario = Scenario(overworld(facing=2), [event('DIALOGUE_READY'), overworld()])
        result = scenario.route().navigate_starter_event()
        self.assertEqual(result.state, 'DIALOGUE_READY')
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])
        self.assertEqual(len(scenario.outcomes), 1)

    def test_large_jump_wrong_axis_and_height_change_fail_closed(self):
        cases = (
            ('large', overworld((8217.0, 147.0, 9891.0), 2)),
            ('axis', overworld((8253.0, 147.0, 9873.0), 2)),
            ('height', overworld((8235.0, 148.0, 9891.0), 2)),
        )
        for label, outcome in cases:
            with self.subTest(case=label):
                scenario = Scenario(overworld(facing=2), [outcome])
                with self.assertRaisesRegex(ManualMode, 'Unexpected LEFT movement'):
                    scenario.route().navigate_starter_event()
                self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])

    def test_one_tile_without_event_stops_outside_scoped_area(self):
        scenario = Scenario(overworld(facing=2), [overworld((8235.0, 147.0, 9891.0), 2)])
        with self.assertRaisesRegex(ManualMode, 'without triggering'):
            scenario.route().navigate_starter_event()
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])

    def test_unknown_and_unstable_state_send_no_input(self):
        unknown = Scenario(Observation('UNKNOWN', 'replay', {'reason': 'torn'}))
        with self.assertRaisesRegex(ManualMode, 'UNKNOWN'):
            unknown.route().navigate_starter_event()
        self.assertEqual(unknown.sent, [])

        states = iter([overworld(), overworld((8253.0, 147.0, 9873.0), 2)])
        scenario = Scenario(overworld())
        scenario.reader.side_effect = lambda: next(states)
        with self.assertRaisesRegex(ManualMode, 'Unstable'):
            scenario.route().navigate_starter_event()
        self.assertEqual(scenario.sent, [])

    def test_movement_bound_includes_turn(self):
        scenario = Scenario(overworld(facing=0), [overworld(facing=2)])
        scenario.reader.profile['player']['starter_approach']['max_left_inputs'] = 1
        with self.assertRaisesRegex(ManualMode, 'within 1 LEFT inputs'):
            scenario.route().navigate_starter_event()
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])

    def test_stop_during_navigation_releases_and_sends_no_second_input(self):
        stopped = [False]
        scenario = Scenario(overworld(facing=0))
        def press(button, hold):
            scenario.sent.append((button, hold)); stopped[0] = True
            return {'button': button}
        scenario.controls.press.side_effect = press
        route = scenario.route(stop=lambda: stopped[0])
        with self.assertRaisesRegex(ManualMode, 'Stop'):
            route.navigate_starter_event()
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])
        scenario.controls.release_all.assert_called()

    def test_no_confirmed_left_effect_stops_without_a_second_input(self):
        scenario = Scenario(overworld(facing=0))
        route = scenario.route()
        # Simulate the bounded RAM wait expiring after a delivered LEFT with
        # neither event, facing, nor position change.
        route.wait = Mock(side_effect=ManualMode('starter navigation timeout; last=OVERWORLD'))
        with self.assertRaisesRegex(ManualMode, 'timeout'):
            route.navigate_starter_event()
        self.assertEqual([button for button, _ in scenario.sent], ['LEFT'])

    def test_existing_speed_aware_hold_is_reused(self):
        scenario = Scenario(overworld(facing=2), [event()])
        scenario.route(speed_percent=400).navigate_starter_event()
        scenario.controls.press.assert_called_once_with('LEFT', hold=.025)

    def test_route_handoff_has_no_historical_up_inputs(self):
        current = [Observation('TITLE', 'replay')]
        sent = []
        reader = Mock(side_effect=lambda: current[0])
        reader.profile = copy.deepcopy(PROFILE); reader.trainer = TRAINER
        trainer = bytearray(0x62)
        struct.pack_into('<HH', trainer, 0, TRAINER['tid'], TRAINER['sid'])
        name = TRAINER['name'].encode('utf-16-le')
        trainer[0x48:0x48+len(name)] = name
        reader.g.read.return_value = bytes(trainer)
        def press(button, hold):
            sent.append(button)
            if current[0].state == 'TITLE': current[0] = Observation('CONTINUE', 'replay')
            elif current[0].state == 'CONTINUE': current[0] = overworld(facing=2)
            elif button == 'LEFT': current[0] = event()
            return {'button': button}
        controls = Mock(); controls.press.side_effect = press
        route = OneRoute(reader, controls); route.empty_party = Mock()
        route.run_event = Mock(return_value='event-handoff')
        self.assertEqual(route.run_after_restart(), 'event-handoff')
        self.assertEqual(sent, ['START', 'A', 'LEFT'])
        self.assertNotIn('UP', sent)
        route.run_event.assert_called_once_with()

    def test_copy_result_contains_navigation_diagnostics(self):
        text = summary({'status': 'ERROR', 'starter_navigation': {
            'start_position': [8253.0, 147.0, 9891.0], 'start_facing': 0,
            'supported_area': True, 'left_inputs': 2,
            'steps': [{'number': 1, 'result': 'TURN_ONLY'},
                      {'number': 2, 'result': 'EVENT_TRIGGERED'}],
            'final_position': [8253.0, 147.0, 9891.0], 'final_facing': 2,
            'event_triggered': True}})
        self.assertIn('supported_area=YES', text)
        self.assertIn('LEFT #1 TURN_ONLY, LEFT #2 EVENT_TRIGGERED', text)
        self.assertIn('event_triggered=YES', text)


if __name__ == '__main__':
    unittest.main()
