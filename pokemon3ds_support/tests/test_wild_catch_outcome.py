import unittest

from pokemon3ds_support.wild_catch_outcome import FLEE_MOVES, classify_catch_outcome


IDENTITY='pid:1/ec:2'


def move(move_id, *, sequence=11, side='OPPONENT', executed=True, successful=True):
    return {'encounter_identity':IDENTITY,'sequence':sequence,'side':side,
            'move_id':move_id,'attempted':True,'executed':executed,
            'resolved_successfully':successful}


def hp(value, *, sequence=11, faint=False):
    return {'encounter_identity':IDENTITY,'sequence':sequence,'verified':True,
            'current_hp':value,'faint_confirmed':faint}


class CatchOutcomeTests(unittest.TestCase):
    def classify(self, **values):
        return classify_catch_outcome(encounter_identity=IDENTITY,
                                      throw_sequence=10,**values)

    def test_positive_capture_has_highest_normal_priority(self):
        out=self.classify(capture={'verified':True,'encounter_identity':IDENTITY,
                                   'sequence':12,'pid_ec_match':True},
                          target_hp=hp(0,faint=True),field_verified=True)
        self.assertEqual(out.status,'CAUGHT')

    def test_known_move_is_not_execution_proof(self):
        out=self.classify(move_event=move(100,executed=False,successful=False),
                          field_verified=False)
        self.assertEqual(out.status,'UNKNOWN')

    def test_failed_teleport_with_field_is_unclassified_loss(self):
        out=self.classify(move_event=move(100,executed=True,successful=False),
                          field_verified=True)
        self.assertEqual(out.status,'TARGET_LOST_UNCLASSIFIED')

    def test_all_supported_successful_flee_moves(self):
        for move_id,name in FLEE_MOVES.items():
            with self.subTest(move_id=move_id):
                out=self.classify(move_event=move(move_id),field_verified=True)
                self.assertEqual(out.status,'TARGET_FLED')
                self.assertEqual(out.move_name,name)
                self.assertTrue(out.recovery_required)

    def test_player_move_cannot_be_target_flee(self):
        out=self.classify(move_event=move(100,side='PLAYER'),field_verified=True)
        self.assertEqual(out.status,'TARGET_LOST_UNCLASSIFIED')

    def test_old_or_other_encounter_move_cannot_be_reused(self):
        old=move(100,sequence=9)
        self.assertEqual(self.classify(move_event=old,field_verified=True).status,
                         'TARGET_LOST_UNCLASSIFIED')
        other=dict(move(100));other['encounter_identity']='different'
        self.assertEqual(self.classify(move_event=other,field_verified=True).status,
                         'TARGET_LOST_UNCLASSIFIED')

    def test_verified_opponent_faint(self):
        out=self.classify(target_hp=hp(0,faint=True))
        self.assertEqual(out.status,'TARGET_FAINTED');self.assertTrue(out.recovery_required)

    def test_zero_hp_without_faint_confirmation_is_not_enough(self):
        self.assertEqual(self.classify(target_hp=hp(0,faint=False)).status,'UNKNOWN')

    def test_active_player_faint_is_not_party_wipe(self):
        party={'verified':True,'encounter_identity':IDENTITY,'sequence':11,
               'current_hp':[0,42,10],'whiteout_confirmed':False}
        self.assertEqual(self.classify(player_party=party).status,'UNKNOWN')

    def test_verified_full_party_wipe(self):
        party={'verified':True,'encounter_identity':IDENTITY,'sequence':11,
               'current_hp':[0,0,0],'whiteout_confirmed':True}
        self.assertEqual(self.classify(player_party=party).status,'PLAYER_PARTY_WIPED')

    def test_breakout_requires_same_positive_hp_target_and_new_menu(self):
        out=self.classify(target_hp=hp(12),battle_verified=True,
                          same_target_active=True,new_command_menu_ready=True)
        self.assertEqual(out.status,'BROKE_FREE')
        missing=self.classify(battle_verified=True,same_target_active=True,
                              new_command_menu_ready=True)
        self.assertEqual(missing.status,'UNKNOWN')

    def test_supervised_breakout_identity_can_be_verified_without_hp(self):
        out=self.classify(battle_verified=True, same_target_active=True,
                          same_target_identity_verified=True,
                          new_command_menu_ready=True)
        self.assertEqual(out.status,'BROKE_FREE')

    def test_field_without_capture_or_flee_proof_is_loss(self):
        out=self.classify(field_verified=True)
        self.assertEqual(out.status,'TARGET_LOST_UNCLASSIFIED')
        self.assertTrue(out.recovery_required)

    def test_stale_capture_is_unknown_and_never_caught(self):
        out=self.classify(capture={'verified':True,'encounter_identity':IDENTITY,
                                   'sequence':9,'pid_ec_match':True},field_verified=True)
        self.assertEqual(out.status,'UNKNOWN')

    def test_contradictory_evidence_is_unknown(self):
        self.assertEqual(self.classify(contradictory=True,field_verified=True).status,'UNKNOWN')


if __name__=='__main__': unittest.main()
