"""Static GUI contract tests; no Tk window, worker, emulator input or reset."""
import inspect
import unittest
import queue
import ast
import hashlib
import threading
from pathlib import Path
from unittest.mock import patch

from pokemon3ds_support.gui import Dashboard, VerticalContent, calibration_control_ready
from pokemon3ds_support.hunt_runtime import TARGETS
from pokemon3ds_support.profiles import load_profile
from pokemon3ds_support.speed import AVAILABLE_SPEEDS
from pokemon3ds_support.xy_rng_target import XYStarterEncounter


class GuiHuntControls(unittest.TestCase):
    def test_oras_action_navigation_uses_battle_grid(self):
        # Live AS probe: FIGHT=0, BAG=1, POKÉMON=2, RUN=3; the keyboard
        # navigation is a non-row-major grid on the active profile.
        self.assertEqual(Dashboard._oras_action_steps(0, 1), ('LEFT',))
        self.assertEqual(Dashboard._oras_action_steps(0, 3), ('LEFT', 'RIGHT'))
        self.assertEqual(Dashboard._oras_action_steps(2, 1), ('UP', 'LEFT'))
        self.assertEqual(Dashboard._oras_action_steps(1, 3), ('RIGHT',))
        self.assertEqual(Dashboard._oras_action_steps(3, 1), ('UP', 'LEFT'))

    def test_oras_registration_overlap_uses_verified_nickname_b_path(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn("controls.press('B'", source)
        self.assertIn('read_as_transfer_candidate', source)
        self.assertIn('ORAS_POSTCAPTURE_B_TRANSITION_UNVERIFIED', source)
        self.assertIn('ORAS_REGISTRATION_UNVERIFIED', source)
        self.assertNotIn('ORAS_REGISTRATION_EXIT_UNVERIFIED', source)

    def test_oras_bag_selection_waits_for_verified_settled_row(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn('for _ in range(20):', source)
        self.assertIn("time.sleep(.05)", source)
        self.assertIn("selected_index') == 1", source)
        self.assertIn("BAG_MENU_SELECTION_UNVERIFIED", source)

    def test_oras_worker_binds_trainer_before_fainted_party_reads(self):
        source = inspect.getsource(Dashboard._oras_wild_worker)
        self.assertIn("trainer = battle.get('candidate', {}).get('trainer')", source)
        self.assertIn("ORAS_TRAINER_UNVERIFIED", source)

    def test_oras_observation_prefers_verified_battle_over_stale_faint_publication(self):
        source = inspect.getsource(Dashboard._oras_wild_worker)
        observe = source[source.index('def observe(release_walk=None):'):source.index('initial = observe()')]
        self.assertLess(observe.index('battle = read_verified_as_battle_snapshot'),
                        observe.index('runtime = read_as_runtime_state'))
        self.assertIn("runtime.get('status') == 'AS_FAINTED_MENU_CANDIDATE'", observe)

    def test_oras_start_waits_for_trainer_gdb_refresh(self):
        source = inspect.getsource(Dashboard.start_oras_wild)
        self.assertIn('_oras_trainer_refresh_active', source)
        self.assertIn('waiting for trainer read to release GDB', source)

    def test_oras_replacement_delegates_to_native_reader(self):
        source = inspect.getsource(Dashboard._oras_wild_worker)
        self.assertEqual(source.count('self._oras_replace_fainted(gdb, controls)'), 2)
        self.assertNotIn('allow_single_unknown=True', source)
        self.assertNotIn('_oras_party_slot_steps', source)

    def test_wild_hourly_rate_uses_completed_encounters_only(self):
        from pokemon3ds_support.gui import Dashboard
        self.assertEqual(Dashboard.wild_projected_hourly_rate(3, 90), 120.0)
        self.assertIsNone(Dashboard.wild_projected_hourly_rate(0, 90))
        self.assertIsNone(Dashboard.wild_projected_hourly_rate(1, 0))

    def test_protected_starter_methods_match_v29_baseline(self):
        baseline = {
            # V37.27.3 changes only the speed-selector presentation and its
            # selection-bound warning text:
            # no Starter/RNG route, stop, calibration, or prediction callback
            # was altered.
            'build_hunt':'92298c92106edf04caf20e71b0eed78da805e7c677f87924f725ac3dfccaf05b',
            # Maps the concise GUI label to the unchanged historical worker
            # token; no route or speed behavior is changed.
            'start_hunt':'56bc003255b8fc1ec096a52a599051d288fdd49fd1e4e59adb9bcd7de3ec2135',
            'stop_hunt':'b0f762011ad1d065acb7a3307b582b47fbae02d906272cb794011cc541aaa69a',
            'start_shiny':'91195669b46079bdef571477c3a591d501b0f4217afe1f14ec09aade2f48b566',
            'start_rng':'de429e3be6355f7e907bb5a3149ba6c11b51598fa25252978dbeebc98a6c92d3',
            'start_rng_hunt':'c02ef79a960403bab28d2e2074e9d72c3c74ae2a945b7daf43cf57b1f7d4e86c',
            'automatic_rng_text':'615fe408c233246508c41e24edca43aecf356c028d65be97b08e148e105d35b9',
            'reset_auto_rng_display':'de88b332589ac7364503d779f9e5f86930c54970567c7d4916ec7f5228ee899f',
        }
        tree=ast.parse(inspect.getsource(__import__('pokemon3ds_support.gui',fromlist=['x'])))
        cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Dashboard')
        for name,expected in baseline.items():
            node=next(n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name==name)
            actual=hashlib.sha256(ast.dump(node,include_attributes=False).encode()).hexdigest()
            self.assertEqual(actual,expected,name)

    def test_wild_tab_is_default_and_scrolled_to_top(self):
        source = inspect.getsource(Dashboard.__init__)
        self.assertIn('tabs.select(1)', source)
        self.assertIn('self.scroller.canvas.yview_moveto(0.0)', source)

    def test_startup_result_updates_cursor_and_status_through_queue(self):
        source = inspect.getsource(Dashboard.poll)
        self.assertIn("if 'cursor' in item", source)
        self.assertIn("item['startup']", source)
        self.assertIn("'status':f\"LIVE", inspect.getsource(Dashboard._wild_startup_worker))
        self.assertIn('resident PK6 is not current-encounter proof', inspect.getsource(Dashboard.poll))

    def test_wild_controls_and_disabled_safety_contract_are_exposed(self):
        source=inspect.getsource(Dashboard.build_wild)
        for label in ('Auto Catch selected targets; finish capture dialogue, then resume hunting (Singles only)',
                      'Sprint while hunting (Recommended)','Unified Wild / Horde Shiny Hunter',
                      'SHINY HUNT START','Pokémon/hour:','self._build_wild_shiny_log(parent)'):
            self.assertIn(label,source)
        self.assertNotIn("text='START SHINY HUNT'", source)
        self.assertNotIn('Every battle uses two independent five-slot reads before any escape input.',source)
        self.assertIn("self.wild_status=tk.StringVar(value='SHINY HUNT')",source)
        self.assertIn("self.wild_method=tk.StringVar(value='Automatic walking/spinning')", source)
        self.assertIn("state='readonly'",source)

    def test_wild_error_style_is_reserved_for_fail_closed_states(self):
        source=inspect.getsource(Dashboard._refresh_wild_error_style)
        self.assertIn('WildError.TLabel',source)
        self.assertIn('WildShiny.TLabel',source)
        self.assertIn('STOPPED_UNCERTAIN',source)
        self.assertIn('stop/error reason:',source)
        self.assertIn("'NONE'",source)
        self.assertIn('not shiny_found',source)

    def test_shiny_title_blue_precedes_generic_stop_reason(self):
        class V:
            def __init__(self,value): self.value=value
            def get(self): return self.value
        class L:
            def __init__(self): self.style=None
            def configure(self,**kw): self.style=kw.get('style')
        d=Dashboard.__new__(Dashboard)
        d.wild_status=V('SHINY FOUND — battle preserved')
        d.wild_test_result=V('Stop/error reason: terminal hunt stop')
        d.wild_status_label=L();d.wild_test_result_label=L()
        d._refresh_wild_error_style()
        self.assertEqual(d.wild_status_label.style,'WildShiny.TLabel')
        self.assertEqual(d.wild_test_result_label.style,'WildNormal.TLabel')

    def test_shiny_history_date_is_day_month_year_only(self):
        # Local epoch chosen from a known local calendar value; raw history is
        # passed by value and remains untouched by display formatting.
        import time
        raw=time.mktime((2026,10,1,14,35,49,0,0,-1))
        self.assertEqual(Dashboard._wild_history_date(raw),'01/10/26')
        self.assertEqual(raw,time.mktime((2026,10,1,14,35,49,0,0,-1)))
        self.assertEqual(Dashboard._wild_history_date('bad'),'Unknown date')
        source=inspect.getsource(Dashboard._build_wild_shiny_log)
        self.assertIn("('found','Date',82)",source)
        self.assertNotIn('Date/time',source)

    def test_uncertain_title_and_reason_are_red(self):
        class V:
            def __init__(self,value): self.value=value
            def get(self): return self.value
        class L:
            def __init__(self): self.style=None
            def configure(self,**kw): self.style=kw.get('style')
        d=Dashboard.__new__(Dashboard)
        d.wild_status=V('STOPPED_UNCERTAIN — focus changed')
        d.wild_test_result=V('Stop/error reason: focus changed')
        d.wild_status_label=L();d.wild_test_result_label=L()
        d._refresh_wild_error_style()
        self.assertEqual(d.wild_status_label.style,'WildError.TLabel')
        self.assertEqual(d.wild_test_result_label.style,'WildError.TLabel')

    def test_wild_widget_values_build_real_backend_configuration(self):
        class V:
            def __init__(self,value): self.value=value
            def get(self): return self.value
        d=Dashboard.__new__(Dashboard)
        d.wild_method=V('Automatic walking/spinning'); d.wild_target=V('Scatterbug')
        d.wild_auto_catch=V(True); d.wild_perfect=V(True); d.wild_pre_save=V(True)
        d.wild_save=V(True); d.wild_sprint=V(False); d.wild_direction=V('Vertical — 4 Up → 4 Down')
        d._wild_config_changed()
        self.assertEqual(d.wild_backend_config.target,'Any Pokémon')
        self.assertTrue(d.wild_backend_config.auto_catch)
        self.assertFalse(d.wild_backend_config.sprint)
        self.assertEqual(d.wild_backend_config.movement_direction,'Vertical — 4 Up → 4 Down')

    def test_wild_target_and_catch_controls_are_wired_and_validated(self):
        source=inspect.getsource(Dashboard.build_wild)
        for text in ('Catch Every Encounter','Minimum IV per stat:',
                     'Minimum total IV:','Use Quick Ball on first turn when available','Allow Master Ball',
                     'Poké Ball priority'):
            self.assertIn(text,source)
        self.assertNotIn("Ball priority (ordered, comma-separated",source)
        self.assertIn("'catch_config': effective_catch_config",
                      inspect.getsource(Dashboard._start_wild_run))
        class V:
            def __init__(self,value):self.value=value
            def get(self):return self.value
        d=Dashboard.__new__(Dashboard)
        d.wild_method=V('Automatic walking/spinning');d.wild_target=V('Any Pokémon')
        d.wild_auto_catch=V(True);d.wild_catch_every=V(True);d.wild_perfect=V(True)
        d.wild_iv_min_enabled=V(True);d.wild_iv_min=V('30')
        d.wild_iv_total_enabled=V(True);d.wild_iv_total=V('180')
        d.wild_pre_save=V(True);d.wild_save=V(False);d.wild_quick_first=V(True)
        d.wild_allow_master=V(False);d.wild_ball_priority=V('Quick Ball, Ultra Ball, Poké Ball')
        d.wild_sprint=V(True);d.wild_direction=V('Horizontal — 4 Left → 4 Right')
        d._wild_config_changed()
        self.assertIsNone(d.wild_config_error)
        self.assertEqual(d.wild_backend_config.minimum_iv_per_stat,30)
        self.assertEqual(d.wild_backend_config.minimum_iv_total,180)
        self.assertTrue(d.wild_backend_config.catch_every_encounter)
        d.wild_iv_total=V('187');d._wild_config_changed()
        self.assertIn('0..186',d.wild_config_error)

    def test_wild_unknown_and_stop_paths_are_explicit(self):
        self.assertIn('ActionSelectReader',inspect.getsource(Dashboard._wild_read_cursor))
        self.assertIn('self.wild_diag_stop.set()',inspect.getsource(Dashboard.stop_wild))
        self.assertIn('self.wild_diag_stop.set()',inspect.getsource(Dashboard.close))
        self.assertIn('self.wild_screen_confirmed.set(False)',inspect.getsource(Dashboard.wild_direction_test))
        self.assertIn('Unified Wild / Horde Shiny Hunter',inspect.getsource(Dashboard.build_wild))
        self.assertIn('window(focus=True)',inspect.getsource(Dashboard._wild_read_cursor))
        self.assertIn('battle state UNKNOWN',inspect.getsource(Dashboard._wild_startup_worker))
        self.assertIn('self.wild_stop_event.set()', inspect.getsource(Dashboard.stop_wild))
        self.assertNotIn('self.stop_event.set()', inspect.getsource(Dashboard.stop_wild))

    def test_level_dispatch_hands_fresh_move_learning_to_its_verified_route(self):
        source = Path(__file__).resolve().parents[1].joinpath("gui.py").read_text()
        handoff = source.index("fresh owned post-level transition is a move-learning candidate")
        unknown = source.index("level-up was not revalidated")
        self.assertLess(handoff, unknown)
        self.assertIn("for handoff_probe in range(10)", source)
        self.assertIn("MOVE_LEARNING_INFORMATION', 'MOVE_LEARNING_CHOICE_AMBIGUOUS", source)

    def test_generic_move_information_handoff_is_revalidated_before_input(self):
        source = inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        self.assertIn("def move_learning_information_candidate", source)
        self.assertIn("MOVE_LEARNING_SUBSTITUTION_CANDIDATE", source)
        self.assertIn("owned generic move-information topology", source)

    def test_level_dispatch_reads_exph_before_postcapture_child_resolution(self):
        source = inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        handler = source.index("def handle_level_up_interruptions")
        first_exph = source.index("current=read_experience_dialogue(g.read)", handler)
        initial_screen = source.index("initial_screen=detect_postcapture_screen(g.read)", handler)
        self.assertLess(first_exph, initial_screen)
        self.assertIn("fresh owned level-dispatch entry is a move-learning candidate", source)

    def test_unverified_level_gate_defers_to_bounded_move_learning_handoff(self):
        source = inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        defer = source.index("deferred_level_gate = (gate, reason)")
        handoff = source.index("for handoff_probe in range(10)", defer)
        stop = source.index("if deferred_level_gate is not None:", handoff)
        self.assertLess(defer, handoff)
        self.assertLess(handoff, stop)

    def test_post_throw_reads_owned_exph_before_slow_postcapture_detector(self):
        source = inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        monitor = source.index("def monitor_throw(sequence):")
        priority_read = source.index("Read the short-lived owned EXPH state", monitor)
        slow_detector = source.index("screen=detect_postcapture_screen(g.read)", monitor)
        self.assertLess(priority_read, slow_detector)

    def test_autocatch_worker_binds_live_profile_before_party_postcapture_reads(self):
        """Registration/monitor rereads must use the worker's active profile."""
        source = inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        profile_init = source.index("live_profile = load_profile(info.get('profile'))")
        party_reader = source.index("def read_named_party():")
        self.assertLess(profile_init, party_reader)
        self.assertIn("validate_executable(g, live_profile)", source[profile_init:party_reader])

    def test_move_learning_runtime_uses_bounded_verified_loop_without_modal_fallback(self):
        source = Path(__file__).resolve().parents[1].joinpath("gui.py").read_text()
        self.assertIn("while completed_routes < maximum_routes", source)
        self.assertIn("SHOULD_DELETE_MOVE_CHOICE_FORGET", source)
        self.assertIn("SHOULD_DELETE_MOVE_CHOICE_KEEP_OLD", source)
        self.assertIn("GIVE_UP_LEARNING_PROMPT_YES", source)
        self.assertIn("MOVE_LEARNING_HANDOFF_UNVERIFIED", source)
        self.assertNotIn("_autocatch_confirm_fallback", source)

    def test_autocatch_popup_free_runtime_preserves_structured_postcapture_handling(self):
        source=inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        self.assertNotIn('_autocatch_confirm_fallback',source)
        self.assertNotIn('autocatch_confirmation_request',source)
        self.assertNotIn('messagebox',source)
        self.assertIn('ACTIVE_LEVEL_UNVERIFIED',source)
        self.assertIn('MOVE_LEARNING_UNVERIFIED',source)
        self.assertIn('OUTCOME_UNKNOWN',source)
        self.assertIn("postcapture_state = evidence.get('postcapture_evidence') or {}",source)
        self.assertNotIn("evidence.get('postcapture_evidence', {}).get",source)

    def test_catch_all_has_run_bound_retry_and_preapproval_contracts(self):
        source=inspect.getsource(Dashboard.start_catch_all_test)
        self.assertIn("'retry_verified_breakouts':True",source)
        worker=inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        self.assertIn('two fresh ActionSelect samples plus two opponent-buffer reads',worker)
        self.assertIn("retry_enabled=bool(run_options.get('retry_verified_breakouts',False))",worker)
        self.assertIn("'AUTOMATIC_ACTIVE_PARTY_LEVEL_MATCH'",worker)
        self.assertIn("'retry_menu_evidence'",worker)

    def test_catch_all_starts_without_runtime_level_approval_or_popup(self):
        class V:
            def __init__(self, value=None): self.value=value
            def get(self): return self.value
            def set(self, value): self.value=value
        class DeadWorker:
            def is_alive(self): return False
        d=Dashboard.__new__(Dashboard)
        d.wild_test_worker=DeadWorker()
        d.wild_autocatch_status=V()
        d._autocatch_run_options=None
        launches=[]
        d.start_autocatch_test=lambda: launches.append(dict(d._autocatch_run_options))
        d.start_catch_all_test()
        options=launches[-1]
        self.assertTrue(options['catch_all'])
        self.assertTrue(options['retry_verified_breakouts'])
        self.assertNotIn('preapproved_active_level_up',options)
        self.assertNotIn('approval_token',options)
        build=inspect.getsource(Dashboard.build_wild)
        self.assertNotIn('Supervised active-Pokémon level-up',build)
        persistence=inspect.getsource(Dashboard._wild_config_changed)
        self.assertNotIn('wild_supervised_active_level',persistence)

    def test_autocatch_retry_settings_persist_with_existing_wild_settings(self):
        class V:
            def __init__(self, value): self.value=value
            def get(self): return self.value
        persisted=[]
        d=Dashboard.__new__(Dashboard)
        d._persist_wild_settings=persisted.append
        d.wild_method=V('Automatic walking/spinning'); d.wild_target=V('Any Pokémon')
        d.wild_auto_catch=V(False); d.wild_catch_every=V(False)
        d.wild_iv_min_enabled=V(False); d.wild_iv_total_enabled=V(False)
        d.wild_iv_min=V('30'); d.wild_iv_total=V('180')
        d.wild_pre_save=V(True); d.wild_save=V(True); d.wild_quick_first=V(True)
        d.wild_allow_master=V(False); d.wild_ball_priority=V('Quick Ball, Ultra Ball')
        d.wild_sprint=V(True); d.wild_direction=V('Horizontal — 4 Left → 4 Right')
        d.wild_speed_target=V('Unchanged — existing speed (legacy working hunt)')
        d.wild_retry_failed=V(True); d.wild_max_throws=V('5')
        d._wild_config_changed()
        self.assertIsNone(d.wild_config_error)
        self.assertEqual(persisted[-1]['supervised_retry_failed_throw'],True)
        self.assertEqual(persisted[-1]['supervised_max_throws'],'5')

    def test_structured_ball_priority_uses_enabled_order_and_master_gate(self):
        class V:
            def __init__(self,value): self.value=value
            def get(self): return self.value
        d=Dashboard.__new__(Dashboard)
        d.wild_ball_priority=V('Quick Ball, Ultra Ball, Great Ball')
        d.wild_ball_order=['Great Ball','Master Ball','Quick Ball','Ultra Ball']
        d.wild_ball_enabled={
            'Great Ball':V(True),'Master Ball':V(True),
            'Quick Ball':V(False),'Ultra Ball':V(True)}
        d.wild_allow_master=V(False)
        d._wild_config_changed()
        self.assertIsNone(d.wild_config_error)
        self.assertEqual(d.wild_backend_config.ball_priority,('Great Ball','Ultra Ball'))
        d.wild_allow_master=V(True)
        d._wild_config_changed()
        self.assertEqual(d.wild_backend_config.ball_priority,
                         ('Great Ball','Master Ball','Ultra Ball'))

    def test_retry_settings_round_trip_through_settings_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as temporary:
            path=Path(temporary)/'wild_encounter_settings.json'
            original=Dashboard._wild_settings_path
            Dashboard._wild_settings_path=staticmethod(lambda:path)
            try:
                d=Dashboard.__new__(Dashboard)
                d._persist_wild_settings({
                    'supervised_retry_failed_throw':True,
                    'supervised_max_throws':'3',
                })
                restored=d._load_wild_settings()
            finally:
                Dashboard._wild_settings_path=original
        self.assertTrue(restored['supervised_retry_failed_throw'])
        self.assertEqual(restored['supervised_max_throws'],'3')

    def test_autocatch_launch_snapshots_validated_retry_settings(self):
        class V:
            def __init__(self, value=None): self.value=value
            def get(self): return self.value
            def set(self, value): self.value=value
        class DeadWorker:
            def is_alive(self): return False
        class Thread:
            starts=0
            def __init__(self, *args, **kwargs): pass
            def start(self): type(self).starts += 1
        d=Dashboard.__new__(Dashboard)
        d.wild_test_worker=DeadWorker(); d.wild_max_throws=V('4'); d.wild_retry_failed=V(True)
        d.wild_test_stop=threading.Event(); d.wild_stop_event=threading.Event()
        d.wild_autocatch_status=V(); d._autocatch_run_options=None
        d.update_wild_diag_controls=lambda:None
        with patch('pokemon3ds_support.gui.threading.Thread',Thread):
            d.start_autocatch_test()
        self.assertEqual(d._autocatch_run_options['max_throws'],4)
        self.assertTrue(d._autocatch_run_options['retry_verified_breakouts'])
        self.assertEqual(Thread.starts,1)
        d.wild_test_worker=DeadWorker(); d.wild_max_throws=V('6'); d._autocatch_run_options={'catch_all':True}
        with patch('pokemon3ds_support.gui.threading.Thread',Thread):
            d.start_autocatch_test()
        self.assertIsNone(d._autocatch_run_options)
        self.assertIn('1–5',d.wild_autocatch_status.get())
        worker=inspect.getsource(Dashboard._legacy_autocatch_test_worker)
        self.assertNotIn('self.wild_max_throws.get()',worker)
        self.assertNotIn('self.wild_retry_failed.get()',worker)

    def test_scroll_container_exposes_horizontal_scroll_and_shift_wheel(self):
        source=inspect.getsource(VerticalContent)
        for fragment in ('self.xscrollbar', 'xscrollcommand', '<Shift-MouseWheel>',
                         'horizontal_wheel', 'self.canvas.xview_scroll'):
            self.assertIn(fragment,source)
        layout=inspect.getsource(Dashboard.build_wild)
        self.assertNotIn('Auto Catch tests (verified-breakout retry is optional)', layout)
        class Canvas:
            def __init__(self): self.calls=[]; self.position=(.2,.8)
            def xview(self): return self.position
            def xview_scroll(self,*args): self.calls.append(args)
        c=Canvas(); container=VerticalContent.__new__(VerticalContent); container.canvas=c
        event=type('Event',(),{'delta':120})()
        self.assertEqual(container.horizontal_wheel(event),'break')
        self.assertEqual(c.calls,[(-1,'units')])
        c.position=(0.0,1.0)
        container.horizontal_wheel(event)
        self.assertEqual(c.calls,[(-1,'units')])

    def test_wild_stop_does_not_cancel_starter_reader(self):
        d=Dashboard.__new__(Dashboard)
        d.stop_event=threading.Event(); d.wild_stop_event=threading.Event(); d.wild_diag_stop=threading.Event()
        class Status:
            def set(self, value): self.value=value
        d.wild_status=Status()
        d.stop_wild()
        self.assertFalse(d.stop_event.is_set())
        self.assertTrue(d.wild_stop_event.is_set())
        self.assertTrue(d.wild_diag_stop.is_set())

    def test_wild_refresh_rejects_unsupported_revision(self):
        d=Dashboard.__new__(Dashboard); d.detect_status=lambda:{'profile':'XY_X_1.5'}; d.wild_diag_queue=queue.Queue()
        d._wild_refresh_worker()
        item=d.wild_diag_queue.get_nowait()
        self.assertNotIn('AUTO_CATCH_PROFILE_',item.get('error',''))

    def test_x15_hunt_admission_is_a_ready_profile(self):
        from pokemon3ds_support.autocatch_profiles import require_manual_test_profile
        capability=require_manual_test_profile({'profile':'XY_X_1.5'})
        self.assertEqual(capability.state,'READY')
        source=inspect.getsource(Dashboard._start_wild_run)
        self.assertIn("require_y15_autocatch_profile(self.detect_status())",source)
        self.assertIn("'x15_profile'",source)

    def test_wild_refresh_reports_disconnected_gdb(self):
        d=Dashboard.__new__(Dashboard); d.detect_status=lambda:{'profile':'XY_Y_1.5'}; d.wild_diag_queue=queue.Queue()
        win={'active':True,'caption':'Azahar 2126.1.1 | Pokémon Y','id':'test'}
        with patch('pokemon3ds_support.gui.window',return_value=[win]), patch('pokemon3ds_support.gui.GDB',side_effect=OSError('connection refused')):
            d._wild_refresh_worker()
        self.assertIn('connection refused',d.wild_diag_queue.get_nowait()['error'])
    def test_primary_controls_and_automatic_modes_are_exposed(self):
        source=inspect.getsource(Dashboard.build_hunt)
        for label in ("text='SHINY HUNT'", "text='RNG HUNT'", "text='STOP'"):
            self.assertIn(label,source)
        self.assertNotIn("('Method',self.hunt_method",source)
        self.assertIn("self.perfect_iv_requirement=tk.StringVar(value='0')",source)
        self.assertIn("values=[str(n) for n in range(7)]",source)
        self.assertIn("perfect_iv_requirement=int(self.perfect_iv_requirement.get())",inspect.getsource(Dashboard.start_hunt))

    def test_xy_starter_rng_is_presented_as_supported_for_all_six_choices(self):
        source=inspect.getsource(Dashboard.build_hunt)
        self.assertIn("['Chespin','Fennekin','Froakie']",source)
        self.assertIn("text='RNG HUNT'",source)
        self.assertNotIn('RNG Experimental',source)
        self.assertNotIn('Starter RNG Experimental',source)
        self.assertNotIn('START SHINY HUNT (EXPERIMENTAL)',source)
        self.assertNotIn('other starters await live generation tests',source)
        self.assertEqual(TARGETS,{'Chespin':650,'Fennekin':653,'Froakie':656})
        for game,profile_name in (('X','XY_X_1.5'),('Y','XY_Y_1.5')):
            profile=load_profile(profile_name)
            self.assertTrue(calibration_control_ready({'profile':profile_name},'RNG Manipulation','Normal'))
            self.assertNotIn('PROVISIONAL',f'Pokémon {game} | 1.5 | {profile_name}'.upper())
            for starter in TARGETS:
                encounter=XYStarterEncounter(
                    {'game':game,'version':'1.5','profile':profile_name},profile,
                    {'name':'Current','tid':1,'sid':2,'sha256':'current-save'},
                    starter,100,lambda *args:None)
                self.assertEqual(encounter.key.encounter_model,'XY_ORDINARY_STARTER_V1')

    def test_speed_selector_uses_concise_unthrottled_label(self):
        self.assertEqual(AVAILABLE_SPEEDS['2x (Experimental)'],200)
        self.assertEqual(AVAILABLE_SPEEDS['3x (Experimental)'],300)
        self.assertEqual(AVAILABLE_SPEEDS['4x (Experimental)'],400)
        self.assertIn('Unthrottled (Experimental)',AVAILABLE_SPEEDS)
        from pokemon3ds_support.speed import HUNT_SPEED_OPTIONS
        self.assertEqual(HUNT_SPEED_OPTIONS,('Normal','Unthrottled'))
        source=inspect.getsource(Dashboard.build_hunt)
        self.assertIn('Before starting, leave Azahar at Normal (100%).',source)
        self.assertIn("Do not manually change Azahar's speed while the hunt is running.",source)
        self.assertIn("self.hunt_speed.get()=='Unthrottled'",source)

    def test_developer_diagnostics_are_retained_in_hidden_section(self):
        source=inspect.getsource(Dashboard.build_hunt)
        self.assertIn("text='Advanced / Developer'",source)
        for label in ('TEST RNG CALIBRATION','TEST RNG REFERENCE AUDIT','TEST RNG TARGET'):
            self.assertIn(label,source)
        self.assertIn('self.advanced_frame=rng_frame',source)

    def test_main_buttons_select_their_runtime_modes(self):
        self.assertIn("self.hunt_method.set('Soft Reset')",inspect.getsource(Dashboard.start_shiny))
        self.assertIn("self.hunt_method.set('RNG Manipulation')",inspect.getsource(Dashboard.start_rng))
        source=inspect.getsource(Dashboard.start_rng_hunt)
        self.assertIn("self.reset_auto_rng_display()",source)
        self.assertIn("self.start_rng('rng_start')",source)

    def test_rng_status_distinguishes_trigger_and_ec_target(self):
        source=inspect.getsource(Dashboard.automatic_rng_text)
        self.assertIn('Trigger remaining:',source)
        self.assertIn('Target EC:',source)
        self.assertIn('Planned A:',source)
        self.assertIn('Target EC remaining:',source)
        self.assertNotIn('| Remaining:',source)


if __name__=='__main__':unittest.main()

class OrasHealthyReplacementContract(unittest.TestCase):
    def test_replacement_owner_requires_fainted_menu_to_close(self):
        candidate = {'status': 'AS_REPLACEMENT_SELECTION_CANDIDATE'}
        self.assertFalse(Dashboard._oras_replacement_owner_ready(
            {}, candidate))
        self.assertTrue(Dashboard._oras_replacement_owner_ready(
            {}, {'status': 'AS_REPLACEMENT_SELECTION_CANDIDATE', 'rows': (1, 2)}))

    def test_replacement_uses_one_guarded_controller(self):
        source = inspect.getsource(Dashboard._oras_replace_fainted)
        self.assertIn('replace_fainted(gdb.read, controls.press', source)
        self.assertIn('self.oras_capture_stop.is_set', source)

    def test_oras_party_slot_navigation_uses_two_column_grid(self):
        self.assertEqual(Dashboard._oras_party_slot_steps(0), ())
        self.assertEqual(Dashboard._oras_party_slot_steps(1), ('RIGHT',))
        self.assertEqual(Dashboard._oras_party_slot_steps(2), ('DOWN',))
        self.assertEqual(Dashboard._oras_party_slot_steps(3), ('DOWN', 'RIGHT'))
        self.assertEqual(Dashboard._oras_party_slot_steps(5), ('DOWN', 'DOWN', 'RIGHT'))

    def test_oras_throw_verification_allows_slow_detail_transition(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn('for use_attempt in range(2)', source)
        self.assertIn('for _ in range(30)', source)

    def test_oras_capture_persists_selected_ball_anchor(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn('self._oras_last_ball_anchor', source)

    def test_oras_throw_has_bounded_bag_recovery(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertNotIn('battle_reopened', source)
        self.assertNotIn('if bag_anchor is None:', source)
        self.assertIn('exact_ball_consumption(inventory, after', source)

    def test_faint_signal_requires_native_active_zero_hp(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn('read_battle_party(gdb.read)', source)
        self.assertIn("live_party['rows'][0]['current_hp'] != 0", source)

    def test_oras_walking_rechecks_battle_before_replacement_branch(self):
        source = inspect.getsource(Dashboard._oras_wild_worker)
        self.assertIn('battle_recheck = read_verified_as_battle_snapshot', source)
        self.assertIn("state = {'state': 'BATTLE', 'battle': battle_recheck}", source)

    def test_oras_ball_path_normalizes_cursor_before_navigation(self):
        source = inspect.getsource(Dashboard._oras_capture_from_battle)
        self.assertIn("('UP', 'UP', 'UP', 'LEFT', 'LEFT', 'LEFT')", source)

    def test_no_cached_active_party_slot(self):
        source = inspect.getsource(Dashboard._oras_wild_worker)
        self.assertNotIn('active_party_slot = 0', source)
