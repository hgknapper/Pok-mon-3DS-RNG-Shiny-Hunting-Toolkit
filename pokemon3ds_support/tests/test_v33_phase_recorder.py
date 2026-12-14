import json
import tempfile
import unittest
from pathlib import Path


class PhaseRecorderContractTests(unittest.TestCase):
    def test_recorder_defines_operator_phases_and_never_overwrites(self):
        source = Path(__file__).resolve().parents[1] / "research" / "v33_phase_recorder.py"
        text = source.read_text()
        self.assertIn("PHASE_A_ACTIVE_BATTLE_BASELINE", text)
        self.assertIn("PHASE_B_POST_BATTLE_OVERWORLD", text)
        self.assertIn("PHASE_C_NEW_WILD_ENCOUNTER", text)
        self.assertIn("mkdir(exist_ok=False)", text)
        self.assertIn("gameplay_input_sent':False", text)
        self.assertIn("coherent_snapshot':False", text)

    def test_phase_manifest_preserves_unknown_ownership_and_five_slots(self):
        manifest = Path(__file__).resolve().parents[1] / "captures" / "v33" / "PHASE_A_ACTIVE_BATTLE_BASELINE" / "manifest.json"
        if not manifest.exists():
            self.skipTest("live Phase A fixture unavailable")
        data = json.loads(manifest.read_text())
        self.assertEqual(data["phase"], "PHASE_A_ACTIVE_BATTLE_BASELINE")
        self.assertFalse(data["gameplay_input_sent"])
        self.assertEqual(len(data["samples"]), 3)
        for sample in data["samples"]:
            self.assertFalse(sample["coherent_snapshot"])
            self.assertEqual(len(sample["slots"]), 5)
            self.assertEqual(sample["lifecycle_candidates"]["enemy_owner"], "UNKNOWN")
            self.assertEqual(sample["lifecycle_candidates"]["freshness"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
