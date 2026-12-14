"""Only the real Azahar executable may supply Wild session provenance."""

import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research.v36_live_recheck import (
    emulator_process_provenance,
    valid_emulator_process_provenance,
)


class ProcessProvenanceTests(unittest.TestCase):
    def row(self, root, pid, executable, cmdline):
        proc = root / str(pid); proc.mkdir()
        (proc / "cmdline").write_bytes(cmdline.encode() + b"\0")
        (proc / "stat").write_text("python) " + " ".join(["0"] * 20))
        target = root / "bin" / executable; target.parent.mkdir(exist_ok=True); target.touch(exist_ok=True)
        (proc / "exe").symlink_to(target)

    def test_ignores_shells_that_merely_mention_azahar(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.row(root, 10, "bash", "bash -c azahar diagnostic")
            self.row(root, 11, "azahar", "/usr/bin/azahar")
            rows = emulator_process_provenance(root)
        self.assertEqual([row["pid"] for row in rows], [11])
        self.assertTrue(valid_emulator_process_provenance(rows))
        self.assertEqual(Path(rows[0]["exe_path"]).name, "azahar")

    def test_rejects_ambiguous_or_missing_real_emulator_processes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            self.row(root, 10, "azahar", "/usr/bin/azahar")
            self.row(root, 11, "azahar", "/usr/bin/azahar")
            self.assertFalse(valid_emulator_process_provenance(emulator_process_provenance(root)))
            empty = root / "empty"; empty.mkdir()
            self.assertFalse(valid_emulator_process_provenance(emulator_process_provenance(empty)))
