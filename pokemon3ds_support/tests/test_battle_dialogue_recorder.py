import struct
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.battle_dialogue_recorder import BattleDialogueRecorder


def fixture_read():
    mem = {}
    def put(address, data): mem[address] = bytes(data)
    def word(value): return struct.pack("<I", value)
    put(0x005EDA08, word(0x08001000))
    context=bytearray(0x200); struct.pack_into("<I", context, 0x14, 0x08002000); put(0x08001000, context)
    manager=bytearray(0x80); struct.pack_into("<I", manager, 0x10, 0x08003000); put(0x08002000, manager)
    handle=bytearray(0x80); struct.pack_into("<I", handle, 0x0C, 0x08004000); put(0x08003000, handle)
    process=bytearray(0x100); struct.pack_into("<I", process, 0x34, 0x08005000); put(0x08004000, process)
    child=bytearray(0x300); struct.pack_into("<I",child,0,0x0059BAE8)
    struct.pack_into("<I",child,0x08,0x625); struct.pack_into("<I",child,0x74,0x625)
    struct.pack_into("<I",child,0x38,0x45585048); struct.pack_into("<I",child,0x4C,0x00040003); put(0x08005000,child)
    def read(address, size):
        if address not in mem: raise OSError(hex(address))
        return mem[address][:size]
    return read


class BattleDialogueRecorderTests(unittest.TestCase):
    def test_records_raw_exph_and_input_journal(self):
        with tempfile.TemporaryDirectory() as temp:
            rec=BattleDialogueRecorder(fixture_read(), Path(temp))
            row=rec.sample("PRE_THROW")
            rec.record_input("A", {"cancelled": False}, stage="THROW_SENT")
            summary=rec.close()
            self.assertEqual(row["status"], "VALID_EXPH")
            self.assertEqual(row["runtime_message_id"], "0x625")
            self.assertEqual(summary["input_count"], 1)
            self.assertTrue((Path(temp)/"battle_dialogue_timeline"/"timeline.json").exists())

    def test_invalid_child_is_saved_as_exclusion(self):
        read=fixture_read()
        with tempfile.TemporaryDirectory() as temp:
            rec=BattleDialogueRecorder(read, Path(temp))
            # The fixture is valid; a missing read callback must become a row,
            # never an exception that abandons the Auto Catch report.
            rec.read=lambda address, size: (_ for _ in ()).throw(OSError("offline"))
            row=rec.sample("POST_THROW")
            self.assertEqual(row["status"], "READ_ERROR")
            rec.close()

    def test_level_boundary_records_bounded_application_and_ui_state(self):
        base=fixture_read()
        app=bytearray(0x6BC); struct.pack_into('<I',app,0x6A4,4); struct.pack_into('<I',app,0x6B8,8)
        ui=bytearray(0x90); struct.pack_into('<I',ui,0x38,11); struct.pack_into('<I',ui,0x3C,2); ui[0x41]=1
        def read(address,size):
            if address==0x08006000: return bytes(app[:size])
            if address==0x08007000: return bytes(ui[:size])
            return base(address,size)
        with tempfile.TemporaryDirectory() as temp:
            rec=BattleDialogueRecorder(read, Path(temp))
            row=rec.sample('LEVEL_UP_PRE_INPUT', application_address=0x08006000,
                           ui_owner_address=0x08007000, capture_phase=True)
            self.assertEqual(row['application_phase']['+0x6B8'],'0x8')
            self.assertEqual(row['ui_state']['+0x41'],'0x1')
            self.assertTrue((Path(temp)/'battle_dialogue_timeline'/row['application_raw']['file']).exists())
            rec.close()


if __name__ == "__main__":
    unittest.main()
