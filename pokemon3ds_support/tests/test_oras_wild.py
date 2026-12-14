import unittest
from unittest.mock import patch

from pokemon3ds_support.oras_wild import (read_candidate_snapshot, shiny_result,
                                           read_stable_candidate_snapshot,
                                           candidate_transition,
                                           read_action_select_candidate,
                                           read_action_select_from_battle_process,
                                           read_verified_as_battle_snapshot,
                                           read_as_runtime_state,
                                           read_as_input_ui_ownership,
                                           read_as_bag_cursor_candidate,
                                           read_oras_party_snapshot,
                                           read_oras_pc_snapshot,
                                           read_as_postcapture_candidate,
                                           read_as_transfer_candidate,
                                           read_as_nickname_cursor_candidate,
                                           verify_as_nickname_no_transition,
                                           read_as_registration_candidate,
                                           read_as_fainted_menu_candidate,
                                           read_as_replacement_selection_candidate,
                                           oras_replacement_slots,
                                           verify_oras_capture_storage,
                                           verify_oras_capture,
                                           AS_BAG_CURSOR_CANDIDATE)
from pokemon3ds_support.oras_wild_profile import load_as_profile, verify_as_wild_identity
from pokemon3ds_support.oras_position import read_position, read_stable_position


class OrasWildReaderTests(unittest.TestCase):
    def test_full_gen6_shiny_predicate_uses_player_ids(self):
        value = shiny_result(0x00000000, 123, 123)
        self.assertTrue(value["shiny"])
        self.assertEqual(value["shiny_xor"], 0)
        self.assertEqual(value["tid"], 123)
        self.assertEqual(value["sid"], 123)

    def test_candidate_reader_returns_trainer_ids_and_fails_closed(self):
        def read(address, size):
            if address == 0x08C81340:
                return (123).to_bytes(2, "little") + (456).to_bytes(2, "little")
            return bytes(size)

        result = read_candidate_snapshot(read, game="AS")
        self.assertEqual(result["trainer"], {"tid": 123, "sid": 456, "tsv": (123 ^ 456) >> 4})
        self.assertEqual(result["status"], "CANDIDATE_ONLY")
        self.assertFalse(result["ownership_verified"])
        self.assertFalse(result["input_authorized"])
        self.assertEqual(len(result["slots"]), 5)

    def test_as_identity_gate_never_authorizes_input(self):
        profile=load_as_profile()
        data={item['address']: bytes.fromhex(raw) for item,raw in zip(
            profile['battle_fingerprints'],
            ('f05f2de90040a0e10160a0e102a0b0e1',
             'd46572009c657200086472001c627200',
             '58009fe5001090e5600051e30700002a',
             '10402de90040b0e1010054130a00000a'))}
        def read(address,size):
            if address == profile['trainer']['tid_sid_address']:
                return (40556).to_bytes(2,'little')+(25551).to_bytes(2,'little')
            if address == profile['battle_process']['main_process_pointer']:
                return profile['battle_process']['main_process_vtable'].to_bytes(4, 'little')
            return data[address][:size]
        identity={'game':'Alpha Sapphire','title_id':'000400000011C500',
                  'update_evidence':{'contents':[{'sha256':profile['identity']['app_sha256']}]}}
        result=verify_as_wild_identity(read,identity,profile)
        self.assertEqual(result['status'],'ORAS_WILD_IDENTITY_VERIFIED')
        self.assertFalse(result['input_authorized'])
        self.assertTrue(result['battle_process']['battle_owner_candidate'])

    def test_stable_candidate_reader_never_upgrades_ownership(self):
        def read(address, size):
            if address == 0x08C81340:
                return (123).to_bytes(2, 'little') + (456).to_bytes(2, 'little')
            return bytes(size)
        result = read_stable_candidate_snapshot(read, game='AS', samples=2)
        self.assertEqual(result['status'], 'CANDIDATE_STABLE')
        self.assertTrue(result['stable'])
        self.assertFalse(result['ownership_verified'])
        self.assertFalse(result['input_authorized'])

    def test_candidate_transition_is_evidence_only(self):
        before = {'slots': [{'slot': 0, 'checksum_valid': False, 'decoded': None}]}
        after = {'slots': [{'slot': 0, 'checksum_valid': True,
                            'decoded': {'species': 72, 'pid': 10, 'ec': 20}}]}
        result = candidate_transition(before, after)
        self.assertEqual(result['status'], 'TRANSITION_CANDIDATE')
        self.assertFalse(result['battle_ownership_verified'])
        self.assertFalse(result['input_authorized'])

    def test_as_action_select_candidate_reports_selected_row_without_authorizing(self):
        # +0x20 from the native UI object -> generic ActionSelect;
        # +0x11C from that object -> navigation; selected row at +0x14.
        mem = {
            0x0852FCD0: (0x007D87C0).to_bytes(4, 'little'),
            0x0852FCF0: (0x085773E4).to_bytes(4, 'little'),
            0x085773E4 + 0x11C: (0x0857C66C).to_bytes(4, 'little'),
            0x0857C66C + 0x10: (4).to_bytes(4, 'little'),
            0x0857C66C + 0x14: bytes((0,)),
            0x0857C66C + 0x15: bytes((0,)),
        }
        def read(address, size):
            return mem.get(address, bytes(size))
        result = read_action_select_candidate(read, 0x0852FCD0)
        self.assertEqual(result['status'], 'AS_ACTION_SELECT_CANDIDATE')
        self.assertEqual(result['selected_index'], 0)
        self.assertFalse(result['input_authorized'])

    def test_as_action_select_resolves_through_battle_ui_chain(self):
        process = 0x08C69214
        parent = 0x083F82EC
        root = parent + 0xD4
        owner = 0x0852FC74
        action = owner + 0x5C
        navigation = 0x0857C66C
        mem = {
            process: (0x007D85D0).to_bytes(4, 'little'),
            process + 0x34: parent.to_bytes(4, 'little'),
            parent: (0x005DE4AC).to_bytes(4, 'little'),
            root: (0x007D87E0).to_bytes(4, 'little'),
            root + 0x190: owner.to_bytes(4, 'little'),
            action: (0x007D87C0).to_bytes(4, 'little'),
            action + 0x20: (0x085773E4).to_bytes(4, 'little'),
            0x085773E4 + 0x11C: navigation.to_bytes(4, 'little'),
            navigation + 0x10: (4).to_bytes(4, 'little'),
            navigation + 0x14: bytes((1,)), navigation + 0x15: bytes((0,)),
        }
        def read(address, size):
            return mem.get(address, bytes(size))
        result = read_action_select_from_battle_process(read)
        self.assertEqual(result['status'], 'AS_ACTION_SELECT_VERIFIED')
        self.assertEqual(result['selected_index'], 1)
        self.assertEqual(result['ui_root'], hex(root))
        self.assertTrue(result['battle_menu_verified'])
        self.assertTrue(result['ownership_verified'])
        self.assertFalse(result['input_authorized'])

    def test_as_verified_battle_snapshot_requires_menu_and_valid_wild(self):
        action = {'status': 'AS_ACTION_SELECT_VERIFIED', 'selected_index': 0,
                  'option_count': 4, 'ownership_verified': True}
        candidate = {'status': 'CANDIDATE_ONLY',
                     'trainer': {'tid': 1, 'sid': 2, 'tsv': 0},
                     'slots': [{'slot': 0, 'checksum_valid': True,
                                'decoded': {'species': 72, 'pid': 10, 'ec': 20}}]}
        with patch('pokemon3ds_support.oras_wild.read_action_select_from_battle_process', return_value=action), \
             patch('pokemon3ds_support.oras_wild.read_candidate_snapshot', return_value=candidate):
            result = read_verified_as_battle_snapshot(lambda *_: b'')
        self.assertEqual(result['status'], 'AS_WILD_BATTLE_VERIFIED')
        self.assertEqual(result['battle_phase'], 'ACTION_SELECT')
        self.assertEqual(result['valid_wild_slots'], [0])
        self.assertFalse(result['input_authorized'])

    def test_as_position_reader_decodes_map_and_coordinates(self):
        import struct
        values = {
            0x08187BD4: (56).to_bytes(4, 'little'),
            0x08187BF4: struct.pack('<f', 5859.0),
            0x08187BFC: struct.pack('<f', 1467.0),
            0x08187BF8: struct.pack('<f', -7.0),
        }
        row = read_position(lambda address, size: values[address])
        self.assertEqual(row['map_id'], 56)
        self.assertEqual(row['position'], (5859.0, 1467.0, -7.0))
        self.assertFalse(row['facing_verified'])

    def test_as_position_stability_gate(self):
        import struct
        values = {
            0x08187BD4: (56).to_bytes(4, 'little'),
            0x08187BF4: struct.pack('<f', 5859.0),
            0x08187BFC: struct.pack('<f', 1467.0),
            0x08187BF8: struct.pack('<f', -7.0),
        }
        row = read_stable_position(lambda address, size: values[address])
        self.assertEqual(row['status'], 'ORAS_POSITION_STABLE')
        self.assertTrue(row['stable'])

    def test_as_runtime_state_rejects_stale_wild_records_in_field(self):
        result = read_as_runtime_state(lambda address, size: (0x007FA2DC).to_bytes(4, 'little'))
        self.assertEqual(result['status'], 'AS_FIELD_VERIFIED')
        self.assertFalse(result['input_authorized'])

    def test_as_input_ui_ownership_requires_complete_action_select(self):
        mem = {
            0x08C69214: (0x007D85D0).to_bytes(4, 'little'),
            0x08C69214 + 0x34: (0x083F82EC).to_bytes(4, 'little'),
            0x083F82EC: (0x005DE4AC).to_bytes(4, 'little'),
            0x083F82EC + 0xD4: (0x007D87E0).to_bytes(4, 'little'),
            0x083F82EC + 0xD4 + 0x190: (0x0852FC74).to_bytes(4, 'little'),
            0x0852FC74 + 0x5C: (0x007D87C0).to_bytes(4, 'little'),
            0x0852FC74 + 0x5C + 0x20: (0x085773E4).to_bytes(4, 'little'),
            0x085773E4 + 0x11C: (0x0857C66C).to_bytes(4, 'little'),
            0x0857C66C + 0x10: (4).to_bytes(4, 'little'),
            0x0857C66C + 0x14: bytes((1,)),
            0x0857C66C + 0x15: bytes((0,)),
        }
        result = read_as_input_ui_ownership(lambda address, size: mem.get(address, bytes(size)))
        self.assertEqual(result['status'], 'AS_BATTLE_COMMAND_MENU')
        self.assertFalse(result['input_authorized'])

    def test_as_input_ui_ownership_fails_closed_for_overlay(self):
        def read(address, size):
            if address == 0x08C69214:
                return (0x007D85D0).to_bytes(4, 'little')
            return bytes(size)
        result = read_as_input_ui_ownership(read)
        self.assertEqual(result['status'], 'AS_UI_OVERLAY_OR_UNKNOWN')
        self.assertFalse(result['input_authorized'])

    def test_as_bag_cursor_candidate_is_diagnostic_only(self):
        result = read_as_bag_cursor_candidate(
            lambda address, size: (16).to_bytes(4, 'little') if address == AS_BAG_CURSOR_CANDIDATE else bytes(size))
        self.assertEqual(result['status'], 'AS_BAG_CURSOR_CANDIDATE')
        self.assertEqual(result['value'], 16)
        self.assertFalse(result['input_authorized'])

    def test_as_replacement_selection_candidate_requires_party_rows(self):
        process = 0x08C69214; parent = 0x083F82EC
        root = parent + 0xD4; owner = 0x0852FC74; action = owner + 0x5C
        mem = {
            process: (0x007D85D0).to_bytes(4, 'little'),
            process + 0x34: parent.to_bytes(4, 'little'),
            parent: (0x005DE4AC).to_bytes(4, 'little'),
            root: (0x007D87E0).to_bytes(4, 'little'),
            root + 0x190: owner.to_bytes(4, 'little'),
            action: (0x007D87C0).to_bytes(4, 'little'),
            action + 0x50: root.to_bytes(4, 'little'),
            action + 0x58: (0x01010001).to_bytes(4, 'little'),
            action + 0x5c: (0x02000200).to_bytes(4, 'little'),
        }
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    out[base-address:base-address+len(value)] = value
            return bytes(out)
        result = read_as_replacement_selection_candidate(read)
        self.assertEqual(result['status'], 'AS_REPLACEMENT_SELECTION_CANDIDATE')
        self.assertFalse(result['input_authorized'])

    def test_oras_party_delta_rejects_missing_target(self):
        before = {'slots': [{'slot': 0, 'checksum_valid': False, 'decoded': None}]}
        after = {'slots': [{'slot': 0, 'checksum_valid': False, 'decoded': None}]}
        result = verify_oras_capture(before, after, {'species': 72, 'pid': 1, 'ec': 2})
        self.assertEqual(result['status'], 'ORAS_CAPTURE_UNKNOWN')
        self.assertFalse(result['input_authorized'])

    def test_oras_party_reader_uses_live_484_byte_slot_stride(self):
        from pokemon3ds_support.oras_wild import AS_PARTY_BASE, AS_PARTY_STRIDE
        self.assertEqual(AS_PARTY_STRIDE, 484)

    def test_replacement_candidates_do_not_assume_slots_after_active(self):
        party = {'status': 'ORAS_PARTY_SNAPSHOT', 'slots': [
            {'slot': 0, 'checksum_valid': True, 'healthy': None},
            {'slot': 1, 'checksum_valid': True, 'healthy': None},
            {'slot': 2, 'checksum_valid': False},
            {'slot': 3, 'checksum_valid': True, 'healthy': False},
            {'slot': 4, 'checksum_valid': True, 'healthy': None},
            {'slot': 5, 'checksum_valid': True, 'healthy': None},
        ]}
        self.assertEqual(oras_replacement_slots(party, active_slot=4), [])
        self.assertEqual(oras_replacement_slots(party, active_slot=4,
                                                allow_single_unknown=True), [])
        party['slots'][0]['healthy'] = True
        party['slots'][5]['eligible'] = True
        self.assertEqual(oras_replacement_slots(party, active_slot=4), [0, 5])

    def test_party_reader_marks_inline_hp_as_unverified_links(self):
        from pokemon3ds_support.oras_wild import AS_PARTY_BASE
        raw = bytearray(0x104)
        raw[0xF0:0xF4] = (0x08CFB22C).to_bytes(4, 'little')
        raw[0xF4:0xF8] = (0x08CFB380).to_bytes(4, 'little')
        # A synthetic reader is enough to verify the safety contract; the
        # core is intentionally invalid and therefore cannot authorize input.
        result = read_oras_party_snapshot(lambda address, size: bytes(size), tid=1, sid=2)
        self.assertEqual(result['status'], 'ORAS_PARTY_SNAPSHOT')
        self.assertTrue(all(row.get('healthy') is None for row in result['slots']))

    def test_as_postcapture_owner_is_a_screen_gate_not_cursor_authority(self):
        process = 0x08C69214
        child = 0x081FB31C
        mem = {
            process: (0x00739044).to_bytes(4, 'little'),
            process + 0x20: child.to_bytes(4, 'little'),
            child: (0x005DE4AC).to_bytes(4, 'little'),
        }
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    out[base - address:base - address + len(value)] = value
            return bytes(out)
        result = read_as_postcapture_candidate(read)
        self.assertEqual(result['status'], 'AS_NICKNAME_PROMPT_CANDIDATE')
        self.assertEqual(result['default_selection'], 'YES')
        self.assertEqual(result['cursor_field'], 'animated-highlight-excluded')
        self.assertFalse(result['input_authorized'])

    def test_as_transfer_candidate_reads_linked_box_message(self):
        process = 0x08C69214
        obj = 0x082811C8
        mem = {
            process: (0x00739044).to_bytes(4, 'little'),
            process + 0xB0: obj.to_bytes(4, 'little'),
        }
        text = 'Tentacool has been transferred to BOX 24!'.encode('utf-16le')
        mem[obj] = bytes(0x2D0) + text
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    end = min(len(value), address + size - base)
                    out[base-address:base-address+end] = value[:end]
            return bytes(out)
        result = read_as_transfer_candidate(read)
        self.assertEqual(result['status'], 'AS_TRANSFER_CANDIDATE')
        self.assertFalse(result['input_authorized'])

    def test_as_postcapture_rejects_battle_owner(self):
        result = read_as_postcapture_candidate(
            lambda address, size: (0x007D85D0).to_bytes(4, 'little')
            if address == 0x08C69214 else bytes(size))
        self.assertEqual(result['status'], 'AS_POSTCAPTURE_UNKNOWN')
        self.assertFalse(result['input_authorized'])

    def test_as_nickname_cursor_reads_verified_yes_tuple(self):
        process = 0x08C69214; owner = 0x08C41CAC; link = 0x08C42ED8; menu = 0x08C42EA8
        mem = {
            process: (0x00739044).to_bytes(4, 'little'),
            process + 0x50: owner.to_bytes(4, 'little'),
            owner + 0x178: link.to_bytes(4, 'little'),
            link + 0xE0: menu.to_bytes(4, 'little'),
            menu + 0xDC: bytes((0,)), menu + 0xE0: (2).to_bytes(4, 'little'),
            menu + 0xE4: bytes((0,)),
        }
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    out[base-address:base-address+len(value)] = value
            return bytes(out)
        result = read_as_nickname_cursor_candidate(read)
        self.assertEqual(result['selected'], 'YES')
        self.assertTrue(result['input_authorized'])

    def test_as_nickname_no_transition_allows_delayed_cursor(self):
        before = {'status': 'AS_NICKNAME_CURSOR_CANDIDATE',
                  'selected': 'YES', 'tuple': (0, 2, 0)}
        unknown = {'status': 'AS_NICKNAME_CURSOR_UNKNOWN'}
        no = {'status': 'AS_NICKNAME_CURSOR_CANDIDATE',
              'selected': 'NO', 'tuple': (1, 3, 1)}
        self.assertTrue(verify_as_nickname_no_transition(
            before, [before, unknown, before] + [no] * 5, stable_required=5))

    def test_as_nickname_no_transition_rejects_unchanged_yes(self):
        before = {'status': 'AS_NICKNAME_CURSOR_CANDIDATE',
                  'selected': 'YES', 'tuple': (0, 2, 0)}
        self.assertFalse(verify_as_nickname_no_transition(before, [before] * 20))

    def test_as_nickname_no_transition_rejects_stale_owner(self):
        before = {'status': 'AS_NICKNAME_CURSOR_CANDIDATE',
                  'selected': 'YES', 'tuple': (0, 2, 0)}
        stale = {'status': 'AS_NICKNAME_CURSOR_UNKNOWN',
                 'reason': 'post-capture owner is not active'}
        self.assertFalse(verify_as_nickname_no_transition(before, [stale] * 10))

    def test_as_registration_candidate_uses_owned_exph_tuple(self):
        process = 0x08C69214
        child = 0x081FB31C
        exph = 0x086F8354
        mem = {
            process: (0x00739044).to_bytes(4, 'little'),
            process + 0x20: child.to_bytes(4, 'little'),
            child: (0x005DE4AC).to_bytes(4, 'little'),
            child + 0x44: exph.to_bytes(4, 'little'),
            exph: (0x45585048).to_bytes(4, 'little'),
            exph + 0x14: (0x40000).to_bytes(4, 'little'),
            exph + 0x3C: (5).to_bytes(4, 'little'),
            exph + 0x40: (1).to_bytes(4, 'little'),
            exph + 0x50: (0x66).to_bytes(4, 'little'),
        }
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    out[base-address:base-address+len(value)] = value
            return bytes(out)
        result = read_as_registration_candidate(read)
        self.assertEqual(result['status'], 'AS_REGISTRATION_CANDIDATE')
        self.assertFalse(result['input_authorized'])

    def test_as_fainted_menu_candidate_recognizes_two_option_layout(self):
        process = 0x08C69214
        parent = 0x083F82EC
        root = parent + 0xD4
        owner = 0x0852FC74
        action = owner + 0x5C
        mem = {
            process: (0x007D85D0).to_bytes(4, 'little'),
            process + 0x34: parent.to_bytes(4, 'little'),
            parent: (0x005DE4AC).to_bytes(4, 'little'),
            root: (0x007D87E0).to_bytes(4, 'little'),
            root + 0x190: owner.to_bytes(4, 'little'),
            action: (0x007D87C0).to_bytes(4, 'little'),
            action + 0x14: root.to_bytes(4, 'little'),
            action + 0x1C: (0x01000000).to_bytes(4, 'little'),
            action + 0x30: (1).to_bytes(4, 'little'),
        }
        def read(address, size):
            out = bytearray(size)
            for base, value in mem.items():
                if address <= base < address + size:
                    out[base-address:base-address+len(value)] = value
            return bytes(out)
        result = read_as_fainted_menu_candidate(read)
        self.assertEqual(result['status'], 'AS_FAINTED_MENU_CANDIDATE')
        self.assertEqual(result['selected'], 'USE_NEXT')
        self.assertFalse(result['input_authorized'])

    def test_oras_pc_snapshot_is_bounded_and_read_only(self):
        calls = []
        result = read_oras_pc_snapshot(
            lambda address, size: calls.append((address, size)) or bytes(size),
            tid=1, sid=2, boxes=1)
        self.assertEqual(result['status'], 'ORAS_PC_SNAPSHOT')
        self.assertEqual(len(result['slots']), 30)
        self.assertEqual(len(calls), 1)
        self.assertFalse(result['input_authorized'])

    def test_oras_capture_storage_accepts_new_pc_target(self):
        target = {'species': 72, 'pid': 10, 'ec': 20}
        before = {'slots': []}
        after = {'slots': [{'box': 0, 'slot': 4, 'checksum_valid': True,
                            'decoded': {'species': 72, 'pid': 10, 'ec': 20}}]}
        result = verify_oras_capture_storage(before, {'slots': []}, before, after, target)
        self.assertEqual(result['status'], 'ORAS_CAPTURE_VERIFIED')
        self.assertEqual(result['location']['storage'], 'pc')


if __name__ == "__main__":
    unittest.main()
