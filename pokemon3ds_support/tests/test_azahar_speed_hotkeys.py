import unittest

from pokemon3ds_support.azahar_speed_hotkeys import AzaharSpeedHotkeys, SpeedHotkeyError, requested_steps


class FakeDevice:
    writes = []
    def __init__(self, *_args, **_kwargs): pass
    def __enter__(self): return self
    def __exit__(self, *_args): return False
    def write(self, event, key, value): self.writes.append((event, key, value))
    def syn(self): self.writes.append(("syn",))


def focused(*, focus=False, all_azahar=False):
    return [{"id":"w1", "active":True, "caption":"Azahar 2126.1.1",
             "resourceClass":"org.azahar_emu.Azahar"}]


def process(): return {"pid":7,"start_ticks":11,"command":"/tmp/.mount/azahar"}


class AzaharSpeedHotkeyTests(unittest.TestCase):
    def setUp(self): FakeDevice.writes=[]

    def test_source_backed_relative_plan(self):
        self.assertEqual(requested_steps(100, 200), ("increase", 20))
        self.assertEqual(requested_steps(400, 100), ("decrease", 60))
        with self.assertRaises(SpeedHotkeyError): requested_steps(95, 200)

    def test_increase_delivery_is_released_and_unverified(self):
        result=AzaharSpeedHotkeys(window_query=focused,process_query=process,uinput_factory=FakeDevice,sleep=lambda _:None).pulse("increase")
        self.assertEqual(result["status"], "HOST_SHORTCUT_DELIVERED_UNVERIFIED")
        self.assertTrue(result["released"])
        self.assertTrue(any(row[-1] == 1 for row in FakeDevice.writes if len(row)==3))

    def test_stop_refuses_before_keydown(self):
        with self.assertRaisesRegex(SpeedHotkeyError,"STOP"):
            AzaharSpeedHotkeys(stop=lambda:True,window_query=focused,process_query=process,uinput_factory=FakeDevice,sleep=lambda _:None).pulse("decrease")
        self.assertEqual(FakeDevice.writes,[])

    def test_ambiguous_window_refuses(self):
        with self.assertRaisesRegex(SpeedHotkeyError,"exactly one"):
            AzaharSpeedHotkeys(window_query=lambda **_:[],process_query=process,uinput_factory=FakeDevice,sleep=lambda _:None).pulse("decrease")

    def test_preset_is_bounded_and_records_assumed_transition_separately(self):
        result=AzaharSpeedHotkeys(window_query=focused,process_query=process,uinput_factory=FakeDevice,sleep=lambda _:None).transition(100,200)
        self.assertEqual(result["steps"],20)
        self.assertEqual(result["initial_percent"],100)
        self.assertEqual(result["requested_percent"],200)
        self.assertFalse(result["automatic_speed_readback"])

    def test_process_change_aborts_without_next_key(self):
        rows=[{"pid":7,"start_ticks":11,"command":"azahar"},{"pid":8,"start_ticks":12,"command":"azahar"}]
        def changing_process(): return rows.pop(0) if rows else {"pid":8,"start_ticks":12,"command":"azahar"}
        with self.assertRaisesRegex(SpeedHotkeyError,"identity changed"):
            AzaharSpeedHotkeys(window_query=focused,process_query=changing_process,uinput_factory=FakeDevice,sleep=lambda _:None).transition(100,200)
