import unittest

from pokemon3ds_support.wild_module_state import (
    BATTLE_MODULE_UNLOADED_OR_REPLACED,
    BATTLE_MODULE_VERIFIED,
    BATTLE_POINTS,
    FIELD_FILE,
    _source_hash,
    observe_battle_module,
)


class DynamicBattleModuleStateTests(unittest.TestCase):
    def _log(self, module):
        return '\n'.join((
            '[1] Service.LDR <Info> ldr_ro.cpp:UnloadCRO:369: Unloading CRO "DllBattle"',
            f'[2] Service.LDR <Info> ldr_ro.cpp:LoadCRO:331: CRO "{module}" loaded at 0x006A9000, fixed_end=0x007C8000',
        ))

    def test_field_replacement_is_not_game_identity_failure(self):
        source = {point: _source_hash(FIELD_FILE, point) for point in BATTLE_POINTS}
        result = observe_battle_module(lambda address, size: source[address], self._log('DllField'))
        self.assertEqual(result['status'], BATTLE_MODULE_UNLOADED_OR_REPLACED)
        self.assertTrue(all(point['field_match'] for point in result['points']))

    def test_battle_module_requires_bytes_and_loader_event(self):
        from pokemon3ds_support.wild_module_state import BATTLE_FILE
        source = {point: _source_hash(BATTLE_FILE, point) for point in BATTLE_POINTS}
        result = observe_battle_module(lambda address, size: source[address], self._log('DllBattle'))
        self.assertEqual(result['status'], BATTLE_MODULE_VERIFIED)
        result = observe_battle_module(lambda address, size: source[address], self._log('DllField'))
        self.assertNotEqual(result['status'], BATTLE_MODULE_VERIFIED)


if __name__ == '__main__':
    unittest.main()


# Public fixtures are synthetic; production fingerprints remain immutable data.
def setUpModule():
    from unittest.mock import patch
    from pokemon3ds_support import wild_module_state as module
    from pokemon3ds_support import wild_fast_watch as watch, wild_fast_samples as samples
    global _signature_patches
    def synthetic(path, point):
        return bytes([1 if path == module.BATTLE_FILE else 2]) * 16
    _signature_patches = [patch.object(module, '_source_hash', synthetic),
                          patch.object(watch, '_source_hash', synthetic),
                          patch.object(samples, '_BATTLE_BYTES', (bytes([1])*16,)*2),
                          patch.object(samples, '_FIELD_BYTES', (bytes([2])*16,)*2)]
    for item in _signature_patches: item.start()
    globals()['_source_hash'] = synthetic

def tearDownModule():
    for item in reversed(_signature_patches): item.stop()
