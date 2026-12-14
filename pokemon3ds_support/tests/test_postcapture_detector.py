import unittest
import struct
from unittest.mock import patch
from pokemon3ds_support.postcapture_detector import (detect_pokedex, operator_gate,
                                                     detect_postcapture_screen,
                                                     registration_advance_authorized,
                                                     registration_transition_valid,
                                                     PostCaptureObservation,
                                                     capture_success_candidate)
from pokemon3ds_support.research.xy_registration_detector import (REGISTRATION_TUPLE,
                                                                  NICKNAME_TUPLE,
                                                                  TRANSFER_TUPLE)

def tuple_read(values):
 mem={}
 def put(a,b): mem[a]=bytes(b)
 def word(v): return struct.pack('<I',v)
 put(0x005EDA08,word(0x08010000))
 c=bytearray(0x200); struct.pack_into('<I',c,0x14,0x08011000); put(0x08010000,c)
 m=bytearray(0x80); struct.pack_into('<I',m,0x10,0x08012000); put(0x08011000,m)
 h=bytearray(0x80); struct.pack_into('<I',h,0x0c,0x08013000); put(0x08012000,h)
 p=bytearray(0x100); struct.pack_into('<I',p,0x44,0x08014000); put(0x08013000,p)
 child=bytearray(0x300); struct.pack_into('<I',child,0,0x006AC2E4)
 for off,v in zip((0x08c,0x094,0x0a0,0x138,0x144,0x1c0),values): struct.pack_into('<I',child,off,v)
 put(0x08014000,child)
 return lambda a,n: mem[a][:n]

def registration_read():
 return tuple_read(REGISTRATION_TUPLE)

def nickname_tuple_read():
 return tuple_read(NICKNAME_TUPLE)

class PostCaptureTests(unittest.TestCase):
 def test_unknown_is_fail_closed(self): self.assertEqual(detect_pokedex().state,'UNKNOWN')
 def test_operator_gate_is_explicit(self): self.assertEqual(operator_gate('NICKNAME_PROMPT').state,'NICKNAME_PROMPT')
 def test_invalid_gate_unknown(self): self.assertEqual(operator_gate('OVERWORLD').state,'UNKNOWN')
 def test_registration_observation_requires_two_matching_reads(self):
  result=detect_pokedex(registration_read())
  self.assertEqual(result.state,'POKEDEX_REGISTRATION'); self.assertFalse(result.automatic)
 def test_nickname_tuple_is_screen_identity_even_before_cursor_initializes(self):
  result=detect_postcapture_screen(nickname_tuple_read())
  self.assertEqual(result.state,'NICKNAME_PROMPT')
  self.assertFalse(result.automatic)
 def test_registration_advance_requires_stable_evidence(self):
  result=detect_pokedex(registration_read())
  self.assertTrue(registration_advance_authorized(result))
  self.assertFalse(registration_advance_authorized(
   PostCaptureObservation('POKEDEX_REGISTRATION','unstable',False,{'stable':False})))
 def test_fresh_postcapture_screen_is_candidate_only_until_outcome_gate(self):
  obs=detect_postcapture_screen(nickname_tuple_read())
  candidate=capture_success_candidate(obs, encounter_identity='pid:1/ec:2', throw_sequence=4, observed_sequence=5)
  self.assertEqual(candidate['status'],'CAPTURE_SUCCESS_CANDIDATE')
  self.assertFalse(candidate['automatic_capture_proof'])
  stale=capture_success_candidate(obs, encounter_identity='pid:1/ec:2', throw_sequence=5, observed_sequence=5)
  self.assertEqual(stale['status'],'UNKNOWN')
 def test_registration_transition_accepts_only_known_next_states(self):
  self.assertTrue(registration_transition_valid(PostCaptureObservation('NICKNAME_PROMPT','',False,{})))
  self.assertTrue(registration_transition_valid(PostCaptureObservation('TRANSFER','',False,{})))
  self.assertFalse(registration_transition_valid(PostCaptureObservation('POKEDEX_REGISTRATION','',False,{})))
  self.assertFalse(registration_transition_valid(PostCaptureObservation('UNKNOWN','',False,{})))
 def test_transfer_like_tuple_yields_to_dynamic_nickname_owner(self):
  with patch('pokemon3ds_support.postcapture_detector.detect_nickname',
             return_value=PostCaptureObservation('NICKNAME_PROMPT','dynamic owner',True,{'stable':True})):
   result=detect_postcapture_screen(tuple_read(TRANSFER_TUPLE))
  self.assertEqual(result.state,'NICKNAME_PROMPT')
if __name__=='__main__':unittest.main()
