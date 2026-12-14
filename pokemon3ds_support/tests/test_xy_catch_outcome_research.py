import inspect
import json
import tempfile
import unittest
from pathlib import Path

from pokemon3ds_support.research import xy_catch_outcome_research as research
from pokemon3ds_support.research import xy_abra_message_recorder as recorder
from pokemon3ds_support.research import xy_abra_message_export as exporter
from pokemon3ds_support.research import xy_abra_focused_recorder as focused
from pokemon3ds_support.research import xy_battle_outcome_classifier as classifier


class XYCatchOutcomeResearchTests(unittest.TestCase):
    def test_capture_is_bounded_read_only_and_labelled(self):
        source=inspect.getsource(research.capture)
        self.assertIn('WildGDBReadLock',source)
        self.assertIn('ActionSelectReader',source)
        self.assertIn('candidates[:32]',source)
        self.assertNotIn('press(',source)
        self.assertNotIn('controller',source.lower())
        self.assertIn('D_OPPONENT_ACTION_START',research.LABELS)
        self.assertIn('E_OPPONENT_ACTION_RESOLVED',research.LABELS)

    def test_move_ids_are_research_targets_only(self):
        self.assertEqual(research.MOVE_IDS[100],'TELEPORT')
        self.assertEqual(set(research.MOVE_IDS),{18,46,100,509,525})
        source=inspect.getsource(research)
        self.assertIn('"unresolved"',source)

    def test_abra_stages_and_raw_objects_are_supported(self):
        self.assertIn('ABRA_01_COMMAND_MENU',research.LABELS)
        self.assertIn('ABRA_05_FIELD_RETURN',research.LABELS)
        source=inspect.getsource(research.capture)
        self.assertIn('action_select',source)
        self.assertIn('battle_module',source)
        self.assertIn('ui_pointer_candidates',source)

    def test_rolling_recorder_is_read_only_and_preserves_raw_stream(self):
        source=inspect.getsource(recorder.record)
        self.assertIn('WildGDBReadLock',source)
        self.assertIn('samples.bin',source)
        self.assertIn('samples.jsonl',source)
        self.assertNotIn('press(',source)
        self.assertNotIn('write_memory',source)
        self.assertEqual(recorder.WILD_BASE,0x081FF744)

    def test_export_marks_single_sequence_candidates_unverified(self):
        source=inspect.getsource(exporter.build)
        self.assertIn('CANDIDATE_ONLY_ONE_ABRA_SEQUENCE',source)
        self.assertIn('ActionSelect + 0x27C',source)
        self.assertIn('No candidate is production-verified',source)

    def test_focused_recorder_uses_small_read_only_watch_set(self):
        source=inspect.getsource(focused.record)
        self.assertEqual(focused.PROMPTS['pokeball'],'READY — THROW POKÉ BALL NOW')
        self.assertEqual(focused.PROMPTS['faint'],'READY — ATTACK ABRA NOW')
        self.assertIn('cursor.action_select, 0x2A0',source)
        self.assertIn('cursor.ui_owner, 0x90',source)
        self.assertIn('current_app + 0x680, 0x60',source)
        self.assertNotIn('press(',source)
        self.assertNotIn('write_memory',source)
        self.assertEqual(focused.EXPECTED['species'],63)

    def test_focused_recorder_revalidates_dynamic_battle_provenance(self):
        source=inspect.getsource(focused.record)
        self.assertIn('root_application_link',source)
        self.assertIn('current_root == cursor.root',source)
        self.assertIn('current_app == cursor.application',source)
        self.assertIn('ActionSelectReader.APP_VPTR',source)
        self.assertIn('dynamic_regions_skipped',source)
        self.assertIn('battle_text_substitution',source)

    def test_battle_text_names_are_length_bounded_and_duplicated(self):
        raw=bytearray(focused.TEXT_OBJECT_SIZE)
        for block in (0,focused.TEXT_BLOCK_STRIDE):
            raw[block+focused.TEXT_NAME_LENGTH_OFFSET]=4
            start=block+focused.TEXT_NAME_OFFSET
            raw[start:start+18]='Abraxxxxx'.encode('utf-16le')
        first=focused.decode_length_bounded_name(bytes(raw),0)
        second=focused.decode_length_bounded_name(bytes(raw),focused.TEXT_BLOCK_STRIDE)
        self.assertEqual(first,{'status':'OK','length':4,'name':'Abra'})
        self.assertEqual(second,first)

    def test_future_supervised_comparison_modes_are_bounded_and_manual(self):
        self.assertIn('normal_attack',focused.PROMPTS)
        self.assertIn('capture',focused.PROMPTS)
        self.assertIn('breakout',focused.PROMPTS)
        for prompt in focused.PROMPTS.values():
            self.assertTrue(prompt.startswith('READY'))
        signature=inspect.signature(focused.record)
        self.assertTrue(signature.parameters['require_saved_abra'].default)

    def test_offline_classifier_requires_menu_return_for_breakout(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp); (folder/'samples.bin').write_bytes(b'')
            (folder/'manifest.json').write_text(json.dumps({'opponent':{'species':63}}))
            rows=[
                {'sequence':0,'monotonic':0.0,'values':{'battle_provenance_valid':True,'command_current':0,'ui_41':0}},
                {'sequence':1,'monotonic':1.0,'values':{'battle_provenance_valid':True,'command_current':'MISSING','ui_41':4}},
                {'sequence':2,'monotonic':2.0,'values':{'battle_provenance_valid':True,'command_current':1,'ui_41':1}},
            ]
            (folder/'samples.jsonl').write_text('\n'.join(json.dumps(row) for row in rows)+'\n')
            result=classifier.classify_session(folder)
            self.assertEqual(result['predicted'],'BROKE_FREE')

    def test_offline_classifier_faint_and_field_are_ordered(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp); (folder/'samples.bin').write_bytes(b'')
            (folder/'manifest.json').write_text(json.dumps({'opponent':{'species':63}}))
            rows=[
                {'sequence':0,'monotonic':0.0,'values':{'battle_provenance_valid':True,'command_current':0,'ui_41':0,'app_6a4':0}},
                {'sequence':1,'monotonic':1.0,'values':{'battle_provenance_valid':True,'command_current':'MISSING','ui_41':10,'app_6a4':10}},
                {'sequence':2,'monotonic':2.0,'values':{'battle_provenance_valid':False,'module_battle':False}},
            ]
            (folder/'samples.jsonl').write_text('\n'.join(json.dumps(row) for row in rows)+'\n')
            result=classifier.classify_session(folder)
            self.assertEqual(result['predicted'],'FAINTED')

    def test_offline_classifier_does_not_call_field_after_ball_caught(self):
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp); (folder/'samples.bin').write_bytes(b'')
            (folder/'manifest.json').write_text(json.dumps({'opponent':{'species':676}}))
            rows=[
                {'sequence':0,'monotonic':0.0,'values':{'battle_provenance_valid':True,'command_current':0,'ui_41':0}},
                {'sequence':1,'monotonic':1.0,'values':{'battle_provenance_valid':True,'command_current':'MISSING','ui_41':4}},
                {'sequence':2,'monotonic':2.0,'values':{'battle_provenance_valid':False,'module_battle':False}},
            ]
            (folder/'samples.jsonl').write_text('\n'.join(json.dumps(row) for row in rows)+'\n')
            result=classifier.classify_session(folder)
            self.assertEqual(result['predicted'],'UNKNOWN')


if __name__=='__main__': unittest.main()
