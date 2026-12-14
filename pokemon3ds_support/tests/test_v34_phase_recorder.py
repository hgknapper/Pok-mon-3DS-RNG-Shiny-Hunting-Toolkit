import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from pokemon3ds_support.research.v34_phase_recorder import verify_archive_manifest, verify_manifest_files, phase_status, sampler_ready


class V34RecorderIntegrityTests(unittest.TestCase):
    def _manifest(self):
        return {
            'samples': [
                {'reads': [{'file': 'run/PHASE_A/000/value.bin', 'length': 1,
                            'sha256': hashlib.sha256(b'A').hexdigest()}]},
                {'reads': [{'file': 'run/PHASE_A/001/value.bin', 'length': 1,
                            'sha256': hashlib.sha256(b'B').hexdigest()}]},
            ]
        }

    def test_sample_specific_files_detect_changed_data(self):
        manifest = self._manifest()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'run/PHASE_A/000').mkdir(parents=True)
            (root / 'run/PHASE_A/001').mkdir(parents=True)
            (root / 'run/PHASE_A/000/value.bin').write_bytes(b'A')
            (root / 'run/PHASE_A/001/value.bin').write_bytes(b'B')
            self.assertEqual(verify_manifest_files(manifest, root), [])
            (root / 'run/PHASE_A/001/value.bin').write_bytes(b'A')
            self.assertTrue(verify_manifest_files(manifest, root))

    def test_archive_level_verification_catches_overwrite(self):
        manifest = self._manifest()
        with tempfile.TemporaryDirectory() as td:
            archive = Path(td) / 'evidence.zip'
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr('run/PHASE_A/000/value.bin', b'A')
                zf.writestr('run/PHASE_A/001/value.bin', b'B')
            with zipfile.ZipFile(archive) as zf:
                self.assertEqual(verify_archive_manifest(zf, manifest), [])
            with zipfile.ZipFile(archive, 'w') as zf:
                zf.writestr('run/PHASE_A/000/value.bin', b'A')
                zf.writestr('run/PHASE_A/001/value.bin', b'A')
            with zipfile.ZipFile(archive) as zf:
                self.assertTrue(verify_archive_manifest(zf, manifest))

    def test_v34_source_uses_unique_run_and_sample_paths(self):
        source = Path(__file__).resolve().parents[1] / 'research' / 'v34_phase_recorder.py'
        text = source.read_text()
        self.assertIn("BASE=ROOT/'captures'/'v34'", text)
        self.assertIn("run_dir=BASE/run_id", text)
        self.assertIn("sample_dir=run_dir/phase/f'{index:03d}'", text)
        self.assertIn('verify_manifest_files', text)

    def test_fingerprint_failure_after_samples_invalidates_phase(self):
        self.assertEqual(phase_status([{'sample': 0}, {'sample': 1}], []), 'COMPLETE')
        self.assertEqual(phase_status([{'sample': 0}, {'sample': 1}], [{'error': 'fingerprint mismatch'}]),
                         'INVALID_INTERRUPTED_ERROR')
        self.assertEqual(phase_status([], [{'error': 'disconnect'}]), 'INVALID_INTERRUPTED_ERROR')
        source = Path(__file__).resolve().parents[1] / 'research' / 'v34_phase_recorder.py'
        text = source.read_text()
        self.assertIn("Phase C will not be offered", text)

    def test_phase_c_readiness_and_timeout_fail_closed(self):
        self.assertFalse(sampler_ready([], []))
        self.assertFalse(sampler_ready([{'sample': 0}], [{'error': 'fingerprint mismatch'}]))
        self.assertTrue(sampler_ready([{'sample': 0}], []))
        self.assertEqual(phase_status([{'sample': 0}], [], timed_out=True), 'INVALID_TIMEOUT')
        self.assertEqual(phase_status([{'sample': 0}], [{'error': 'disconnect'}]), 'INVALID_INTERRUPTED_ERROR')
        source = Path(__file__).resolve().parents[1] / 'research' / 'v34_phase_recorder.py'
        text = source.read_text()
        self.assertIn('first_sample_saved', text)
        self.assertIn('arm_phase_c_before_manual_encounter', text)
        self.assertIn('approval_prompt', text)
        self.assertIn('READ_ONLY_SAMPLING_STARTED', text)


if __name__ == '__main__':
    unittest.main()
