"""No-emulator tests for metadata-bound Wild CRO reference-span caching."""
import os
import tempfile
from pathlib import Path
import unittest

from pokemon3ds_support import wild_module_state as module


class WildReferenceCacheTests(unittest.TestCase):
    def test_same_file_and_span_is_not_reread_each_observation(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'DllField.cro.update.bin'
            path.write_bytes(bytes(range(100)))
            guest = module.CODE_BASE - 0x180 + 10
            before = module._cached_source_span.cache_info()
            self.assertEqual(module._source_bytes(path, guest), bytes(range(10, 26)))
            next_info = module._cached_source_span.cache_info()
            self.assertEqual(next_info.misses, before.misses + 1)
            self.assertEqual(module._source_bytes(path, guest), bytes(range(10, 26)))
            next_info = module._cached_source_span.cache_info()
            self.assertEqual(next_info.hits, before.hits + 1)

    def test_replaced_file_must_be_reread_even_if_length_and_mtime_match(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'DllBattle.cro.update.bin'
            path.write_bytes(bytes(range(100)))
            guest = module.CODE_BASE - 0x180 + 10
            previous = path.stat()
            self.assertEqual(module._source_bytes(path, guest), bytes(range(10, 26)))
            new_path = Path(temp) / 'new.bin'
            new_path.write_bytes(bytes([77]) * 100)
            os.utime(new_path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
            os.replace(new_path, path)
            self.assertEqual(module._source_bytes(path, guest), bytes([77]) * 16)

    def test_invalid_range_stays_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'DllField.cro.update.bin'
            path.write_bytes(bytes(20))
            with self.assertRaisesRegex(ValueError, 'source offset outside'):
                module._source_bytes(path, module.CODE_BASE - 0x180 + 11, length=16)


if __name__ == '__main__':
    unittest.main()
