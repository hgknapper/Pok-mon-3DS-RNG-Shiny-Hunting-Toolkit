import unittest
import tempfile
import time
from pathlib import Path

from pokemon3ds_support.emulator_speed import SpeedController, SpeedError, SpeedSession
from pokemon3ds_support.wild_speed_adapter import run_at_speed, speed_test, persist_encounter_summaries
from pokemon3ds_support.speed import UNTHROTTLED


class FakeBridge:
    def __init__(self, value=100, fail_set=False, fail_read=False):
        self.value=value; self.fail_set=fail_set; self.fail_read=fail_read; self.calls=[]
    def _row(self):
        return {"percent": self.value, "runtime_verified": True, "source": "fake native bridge",
                "process": {"pid": 4}, "window": {"id": "azahar"}}
    def read_speed(self):
        self.calls.append(("read", self.value))
        if self.fail_read: raise SpeedError("read failed")
        return self._row()
    def set_speed(self, value):
        self.calls.append(("set", value))
        if self.fail_set: raise SpeedError("set failed")
        self.value=value
        return self._row()


class EmulatorSpeedTests(unittest.TestCase):
    def test_wild_unthrottled_uses_existing_session_and_restores(self):
        class LegacySpeed:
            def __init__(self, *, stop, title_id):
                self.stop=stop; self.title_id=title_id; self.last_control={}; self.calls=[]
            def _verify_unthrottled_setup(self): self.calls.append('verify'); return {}
            def _toggle_per_application_speed(self, restoring=False):
                self.calls.append('restore' if restoring else 'enter'); self.last_control={'keys_released':True}
        created=[]
        def factory(**kwargs):
            item=LegacySpeed(**kwargs); created.append(item); return item
        result=run_at_speed(UNTHROTTLED, lambda:{'status':'DONE'}, title_id='0004000000055E00', speed_factory=factory)
        self.assertEqual(result['speed']['status'],'UNTHROTTLED_SHORTCUT_SESSION_RESTORED')
        self.assertEqual(created[0].calls,['verify','enter','restore'])

    def test_wild_unthrottled_records_host_delivery_timing_without_claiming_readback(self):
        class LegacySpeed:
            def __init__(self, **_): self.last_control={'keys_released':True}
            def _verify_unthrottled_setup(self): return {}
            def _toggle_per_application_speed(self, restoring=False): return None
        timing={'wild_start_requested_monotonic':time.monotonic()}
        result=run_at_speed(UNTHROTTLED,lambda:{'status':'DONE'},title_id='0004000000055E00',
                            speed_factory=LegacySpeed,timing_context=timing)
        values=result['speed']['startup_timing']
        self.assertIn('speed_control_entry_started_monotonic',values)
        self.assertIn('ctrl_z_operation_started_monotonic',values)
        self.assertIn('ctrl_z_release_acknowledged_monotonic',values)
        self.assertGreaterEqual(values['ctrl_z_release_acknowledged_monotonic'],values['ctrl_z_operation_started_monotonic'])
        self.assertEqual(result['speed']['configured_state_readback'],'NOT_REQUESTED')

    def test_wild_unthrottled_restore_failure_refuses_result(self):
        class BadRestore:
            def __init__(self, **_): self.last_control={}; self.count=0
            def _verify_unthrottled_setup(self): return {}
            def _toggle_per_application_speed(self, restoring=False):
                self.count+=1
                if restoring: raise RuntimeError('focus lost')
        with self.assertRaisesRegex(SpeedError,'UNTHROTTLED RESTORE UNVERIFIED'):
            run_at_speed(UNTHROTTLED, lambda:{'status':'DONE'}, title_id='0004000000055E00', speed_factory=BadRestore)

    def test_session_restores_original_not_default(self):
        bridge=FakeBridge(300)
        with SpeedSession(SpeedController(bridge), 200) as session:
            self.assertEqual(session.target.percent, 200)
        self.assertEqual(bridge.value, 300)
        self.assertIn(("set", 300), bridge.calls)

    def test_all_supported_targets_restore(self):
        for target in (100, 200, 300, 400):
            bridge=FakeBridge(100)
            result=speed_test(target, bridge=bridge)
            self.assertEqual(result["speed"]["verified_percent"], target)
            self.assertEqual(result["speed"]["restored_percent"], 100)

    def test_failure_before_run_never_calls_gameplay(self):
        bridge=FakeBridge(fail_set=True); calls=[]
        with self.assertRaises(SpeedError):
            run_at_speed(200, lambda: calls.append("run") or {}, bridge=bridge)
        self.assertEqual(calls, [])

    def test_exception_restores(self):
        bridge=FakeBridge(400)
        with self.assertRaisesRegex(RuntimeError, "boom"):
            with SpeedSession(SpeedController(bridge), 200):
                raise RuntimeError("boom")
        self.assertEqual(bridge.value, 400)

    def test_unverified_readback_refuses(self):
        class Bad(FakeBridge):
            def _row(self):
                row=super()._row(); row["runtime_verified"]=False; return row
        with self.assertRaises(SpeedError):
            SpeedController(Bad()).read_current_speed()

    def test_process_or_window_change_refuses_and_restores(self):
        class Changed(FakeBridge):
            def __init__(self): super().__init__(100); self.changed=False
            def read_speed(self):
                row=super().read_speed()
                if self.changed: row["window"]={"id":"replacement"}
                return row
        bridge=Changed()
        controller=SpeedController(bridge)
        with self.assertRaisesRegex(SpeedError, "window provenance"):
            with SpeedSession(controller, 200):
                bridge.changed=True
                controller.verify_speed(200)
        # The changed window blocks restoration before a new host-side write.
        self.assertEqual(bridge.value, 200)

    def test_setup_process_change_never_writes_restore_to_replacement(self):
        class ReplacedAfterSet(FakeBridge):
            def __init__(self): super().__init__(100); self.replaced=False
            def set_speed(self, value):
                self.value=value; self.replaced=value == 200; self.calls.append(("set",value)); return self._row()
            def read_speed(self):
                row=super().read_speed()
                if self.replaced: row["process"]={"pid":99}
                return row
        bridge=ReplacedAfterSet()
        with self.assertRaisesRegex(SpeedError,"restoration failed"):
            with SpeedSession(SpeedController(bridge),200): pass
        self.assertEqual(bridge.calls.count(("set",100)),0)

    def test_stop_refuses_before_gameplay(self):
        calls=[]
        with self.assertRaisesRegex(SpeedError, "STOP"):
            run_at_speed(200, lambda: calls.append("run") or {}, bridge=FakeBridge(), cancel=lambda: True)
        self.assertEqual(calls, [])

    def test_unmanaged_path_runs_existing_action_without_speed_access(self):
        calls=[]
        result=run_at_speed(None, lambda: calls.append("run") or {"status":"OK"})
        self.assertEqual(calls,["run"])
        self.assertEqual(result["speed"]["status"],"UNMANAGED_UNCHANGED")

    def test_enter_set_changes_then_raises_restores_original(self):
        class ChangesThenRaises(FakeBridge):
            def set_speed(self, value):
                self.value=value
                self.calls.append(("set",value))
                if value == 200: raise SpeedError("post-write failure")
                return self._row()
        bridge=ChangesThenRaises(300)
        with self.assertRaisesRegex(SpeedError,"post-write failure"):
            with SpeedSession(SpeedController(bridge),200): pass
        self.assertEqual(bridge.value,300)

    def test_enter_wrong_target_readback_restores_original(self):
        class WrongReadback(FakeBridge):
            def set_speed(self,value):
                self.value=300 if value == 200 else value
                self.calls.append(("set",value)); return self._row()
        bridge=WrongReadback(100)
        with self.assertRaisesRegex(SpeedError,"mismatch"):
            with SpeedSession(SpeedController(bridge),200): pass
        self.assertEqual(bridge.value,100)

    def test_enter_restore_failure_is_reported(self):
        class RestoreFails(FakeBridge):
            def set_speed(self,value):
                self.calls.append(("set",value))
                if value == 100 and len(self.calls) > 1: raise SpeedError("restore failed")
                self.value=250 if value == 200 else value; return self._row()
        with self.assertRaisesRegex(SpeedError,"restoration failed"):
            with SpeedSession(SpeedController(RestoreFails(100)),200): pass

    def test_per_encounter_summary_keeps_speed_and_phase_timings(self):
        with tempfile.TemporaryDirectory() as temp:
            run=Path(temp) / "run"; run.mkdir()
            result={"speed":{"target_percent":200,"verified_percent":200,"restored_percent":100},
                    "run":"run","status":"ESCAPE_TRANSITION_VERIFIED","cycle_elapsed_seconds":30.0,
                    "pulse_seconds":[.06,.06],"timing":{"walking_seconds":5.0,
                    "battle_transition_seconds":10.0,"inspection_seconds":1.5,
                    "inspection_to_first_down_seconds":.8,"down_right_a_seconds":.3,
                    "field_teardown_seconds":4.0,"a_to_first_positive_field_seconds":3.5,
                    "a_to_second_positive_field_seconds":3.9,
                    "verified_field_to_next_walking_keydown_seconds":.7,
                    "ctrl_z_release_to_first_walking_keydown_seconds":1.2,
                    "startup_timing":{"ctrl_z_release_acknowledged_monotonic":10.0},"sampling_pause_seconds":.02,
                    "owner_observation_breakdown":{"gdb_read_count": 8}}}
            paths=persist_encounter_summaries(result,temp)
            self.assertEqual(paths,[run / "speed_timing_summary.json"])
            payload=__import__('json').loads(paths[0].read_text())
            self.assertEqual(payload["selected_speed_target_percent"],200)
            self.assertEqual(payload["encounters_per_hour"],120.0)
            self.assertEqual(payload["a_to_verified_field_seconds"],4.0)
            self.assertEqual(payload["a_to_first_positive_field_seconds"],3.5)
            self.assertEqual(payload["verified_field_to_next_walking_keydown_seconds"],.7)
            self.assertEqual(payload["owner_observation_breakdown"]["gdb_read_count"],8)
