import unittest,json,struct
from pathlib import Path
from unittest.mock import Mock
from pokemon3ds_support.state_observer import inspect_xy_player,inspect_xy_candidates,XYRamReader
ROOT=Path(__file__).parents[1]/'captures/third_state_pass'
class StateEvidenceTests(unittest.TestCase):
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_turn_and_three_steps(self):
        labels=['03_overworld','04_up_turn','05_up_move','06_up_move','07_up_move','08_left_turn']
        rows=[inspect_xy_player((ROOT/n/'resident.bin').read_bytes()[0x7000:0x7200]) for n in labels]
        self.assertEqual([r['position_candidate'][2] for r in rows],[9891,9891,9873,9855,9837,9837])
        self.assertEqual([r['direction_candidate'] for r in rows],[2,0,0,0,0,2])
        self.assertTrue(all(r['readiness_verified'] is False for r in rows))
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_nickname_cursor_revisit(self):
        for names,off in [(['26_nickname_menu','26b_nickname_down','26c_nickname_up'],0xd34),(['28_nickname_yes','28b_nickname_no','28c_nickname_yes'],0x1828)]:
            values=[]
            for n in names:
                b=bytes.fromhex(json.loads((ROOT/n/'transitions.jsonl').read_text().splitlines()[-1])['event'])
                values.append(struct.unpack_from('<I',b,off)[0])
            self.assertEqual(values,[0,1,0])
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_dialogue_buffer_cannot_distinguish_page(self):
        rows=[bytes.fromhex(json.loads((ROOT/n/'transitions.jsonl').read_text().splitlines()[-1])['event']) for n in ['18_crew','19_h_meister']]
        self.assertEqual(rows[0][0x21d0:0x2350],rows[1][0x21d0:0x2350])
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_starter_cursor_not_in_event_capture(self):
        rows=[bytes.fromhex(json.loads((ROOT/n/'transitions.jsonl').read_text().splitlines()[-1])['event']) for n in ['35_fennekin','36_froakie']]
        self.assertEqual(*rows)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_real_third_pk6_presence(self):
        d=Path(__file__).parents[1]/'captures/20260921T135926.658273Z'
        g=Mock();g.read.side_effect=[(d/'00087_party.bin').read_bytes(),(d/'00087_party_confirm.bin').read_bytes()]
        result=XYRamReader(g,{'tid':12345,'sid':20255},'third')()
        self.assertEqual(result.state,'PK6_PRESENT');self.assertEqual(result.evidence['pokemon']['species'],656)
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_torn_pk6_fails(self):
        d=Path(__file__).parents[1]/'captures/20260921T135926.658273Z';b=(d/'00087_party.bin').read_bytes();a=bytearray(b);a[0]^=1
        g=Mock();g.read.side_effect=[bytes(a),b]
        with self.assertRaises(ValueError):XYRamReader(g,{'tid':12345,'sid':20255},'third')()
    def test_short_location(self):
        with self.assertRaises(ValueError):inspect_xy_player(bytes(12))
    def test_object_type_follows_pointer(self):
        b=bytearray(0x200);struct.pack_into('<I',b,0x1c,0x08803cd0);struct.pack_into('<I',b,0x28,1)
        g=Mock();g.read.side_effect=[bytes(b),bytes(b),struct.pack('<I',0x599294),struct.pack('<I',0x08803cd0)]
        r=inspect_xy_candidates(g);self.assertEqual(r['candidate_state'],'STARTER_SELECTION_OBJECT');self.assertFalse(r['readiness_verified'])
    @unittest.skip("Private capture/game-code replay excluded from public distribution")
    def test_menu_pointer_chain_relocates(self):
        for name,cursor,count in [('26_nickname_menu',0,4),('26b_nickname_down',1,4),('26c_nickname_up',0,4),('28_nickname_yes',0,2),('28b_nickname_no',1,2),('28c_nickname_yes',0,2)]:
            s=json.loads((ROOT/name/'transitions.jsonl').read_text().splitlines()[-1]);player=bytes.fromhex(s['player']);event=bytes.fromhex(s['event'])
            def read(addr,size):
                base,data=(0x08c67000,player) if addr>=0x08c67000 else (0x08803000,event)
                result=data[addr-base:addr-base+size]
                if len(result)!=size:raise ValueError('Outside recorded region')
                return result
            g=Mock();g.read.side_effect=read;r=inspect_xy_candidates(g)
            self.assertEqual(r['menu_candidate']['cursor'],cursor)
            self.assertEqual(r['menu_candidate']['options'],count)
            self.assertFalse(r['readiness_verified'])
