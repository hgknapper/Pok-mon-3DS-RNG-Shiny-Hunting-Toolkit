import hashlib
from pathlib import Path
import struct
import unittest
from pokemon3ds_support.pokemon import decode, decode_ability_id, decode_nickname, decrypt, shiny_xor, PERMS

from pokemon3ds_support.tests.synthetic_pk6 import record
FIXTURES={'castform.pk6':record(species=351,nickname='Castform',encrypted=False),
          'shiny_tropius.pk6':record(species=357,pid=12345^20255^13,encrypted=False)}

class PokemonTests(unittest.TestCase):
    def test_synthetic_fixture_identity(self):
        # Known synthetic species and full raw shiny XOR.
        castform=decode(FIXTURES['castform.pk6'],encrypted=False)
        tropius=decode(FIXTURES['shiny_tropius.pk6'],encrypted=False)
        self.assertEqual(castform['species'],351)
        self.assertFalse(castform['shiny'])
        self.assertEqual(tropius['species'],357)
        self.assertTrue(tropius['shiny'])
        self.assertEqual(tropius['shiny_xor'],13)
    def test_bounded_nickname_uses_checksum_validated_pk6(self):
        self.assertEqual(decode_nickname(FIXTURES['castform.pk6'], encrypted=False), 'Castform')

    def test_ability_id_is_available_without_mutating_decode_schema(self):
        raw=FIXTURES['castform.pk6']
        self.assertEqual(decode_ability_id(raw, encrypted=False),raw[0x14])
        self.assertNotIn('ability_id',decode(raw,encrypted=False))

    def test_all_shuffle_selectors(self):
        # Synthetic encryption of independent plaintext fixtures exercises every
        # shuffle selector. This is a round-trip test, not a live capture oracle.
        for fixture in FIXTURES.values():
            for selector in range(32):
                raw=bytearray(fixture)
                ec=(int.from_bytes(raw[:4],'little')&~(31<<13))|(selector<<13)
                struct.pack_into('<I',raw,0,ec)
                wire=bytearray(raw)
                for target,source in enumerate(PERMS[selector%24]):
                    source=int(source)
                    wire[8+56*source:8+56*(source+1)]=raw[8+56*target:8+56*(target+1)]
                seed=ec
                for offset in range(8,232,2):
                    seed=(seed*0x41C64E6D+0x6073)&0xffffffff
                    struct.pack_into('<H',wire,offset,struct.unpack_from('<H',wire,offset)[0]^(seed>>16))
                self.assertEqual(decrypt(wire),raw)
                self.assertEqual(decode(wire),decode(raw,encrypted=False))
    def test_empty_and_corrupt_rejected(self):
        with self.assertRaises(ValueError):decode(bytes(232),encrypted=False)
        raw=bytearray(FIXTURES['castform.pk6']);raw[10]^=1
        with self.assertRaises(ValueError):decode(raw,encrypted=False)
    def test_generation6_shiny_boundary_and_owner(self):
        self.assertEqual(shiny_xor(0x0000000f,0,0),15)
        self.assertEqual(shiny_xor(0x00000010,0,0),16)
        p=decode(FIXTURES['shiny_tropius.pk6'],encrypted=False,trainer={'tid':1,'sid':2})
        self.assertTrue(p['shiny'])
        self.assertFalse(p['player_ids_match'])
