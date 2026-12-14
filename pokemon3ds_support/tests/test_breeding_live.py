import unittest
from pathlib import Path

from pokemon3ds_support.breeding_live import predict_live_waiting_egg


class _FakeGDB:
    def __init__(self):
        root = Path(__file__).resolve().parents[1]
        from pokemon3ds_support.tests.synthetic_pk6 import record
        seed = int("EF55F8920E3307AC",16).to_bytes(8,"little")
        items = bytearray(0xC00)
        items[0:2] = (632).to_bytes(2, 'little')
        items[2:4] = (1).to_bytes(2, 'little')
        self.data = {
            0x08C80124: b'\x01', 0x08C8012C: seed,
            0x08C7FF44: b'\x01', 0x08C7FF4C: record(species=132,language=8,item=280),
            0x08C80034: b'\x01', 0x08C8003C: record(species=2,ivs=(1,31,20,1,11,19)),
            0x08C67564: bytes(items),
        }

    def read(self, address, size):
        return self.data[address][:size]


class BreedingLiveTests(unittest.TestCase):
    def test_missing_trainer_identity_fails_closed(self):
        from pokemon3ds_support.breeding_live import BreedingReadError
        with self.assertRaises(BreedingReadError):
            predict_live_waiting_egg(_FakeGDB(), trainer=None)

    def test_live_reader_uses_parent_metadata_and_predictor(self):
        result = predict_live_waiting_egg(_FakeGDB(), trainer={'tid': 10000, 'sid': 29471, 'tsv': 1344})
        prediction = result['prediction']
        self.assertTrue(result['masuda'])
        self.assertTrue(result['shiny_charm'])
        self.assertEqual(result['male']['species'], 2)
        self.assertEqual(result['female']['species'], 132)
        self.assertEqual(prediction['nature'], 'Timid')
        self.assertEqual(prediction['ec'], 0xF71F9160)
        self.assertEqual(prediction['pid'], 0x7E1B9AEE)
        self.assertFalse(prediction['shiny'])
        self.assertEqual(prediction['tsv'], 1344)
        self.assertEqual(prediction['tid'], 10000)
        self.assertEqual(prediction['sid'], 29471)

    def test_foreign_parent_ids_do_not_disable_masuda(self):
        from unittest.mock import patch
        from pokemon3ds_support import breeding_live
        p1 = {'species': 132, 'tid': 111, 'sid': 222, 'language_id': 8,
              'held_item_id': 280, 'ivs': {'HP':31,'Attack':31,'Defense':31,
              'SpAttack':31,'SpDefense':31,'Speed':31}}
        p2 = {'species': 2, 'tid': 333, 'sid': 444, 'language_id': 2,
              'held_item_id': 0, 'ivs': {'HP':1,'Attack':31,'Defense':20,
              'SpAttack':1,'SpDefense':11,'Speed':19}}
        with patch.object(breeding_live, '_parent', side_effect=[p1, p2]):
            result = breeding_live.predict_live_waiting_egg(
                _FakeGDB(), trainer={'tid': 10000, 'sid': 29471, 'tsv': 1344})
        self.assertTrue(result['masuda'])


if __name__ == '__main__':
    unittest.main()
