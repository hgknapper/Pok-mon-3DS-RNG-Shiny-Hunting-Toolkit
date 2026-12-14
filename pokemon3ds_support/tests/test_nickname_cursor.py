import struct,unittest
from pokemon3ds_support.nickname_cursor import (initialize_and_select_no,confirm_no_and_exit,
                                                verify_nickname_exit,
                                                normalize_post_confirmation_transition)
from pokemon3ds_support.research.xy_nickname_dynamic_resolver import ANCHOR
from pokemon3ds_support.postcapture_detector import detect_nickname
class NickCursorTests(unittest.TestCase):
 def test_dynamic_nickname_detector_accepts_owned_two_option_record(self):
  mem={ANCHOR:struct.pack('<I',0x082B3D7C),0x082B3D7C:struct.pack('<I',0x0059BAE8),0x082B3D44:struct.pack('<I',0x082B48F4),0x082B48F4:struct.pack('<I',0x082B3D7C),0x082B4904:struct.pack('<I',2),0x082B4908:b'\0',0x082B4909:b'\1'}
  def read(a,n):
   for k,v in mem.items():
    if k<=a<=k+len(v)-n:return v[a-k:a-k+n]
   return b'\0'*n
  result=detect_nickname(read)
  self.assertEqual(result.state,'NICKNAME_PROMPT')
  self.assertTrue(result.automatic)
 def test_uninitialized_requires_confirmation(self):
  mem={ANCHOR:struct.pack('<I',0x082B3D7C),0x082B3D7C:struct.pack('<I',0x0059BAE8),0x082B3D44:struct.pack('<I',0x082B48F4),0x082B48F4:struct.pack('<I',0x082B3D7C),0x082B4904:struct.pack('<I',2),0x082B4908:b'\0',0x082B4909:b'\0'}
  def read(a,n):
   for k,v in mem.items():
    if k<=a<=k+len(v)-n:return v[a-k:a-k+n]
   return b'\0'*n
  self.assertEqual(initialize_and_select_no(read,lambda:True)['state'],'UNKNOWN')
  self.assertEqual(detect_nickname(read).state,'UNKNOWN')
  self.assertFalse(detect_nickname(read).automatic)
 def test_exit_requires_repeated_nonreadable_transition(self):
  calls=[0]
  def read(a,n):
   calls[0]+=1
   return b'\0'*n
  result=verify_nickname_exit(read,samples=2,delay=0)
  self.assertEqual(result['state'],'NICKNAME_EXIT_CANDIDATE')
 def test_controlled_move_can_reach_no(self):
  state=[0,0]
  def read(a,n):
   vals={ANCHOR:struct.pack('<I',0x082B3D7C),0x082B3D7C:struct.pack('<I',0x0059BAE8),0x082B3D44:struct.pack('<I',0x082B48F4),0x082B48F4:struct.pack('<I',0x082B3D7C),0x082B4904:struct.pack('<I',2),0x082B4908:bytes([state[0]]),0x082B4909:bytes([state[1]])}
   for k,v in vals.items():
    if k<=a<=k+len(v)-n:return v[a-k:a-k+n]
   return b'\0'*n
  def move():state[:]=[1,0];return True
  self.assertEqual(initialize_and_select_no(read,move,screen_confirmed=True)['state'],'NO')
 def test_confirm_no_one_a_then_exit(self):
  mem={ANCHOR:struct.pack('<I',0x082B3D7C),0x082B3D7C:struct.pack('<I',0x0059BAE8),0x082B3D44:struct.pack('<I',0x082B48F4),0x082B48F4:struct.pack('<I',0x082B3D7C),0x082B4904:struct.pack('<I',2),0x082B4908:b'\1',0x082B4909:b'\0'}
  def read(a,n):
   for k,v in mem.items():
    if k<=a<=k+len(v)-n:return v[a-k:a-k+n]
   return b'\0'*n
  calls=[]
  r=confirm_no_and_exit(read,lambda:calls.append('A') or True,lambda:True)
  self.assertEqual(r['state'],'FIELD_PENDING'); self.assertEqual(calls,['A'])
 def test_successful_first_a_can_enter_supervised_transfer_transition(self):
  r=normalize_post_confirmation_transition(
      {'state':'UNKNOWN','reason':'nickname menu did not exit'},
      confirm_sent=True,
      exit_observation={'state':'NICKNAME_STILL_ACTIVE'})
  self.assertEqual(r['state'],'POST_NICKNAME_TRANSITION')
  self.assertTrue(r['confirm_a_sent'])
 def test_failed_first_a_cannot_authorize_transfer_a(self):
  r=normalize_post_confirmation_transition(
      {'state':'UNKNOWN','reason':'guarded A failed'},
      confirm_sent=False,
      exit_observation={'state':'NICKNAME_STILL_ACTIVE'})
  self.assertEqual(r['state'],'UNKNOWN')
 def test_exit_candidate_remains_field_pending(self):
  r=normalize_post_confirmation_transition(
      {'state':'FIELD_PENDING'}, confirm_sent=True,
      exit_observation={'state':'NICKNAME_EXIT_CANDIDATE'})
  self.assertEqual(r['state'],'FIELD_PENDING')
if __name__=='__main__':unittest.main()
