"""Unit coverage for the single-owner Wild GDB coordination contract."""

import hashlib
import json
import os
import tempfile
import time
import unittest
from contextlib import nullcontext
from pathlib import Path

from pokemon3ds_support.wild_gdb_owner import GDBObservationOwner, recorder_status_live


class _GDB:
    made = 0
    def __init__(self, timeout=3):
        type(self).made += 1
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def select(self): return {'execution_resumed': True}


def _sample(gdb, identity, run, phase, index, **kwargs):
    directory = run / phase / f'{index:03d}'
    directory.mkdir(parents=True, exist_ok=False)
    payload = f'sample-{index}'.encode()
    path = directory / 'raw.bin'
    path.write_bytes(payload)
    return {'sample': index, 'ended': time.time(), 'reads': [
        {'file': str(path.relative_to(kwargs['storage_base'])), 'length': len(payload),
         'sha256': hashlib.sha256(payload).hexdigest()}]}


def _verify(manifest, root):
    failures = []
    for sample in manifest['samples']:
        for row in sample['reads']:
            data = (root / row['file']).read_bytes()
            if len(data) != row['length'] or hashlib.sha256(data).hexdigest() != row['sha256']:
                failures.append(row['file'])
    return failures


class GDBOwnerTests(unittest.TestCase):
    def owner(self, root, *, sample_fn=_sample):
        _GDB.made = 0
        return GDBObservationOwner(run_dir=root / 'run', phase='PHASE', sample_fn=sample_fn,
                                   identity_fn=lambda: {'profile': 'XY_Y_1.5'}, storage_base=root,
                                   interval=.05, timeout=10, gdb_factory=_GDB,
                                   lock_factory=lambda timeout: nullcontext(), verify_fn=_verify)

    def test_one_connection_services_continuous_pre_and_keydown_requests(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.start(); owner.wait_first()
            request = owner.request_observation('PRE_DOWN')
            resumed = owner.wait_for_continuous_after(request['sample'] + 1)
            keydown = owner.request_observation('KEYDOWN_DOWN')
            owner.wait_for_continuous_after(keydown['sample'] + 1)
            status = owner.live_status()
            self.assertEqual(_GDB.made, 1)
            self.assertEqual(status['gdb_connection_count'], 1)
            self.assertEqual(resumed['observation_label'], 'CONTINUOUS')
            self.assertTrue(recorder_status_live(status, maximum_age=5))
            final = owner.finish('INPUT_DISABLED_DRY_RUN_COMPLETE')
            self.assertEqual(final['status'], 'INPUT_DISABLED_DRY_RUN_COMPLETE')
            self.assertEqual(_verify(json.loads(owner.manifest_path.read_text()), Path(temp)), [])

    def test_owner_bound_identity_cache_invalidates_on_emulator_process_change(self):
        seen = []
        process = {'value': [{'pid': 10, 'start_ticks': 20}]}
        def sample_with_identity(gdb, info, run, phase, index, **kwargs):
            seen.append(dict(info))
            row = _sample(gdb, info, run, phase, index, **kwargs)
            row['game_identity'] = {'status': 'GAME_IDENTITY_VERIFIED', 'fingerprints': ['initial']}
            return row
        def enrich(row):
            row['emulator_process'] = list(process['value'])
            return row
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp), sample_fn=sample_with_identity)
            owner.enrich_fn = enrich
            owner.start(); owner.wait_first()
            owner.request_observation('FAST_WALK')
            self.assertIn('_wild_verified_identity', seen[-1])
            process['value'] = [{'pid': 11, 'start_ticks': 21}]
            changed = owner.request_observation('FAST_WALK')
            self.assertEqual(changed['game_identity']['status'], 'GAME_IDENTITY_INVALID')
            self.assertIsNone(owner.identity_cache)
            owner.request_observation('FRESH_REVERIFY')
            self.assertNotIn('_wild_verified_identity', seen[-1])
            owner.finish('INPUT_DISABLED_DRY_RUN_COMPLETE')

    def test_request_label_is_available_to_phase_specific_wild_sampler(self):
        """POST_A checks must see the request label, not only the run phase."""
        seen = []
        def sample_with_label(gdb, info, run, phase, index, **kwargs):
            seen.append((phase, info.get('_wild_observation_label')))
            return _sample(gdb, info, run, phase, index, **kwargs)
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp), sample_fn=sample_with_label)
            owner.start(); owner.wait_first()
            owner.request_observation('POST_A_OVERWORLD_FIRST')
            self.assertIn(('PHASE', 'POST_A_OVERWORLD_FIRST'), seen)
            owner.cancel('ABORTED')

    def test_walking_observation_can_defer_manifest_rewrite_while_raw_evidence_remains(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.start(); owner.wait_first()
            before=json.loads(owner.manifest_path.read_text())
            row=owner.request_observation('WALK_TRANSITION_LEFT', persist_manifest=False)
            self.assertEqual(row['sample'], 1)
            during=json.loads(owner.manifest_path.read_text())
            self.assertEqual(during['total_samples'], before['total_samples'])
            self.assertEqual(len(owner.samples), 2)
            final=owner.finish('INPUT_DISABLED_DRY_RUN_COMPLETE')
            self.assertEqual(final['status'], 'INPUT_DISABLED_DRY_RUN_COMPLETE')
            persisted=json.loads(owner.manifest_path.read_text())
            self.assertGreaterEqual(persisted['total_samples'], 2)
            self.assertEqual(_verify(persisted, Path(temp)), [])

    def test_fast_publication_uses_same_single_owner_and_defers_continuous_manifest(self):
        published = []
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _GDB.made = 0
            owner = GDBObservationOwner(
                run_dir=root / 'run', phase='PHASE', sample_fn=_sample,
                identity_fn=lambda: {'profile': 'XY_Y_1.5'}, storage_base=root,
                interval=.05, timeout=10, gdb_factory=_GDB,
                lock_factory=lambda timeout: nullcontext(), verify_fn=_verify,
                sample_sink=published.append, persist_continuous_manifest=False)
            owner.start(); owner.wait_first()
            first_manifest = json.loads(owner.manifest_path.read_text())['total_samples']
            owner.wait_for_continuous_after(1, timeout=2)
            self.assertEqual(_GDB.made, 1)
            self.assertGreaterEqual(len(published), 2)
            # Continuous raw files exist, while the rolling manifest remains
            # at the last explicit persistence boundary until final audit.
            self.assertEqual(json.loads(owner.manifest_path.read_text())['total_samples'], first_manifest)
            owner.finish('INPUT_DISABLED_DRY_RUN_COMPLETE')
            self.assertEqual(_verify(json.loads(owner.manifest_path.read_text()), root), [])

    def test_compact_continuous_probe_skips_full_sampler_identity_and_disk(self):
        published = []
        identity_calls = []
        full_calls = []
        compact_calls = []
        def full_sample(*args, **kwargs):
            full_calls.append(args[4])
            return _sample(*args, **kwargs)
        def compact(gdb, sequence):
            compact_calls.append(sequence)
            return {'sample': f'tier1-{sequence}', 'fast_tier1': True,
                    'fast_tier1_state': 'FIELD', 'reads': [],
                    'timing': {'gdb_read_count': 1, 'bytes_read': 16}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            _GDB.made = 0
            owner = GDBObservationOwner(
                run_dir=root / 'run', phase='PHASE', sample_fn=full_sample,
                identity_fn=lambda: identity_calls.append(True) or {'profile': 'XY_Y_1.5'},
                storage_base=root, interval=.05, timeout=10, gdb_factory=_GDB,
                lock_factory=lambda timeout: nullcontext(), verify_fn=_verify,
                sample_sink=published.append, continuous_sample_fn=compact)
            owner.start(); owner.wait_first()
            deadline = time.monotonic() + 1
            while not compact_calls and time.monotonic() < deadline:
                time.sleep(.01)
            owner.set_continuous_sampling(False)
            self.assertTrue(compact_calls)
            self.assertEqual(len(full_calls), 1)
            self.assertEqual(len(identity_calls), 1)
            self.assertEqual(owner.total_samples, 1)
            self.assertEqual(len(list((root / 'run' / 'PHASE').glob('[0-9][0-9][0-9]'))), 1)
            self.assertTrue(any(row.get('fast_tier1') for row in published))
            self.assertEqual(_GDB.made, 1)
            owner.cancel('ABORTED')

    def test_failure_preserves_samples_and_refuses_new_admission(self):
        def fail_after_two(*args, **kwargs):
            index = args[4]
            if index >= 2:
                raise OSError('simulated transport failure')
            return _sample(*args, **kwargs)
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp), sample_fn=fail_after_two); owner.start(); owner.wait_first()
            owner.request_observation('PRE_DOWN')
            with self.assertRaisesRegex(RuntimeError, 'transport failure'):
                owner.wait_for_continuous_after(2, timeout=2)
            self.assertEqual(owner.live_status()['status'], 'INVALID_INTERRUPTED_ERROR')
            with self.assertRaisesRegex(RuntimeError, 'not available'):
                owner.request_observation('KEYDOWN_DOWN')
            self.assertEqual(_verify(json.loads(owner.manifest_path.read_text()), Path(temp)), [])

    def test_dead_or_stale_status_cannot_be_live(self):
        live = {'status': 'RECORDING', 'process': {'pid': os.getpid(), 'start_ticks': int(Path(f'/proc/{os.getpid()}/stat').read_text().split()[21])},
                'heartbeat': time.time()}
        self.assertTrue(recorder_status_live(live))
        self.assertFalse(recorder_status_live({**live, 'heartbeat': time.time() - 100}))
        self.assertFalse(recorder_status_live({**live, 'process': {'pid': 999999, 'start_ticks': 1}}))

    def test_complete_requires_explicit_transition_evidence(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.start(); owner.wait_first()
            with self.assertRaisesRegex(RuntimeError, 'without an observed transition'):
                owner.finish('COMPLETE')
            owner.finish('INPUT_DISABLED_DRY_RUN_COMPLETE')

    def test_cancel_persists_aborted_status_instead_of_stale_recording(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.start(); owner.wait_first()
            result = owner.cancel('ABORTED')
            self.assertEqual(result['status'], 'ABORTED')
            self.assertFalse(recorder_status_live(result))

    def test_pause_acknowledges_after_an_active_read_finishes(self):
        entered = __import__('threading').Event()
        def slow_sample(*args, **kwargs):
            entered.set()
            time.sleep(.12)
            return _sample(*args, **kwargs)
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp), sample_fn=slow_sample)
            owner.start()
            self.assertTrue(entered.wait(1))
            owner.suspend_sampling(timeout=1)
            self.assertTrue(owner.pause_ack.is_set())
            self.assertFalse(owner.capture_active.is_set())
            owner.resume_sampling()
            owner.wait_first()
            owner.cancel('ABORTED')

    def test_pause_wakes_an_idle_disabled_owner_without_a_guest_read(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.interval = .50
            owner.start(); owner.wait_first(); owner.set_continuous_sampling(False)
            before = len(owner.samples)
            started = time.monotonic()
            owner.suspend_sampling(timeout=1)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, .15)
            self.assertEqual(len(owner.samples), before)
            owner.resume_sampling(); owner.cancel('ABORTED')

    def test_disabling_idle_sampling_keeps_fresh_requests_available(self):
        with tempfile.TemporaryDirectory() as temp:
            owner = self.owner(Path(temp)); owner.start(); owner.wait_first()
            owner.set_continuous_sampling(False)
            count = len(owner.samples)
            time.sleep(.15)
            self.assertEqual(len(owner.samples), count)
            row = owner.request_observation('WALK_TRANSITION_LEFT')
            self.assertEqual(row['observation_label'], 'WALK_TRANSITION_LEFT')
            owner.set_continuous_sampling(True)
            owner.wait_for_continuous_after(len(owner.samples), timeout=2)
            owner.cancel('ABORTED')

    def test_continuous_owner_has_no_elapsed_deadline_and_bounds_live_sample_memory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            owner = GDBObservationOwner(run_dir=root / 'run', phase='PHASE', sample_fn=_sample,
                                        identity_fn=lambda: {'profile': 'XY_Y_1.5'}, storage_base=root,
                                        interval=.05, timeout=None, max_in_memory_samples=16,
                                        gdb_factory=_GDB, lock_factory=lambda timeout: nullcontext(),
                                        verify_fn=_verify)
            owner.start(); owner.wait_first()
            owner.set_continuous_sampling(False)
            for index in range(24):
                owner.request_observation(f'LONG_RUN_{index}')
            self.assertIsNone(owner.deadline)
            self.assertGreaterEqual(owner.total_samples, 25)
            self.assertEqual(len(owner.samples), 16)
            status = owner.cancel('ABORTED')
            self.assertGreaterEqual(status['samples'], 25)
            self.assertEqual(status['retained_samples'], 16)
