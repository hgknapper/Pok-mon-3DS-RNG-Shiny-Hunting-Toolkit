import struct
import unittest

from pokemon3ds_support.autocatch_dialogue import (classify_after_level_up,
                                                   decide_dialogue,
                                                   level_up_action_authorized,
                                                   level_up_progression_gap,
                                                   level_up_page_advanced,
                                                   level_up_initial_action_authorized,
                                                   active_level_two_a_authorized,
                                                   move_learning_candidate_authorized)
from pokemon3ds_support.dialogue_reader import (DialogueObservation,
                                                 DialogueSequenceTracker,
                                                 decode_gen6_pages,
                                                 read_active_battle_dialogue,
                                                 read_current_dialogue,
                                                 read_experience_dialogue,
                                                 decode_battle_substitution_name,
                                                 read_battle_name_substitutions)
from pokemon3ds_support.battle_event_tracker import classify_battle_event
from pokemon3ds_support.battle_text_mapping import event_for_verified_rom_entry
from pokemon3ds_support.research.xy_registration_detector import (
    NICKNAME_TUPLE, REGISTRATION_TUPLE, TRANSFER_TUPLE)


def memory(values, text="", *, child=0x08014000, vtable=0x006AC2E4):
    mem = {}
    def put(address, data): mem[address] = bytes(data)
    def word(value): return struct.pack('<I', value)
    put(0x005EDA08, word(0x08010000))
    context=bytearray(0x200); struct.pack_into('<I',context,0x14,0x08011000); put(0x08010000,context)
    manager=bytearray(0x80); struct.pack_into('<I',manager,0x10,0x08012000); put(0x08011000,manager)
    handle=bytearray(0x80); struct.pack_into('<I',handle,0x0c,0x08013000); put(0x08012000,handle)
    process=bytearray(0x100); struct.pack_into('<I',process,0x44,child); put(0x08013000,process)
    raw=bytearray(0x300); struct.pack_into('<I',raw,0,vtable)
    for off,value in zip((0x08c,0x094,0x0a0,0x138,0x144,0x1c0),values):
        struct.pack_into('<I',raw,off,value)
    encoded=text.encode('utf-16le')
    raw[0x270:0x270+len(encoded)] = encoded
    put(child,raw)
    def read(address,size):
        if address not in mem: raise OSError(hex(address))
        return mem[address][:size]
    return read


def experience_memory(message_id, kind, *, animations=(1,0)):
    base=memory(TRANSFER_TUPLE)
    calls=[0]
    def read(address,size):
        if address == 0x08013000:
            raw=bytearray(base(address,size));struct.pack_into('<I',raw,0,0x00783DD0)
            struct.pack_into('<I',raw,0x34,0x08015000);return bytes(raw)
        if address == 0x08015000:
            raw=bytearray(0x300);struct.pack_into('<I',raw,0,0x0059BAE8)
            struct.pack_into('<I',raw,0x08,message_id);struct.pack_into('<I',raw,0x74,message_id)
            struct.pack_into('<I',raw,0x38,0x45585048);struct.pack_into('<I',raw,0x4c,kind)
            struct.pack_into('<I',raw,0x168,animations[min(calls[0],len(animations)-1)])
            calls[0]+=1;return bytes(raw)
        return base(address,size)
    return read


class DialogueReaderTests(unittest.TestCase):
    def test_nickname_text_overrides_transfer_like_tuple(self):
        result=read_current_dialogue(memory(TRANSFER_TUPLE,'Give a nickname to the\ncaught ?'))
        self.assertTrue(result.verified)
        self.assertEqual(result.message_id,'NICKNAME_PROMPT')

    def test_transfer_text(self):
        result=read_current_dialogue(memory(TRANSFER_TUPLE,' has been transferred to\nBox 1!'))
        self.assertTrue(result.verified)
        self.assertEqual(result.message_id,'TRANSFER_TO_BOX')
        self.assertEqual(decide_dialogue(result)['decision'],'DISMISS_TRANSFER')

    def test_registration_tuple_without_text(self):
        result=read_current_dialogue(memory(REGISTRATION_TUPLE))
        self.assertTrue(result.verified)
        self.assertEqual(result.message_id,'POKEDEX_REGISTRATION')

    def test_unknown_owned_text_is_not_authorized(self):
        result=read_current_dialogue(memory(NICKNAME_TUPLE,'Something unrelated.'))
        self.assertFalse(result.verified)
        self.assertEqual(decide_dialogue(result)['decision'],'STOP_UNKNOWN')

    def test_variable_names_do_not_change_move_or_gotcha_identity(self):
        gotcha=read_current_dialogue(memory(TRANSFER_TUPLE,'Gotcha! Flabebe was caught!'))
        move=read_current_dialogue(memory(TRANSFER_TUPLE,'Bulbasaur wants to learn the move Take Down.'))
        self.assertEqual(gotcha.message_id,'GOTCHA')
        self.assertEqual(decide_dialogue(gotcha)['decision'],'CAPTURE_SUCCESS_CANDIDATE')
        self.assertEqual(move.message_id,'MOVE_LEARNING_INTRO')
        self.assertEqual(decide_dialogue(move)['decision'],'HANDLE_MOVE_LEARNING')

    def test_wrong_vtable_fails_closed(self):
        result=read_current_dialogue(memory(NICKNAME_TUPLE,'Give a nickname to the caught ?',vtable=1))
        self.assertFalse(result.verified)

    def test_changing_owner_is_stale(self):
        first=memory(TRANSFER_TUPLE,' has been transferred to Box 1!',child=0x08014000)
        second=memory(TRANSFER_TUPLE,' has been transferred to Box 1!',child=0x08015000)
        readers=[first,second]
        # Each complete observation starts at ROOT. Select its owner there.
        current=[None]
        roots=[0]
        def read(address,size):
            if address == 0x005EDA08:
                current[0]=readers[min(roots[0],1)]
                roots[0] += 1
            return current[0](address,size)
        result=read_current_dialogue(read)
        self.assertFalse(result.verified)
        self.assertIn('disagree',result.reason)

    def test_decision_tree_never_authorizes_unverified_message(self):
        result=decide_dialogue(DialogueObservation(message_id='NICKNAME_PROMPT',active=True))
        self.assertEqual(result['decision'],'STOP_UNKNOWN')

    def test_level_up_id_ignores_animation_volatility(self):
        result=read_experience_dialogue(experience_memory(0x625,0x00040003))
        self.assertTrue(result.verified)
        self.assertEqual(result.message_id,'LEVEL_UP_DIALOGUE')
        self.assertEqual(result.runtime_message_id,0x625)
        self.assertEqual(decide_dialogue(result)['decision'],'ADVANCE_LEVEL_UP')

    def test_raw_exph_id_is_not_a_rom_entry_mapping(self):
        result=read_active_battle_dialogue(experience_memory(0x63c,0x00040005))
        self.assertTrue(result.active)
        self.assertEqual(result.runtime_message_id,0x63c)
        self.assertEqual(result.text_mapping_status,'RUNTIME_ID_UNMAPPED')
        event=classify_battle_event(result)
        self.assertEqual(event.event,'UNKNOWN')
        self.assertFalse(event.verified)

    def test_rom_catalogue_needs_a_live_resource_pair(self):
        entry=event_for_verified_rom_entry(124,67)
        self.assertEqual(entry['event'],'CAPTURE_SUCCESS')
        result=read_experience_dialogue(experience_memory(0x625,0x00040003))
        event=classify_battle_event(result)
        self.assertEqual(event.event,'LEVEL_UP')
        self.assertTrue(event.verified)

    def test_verified_live_resource_pair_can_classify_capture_success(self):
        # This fixture models the future renderer/resource resolver. The
        # EXPH raw value itself is deliberately irrelevant to this mapping.
        message=DialogueObservation(message_id='UNKNOWN', active=True, verified=True,
                                    runtime_message_id=0x999, text_file=124,
                                    text_entry=67, text_mapping_status='VERIFIED_RESOURCE_PAIR')
        event=classify_battle_event(message)
        self.assertEqual(event.event,'CAPTURE_SUCCESS')
        self.assertTrue(event.verified)

    def test_move_learning_yes_no_id_remains_ambiguous(self):
        result=read_experience_dialogue(experience_memory(0x61c,0x00040004))
        self.assertFalse(result.verified)
        self.assertEqual(result.message_id,'MOVE_LEARNING_CHOICE_AMBIGUOUS')
        self.assertEqual(decide_dialogue(result)['decision'],'STOP_UNKNOWN')

    def test_level_up_action_is_bounded_and_transition_requires_gap(self):
        level=read_experience_dialogue(experience_memory(0x625,0x00040003))
        self.assertTrue(level_up_action_authorized(level,actions_sent=0))
        self.assertFalse(level_up_action_authorized(level,actions_sent=6))
        self.assertEqual(classify_after_level_up('UNKNOWN',level,gap_samples=0),'WAIT')
        self.assertEqual(classify_after_level_up('UNKNOWN',level,gap_samples=2),'NEXT_LEVEL_UP')
        self.assertEqual(classify_after_level_up('NICKNAME_PROMPT',None),'NICKNAME_PROMPT')

    def test_unknown_reads_do_not_make_a_level_up_page_fresh(self):
        unknown=DialogueObservation(message_id='UNKNOWN',active=False,verified=False)
        self.assertFalse(level_up_progression_gap(unknown))
        different=read_experience_dialogue(experience_memory(0x61a,0x00040003))
        self.assertTrue(level_up_progression_gap(different))

    def test_same_level_id_requires_a_new_stable_nonanimation_page(self):
        before=read_experience_dialogue(experience_memory(0x625,0x00040003))
        same=read_experience_dialogue(experience_memory(0x625,0x00040003))
        changed=DialogueObservation(
            message_id='LEVEL_UP_DIALOGUE', active=True, verified=True,
            evidence={**before.evidence, 'page_fingerprint':'new-page'})
        self.assertFalse(level_up_page_advanced(before,same))
        self.assertTrue(level_up_page_advanced(before,changed))
        self.assertFalse(level_up_page_advanced(before,changed,
                                                seen_fingerprints={'new-page'}))

    def test_supervised_active_level_policy_needs_identity_or_confirmation(self):
        level=read_experience_dialogue(experience_memory(0x625,0x00040003))
        self.assertFalse(level_up_initial_action_authorized(level))
        self.assertTrue(level_up_initial_action_authorized(
            level, operator_confirmed_active=True))
        self.assertTrue(level_up_initial_action_authorized(
            level, active_battler_verified=True, active_level_match=True))
        self.assertFalse(active_level_two_a_authorized(
            first_input_accepted=True, current_level_context=True,
            move_learning_active=False, actions_sent=1))
        self.assertTrue(active_level_two_a_authorized(
            first_input_accepted=True, current_level_context=True,
            move_learning_active=False, operator_confirmed_active=True,
            actions_sent=1))
        self.assertFalse(active_level_two_a_authorized(
            first_input_accepted=True, current_level_context=True,
            move_learning_active=True, operator_confirmed_active=True,
            actions_sent=1))
        self.assertFalse(active_level_two_a_authorized(
            first_input_accepted=True, current_level_context=True,
            move_learning_active=False, operator_confirmed_active=True,
            actions_sent=2))

    def test_generic_exph_owner_is_not_move_learning_candidate(self):
        generic=DialogueObservation(message_id='UNKNOWN',active=True,verified=False)
        candidate=read_experience_dialogue(experience_memory(0x61a,0x00040003))
        self.assertFalse(move_learning_candidate_authorized(generic))
        self.assertTrue(move_learning_candidate_authorized(candidate))


    def test_battle_substitution_names_are_candidate_only(self):
        mem = {}
        app = bytearray(0x6C); struct.pack_into('<I', app, 0x68, 0x08016000)
        raw = bytearray(0x300); struct.pack_into('<I', raw, 0, 0x0059BC48)
        for base, name in ((0, 'Quilladin'), (0x180, 'Quilladin')):
            raw[base + 0x9E] = len(name)
            raw[base + 0xD4:base + 0xD4 + len(name) * 2] = name.encode('utf-16le')
        mem[0x08015000] = bytes(app); mem[0x08016000] = bytes(raw)
        def read(address, size): return mem[address][:size]
        result = read_battle_name_substitutions(read, 0x08015000)
        self.assertEqual(result.state, 'CANDIDATE')
        self.assertEqual(result.candidate_names, ('Quilladin', 'Quilladin'))
        self.assertIsNone(result.active_party_slot)
        self.assertFalse(result.identity_verified)

    def test_battle_substitution_rejects_stale_control_bearing_name(self):
        raw = bytearray(0x300); raw[0x9E] = 3
        raw[0xD4:0xDA] = 'A\x10B'.encode('utf-16le')
        self.assertIsNone(decode_battle_substitution_name(raw))

    def test_page_decoder_exposes_pages_but_not_active_page(self):
        raw=('First page'.encode('utf-16le')+struct.pack('<HHH',0x10,1,0xbe01)+
             'Second page'.encode('utf-16le'))
        pages,controls=decode_gen6_pages(raw)
        self.assertEqual(pages,('First page','Second page'))
        self.assertTrue(any('PAGE_' in item for item in controls))

    def test_sequence_tracker_requires_accepted_input_and_changed_identity(self):
        a=DialogueObservation(message_id='A',active=True,verified=True,evidence={'child':'1','text_sha256':'a'})
        b=DialogueObservation(message_id='B',active=True,verified=True,evidence={'child':'1','text_sha256':'b'})
        tracker=DialogueSequenceTracker();self.assertTrue(tracker.bind(a))
        self.assertTrue(tracker.record_input(True));self.assertEqual(tracker.observe(a),'WAIT')
        self.assertEqual(tracker.observe(b),'ADVANCED');self.assertEqual(tracker.sequence,1)
        self.assertEqual(tracker.observe(a),'UNKNOWN')


if __name__ == '__main__': unittest.main()
