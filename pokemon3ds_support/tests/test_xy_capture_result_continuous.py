import unittest
from pokemon3ds_support.research.xy_capture_result_continuous import (
    classify_parent_record, derive_result_addresses, valid_pointer)

class CaptureResultResearchTests(unittest.TestCase):
    def test_static_offsets(self):
        p = 0x081FB1F8
        self.assertEqual(derive_result_addresses(p)['capture_boolean'], p + 0x4465)
        self.assertTrue(valid_pointer(p))

    def test_reject_invalid_parent(self):
        with self.assertRaises(ValueError): derive_result_addresses(0x2)

    def test_candidate_record_is_not_verified(self):
        self.assertEqual(classify_parent_record(bytes.fromhex('0a0000')), 'CANDIDATE_INITIAL_OR_RESULT')
        self.assertEqual(classify_parent_record(bytes.fromhex('0a0100')), 'CANDIDATE_INITIAL_OR_RESULT')
        self.assertEqual(classify_parent_record(bytes.fromhex('123400')), 'CANDIDATE_UNMATCHED')
        self.assertEqual(classify_parent_record(b''), 'UNAVAILABLE')
