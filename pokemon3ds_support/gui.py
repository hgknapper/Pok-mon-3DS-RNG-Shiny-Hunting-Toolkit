"""Revision-aware live RAM dashboard and guarded starter automation controls."""
import json
import hashlib
import os,subprocess,sys,uuid
from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk
from .rsp import GDB
from .action_cursor import ActionSelectReader, UNKNOWN as ACTION_UNKNOWN
from .control import KeyboardController, window
from .verification import validate_executable, sample, compare
from .encounter import stable_party_slots
from .pokemon import decode, decode_nickname
from .profiles import load_profile,is_xy_starter_profile
from .ability_names import ability_name
from .wild_species import species_name
from .autocatch_profiles import require_ready_profile

# The transfer-to-Box message is a deterministic post-nickname handoff for
# registered Pokémon.  Keep the delay short and bounded; it is only a state
# transition guard, not a polling-based success criterion.
AUTO_CATCH_TRANSFER_DELAY = 0.20
# The dialogue recorder samples within the existing post-throw worker.  The
# actual GDB read cost remains authoritative; this is only the bounded idle
# backoff between completed single-owner observation cycles.
AUTO_CATCH_POST_THROW_POLL_DELAY = 0.02

def calibration_control_ready(info,method,speed,busy=False,predicting=False,reader_active=False):
    return (is_xy_starter_profile(info.get('profile')) and method=='RNG Manipulation' and speed=='Normal'
            and not busy and not predicting and not reader_active)

def rng_target_control_ready(info,method,speed,busy=False,predicting=False,reader_active=False):
    """Targeting may opt into a later tracked fast approach; calibration may not."""
    return (is_xy_starter_profile(info.get('profile')) and method=='RNG Manipulation'
            and speed in ('Normal','Unthrottled')
            and not busy and not predicting and not reader_active)

def reader_profile(info):
    profile=load_profile(info.get('profile'))
    if info.get('title_id')!=profile['title_id'] or info.get('version')!=profile['version']:
        raise ValueError('Game/revision/profile mismatch')
    if not info.get('trainer'):
        raise ValueError('One uniquely identified trainer save is required')
    return profile

def read_party(g,trainer,profile):
    spec=profile['party'];size=spec['stride']*spec['slots']
    first=g.read(spec['address'],size);second=g.read(spec['address'],size)
    return stable_party_slots(first,second,trainer,profile)

def require_y15_autocatch_profile(info):
    """Admit a validated Pokémon X/Y 1.5 Auto Catch profile.

    Both current X and Y routes use ordinary READY profile admission. Runtime
    readers still enforce their version-specific checks.
    """
    return require_ready_profile(info)

class VerticalContent(ttk.Frame):
    """Resizable two-axis content with local mouse wheel/touchpad scrolling."""
    def __init__(self, parent):
        super().__init__(parent)
        self.canvas=tk.Canvas(self,highlightthickness=0,yscrollincrement=24)
        self.scrollbar=ttk.Scrollbar(self,orient='vertical',command=self.canvas.yview)
        self.xscrollbar=ttk.Scrollbar(self,orient='horizontal',command=self.canvas.xview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set,
                              xscrollcommand=self.xscrollbar.set)
        self.xscrollbar.pack(side='bottom',fill='x')
        self.scrollbar.pack(side='right',fill='y')
        self.canvas.pack(side='left',fill='both',expand=True)
        self.content=ttk.Frame(self.canvas,padding=16)
        self.item=self.canvas.create_window((0,0),window=self.content,anchor='nw')
        self.content.bind('<Configure>',self.layout)
        self.canvas.bind('<Configure>',self.layout)
        self.wheel_tag='VerticalContent:'+str(self)
        for event in ('<MouseWheel>','<Button-4>','<Button-5>'):
            self.bind_class(self.wheel_tag,event,self.wheel)
        for event in ('<Shift-MouseWheel>','<Shift-Button-4>','<Shift-Button-5>'):
            self.bind_class(self.wheel_tag,event,self.horizontal_wheel)

    def layout(self,event=None):
        width=max(self.content.winfo_reqwidth(),self.canvas.winfo_width())
        height=max(self.content.winfo_reqheight(),self.canvas.winfo_height())
        self.canvas.itemconfigure(self.item,width=width,height=height)
        self.canvas.configure(scrollregion=(0,0,width,height))

    def enable_wheel(self):
        # Tag only this content's widgets, before their class bindings. This avoids
        # scrolling the party table or changing a combo selection at the same time.
        def tag(widget):
            if self.wheel_tag not in widget.bindtags():
                widget.bindtags((self.wheel_tag,)+widget.bindtags())
            for child in widget.winfo_children():tag(child)
        tag(self)

    def wheel(self,event):
        if getattr(event,'num',None)==4:units=-1
        elif getattr(event,'num',None)==5:units=1
        else:
            delta=getattr(event,'delta',0)
            if not delta:return 'break'
            units=-int(delta/120) if abs(delta)>=120 else (-1 if delta>0 else 1)
        if self.canvas.yview()!=(0.0,1.0):self.canvas.yview_scroll(units,'units')
        return 'break'

    def horizontal_wheel(self,event):
        if getattr(event,'num',None)==4:units=-1
        elif getattr(event,'num',None)==5:units=1
        else:
            delta=getattr(event,'delta',0)
            if not delta:return 'break'
            units=-int(delta/120) if abs(delta)>=120 else (-1 if delta>0 else 1)
        if self.canvas.xview()!=(0.0,1.0):self.canvas.xview_scroll(units,'units')
        return 'break'

class Dashboard:
    def __init__(self,root,detect_status):
        self.root=root; self.detect_status=detect_status
        self.events=queue.Queue(maxsize=2); self.stop_event=threading.Event(); self.worker=None;self.prediction_worker=None
        self._oras_trainer_refresh_active=False
        self.oras_capture_worker=None
        self.oras_capture_stop=threading.Event()
        self.wild_diag_queue=queue.Queue(maxsize=4); self.wild_diag_worker=None; self.wild_diag_stop=threading.Event(); self.wild_stop_event=threading.Event()
        # Wild tests have their own cancellation and result channel.  They
        # never share the Starter Shiny reader/hunt cancellation state.
        self.wild_test_queue=queue.Queue(maxsize=8); self.wild_test_worker=None; self.wild_test_stop=threading.Event()
        self.breeding_queue=queue.Queue(maxsize=4); self.breeding_worker=None
        self.breeding_lane_worker=None; self.breeding_lane_stop=threading.Event()
        # One immutable option record is created by each Auto Catch launch.
        # It prevents Catch All's guarded retry / supervised level approval
        # from leaking into a later ordinary one-ball test.
        self._autocatch_run_options=None
        self.wild_test_owner=None; self.wild_test_owner_lock=threading.RLock(); self.wild_test_plan=None
        root.title('Pokémon 3DS Bot')
        root.geometry('1060x720'); root.minsize(840,600)
        self.scroller=VerticalContent(root);self.scroller.pack(fill='both',expand=True)
        outer=self.scroller.content
        self.identity=tk.StringVar(value='Disconnected');self.trainer=tk.StringVar()
        self.message=tk.StringVar(value='Select Start Live Reader to detect the revision and validate its RAM profile. Starter Shiny uses the verified X 1.5 route.')
        ttk.Label(outer,text='Pokémon 3DS',font=('',18,'bold')).pack(anchor='w')
        ttk.Label(outer,textvariable=self.identity).pack(anchor='w',pady=(8,2))
        ttk.Label(outer,textvariable=self.trainer).pack(anchor='w')
        ttk.Button(outer,text='Refresh game identity',command=self.refresh_identity).pack(anchor='w',pady=(2,4))
        tabs=ttk.Notebook(outer);tabs.pack(fill='both',expand=True,pady=8)
        starter=ttk.Frame(tabs,padding=10);wild=ttk.Frame(tabs,padding=10);egg=ttk.Frame(tabs,padding=10);live=ttk.Frame(tabs,padding=8)
        tabs.add(starter,text='Starter Shiny');tabs.add(wild,text='Wild Encounter');tabs.add(egg,text='Breeding')
        # These three tools are XY-specific.  Keep the frames constructed so
        # their existing callbacks remain intact, but hide their tabs until a
        # verified XY X/Y 1.5 profile is detected.  Other games (ORAS,
        # Sun/Moon and Ultra Sun/Ultra Moon) must not expose XY controls.
        self._xy_tab_ids = (str(starter), str(wild), str(egg))
        # ORAS and Alola have separate tab identities.  Their RAM profiles
        # are not interchangeable with XY, so these tabs are deliberately
        # conservative placeholders until a game-specific profile and reader
        # have been verified.  Keeping the tabs separate prevents an ORAS or
        # Alola game from ever exposing XY controls by accident.
        self._game_tab_ids = {}
        shared_oras_wild = None
        for family, label in (
                ('Omega Ruby', 'Omega Ruby'), ('Alpha Sapphire', 'Alpha Sapphire'),
                ('Ultra Sun', 'Ultra Sun'), ('Ultra Moon', 'Ultra Moon')):
            frames=[]
            for feature in ('Starter Hunt', 'Wild Hunt', 'Breeding'):
                if family == 'Alpha Sapphire' and feature == 'Wild Hunt':
                    frames.append(shared_oras_wild)
                    continue
                frame=ttk.Frame(tabs,padding=10)
                tabs.add(frame,text=f'{label} {feature}')
                self._build_unverified_game_tab(frame, label, feature)
                frames.append(str(frame))
                if family == 'Omega Ruby' and feature == 'Wild Hunt':
                    shared_oras_wild = str(frame)
            self._game_tab_ids[family]=tuple(frames)
        self.build_hunt(starter)
        self.build_breeding(egg)
        # The former Live RAM Reader tab has been removed from the user GUI.
        # Keep its controls on an unattached frame so internal diagnostics
        # and existing callbacks remain available without a visible tab.
        outer=live
        self.build_wild(tabs.nametowidget(str(tabs.tabs()[1])))
        self.main_tabs=tabs
        # Start fail-closed: no game means no XY-specific controls.  The
        # identity refresh will reveal these tabs only after a verified XY
        # X/Y 1.5 profile is detected.
        self.update_game_tabs(None)
        # Keep the established Wild Encounter default when a supported XY
        # profile is later revealed.  The explicit index also preserves the
        # long-standing GUI contract used by the smoke tests.
        try: tabs.select(1)
        except tk.TclError: pass
        self.scroller.canvas.yview_moveto(0.0)
        controls=ttk.Frame(outer);controls.pack(fill='x',pady=14)
        self.start_button=ttk.Button(controls,text='Start Live Reader',command=self.start)
        self.start_button.pack(side='left')
        ttk.Button(controls,text='Stop Reader',command=self.stop_event.set).pack(side='left',padx=8)
        ttk.Label(controls,text='No reset or dialogue input is sent.').pack(side='left',padx=8)
        self.rng={}
        for kind,title in [('mt','MT19937'),('tiny','TinyMT32')]:
            frame=ttk.LabelFrame(outer,text=title,padding=10);frame.pack(fill='x',pady=4)
            var=tk.StringVar(value='Not connected');self.rng[kind]=var
            ttk.Label(frame,textvariable=var,font=('monospace',10)).pack(anchor='w')
        party=ttk.LabelFrame(outer,text='Party RAM — stable double-read PK6 validation',padding=8)
        party.pack(fill='both',expand=True,pady=8)
        self.table=ttk.Treeview(party,columns=('species','pid','ec','nature','ivs','shiny'),show='tree headings',height=6)
        self.table.heading('#0',text='Slot');self.table.column('#0',width=48,stretch=False)
        for col,width in [('species',85),('pid',100),('ec',100),('nature',80),('ivs',170),('shiny',120)]:
            self.table.heading(col,text=col.upper());self.table.column(col,width=width)
        self.table.pack(fill='both',expand=True)
        for i in range(6):self.table.insert('', 'end',iid=str(i+1),text=str(i+1),values=('—',)*6)
        ttk.Label(outer,textvariable=self.message,wraplength=910).pack(anchor='w',pady=(8,0))
        self.scroller.enable_wheel()
        root.protocol('WM_DELETE_WINDOW',self.close)
        root.after(100,self.poll)
        root.after(200,self.refresh_identity)

    def publish(self,item):
        try:self.events.put_nowait(item)
        except queue.Full:
            try:self.events.get_nowait()
            except queue.Empty:pass
            self.events.put_nowait(item)

    @staticmethod
    def _wild_timing_text(timing):
        """One compact, post-cycle timing line for the Wild-only GUI."""
        def value(key):
            item = timing.get(key)
            return f"{item:.2f}s" if isinstance(item, (int, float)) else "—"
        return ("Timing: Ctrl+Z→walk " + value("ctrl_z_release_to_first_walking_keydown_seconds")
                + " | signal→menu " + value("battle_transition_seconds")
                + " | inspect " + value("inspection_seconds")
                + " | A→Field " + value("a_to_second_positive_field_seconds"))

    def start(self):
        if self.hunt_process and self.hunt_process.poll() is None:return
        if self.worker and self.worker.is_alive():return
        info=self.detect_status()
        self.identity.set(f"{('Pokémon '+info['game']) if info['game'] else 'Unknown game'} | {info['version']} | {info['title_id']} | {info['profile'] or 'No verified profile'}")
        trainer=info.get('trainer')
        try:profile=reader_profile(info)
        except (ValueError,OSError) as exc:
            self.clear_readings()
            self.message.set('RAM reading unavailable: '+str(exc));return
        self.trainer.set(f"{trainer['name']} | TID {trainer['tid']} | SID {trainer['sid']} | TSV {trainer['tsv']}")
        self.stop_event.clear();self.start_button.state(['disabled'])
        self.worker=threading.Thread(target=self.read,args=(trainer,profile),daemon=True);self.worker.start()

    def clear_readings(self):
        self.trainer.set('')
        for var in self.rng.values():var.set('Unavailable')
        for i in range(6):self.table.item(str(i+1),values=('—',)*6)

    def read(self,trainer,profile):
        previous={};totals={'mt':0,'tiny':0}
        try:
            with GDB() as g:
                g.select();validate_executable(g,profile)
                while not self.stop_event.is_set():
                    validate_executable(g,profile)
                    result={'rng':{},'profile':profile['id'],'party_evidence':profile['party']['status']}
                    for kind in ('mt','tiny'):
                        addr,data,stable=sample(g,kind,profile)
                        n=None
                        if kind in previous and stable and previous[kind][0]==addr:
                            n=compare(previous[kind][1],data,kind,10000)['advances']
                            if n is None:totals[kind]=None
                            elif totals[kind] is not None:totals[kind]+=n
                        elif not stable or kind in previous:totals[kind]=None
                        if stable:previous[kind]=(addr,data)
                        else:previous.pop(kind,None)
                        import struct
                        words=struct.unpack('<'+str(len(data)//4)+'I',data)
                        state=(f'index {words[0]} | words '+ ' '.join(f'{w:08X}' for w in words[1:5])) if kind=='mt' else ' '.join(f'{w:08X}' for w in words)
                        result['rng'][kind]=f'0x{addr:08X} | {state}\nAdvances since connection: {totals[kind] if totals[kind] is not None else "unknown (tracking gap)"} | Last interval: {n if n is not None else "baseline/gap"}'
                    result['party']=read_party(g,trainer,profile)
                    self.publish(result)
                    self.stop_event.wait(.25)
        except Exception as exc:self.publish({'error':str(exc)})
        finally:self.publish({'stopped':True})

    def poll(self):
        self.poll_hunt()
        while True:
            try: item=self.breeding_queue.get_nowait()
            except queue.Empty: break
            if 'result' in item:
                result=item['result']; p=result['prediction']
                shiny_state = ('SHINY' if p.get('shiny') is True else
                               'NOT SHINY' if p.get('shiny') is False else 'UNKNOWN')
                self.breeding_status.set('READY — waiting egg predicted (read-only)')
                self.breeding_result.set(
                    f"Seed {result['seed_display']} | {shiny_state}\n"
                    f"Nature {p['nature']} | IVs {'/'.join(map(str,p['ivs']))}\n"
                    f"EC {p['ec']:08X} | PID {p['pid']:08X} | Shiny XOR {p['shiny_xor']:04X}\n"
                    f"PID attempts: {p['pid_attempt_count']} | {' '.join(f'{x:08X}' for x in p['pid_attempts'])}\n"
                    f"TSV {(p['tsv'] if p.get('tsv') is not None else 0):04X} (validated trainer source)\n"
                    f"Masuda={'ON' if result['masuda'] else 'OFF'} | Shiny Charm={'ON' if result['shiny_charm'] else 'OFF'} | Destiny Knot=ON")
            elif 'error' in item:
                self.breeding_status.set('STOPPED — '+str(item['error']))
                self.breeding_result.set('No prediction available.')
            if 'lane_status' in item:
                self.breeding_status.set(str(item['lane_status']))
                self.breeding_task.set('Current task: ' + str(item['lane_status']))
            if 'lane_error' in item:
                self.breeding_status.set('STOPPED — '+str(item['lane_error']))
                self.breeding_result.set('Breeding lane stopped; inspect its report.')
            if 'lane_result' in item:
                report=item['lane_result']; result=report.get('result') or {}
                self.breeding_status.set(str(result.get('status','UNKNOWN')))
                self.breeding_result.set(
                    f"Lane result: {result.get('reason','—')}\n"
                    f"Inputs: {report.get('gameplay_input_count',0)} | "
                    f"Report: {report.get('mode','BREEDING')}"
                )
            if 'rng_status' in item:
                self.breeding_status.set(str(item['rng_status']))
                self.breeding_result.set(str(item.get('rng_detail', 'Inspect the worker report for details.')))
                self.breeding_task.set('Current task: ' + str(item['rng_status']))
                if 'rng_result' in item:
                    self.breeding_rng_button.state(['!disabled'])
        while True:
            try:item=self.wild_diag_queue.get_nowait()
            except queue.Empty:break
            if 'status' in item:self.wild_diag_status.set(item['status'])
            if 'cursor' in item:
                c=item['cursor']
                if c == ACTION_UNKNOWN:
                    self.wild_diag_command.set('UNKNOWN')
                    self.wild_diag_chain.set('Pointer chain: UNKNOWN / invalid or unstable')
                else:
                    names=('FIGHT','BAG','POKÉMON','RUN')
                    self.wild_diag_command.set(f"Current command: {names[c.index]} | Previous: {names[c.previous]}")
                    self.wild_diag_chain.set(f"Pointer chain: VALID | child 0x{c.navigation_child:08X} | menu activity: UNVERIFIED")
                    self.wild_diag_menu.set('Active-menu verification: UNVERIFIED — cursor validity does not authorize hunting')
            if 'candidate' in item:
                candidate=item['candidate']
                self.wild_diag_enemy.set('Current enemy: UNKNOWN — '+candidate.get('text','candidate unavailable'))
                self.wild_diag_slots.set('Opposing slots/count: UNKNOWN — no active enemy owner/count')
                self.wild_diag_ownership.set('Ownership/freshness: UNKNOWN — resident PK6 is not current-encounter proof')
            if 'screenshot' in item:
                self.wild_diag_screenshot.set('Fresh screenshot: '+str(item['screenshot']))
            if 'result' in item:
                result=item['result']
                self.wild_diag_result.set(f"{result.get('button')} released; observed index {result.get('after')} | {result.get('after_screenshot','')}")
                self.wild_screen_confirmed.set(False)
            if 'startup' in item:
                self.wild_startup_diag.set(item['startup'])
            if 'error' in item:
                self.wild_diag_status.set('UNAVAILABLE — '+item['error'])
                self.wild_screen_confirmed.set(False)
            self.update_wild_diag_controls()
        while True:
            try:item=self.wild_test_queue.get_nowait()
            except queue.Empty:break
            if 'proposal' in item:
                self._show_wild_test_proposal(item['proposal'], item.get('preflight'))
            if 'unified_wild_progress' in item:
                progress=item['unified_wild_progress'] or {}
                stats=progress.get('horde_statistics') if isinstance(progress.get('horde_statistics'),dict) else {}
                decision=progress.get('five_slot_decision') if isinstance(progress.get('five_slot_decision'),dict) else {}
                pokemon=progress.get('pokemon') if isinstance(progress.get('pokemon'),dict) else {}
                stage=str(progress.get('stage','RUNNING'))
                self.wild_test_state.set('State: '+stage)
                if stage not in {'SHINY_FOUND'}:
                    self.wild_status.set('RUNNING — '+stage.replace('_',' ').title())
                if pokemon:
                    self.wild_test_pokemon.set(self._wild_pokemon_text(
                        pokemon.get('species','UNKNOWN'), pokemon.get('shiny','UNKNOWN')))
                self.wild_test_encounters.set('Pokémon inspected: '+str(stats.get('pokemon_inspected',0)))
                self.wild_test_completed.set('Completed cycles: '+str(progress.get('completed_cycles',0)))
                self.wild_test_battles.set('Encounters: '+str(stats.get('verified_encounters',0))+
                                           ' | Singles: '+str(stats.get('single_battles',0))+
                                           ' | Hordes: '+str(stats.get('horde_battles',0)))
                self.wild_test_shinies.set('Shinies discovered: '+str(getattr(self,'wild_horde_shinies',0)))
                classification=decision.get('classification','UNKNOWN')
                target=decision.get('target_decision') if isinstance(decision.get('target_decision'),dict) else {}
                target_text=(' | target: '+(', '.join(target.get('reasons') or ()) if target.get('target') else 'No'))
                self.wild_test_timing.set('Encounter class: '+str(classification)+' | new slots: '+str(decision.get('new_slots','—'))+
                                          ' | retained slots: '+str(decision.get('retained_slots','—'))+target_text)
                rates=progress.get('live_rates') if isinstance(progress.get('live_rates'),dict) else {}
                pokemon_rate=rates.get('pokemon_per_hour'); encounter_rate=rates.get('encounters_per_hour')
                rate_text=lambda value: '—' if not isinstance(value,(int,float)) else f'{value:.1f}'
                self.wild_test_rate.set('Pokémon/hour: '+rate_text(pokemon_rate)+' | Encounters/hour: '+rate_text(encounter_rate))
                if decision.get('status') == 'SHINY_FOUND':
                    self.wild_horde_shinies=getattr(self,'wild_horde_shinies',0)+len(decision.get('new_shiny_events') or ())
                    self.wild_test_shinies.set('Shinies discovered: '+str(self.wild_horde_shinies))
                    self.wild_test_result.set('SHINY FOUND — battle preserved; no escape input sent')
                    self.wild_status.set('SHINY FOUND — battle preserved; no escape input sent')
                elif decision.get('status') == 'TARGET_FOUND':
                    self.wild_test_result.set('TARGET FOUND — '+str(decision.get('reason','battle preserved')))
                    self.wild_status.set('TARGET FOUND — battle preserved')
                if decision.get('new_shiny_events'):
                    self._refresh_wild_shiny_log()
            if 'wild_progress' in item:
                progress = item['wild_progress'] or {}
                stage = progress.get('stage', 'UNKNOWN')
                name = progress.get('name', 'UNKNOWN')
                species = progress.get('species', 'UNKNOWN')
                shiny = progress.get('shiny', 'UNKNOWN')
                pokemon = progress.get('pokemon') if isinstance(progress.get('pokemon'), dict) else {}
                if pokemon:
                    species = pokemon.get('species', species)
                    name = pokemon.get('name', name)
                    shiny = pokemon.get('shiny', shiny)
                self.wild_test_state.set('Test stage: '+str(stage))
                self.wild_test_pokemon.set(self._wild_pokemon_text(species, shiny))
                found = progress.get('pokemon_found', 0)
                completed = progress.get('completed_cycles', progress.get('encounters', 0))
                self.wild_test_encounters.set('Pokémon found: '+str(found))
                self.wild_test_completed.set('Completed cycles: '+str(completed))
                self.wild_test_shinies.set('Shinies found: '+str(progress.get('shinies_found', 0)))
                projected_hourly = self.wild_projected_hourly_rate(found, progress.get('elapsed_active_seconds'))
                if projected_hourly is not None:
                    self.wild_test_rate.set(f'Projected: {projected_hourly:.1f} Pokémon/hour')
                if progress.get('stage') == 'INSPECTED':
                    self.wild_test_result.set('Test result: Pokémon inspected; escape gates running')
                elif progress.get('stage') == 'SHINY_FOUND':
                    details = []
                    for key, label in (('ec', 'EC'), ('pid', 'PID'), ('shiny_xor', 'Shiny XOR'), ('nature', 'Nature'), ('ivs', 'IVs')):
                        if key in pokemon:
                            value = pokemon[key]
                            details.append(f'{label}={value:08X}' if key in ('ec', 'pid') and isinstance(value, int) else f'{label}={value}')
                    self.wild_test_result.set('SHINY FOUND — battle preserved' + (': ' + ' | '.join(details) if details else ''))
                    self.wild_status.set('SHINY FOUND — battle preserved; no escape input sent')
                timing = progress.get('timing')
                if isinstance(timing, dict):
                    self.wild_test_timing.set(self._wild_timing_text(timing))
            if 'combined_review' in item:
                result = item['combined_review'] or {}
                slot = result.get('slot0') or {}
                decoded = slot.get('decoded') if isinstance(slot, dict) else {}
                species = decoded.get('species', 'UNKNOWN') if isinstance(decoded, dict) else 'UNKNOWN'
                shiny = decoded.get('shiny', 'UNKNOWN') if isinstance(decoded, dict) else 'UNKNOWN'
                self.wild_test_pokemon.set(self._wild_pokemon_text(species, shiny))
                if result.get('screenshot'):
                    self.wild_diag_screenshot.set('Battle screenshot: '+str(result['screenshot']))
                # The TEST button is the one bounded-cycle authorization. The
                # coordinator still requires explicit non-shiny and all live
                # identity/menu/input gates before RUN; no second popup is
                # used here.
                item['combined_review_result'] = shiny is False
                item['combined_review_event'].set()
            if 'test_result' in item:
                result=item['test_result']
                self.wild_test_result.set('Test result: '+str(result.get('status','UNKNOWN'))+' — '+str(result.get('reason','recorded')))
                journal=result.get('input_journal',{})
                self.wild_test_state.set('Test state: '+str(result.get('status','UNKNOWN'))+
                                         ' | input: '+str(journal.get('status', 'NO_INPUT_ATTEMPTED')))
                if result.get('slot0'):
                    slot=result['slot0']; decoded=slot.get('decoded',{}) if isinstance(slot,dict) else {}
                    self.wild_test_pokemon.set(self._wild_pokemon_text(
                        decoded.get('species','UNKNOWN'), decoded.get('shiny','UNKNOWN')))
                completed = result.get('completed_cycles', result.get('encounters', 0))
                if result.get('status') == 'ESCAPE_TRANSITION_VERIFIED' or result.get('combined_status') == 'ESCAPE_TRANSITION_VERIFIED':
                    completed = 1
                found = result.get('pokemon_found')
                if not isinstance(found, int):
                    found = 1 if result.get('slot0') else 0
                self.wild_test_encounters.set('Pokémon found: '+str(found))
                self.wild_test_completed.set('Completed cycles: '+str(completed))
                self.wild_test_shinies.set('Shinies found: '+str(result.get('shinies_found', 0)))
                elapsed=result.get('cycle_elapsed_seconds', result.get('elapsed_seconds'))
                projected_hourly=self.wild_projected_hourly_rate(found, elapsed)
                if projected_hourly is not None:
                    average = elapsed / found
                    self.wild_test_rate.set(f'Average: {average:.1f}s | Projected: {projected_hourly:.1f} Pokémon/hour')
                else:
                    self.wild_test_rate.set('Average: — | Projected: — Pokémon/hour')
                timing = result.get('timing')
                if isinstance(timing, dict):
                    self.wild_test_timing.set(self._wild_timing_text(timing))
                status = result.get('status')
                if status == 'SHINY_FOUND':
                    self.wild_status.set('SHINY FOUND — battle preserved; no escape input sent')
                elif status == 'TARGET_FOUND':
                    self.wild_status.set('TARGET FOUND — battle preserved')
                elif status == 'BOUNDED_COMPLETE':
                    self.wild_status.set('COMPLETE — three-cycle Wild diagnostic finished')
                elif status == 'USER_STOPPED':
                    self.wild_status.set('USER STOPPED — Wild controls released; current game state preserved')
                else:
                    self.wild_status.set('STOPPED — '+str(result.get('reason', status)))
            if 'unified_wild_result' in item:
                report=item['unified_wild_result'] or {}
                result=report.get('result') if isinstance(report.get('result'),dict) else {}
                stats=report.get('horde_statistics') if isinstance(report.get('horde_statistics'),dict) else {}
                history=report.get('history') if isinstance(report.get('history'),dict) else {}
                rates=report.get('live_rates') if isinstance(report.get('live_rates'),dict) else {}
                status=str(result.get('status','STOPPED_UNCERTAIN'))
                self.wild_test_state.set('State: '+status)
                self.wild_test_encounters.set('Pokémon inspected: '+str(stats.get('pokemon_inspected',0)))
                self.wild_test_completed.set('Completed cycles: '+str(result.get('completed_cycles',0)))
                self.wild_test_battles.set('Encounters: '+str(stats.get('verified_encounters',0))+
                                           ' | Singles: '+str(stats.get('single_battles',0))+
                                           ' | Hordes: '+str(stats.get('horde_battles',0)))
                self.wild_test_shinies.set('Shinies discovered: '+str(history.get('total_shinies',getattr(self,'wild_horde_shinies',0))))
                self.wild_horde_shinies=history.get('total_shinies',getattr(self,'wild_horde_shinies',0))
                rate_text=lambda value: '—' if not isinstance(value,(int,float)) else f'{value:.1f}'
                self.wild_test_rate.set('Pokémon/hour: '+rate_text(rates.get('pokemon_per_hour'))+
                                        ' | Encounters/hour: '+rate_text(rates.get('encounters_per_hour')))
                analyses=report.get('slot_analysis') if isinstance(report.get('slot_analysis'),list) else []
                if analyses:
                    final=analyses[-1] if isinstance(analyses[-1],dict) else {}
                    self.wild_test_timing.set('Encounter class: '+str(final.get('classification','UNKNOWN'))+
                                              ' | new slots: '+str(final.get('new_slots','—'))+
                                              ' | retained slots: '+str(final.get('retained_slots','—')))
                reason=report.get('stop_reason') or result.get('reason') or 'none'
                self.wild_test_result.set('Stop/error reason: '+str(reason))
                self._refresh_wild_shiny_log()
                handoff=report.get('shiny_autocatch_handoff') if isinstance(report.get('shiny_autocatch_handoff'),dict) else {}
                handoff_stop=handoff.get('stop_reason')
                if status == 'SHINY_FOUND':
                    if handoff.get('enabled') and handoff_stop:
                        self.wild_test_result.set('Stop/error reason: '+str(handoff_stop))
                        self.wild_status.set('STOPPED — '+str(handoff_stop)+'; shiny battle preserved')
                    else:
                        self.wild_status.set('SHINY FOUND — battle preserved; no escape input sent')
                elif status == 'USER_STOPPED':
                    self.wild_status.set('STOPPED — Wild worker shutdown completed; current game state preserved')
                elif status == 'BOUNDED_COMPLETE':
                    self.wild_status.set('COMPLETE — three-cycle unified Wild/Horde diagnostic finished')
                else:
                    self.wild_status.set('STOPPED_UNCERTAIN — '+str(reason))
            if 'speed_preset_result' in item:
                result=item['speed_preset_result']
                self.wild_speed_preset_pending=result
                initial=result.get('initial_percent','?'); target=result.get('requested_percent','?')
                self.wild_test_state.set('Test stage: SPEED PRESET PENDING REVIEW')
                self.wild_test_result.set(
                    f'Test result: {initial}% → requested {target}% delivered and released. '
                    'Open Azahar General, enter its observed configured limit, then confirm it below.')
            if 'autocatch_inventory' in item:
                values=item.get('autocatch_inventory') or []
                self.wild_autocatch_ball_box.configure(values=values)
                if values:
                    self.wild_autocatch_ball.set(values[0])
                    self.wild_autocatch_inventory.set(
                        'Available Poké Balls: '+str(len(values))+
                        ' eligible entries read; Master Ball excluded by default')
                    self.wild_autocatch_status.set('Auto Catch test: inventory ready; no gameplay input sent')
                else:
                    self.wild_autocatch_inventory.set('Available Poké Balls: none with positive quantity')
                    self.wild_autocatch_status.set('Auto Catch test: stopped safely — no eligible balls')
            if 'autocatch_error' in item:
                self._set_autocatch_runtime_status(
                    'STOPPED — '+str(item.get('autocatch_error')), error=True)
            if 'battle_dialogue_probe' in item:
                result=item.get('battle_dialogue_probe') or {}
                dialogue=result.get('dialogue') or {}
                event=result.get('event') or {}
                runtime=dialogue.get('runtime_message_id')
                raw=('—' if runtime is None else f'0x{int(runtime):X}')
                self.wild_autocatch_status.set(
                    'Battle message read: '+str(event.get('event','UNKNOWN'))+
                    ' — '+str(event.get('reason','no verified active text')))
                self.wild_autocatch_diag.set(
                    'Battle dialogue: EXPH='+raw+' | state='+str(dialogue.get('message_id','UNKNOWN'))+
                    ' | text mapping='+str(dialogue.get('text_mapping_status','UNKNOWN'))+
                    ' | input=NO')
            if 'autocatch_test_result' in item:
                result=item.get('autocatch_test_result') or {}
                missing=', '.join(str(x) for x in result.get('missing',()))
                suffix=(' Missing capabilities: '+missing) if missing else ''
                state=str(result.get('status','UNKNOWN'))
                self._set_autocatch_runtime_status(
                    ('COMPLETE' if state == 'COMPLETE' else 'STOPPED')+' — '+
                    str(result.get('reason','unknown'))+suffix+' | gameplay input: '+
                    ('YES' if result.get('gameplay_input_sent') else 'NO'),
                    error=state != 'COMPLETE')
            if 'autocatch_controller_result' in item:
                result=item.get('autocatch_controller_result') or {}
                state=str(result.get('state','UNKNOWN'))
                reason=str(result.get('reason') or 'completed')
                error_code=str(result.get('error_code') or 'none')
                self._set_autocatch_runtime_status(
                    ('COMPLETE' if state == 'COMPLETE' else 'STOPPED')+' — '+reason,
                    error=state != 'COMPLETE')
                history=result.get('history') or []
                last=history[-1] if history else {}
                self.wild_autocatch_diag.set(
                    'Diagnostics: stage='+state+' | stopped='+str(reason or 'none')+
                    ' | code='+error_code+
                    ' | attempt='+str(last.get('attempt',0))+
                    ' | input='+('YES' if last.get('gameplay_input_sent') else 'NO'))
                self.wild_test_state.set('Catch All state: '+state)
                if state == 'COMPLETE':
                    self.wild_status.set('CATCH ALL TEST COMPLETE')
                elif state == 'STOPPED':
                    self.wild_status.set('CATCH ALL TEST STOPPED')
                else:
                    self.wild_status.set('CATCH ALL TEST — '+state)
            if 'test_error' in item:
                self.wild_test_result.set('Test result: UNKNOWN — '+str(item['test_error']))
                self.wild_test_state.set('Test state: STOPPED SAFELY')
                self.wild_status.set('UNKNOWN — Wild run stopped safely; no retry or further input')
            if item.get('test_done'):
                self.wild_test_worker=None
                with self.wild_test_owner_lock:self.wild_test_owner=None
            self.update_wild_diag_controls()
        while True:
            try:item=self.events.get_nowait()
            except queue.Empty:break
            if 'error' in item:
                self.clear_readings()
                self.message.set('Reader error: RAM reading unavailable: '+item['error'])
            if 'stopped' in item:
                self.start_button.state(['!disabled'])
                if not self.message.get().startswith('Reader error:'):
                    self.message.set('Reader stopped. Displayed values are the last captured sample.')
            if 'prediction' in item:
                prediction=item['prediction'];search=prediction['search'];candidate=search.get('candidate')
                calibration='Automatic calibration is checked when TEST RNG TARGET / START RNG begins.'
                if candidate:
                    ivs='/'.join(str(candidate['ivs'][k]) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed'))
                    self.rng_prediction.set(
                        f"RNG state: READY | Profile: {prediction['snapshot']['profile']} | Nearest shiny: +{candidate['ec_advance']} MT advances\n"
                        f"Predicted EC {candidate['ec']:08X} | PID {candidate['pid']:08X} | XOR {candidate['shiny_xor']} | {candidate['nature_name']} | IVs {ivs}\n"
                        +calibration)
                else:
                    self.rng_prediction.set(search['status']+'\n'+calibration)
                self.prediction_worker=None;self.update_hunt_controls()
            if 'prediction_error' in item:
                self.rng_prediction.set('RNG prediction unavailable: '+item['prediction_error'])
                self.prediction_worker=None;self.update_hunt_controls()
            if 'rng' in item:
                for kind,value in item['rng'].items():self.rng[kind].set(value)
                self.message.set(item['profile']+' | Live validated memory reads. Advances are RNG calls, not video frames. '+item['party_evidence'])
                for entry in item['party']:
                    p=entry.get('pokemon')
                    values=(str(p['species']),f"{p['pid']:08X}",f"{p['ec']:08X}",p['nature'],'/'.join(str(p['ivs'][k]) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed')),'SHINY' if p['shiny'] else 'Not shiny') if p else (entry['status'], '—','—','—','—','—')
                    self.table.item(str(entry['slot']),values=values)
        self.root.after(100,self.poll)

    def close(self):
        self.stop_hunt()
        self.wild_diag_stop.set()
        self.wild_stop_event.set()
        if self.hunt_process and self.hunt_process.poll() is None:
            self.root.after(100,self.close);return
        self.stop_event.set()
        if self.worker and self.worker.is_alive():
            self.root.after(100,self.close);return
        if self.prediction_worker and self.prediction_worker.is_alive():
            self.root.after(100,self.close);return
        if self.breeding_worker and self.breeding_worker.is_alive():
            self.root.after(100,self.close);return
        if self.breeding_lane_worker and self.breeding_lane_worker.is_alive():
            self.breeding_lane_stop.set(); self.root.after(100,self.close);return
        self.root.destroy()

    def build_breeding(self, parent):
        """Build breeding controls and the fail-closed shiny-RNG entry point."""
        self.breeding_status=tk.StringVar(value='IDLE — no live egg prediction requested')
        self.breeding_result=tk.StringVar(value='Place two compatible parents in the daycare and generate an egg.')
        self.breeding_task=tk.StringVar(value='Current task: idle')
        self.breeding_shiny_required=tk.BooleanVar(value=True)
        self.breeding_total_iv_enabled=tk.BooleanVar(value=False)
        self.breeding_total_iv=tk.StringVar(value='0')
        self.breeding_perfect_iv_enabled=tk.BooleanVar(value=False)
        self.breeding_perfect_iv=tk.StringVar(value='0')
        ttk.Label(parent,text='Breeding / Egg RNG',font=('',14,'bold')).pack(anchor='w',pady=(4,6))
        ttk.Label(parent,text='Calculated shiny-egg RNG uses the verified predictor, bounded daycare lane, and event-owned dialogue reader. Unknown live states remain fail-closed.',wraplength=900).pack(anchor='w')
        self.breeding_rng_stop=threading.Event()
        self.breeding_rng_button=ttk.Button(parent,text='START SHINY EGG RNG',command=self.start_breeding_rng)
        self.breeding_rng_button.pack(anchor='w',pady=(8,4))
        self.breeding_rng_stop_button=ttk.Button(parent,text='STOP',command=self.breeding_rng_stop.set)
        self.breeding_rng_stop_button.pack(anchor='w',pady=(0,8))
        ttk.Label(parent,textvariable=self.breeding_status,font=('',11,'bold')).pack(anchor='w',pady=4)
        ttk.Label(parent,textvariable=self.breeding_result,font=('monospace',10),wraplength=920,justify='left').pack(anchor='w',pady=8)
        filters=ttk.LabelFrame(parent,text='Egg target filters'); filters.pack(anchor='w',fill='x',pady=4)
        ttk.Checkbutton(filters,text='Shiny required',variable=self.breeding_shiny_required).pack(side='left',padx=6)
        ttk.Checkbutton(filters,text='Minimum total IV',variable=self.breeding_total_iv_enabled).pack(side='left',padx=6)
        ttk.Combobox(filters,textvariable=self.breeding_total_iv,values=[str(n) for n in range(187)],state='readonly',width=5).pack(side='left')
        ttk.Checkbutton(filters,text='Minimum perfect IVs',variable=self.breeding_perfect_iv_enabled).pack(side='left',padx=6)
        ttk.Combobox(filters,textvariable=self.breeding_perfect_iv,values=[str(n) for n in range(7)],state='readonly',width=3).pack(side='left')
        ttk.Label(parent,textvariable=self.breeding_task,font=('monospace',10),wraplength=920,
                  justify='left').pack(anchor='w',pady=(8,4))

    def start_breeding_rng(self):
        """Start the guarded orchestration entry point and validate live setup."""
        if getattr(self, 'breeding_rng_worker', None) and self.breeding_rng_worker.is_alive():
            return
        from .breeding_rng_controller import BreedingController
        self.breeding_rng_stop.clear()
        self.breeding_rng_button.state(['disabled'])
        self.breeding_status.set('STARTING — validating breeding setup')
        def work():
            stamp=time.strftime('%Y%m%dT%H%M%S')
            out=Path(__file__).resolve().parent/'captures'/f'xy_breeding_worker_{stamp}'
            out.mkdir(parents=True, exist_ok=True)
            try:
                from .breeding_worker import run_worker
                result=run_worker(output=out, stop=self.breeding_rng_stop.is_set,
                                  status=lambda text:self.breeding_queue.put({'rng_status':text}),
                                  shiny_required=bool(self.breeding_shiny_required.get()),
                                  minimum_total_ivs=int(self.breeding_total_iv.get()) if self.breeding_total_iv_enabled.get() else None,
                                  minimum_perfect_ivs=int(self.breeding_perfect_iv.get()) if self.breeding_perfect_iv_enabled.get() else None)
                detail=result.get('error') or result.get('status','STOPPED')
                self.breeding_queue.put({'rng_status':result.get('status','STOPPED'),
                                         'rng_result':result,
                                         'rng_detail':str(detail)})
            except Exception as exc:
                # Preserve startup/transport failures even when the worker
                # fails before it can write its normal report.
                try:
                    out.mkdir(parents=True, exist_ok=True)
                    (out/'error.json').write_text(json.dumps({
                        'mode':'BREEDING_SHINY_EGG_RNG',
                        'type':type(exc).__name__,
                        'error':str(exc),
                        'timestamp':time.time()}, indent=2)+'\n')
                except Exception:
                    pass
                self.breeding_queue.put({'rng_status': f'ERROR_OR_UNCERTAIN — {type(exc).__name__}',
                                         'rng_detail':str(exc)})
            finally:
                self.breeding_rng_worker=None
        self.breeding_rng_worker=threading.Thread(target=work,daemon=True)
        self.breeding_rng_worker.start()

    def start_breeding_lane(self):
        if (self.breeding_lane_worker and self.breeding_lane_worker.is_alive()) or (self.breeding_worker and self.breeding_worker.is_alive()):
            return
        self.breeding_lane_stop.clear()
        self.breeding_status.set('STARTING — validating profile and lane')
        def work():
            stamp=time.strftime('%Y%m%dT%H%M%S')
            out=Path(__file__).resolve().parent/'captures'/f'xy_breeding_lane_gui_{stamp}'
            out.mkdir(parents=True, exist_ok=True)
            try:
                from .breeding_lane_runner import run_live_breeding_lane
                report=run_live_breeding_lane(output=out, stop=self.breeding_lane_stop.is_set,
                                               status=lambda text:self.breeding_queue.put({'lane_status':text}))
                self.breeding_queue.put({'lane_result':report})
            except Exception as exc:
                (out/'error.json').write_text(json.dumps({
                    'mode':'BREEDING_EGG_GENERATE_AND_RETURN',
                    'error':str(exc), 'type':type(exc).__name__,
                    'timestamp':time.time()}, indent=2)+'\n')
                self.breeding_queue.put({'lane_error':str(exc)})
            finally:
                self.breeding_lane_worker=None
        self.breeding_lane_worker=threading.Thread(target=work,daemon=True)
        self.breeding_lane_worker.start()

    def start_breeding_prediction(self):
        if self.breeding_worker and self.breeding_worker.is_alive(): return
        self.breeding_status.set('READING — acquiring the single GDB owner')
        def work():
            try:
                from .wild_gdb_lock import WildGDBReadLock
                from .breeding_live import predict_live_waiting_egg
                info=self.detect_status(); profile=reader_profile(info)
                if profile.get('id') not in ('XY_Y_1.5', 'XY_X_1.5'):
                    raise RuntimeError('breeding predictor requires Pokémon X/Y 1.5')
                with WildGDBReadLock(timeout=5):
                    with GDB(timeout=3) as g:
                        g.select(); validate_executable(g,profile)
                        result=predict_live_waiting_egg(g, trainer=info.get('trainer'))
                self.breeding_queue.put({'result':result})
            except Exception as exc:
                self.breeding_queue.put({'error':str(exc)})
            finally:
                self.breeding_worker=None
        self.breeding_worker=threading.Thread(target=work,daemon=True);self.breeding_worker.start()


    def build_hunt(self,parent):
        self.hunt_process=None;self.hunt_queue=queue.Queue();self.hunt_request=None;self.last_result={};self.hunt_started=None
        self.hunt_target=tk.StringVar(value='Froakie');self.hunt_method=tk.StringVar(value='Soft Reset');self.hunt_speed=tk.StringVar(value='Normal')
        self.perfect_iv_requirement=tk.StringVar(value='0')
        self.hunt_status=tk.StringVar(value='IDLE');self.hunt_stats=tk.StringVar(value='Pokémon: 0 generated | Elapsed: 0s | Rate: 0/hr')
        self.hunt_result=tk.StringVar(value='No starter generated yet.');self.hunt_help=tk.StringVar()
        options=ttk.Frame(parent);options.pack(fill='x',pady=6)
        from .speed import HUNT_SPEED_OPTIONS
        self.option_widgets=[]
        self.hunt_speed_note=tk.StringVar(value='')
        self.hunt_speed_warning=tk.StringVar(value='')
        for label,var,values in [('Starter',self.hunt_target,['Chespin','Fennekin','Froakie']),('Speed',self.hunt_speed,HUNT_SPEED_OPTIONS)]:
            f=ttk.Frame(options);f.pack(side='left',padx=(0,20));ttk.Label(f,text=label).pack(anchor='w')
            c=ttk.Combobox(f,textvariable=var,values=values,state='readonly',width=34 if label=='Speed' else 20);c.pack();c.bind('<<ComboboxSelected>>',lambda e:self.update_hunt_controls());self.option_widgets.append(c)
            if label=='Speed':
                ttk.Label(f,textvariable=self.hunt_speed_note,wraplength=360,justify='left').pack(anchor='w',pady=(4,0))
                ttk.Label(f,textvariable=self.hunt_speed_warning,wraplength=360,justify='left',font=('',8)).pack(anchor='w',pady=(2,0))
        def update_speed_note(*_):
            enabled=self.hunt_speed.get()=='Unthrottled'
            self.hunt_speed_note.set('Before starting, leave Azahar at Normal (100%). Do not manually enable Unthrottled. The bot activates it automatically after each reset and returns to Normal when the hunt stops.' if enabled else '')
            self.hunt_speed_warning.set("Do not manually change Azahar's speed while the hunt is running." if enabled else '')
        self.hunt_speed.trace_add('write',update_speed_note);update_speed_note()
        iv_frame=ttk.Frame(options);iv_frame.pack(side='left',padx=(0,20));ttk.Label(iv_frame,text='Perfect IVs (RNG HUNT)').pack(anchor='w')
        iv_combo=ttk.Combobox(iv_frame,textvariable=self.perfect_iv_requirement,values=[str(n) for n in range(7)],state='readonly',width=8)
        iv_combo.pack();self.option_widgets.append(iv_combo)
        ttk.Label(parent,text='Normal is default. Unthrottled is a tracked Ctrl+Z mode; active runs do not claim live emulator-speed readback.').pack(anchor='w')
        ttk.Label(parent,text='Soft Reset uses Azahar F6 Restart. RNG Manipulation supports the shared X/Y 1.5 starter route.').pack(anchor='w',pady=4)
        actions=ttk.Frame(parent);actions.pack(fill='x',pady=12)
        self.shiny_hunt_button=ttk.Button(actions,text='SHINY HUNT',command=self.start_shiny_hunt);self.shiny_hunt_button.pack(side='left')
        self.rng_hunt_button=ttk.Button(actions,text='RNG HUNT',command=self.start_rng_hunt);self.rng_hunt_button.pack(side='left',padx=8)
        self.hunt_stop_button=ttk.Button(actions,text='STOP',command=self.stop_hunt);self.hunt_stop_button.pack(side='left')
        self.hunt_status_label=tk.Label(parent,textvariable=self.hunt_status,font=('',20,'bold'),anchor='w');self.hunt_status_label.pack(fill='x',pady=8)
        ttk.Label(parent,textvariable=self.hunt_stats,wraplength=940).pack(anchor='w',pady=4)
        ttk.Label(parent,textvariable=self.hunt_help,wraplength=940).pack(anchor='w',pady=4)
        frame=ttk.LabelFrame(parent,text='Last generated starter — actual PK6 data',padding=12);frame.pack(fill='x',pady=10)
        ttk.Label(frame,textvariable=self.hunt_result,font=('monospace',12),wraplength=920).pack(anchor='w')
        rng_status=ttk.LabelFrame(parent,text='RNG Hunt — automatic calibration / targeting (Normal only)',padding=10);rng_status.pack(fill='x',pady=8)
        self.auto_rng_status=tk.StringVar(value='Calibration: FRESH 0/2 | current hunt starts a new calibration epoch.\n'
            'Two ordinary calibration generations are followed by up to 10 target attempts.')
        ttk.Label(rng_status,textvariable=self.auto_rng_status,wraplength=920).pack(anchor='w')
        self.advanced_visible=tk.BooleanVar(value=False)
        ttk.Checkbutton(parent,text='Advanced / Developer',variable=self.advanced_visible,
            command=self.toggle_advanced).pack(anchor='w',pady=(6,0))
        rng_frame=ttk.LabelFrame(parent,text='Advanced / Developer diagnostics',padding=10)
        self.advanced_frame=rng_frame
        dev_actions=ttk.Frame(rng_frame);dev_actions.pack(fill='x')
        self.test_button=ttk.Button(dev_actions,text='TEST ONE ATTEMPT',command=lambda:self.start_shiny('test'));self.test_button.pack(side='left')
        self.hunt_button=ttk.Button(dev_actions,text='START SHINY HUNT',command=lambda:self.start_shiny('hunt'));self.hunt_button.pack(side='left',padx=8)
        self.rng_prediction=tk.StringVar(value='RNG prediction: not sampled. Automatic calibration is evaluated on Start/Test.')
        self.rng_predict_button=ttk.Button(rng_frame,text='TEST RNG PREDICTION (READ ONLY)',command=self.start_rng_prediction)
        self.rng_predict_button.pack(anchor='w')
        self.rng_calibration_button=ttk.Button(rng_frame,text='TEST RNG CALIBRATION',command=lambda:self.start_rng('calibration'))
        self.rng_calibration_button.pack(anchor='w',pady=(6,0))
        self.rng_audit_button=ttk.Button(rng_frame,text='TEST RNG REFERENCE AUDIT (fresh calibration only)',
            command=lambda:self.start_rng('rng_audit'))
        self.rng_audit_button.pack(anchor='w',pady=(6,0))
        self.force_fresh_calibration=tk.BooleanVar(value=False)
        self.force_calibration_check=ttk.Checkbutton(rng_frame,text='Force fresh calibration (preserve older evidence)',
            variable=self.force_fresh_calibration,command=self.reset_auto_rng_display)
        self.force_calibration_check.pack(anchor='w',pady=(6,0))
        self.rng_target_button=ttk.Button(rng_frame,text='TEST RNG TARGET (auto-calibrate, then one target)',
            command=lambda:self.start_rng('rng_test'))
        self.rng_target_button.pack(anchor='w',pady=(6,0))
        self.rng_start_button=ttk.Button(rng_frame,text='START RNG (bounded: up to 10 targets)',
            command=lambda:self.start_rng('rng_start'))
        self.rng_start_button.pack(anchor='w',pady=(6,0))
        ttk.Label(rng_frame,textvariable=self.rng_prediction,font=('monospace',10),wraplength=920).pack(anchor='w',pady=(6,0))
        bottom=ttk.Frame(parent);bottom.pack(fill='x',pady=12)
        self.copy_button=ttk.Button(bottom,text='COPY LAST RESULT',command=self.copy_result);self.copy_button.pack(side='left')
        ttk.Button(bottom,text='OPEN LOG FOLDER',command=self.open_logs).pack(side='left',padx=8)
        ttk.Button(bottom,text='Refresh game',command=self.refresh_identity).pack(side='left')
        ttk.Label(parent,text='SHINY HUNT uses the normal reset route. RNG HUNT self-calibrates, targets, measures misses and retries. No automatic save.').pack(anchor='w')
        self.active_info={}
        try:
            previous=json.loads((Path(__file__).resolve().parent/'latest_run.json').read_text())
            if previous.get('finished_utc'):self.hunt_queue.put(previous)
        except (OSError,ValueError):pass
        self.update_hunt_controls()

    @staticmethod
    def _wild_settings_path():
        return Path(__file__).resolve().parent/'data'/'wild_encounter_settings.json'

    def _load_wild_settings(self):
        try:
            value=json.loads(self._wild_settings_path().read_text())
            return dict(value) if isinstance(value,dict) else {}
        except (FileNotFoundError,OSError,ValueError,TypeError):
            return {}

    def _persist_wild_settings(self, value):
        path=self._wild_settings_path();path.parent.mkdir(parents=True,exist_ok=True)
        temporary=path.with_suffix('.tmp')
        temporary.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n')
        os.replace(temporary,path)

    def _wild_ball_order_and_enabled(self):
        """Return GUI preferences without deriving a Bag position from them."""
        from .ball_priority import normalize_enabled, normalize_order
        priority=getattr(self,'wild_ball_priority',None)
        legacy=priority.get() if priority is not None and hasattr(priority,'get') else ()
        configured=getattr(self,'wild_ball_order',None)
        order=normalize_order(configured if configured is not None else legacy)
        enabled_vars=getattr(self,'wild_ball_enabled',None)
        if isinstance(enabled_vars,dict):
            enabled={name: bool(var.get()) if hasattr(var,'get') else bool(var)
                     for name,var in enabled_vars.items()}
            return order,normalize_enabled(enabled,order,legacy_priority=legacy)
        # Compatibility for older saved settings and lightweight test fixtures.
        return order,normalize_enabled({},order,legacy_priority=legacy)

    def _refresh_wild_ball_priority_rows(self):
        frame=getattr(self,'wild_ball_priority_rows',None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        order,_=self._wild_ball_order_and_enabled()
        for index,name in enumerate(order):
            row=ttk.Frame(frame);row.pack(fill='x',pady=1)
            ttk.Checkbutton(row,variable=self.wild_ball_enabled[name]).pack(side='left')
            ttk.Label(row,text=f'{index+1}. {name}',width=29).pack(side='left')
            ttk.Button(row,text='+',width=3,command=lambda ball=name:self._move_wild_ball(ball,-1),
                       state='disabled' if index == 0 else 'normal').pack(side='left',padx=(3,1))
            ttk.Button(row,text='−',width=3,command=lambda ball=name:self._move_wild_ball(ball,1),
                       state='disabled' if index == len(order)-1 else 'normal').pack(side='left')

    def _move_wild_ball(self, name, direction):
        from .ball_priority import move
        self.wild_ball_order=list(move(self.wild_ball_order,name,direction))
        self.wild_ball_priority.set(', '.join(self.wild_ball_order))
        self._refresh_wild_ball_priority_rows()
        self._wild_config_changed()

    def _oras_ball_order_and_enabled(self):
        from .ball_priority import normalize_enabled, normalize_order
        from .encounter_catching import ORAS_BALLS
        saved = self._load_wild_settings()
        order = normalize_order(getattr(self, 'oras_ball_order', ORAS_BALLS), game='ORAS')
        enabled = getattr(self, 'oras_ball_enabled', {})
        values = {name: bool(var.get()) if hasattr(var, 'get') else bool(var)
                  for name, var in enabled.items()}
        return order, normalize_enabled(values, order,
                                        legacy_priority=saved.get('oras_ball_priority',
                                            saved.get('ball_priority', ())))

    def _persist_oras_target_settings(self):
        value = self._load_wild_settings()
        value.update(oras_auto_catch=bool(self.oras_auto_catch.get()),
                     oras_catch_every=bool(self.oras_catch_every.get()))
        self._persist_wild_settings(value)

    def _oras_should_catch_target(self, encounter):
        from .oras_hunt_policy import should_catch
        return should_catch(
            shiny=encounter.get('player_shiny'),
            auto_catch=bool(self.oras_auto_catch.get()),
            catch_every=bool(self.oras_catch_every.get()),
            ivs=(encounter.get('decoded') or {}).get('ivs'),
            minimum_iv=(int(self.oras_iv_min.get()) if self.oras_iv_enabled.get() else None),
            minimum_total=(int(self.oras_total_min.get()) if self.oras_total_enabled.get() else None))

    def _persist_oras_ball_settings(self):
        try:
            value = self._load_wild_settings()
            order, enabled = self._oras_ball_order_and_enabled()
            value.update({'oras_ball_order': list(order),
                          'oras_ball_enabled': dict(enabled),
                          'oras_ball_priority': list(order),
                          'oras_quick_first': bool(self.oras_quick_first.get()),
                          'oras_allow_master': bool(self.oras_allow_master.get())})
            self._persist_wild_settings(value)
        except (AttributeError, OSError, ValueError):
            pass

    def _refresh_oras_ball_priority_rows(self):
        frame = getattr(self, 'oras_ball_priority_rows', None)
        if frame is None:
            return
        for child in frame.winfo_children():
            child.destroy()
        order, _ = self._oras_ball_order_and_enabled()
        quantities = getattr(self, 'oras_ball_quantities', {})
        for index, name in enumerate(order):
            row = ttk.Frame(frame); row.pack(fill='x', pady=1)
            ttk.Checkbutton(row, variable=self.oras_ball_enabled[name]).pack(side='left')
            quantity = quantities.get(name)
            used = getattr(self, 'oras_ball_used', {}).get(name, 0)
            suffix = (f' (x{quantity}; used {used})' if isinstance(quantity, int)
                      else f' (—; used {used})')
            ttk.Label(row, text=f'{index + 1}. {name}{suffix}', width=40).pack(side='left')
            ttk.Button(row, text='+', width=3,
                       command=lambda ball=name: self._move_oras_ball(ball, -1),
                       state='disabled' if index == 0 else 'normal').pack(side='left', padx=(3, 1))
            ttk.Button(row, text='−', width=3,
                       command=lambda ball=name: self._move_oras_ball(ball, 1),
                       state='disabled' if index == len(order) - 1 else 'normal').pack(side='left')

    def _oras_publish_ball_inventory(self, snapshot, consumed_name=None):
        from .oras_ball_stock import display_quantities
        quantities = display_quantities(snapshot)
        def apply():
            self.oras_ball_quantities = quantities
            if consumed_name is not None and quantities:
                used = getattr(self, 'oras_ball_used', {})
                used[consumed_name] = used.get(consumed_name, 0) + 1
                self.oras_ball_used = used
            status = getattr(self, 'oras_ball_status', None)
            if status is not None:
                status.set(('Ball stock: verified at ' + time.strftime('%H:%M:%S') +
                            ' | used counts are verified throws this run') if quantities else
                           'Ball stock: UNVERIFIED — quantities unavailable')
            self._refresh_oras_ball_priority_rows()
        try: self.root.after(0, apply)
        except tk.TclError: pass

    def _move_oras_ball(self, name, direction):
        from .ball_priority import move
        self.oras_ball_order = list(move(self.oras_ball_order, name, direction))
        self._refresh_oras_ball_priority_rows()
        self._persist_oras_ball_settings()

    def build_wild(self,parent):
        from .wild_encounter import WildEncounterConfig
        from .wild_movement import DIRECTIONS
        saved=self._load_wild_settings()
        # Walking/spinning is the sole supported Wild Hunt route in this UI.
        # Keep the variable only for compatibility with the immutable config.
        self.wild_method=tk.StringVar(value='Automatic walking/spinning'); self.wild_target=tk.StringVar(value='Any Pokémon')
        self.wild_status=tk.StringVar(value='SHINY HUNT')
        self.wild_help=tk.StringVar(value='')
        box=ttk.LabelFrame(parent,text='Encounter settings',padding=10);box.pack(fill='x',pady=6)
        self.wild_auto_catch=tk.BooleanVar(value=bool(saved.get('auto_catch',False)))
        self.wild_catch_every=tk.BooleanVar(value=bool(saved.get('catch_every_encounter',False)))
        self.wild_iv_min_enabled=tk.BooleanVar(value=bool(saved.get('minimum_iv_per_stat_enabled',False)))
        self.wild_iv_total_enabled=tk.BooleanVar(value=bool(saved.get('minimum_iv_total_enabled',False)))
        # Compatibility name for older GUI contract fixtures; its meaning is
        # now the explicit minimum-per-stat enable control.
        self.wild_perfect=self.wild_iv_min_enabled
        self.wild_iv_min=tk.StringVar(value=str(saved.get('minimum_iv_per_stat',30)))
        self.wild_iv_total=tk.StringVar(value=str(saved.get('minimum_iv_total',180)))
        self.wild_pre_save=tk.BooleanVar(value=bool(saved.get('create_pre_catch_state',True)))
        self.wild_save=tk.BooleanVar(value=False)
        self.wild_quick_first=tk.BooleanVar(value=bool(saved.get('prefer_quick_ball_first_turn',True)))
        self.wild_allow_master=tk.BooleanVar(value=bool(saved.get('allow_master_ball',False)))
        self.wild_retry_failed=tk.BooleanVar(value=bool(saved.get('supervised_retry_failed_throw',False)))
        self.wild_max_throws=tk.StringVar(value=str(saved.get('supervised_max_throws',2)))
        from .ball_priority import normalize_enabled, normalize_order
        legacy_priority=saved.get('ball_priority',('Quick Ball','Ultra Ball','Great Ball','Poké Ball'))
        self.wild_ball_order=list(normalize_order(saved.get('ball_order',legacy_priority)))
        self.wild_ball_enabled={name:tk.BooleanVar(value=value) for name,value in
                                normalize_enabled(saved.get('ball_enabled'),self.wild_ball_order,
                                                  legacy_priority=legacy_priority).items()}
        # Kept only to migrate older settings/test fixtures; no text-entry
        # control is rendered and launch snapshots use the structured model.
        self.wild_ball_priority=tk.StringVar(value=', '.join(self.wild_ball_order))
        ttk.Checkbutton(
            box,
            text='Auto Catch selected targets; finish capture dialogue, then resume hunting (Singles only)',
            variable=self.wild_auto_catch).pack(anchor='w')
        ttk.Checkbutton(box,text='Catch Every Encounter',variable=self.wild_catch_every).pack(anchor='w')
        ttk.Label(box,text='Stop hunting for high-IV Pokémon').pack(anchor='w',pady=(6,0))
        iv_min_row=ttk.Frame(box);iv_min_row.pack(anchor='w',pady=(2,0))
        ttk.Checkbutton(iv_min_row,text='Minimum IV per stat:',variable=self.wild_iv_min_enabled).pack(side='left')
        ttk.Entry(iv_min_row,textvariable=self.wild_iv_min,width=5).pack(side='left',padx=(5,12))
        iv_total_row=ttk.Frame(box);iv_total_row.pack(anchor='w',pady=(2,0))
        ttk.Checkbutton(iv_total_row,text='Minimum total IV:',variable=self.wild_iv_total_enabled).pack(side='left')
        ttk.Entry(iv_total_row,textvariable=self.wild_iv_total,width=5).pack(side='left',padx=(5,12))
        ttk.Checkbutton(box,text='Create pre-catch save state',variable=self.wild_pre_save).pack(anchor='w')
        balls=ttk.LabelFrame(box,text='Poké Ball priority',padding=6);balls.pack(anchor='w',fill='x',pady=(6,0))
        ttk.Label(balls,text='Use     Priority / Ball                       Order').pack(anchor='w')
        self.wild_ball_priority_rows=ttk.Frame(balls);self.wild_ball_priority_rows.pack(anchor='w',pady=(2,0))
        self._refresh_wild_ball_priority_rows()
        ttk.Checkbutton(box,text='Use Quick Ball on first turn when available',variable=self.wild_quick_first).pack(anchor='w',pady=(4,0))
        ttk.Checkbutton(box,text='Allow Master Ball',variable=self.wild_allow_master).pack(anchor='w')
        for variable in self.wild_ball_enabled.values():
            variable.trace_add('write',lambda *_: self._wild_config_changed())
        # Retain lightweight state holders for the verified shiny-handoff
        # worker, but do not expose the old manual Auto Catch test panel.
        self.wild_autocatch_ball=tk.StringVar(value='')
        self.wild_autocatch_inventory=tk.StringVar(value='Available Poké Balls: not read')
        self.wild_autocatch_status=tk.StringVar(value='Auto Catch test: idle')
        self.wild_autocatch_diag=tk.StringVar(value='Diagnostics: idle')
        self.wild_autocatch_input_profile=tk.StringVar(value='Input profile: checking…')
        movement=ttk.LabelFrame(box,text='Movement Settings (Automatic walking/spinning only)',padding=6);movement.pack(fill='x',pady=(8,0))
        self.wild_sprint=tk.BooleanVar(value=bool(saved.get('sprint',True))); self.wild_direction=tk.StringVar(value=saved.get('movement_direction','Horizontal — 4 Left → 4 Right'))
        ttk.Checkbutton(movement,text='Sprint while hunting (Recommended)',variable=self.wild_sprint).pack(anchor='w')
        ttk.Combobox(movement,textvariable=self.wild_direction,values=DIRECTIONS,state='readonly',width=58).pack(anchor='w',pady=(4,0))
        self.wild_speed_target=tk.StringVar(value=saved.get('speed_target','Unchanged — existing speed (legacy working hunt)'))
        speed_row=ttk.Frame(movement); speed_row.pack(anchor='w',pady=(6,0))
        ttk.Label(speed_row,text='Azahar speed preset').pack(side='left')
        ttk.Combobox(speed_row,textvariable=self.wild_speed_target,
                     values=('Unchanged — existing speed (legacy working hunt)','Unthrottled (Experimental)'),
                     state='readonly',width=44).pack(side='left',padx=(8,0))
        ttk.Label(movement,text='Unthrottled uses one Ctrl+Z entry and one Ctrl+Z cleanup; numeric presets are paused.').pack(anchor='w',pady=(4,0))
        actions=ttk.Frame(parent);actions.pack(fill='x',pady=10)
        self.wild_fast_start_button=ttk.Button(actions,text='SHINY HUNT START',command=self.start_fast_wild)
        self.wild_fast_start_button.pack(side='left')
        self.wild_stop_button=ttk.Button(actions,text='STOP',command=self.stop_wild)
        self.wild_stop_button.pack(side='left',padx=8)
        self.wild_status_label=ttk.Label(parent,textvariable=self.wild_status,font=('',14,'bold'),
                                         wraplength=900,style='WildNormal.TLabel')
        self.wild_status_label.pack(anchor='w',pady=6)
        hunter=ttk.LabelFrame(parent,text='Unified Wild / Horde Shiny Hunter',padding=10);hunter.pack(fill='x',pady=8)
        self.wild_test_mode=tk.StringVar(value='Mode: IDLE')
        self.wild_test_state=tk.StringVar(value='State: IDLE')
        self.wild_test_pokemon=tk.StringVar(value='Latest Pokémon: UNKNOWN')
        self.wild_test_result=tk.StringVar(value='Stop/error reason: none')
        self.wild_test_encounters=tk.StringVar(value='Pokémon found: 0')
        self.wild_test_completed=tk.StringVar(value='Completed cycles: 0')
        self.wild_test_battles=tk.StringVar(value='Encounters: 0 | Singles: 0 | Hordes: 0')
        self.wild_test_shinies=tk.StringVar(value='Shinies found: 0')
        self.wild_test_rate=tk.StringVar(value='Pokémon/hour: — | Encounters/hour: —')
        self.wild_test_timing=tk.StringVar(value='Encounter class: UNKNOWN | new slots: — | retained slots: —')
        style=ttk.Style(self.root)
        normal=style.lookup('TLabel','foreground') or '#000000'
        style.configure('WildNormal.TLabel',foreground=normal)
        style.configure('WildError.TLabel',foreground='#b00020')
        style.configure('WildShiny.TLabel',foreground='#1565c0')
        for var in (self.wild_test_mode,self.wild_test_state,self.wild_test_pokemon,self.wild_test_encounters,
                    self.wild_test_completed,self.wild_test_battles,self.wild_test_shinies,self.wild_test_rate,
                    self.wild_test_timing):
            ttk.Label(hunter,textvariable=var,wraplength=900).pack(anchor='w',pady=1)
        self.wild_test_result_label=ttk.Label(hunter,textvariable=self.wild_test_result,
                                              style='WildNormal.TLabel',wraplength=900)
        self.wild_test_result_label.pack(anchor='w',pady=1)
        self.wild_status.trace_add('write',lambda *_: self._refresh_wild_error_style())
        self.wild_test_result.trace_add('write',lambda *_: self._refresh_wild_error_style())
        self._refresh_wild_error_style()
        self.wild_diag_worker=None
        self.wild_screen_confirmed=tk.BooleanVar(value=False)
        for var in (self.wild_method,self.wild_target,self.wild_auto_catch,self.wild_catch_every,
                    self.wild_iv_min_enabled,self.wild_iv_total_enabled,self.wild_iv_min,self.wild_iv_total,
                    self.wild_pre_save,self.wild_save,self.wild_quick_first,self.wild_allow_master,
                    self.wild_ball_priority,self.wild_sprint,self.wild_direction,self.wild_speed_target,
                    self.wild_retry_failed,self.wild_max_throws):
            var.trace_add('write',lambda *_: self._wild_config_changed())
        self._wild_config_changed()
        self.update_wild_diag_controls()
        self._build_wild_shiny_log(parent)

    def _build_wild_shiny_log(self, parent):
        """Render the persistent discovery history below live hunt status."""
        log=ttk.LabelFrame(parent,text='SHINIES FOUND',padding=8);log.pack(fill='both',expand=True,pady=(8,0))
        columns=('found','pokemon','ivs','shiny_value','ability','nature','status')
        self.wild_shiny_tree=ttk.Treeview(log,columns=columns,show='headings',height=7)
        headings=(('found','Date',82),('pokemon','Pokémon',120),
                  ('ivs','IVs (HP/Atk/Def/SpA/SpD/Spe)',190),
                  ('shiny_value','Shiny value',86),
                  ('ability','Ability',125),
                  ('nature','Nature',86),('status','Status',145))
        for column,title,width in headings:
            self.wild_shiny_tree.heading(column,text=title)
            self.wild_shiny_tree.column(column,width=width,
                                        stretch=column in {'pokemon','ivs','status'})
        scrollbar=ttk.Scrollbar(log,orient='vertical',command=self.wild_shiny_tree.yview)
        self.wild_shiny_tree.configure(yscrollcommand=scrollbar.set)
        self.wild_shiny_tree.pack(side='left',fill='both',expand=True)
        scrollbar.pack(side='right',fill='y')
        self._refresh_wild_shiny_log()

    def _refresh_wild_shiny_log(self):
        tree=getattr(self,'wild_shiny_tree',None)
        if tree is None:
            return
        try:
            from .wild_horde_state import HordeHistory
            history=HordeHistory(Path(__file__).resolve().parent/'data'/'wild_horde_shiny_history.json')
            events=history.summary().get('visible_events',())
        except (OSError, ValueError, TypeError):
            events=()
        for item in tree.get_children():
            tree.delete(item)
        for event in events:
            pokemon=event.get('pokemon') if isinstance(event.get('pokemon'),dict) else {}
            found=event.get('found_at')
            found_text=self._wild_history_date(found)
            ivs=pokemon.get('ivs')
            if isinstance(ivs,dict):
                iv_text='/'.join(str(ivs.get(stat,'?')) for stat in
                                 ('HP','Attack','Defense','SpAttack','SpDefense','Speed'))
            else:
                iv_text='Unknown'
            shiny_xor=pokemon.get('shiny_xor')
            shiny_value=str(shiny_xor) if isinstance(shiny_xor,int) else 'Unknown'
            ability_id=pokemon.get('ability_id')
            ability=ability_name(ability_id)
            nature=pokemon.get('nature') or 'Unknown'
            tree.insert('', 'end', values=(
                found_text, species_name(pokemon.get('species')),
                iv_text, shiny_value, ability, nature,
                event.get('catch_status','OUTCOME UNKNOWN')))

    @staticmethod
    def _wild_history_date(value):
        """Format history for display without changing its full raw timestamp."""
        try:
            return time.strftime('%d/%m/%y',time.localtime(float(value)))
        except (TypeError, ValueError, OverflowError, OSError):
            return 'Unknown date'

    @staticmethod
    def _wild_pokemon_text(species, shiny):
        shiny_text = 'Yes' if shiny is True else 'No' if shiny is False else 'UNKNOWN'
        return f'Latest Pokémon: {species_name(species)} | Shiny: {shiny_text}'

    def _refresh_wild_error_style(self):
        """Blue verified shiny title; red only genuine fail-closed states."""
        result_var=getattr(self,'wild_test_result',None)
        status_var=getattr(self,'wild_status',None)
        result=str(result_var.get()) if result_var is not None else ''
        status=str(status_var.get()) if status_var is not None else ''
        error_tokens=('STOPPED_UNCERTAIN','ERROR','UNKNOWN —','UNAVAILABLE','REFUSED')
        reason=result.split(':',1)[1].strip().upper() if result.lower().startswith('stop/error reason:') else ''
        stop_reason=bool(reason) and reason not in {'NONE','USER_STOPPED','SHINY_FOUND','BOUNDED_COMPLETE','COMPLETE'}
        shiny_found=('SHINY FOUND' in status.upper() or 'SHINY_FOUND' in status.upper())
        is_error=(not shiny_found) and (stop_reason or any(token in result or token in status for token in error_tokens))
        result_style='WildError.TLabel' if is_error else 'WildNormal.TLabel'
        title_style=('WildShiny.TLabel' if shiny_found else
                     'WildError.TLabel' if is_error else 'WildNormal.TLabel')
        if getattr(self,'wild_test_result_label',None) is not None:
            self.wild_test_result_label.configure(style=result_style)
        if getattr(self,'wild_status_label',None) is not None:
            self.wild_status_label.configure(style=title_style)

    def start_wild(self):
        self._start_wild_run('CONTINUOUS_SHINY_HUNT', 'STARTING — continuous Wild shiny hunt')

    def start_fast_wild(self):
        self._start_wild_run('FAST_CONTINUOUS_SHINY_HUNT', 'STARTING — FAST SHINY HUNT')

    def refresh_autocatch_inventory(self):
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_autocatch_status.set('Auto Catch test: refused while another Wild worker is active')
            return
        self.wild_autocatch_status.set('Auto Catch test: reading Y 1.5 Items pocket')
        threading.Thread(target=self._autocatch_inventory_worker, daemon=True).start()

    def _set_autocatch_input_profile_status(self, result):
        """Show compact, non-modal input readiness in the Auto Catch panel."""
        state=str((result or {}).get('state','UNKNOWN'))
        name=(result or {}).get('profile_name')
        reason=str((result or {}).get('reason','profile could not be read'))
        if state == 'READY':
            text='Input profile: READY' + (f' — {name}' if name else '')
            colour='#176b2c'
        elif state == 'INVALID':
            text='INPUT PROFILE INVALID — '+reason
            colour='#a00000'
        else:
            text='Input profile: UNKNOWN — '+reason
            colour='#805000'
        if getattr(self,'wild_autocatch_input_profile',None) is not None:
            self.wild_autocatch_input_profile.set(text)
        label=getattr(self,'wild_autocatch_input_profile_label',None)
        if label is not None:
            label.configure(fg=colour)

    def _set_autocatch_runtime_status(self, text, *, error=False):
        """Set CATCH ALL status without opening a modal dialog."""
        self.wild_autocatch_status.set(str(text))
        label=getattr(self,'wild_autocatch_status_label',None)
        if label is not None:
            label.configure(fg=('#a00000' if error else '#202020'))

    def _read_autocatch_input_profile(self):
        from .keyboard_mapping import autocatch_input_profile_preflight
        result=autocatch_input_profile_preflight()
        self._set_autocatch_input_profile_status(result)
        return result

    @staticmethod
    def _record_autocatch_input_profile(result, *, launch):
        """Persist only the compact required-control preflight evidence."""
        root=Path(__file__).resolve().parent/'captures'/'xy_autocatch_preflight'
        root.mkdir(parents=True,exist_ok=True)
        path=root/(time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex[:8]+'.json')
        payload={'timestamp':time.time(),'launch':bool(launch),
                 'input_profile_preflight':result}
        path.write_text(json.dumps(payload,indent=2,sort_keys=True)+'\n')
        return str(path)

    def _refresh_autocatch_input_profile_status(self):
        """Refresh the display only; launch performs its own fresh authority check."""
        try:
            return self._read_autocatch_input_profile()
        except Exception as exc:
            result={'state':'UNKNOWN','reason':str(exc),'profile_name':None}
            self._set_autocatch_input_profile_status(result)
            return result

    def _autocatch_inventory_worker(self):
        try:
            from .encounter_catching import parse_xy_items_pocket
            from .wild_gdb_lock import WildGDBReadLock
            from .xy_ball_position import calculate_positions
            info=self.detect_status()
            require_y15_autocatch_profile(info)
            with WildGDBReadLock(timeout=5):
                with GDB(timeout=3) as g:
                    g.select(); raw=g.read(0x08C67564,0x640)
            positions=calculate_positions(parse_xy_items_pocket(raw),allow_master_ball=False)
            values=[f'{p.name} — {p.quantity} available — Page {p.page}, Row {p.row}, {"Right" if p.column else "Left"}'
                    for p in positions if p.eligible]
            self.wild_test_queue.put({'autocatch_inventory':values,'autocatch_positions':[p.__dict__ for p in positions]})
        except Exception as exc:
            self.wild_test_queue.put({'autocatch_error':str(exc)})

    def start_autocatch_test(self):
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_autocatch_status.set('Auto Catch test: refused while another worker is active')
            return
        try:
            max_throws=int(str(self.wild_max_throws.get()).strip())
            if not 1<=max_throws<=5:raise ValueError()
        except (TypeError,ValueError):
            self.wild_autocatch_status.set('Auto Catch test: maximum throws must be 1–5')
            self._autocatch_run_options=None
            return
        if not isinstance(getattr(self, '_autocatch_run_options', None), dict):
            # TEST AUTO CATCH follows its visible retry checkbox, while
            # CATCH ALL supplies its own run-local retry option below.
            self._autocatch_run_options={'catch_all':False,
                                         'retry_verified_breakouts':bool(self.wild_retry_failed.get())}
        # This must happen immediately before creating the worker, not merely
        # when the GUI was built.  A changed Azahar profile means zero input.
        input_profile=self._read_autocatch_input_profile()
        preflight_path=self._record_autocatch_input_profile(input_profile,launch=True)
        if input_profile.get('state') != 'READY':
            state='INPUT_PROFILE_INVALID' if input_profile.get('state') == 'INVALID' else 'INPUT_PROFILE_UNKNOWN'
            self._set_autocatch_runtime_status(
                state+' — '+str(input_profile.get('reason','profile is unavailable')), error=True)
            self.wild_autocatch_diag.set('Preflight evidence: '+preflight_path)
            self._autocatch_run_options=None
            return
        # Tk variables belong to the GUI thread. Freeze the complete policy
        # here; the background worker must not read live checkbox/spinbox state.
        self._autocatch_run_options['max_throws']=max_throws
        self._autocatch_run_options['input_profile_preflight']=input_profile
        self._autocatch_run_options['input_profile_preflight_path']=preflight_path
        if getattr(self, 'wild_stop_event', None) is not None and self.wild_stop_event.is_set():
            self.wild_stop_event.clear()
        self.wild_test_stop.clear()
        self._set_autocatch_runtime_status('CATCH ALL running — verified input profile; no save-state checkpoint')
        self.wild_test_worker=threading.Thread(target=self._autocatch_test_worker, daemon=True,
                                               name='xy-supervised-autocatch')
        self.wild_test_worker.start()
        self.update_wild_diag_controls()

    def start_catch_all_test(self):
        """Start a bounded multi-throw supervised Catch All run.

        Catch All enables the existing verified-breakout retry route only for
        this run. It does not persist a setting or affect Standard/FAST hunts.
        """
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_autocatch_status.set('Catch All test: refused while another worker is active')
            return
        self._autocatch_run_options={
            'catch_all':True,
            'retry_verified_breakouts':True,
        }
        self._set_autocatch_runtime_status(
            'CATCH ALL starting — bounded verified-breakout retries enabled')
        self.start_autocatch_test()

    def start_read_current_battle_message(self):
        """Capture one read-only, provenance-backed battle dialogue sample."""
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_autocatch_status.set('Battle message read: refused while another Wild worker is active')
            return
        self.wild_test_stop.clear()
        self.wild_autocatch_status.set('Battle message read: resolving current EXPH owner (no gameplay input)')
        self.wild_test_worker=threading.Thread(
            target=self._battle_message_probe_worker, daemon=True,
            name='xy-read-current-battle-message')
        self.wild_test_worker.start()
        self.update_wild_diag_controls()

    def _battle_message_probe_worker(self):
        """Use the existing GDB lock; this worker never sends input."""
        try:
            from .action_cursor import ActionSelectReader, UNKNOWN as ACTION_UNKNOWN
            from .battle_event_tracker import classify_battle_event
            from .dialogue_reader import read_active_battle_dialogue
            from .wild_gdb_lock import WildGDBReadLock
            info=self.detect_status()
            require_y15_autocatch_profile(info)
            with WildGDBReadLock(timeout=5):
                with GDB(timeout=3) as g:
                    g.select()
                    live_profile=load_profile(info.get('profile'))
                    validate_executable(g, live_profile)
                    reader=ActionSelectReader(g.read, lambda address:g.read(address,16))
                    phase=reader.phase_pointers()
                    application=None if phase == ACTION_UNKNOWN else phase.application
                    dialogue=read_active_battle_dialogue(g.read, application_address=application)
                    event=classify_battle_event(dialogue)
            result={'dialogue':dialogue.as_dict(), 'event':event.as_dict(),
                    'application':hex(application) if application is not None else None,
                    'gameplay_input_sent':False, 'profile':info.get('profile'),
                    'monotonic':time.monotonic()}
            self.wild_test_queue.put({'battle_dialogue_probe':result,'test_done':True})
        except Exception as exc:
            self.wild_test_queue.put({'autocatch_error':'battle message read failed: '+str(exc),
                                      'test_done':True})

    def _legacy_autocatch_test_worker(self, *, publish_result=True):
        capture_dir=None; dialogue_recorder=None
        try:
            from .action_cursor import ActionSelectReader, UNKNOWN as ACTION_UNKNOWN
            from .control import KeyboardController
            from .keyboard_mapping import autocatch_input_profile_preflight
            from .encounter_catching import parse_xy_items_pocket
            from .pokemon import decode, decode_nickname
            from .wild_catch_outcome import classify_catch_outcome
            from .wild_catch_outcome import CatchOutcome
            from .postcapture_detector import (detect_pokedex,
                                                detect_nickname,
                                                detect_postcapture_screen,
                                                registration_advance_authorized,
                                                registration_transition_valid)
            from .postcapture_field import (verify_two_positive_field,
                                            transfer_message_action_needed,
                                            automatic_transfer_transition_allowed)
            from .wild_gui_test import _enrich
            from .research.v34_phase_recorder import sample_lightweight
            from .rsp import GDB
            from .wild_gdb_lock import WildGDBReadLock
            from .xy_ball_position import (calculate_positions, next_reserve_ball,
                                            plan_navigation, reserve_eligible_positions,
                                            verify_ball_consumption)
            from .autocatch_diagnostics import AutoCatchDiagnostics
            from .dialogue_reader import (read_active_battle_dialogue,
                                          read_battle_name_substitutions,
                                          read_current_dialogue,
                                          read_experience_dialogue)
            from .active_battler import (ActiveBattlerIdentity,
                                         XY_Y15_COMMAND_PROMPT_NAME_MAPPING_VERIFIED,
                                         bind_command_menu_name)
            from dataclasses import replace
            from .battle_event_tracker import classify_battle_event
            from .autocatch_dialogue import (classify_after_level_up,
                                             level_up_action_authorized,
                                             level_up_initial_action_authorized,
                                             active_level_two_a_authorized,
                                             level_up_progression_gap,
                                             level_up_page_advanced,
                                             move_learning_candidate_authorized)
            info=self.detect_status()
            capability=require_y15_autocatch_profile(info)
            run_options=dict(getattr(self, '_autocatch_run_options', None) or {})
            handoff_target=run_options.get('verified_shiny_handoff_target')
            handoff_priority=tuple(run_options.get('ball_priority') or ())
            selected=(handoff_priority[0] if handoff_priority else '') if isinstance(handoff_target,dict) else str(self.wild_autocatch_ball.get()).split(' — ',1)[0].strip()
            if not selected: raise RuntimeError('select a non-Master Ball before starting the test')
            root=Path(__file__).resolve().parent/'captures'/'xy_autocatch_supervised'
            capture_dir=root/time.strftime('%Y%m%dT%H%M%S'); capture_dir.mkdir(parents=True,exist_ok=False)
            report={'started_at':time.time(),'selected_ball':selected,'inputs':[],
                    'gameplay_input_sent':False,'throw_sent':False,
                    'post_capture_complete':False,'post_capture_invoked':False,
                    'run_options':run_options,
                    'worker_build':'autocatch-x15-20261010-3',
                    'autocatch_profile_capability':capability.as_dict()}
            diagnostics=AutoCatchDiagnostics()
            def emit(stage,event,**kwargs):
                return diagnostics.emit(stage,event,**kwargs)
            emit('PREFLIGHT','START',evidence='detect_status')
            run_input_profile=autocatch_input_profile_preflight()
            report['input_profile_preflight']=run_input_profile
            report['input_profile_launch_preflight']=run_options.get('input_profile_preflight')
            report['input_profile_launch_evidence']=run_options.get('input_profile_preflight_path')
            launch_signature=(run_options.get('input_profile_preflight') or {}).get('signature')
            report['input_profile_launch_signature_changed']=(
                launch_signature is not None and launch_signature != run_input_profile.get('signature'))
            if run_input_profile.get('state') != 'READY':
                report['stop_stage']='INPUT_PROFILE_PREFLIGHT'
                code=('INPUT_PROFILE_INVALID' if run_input_profile.get('state') == 'INVALID'
                      else 'INPUT_PROFILE_UNKNOWN')
                diagnostics.error('INPUT_PROFILE',code,run_input_profile.get('reason','profile is unavailable'))
                raise RuntimeError(code+' — '+str(run_input_profile.get('reason','profile is unavailable')))
            input_profile_signature=run_input_profile.get('signature')

            def assert_input_profile(stage):
                """Reject a changed/invalid mapping before every live key pulse."""
                current=autocatch_input_profile_preflight()
                check={'stage':stage,'timestamp':time.time(),
                       'state':current.get('state'),'signature':current.get('signature'),
                       'profile_index':current.get('profile_index'),
                       'profile_name':current.get('profile_name')}
                report.setdefault('input_profile_checks',[]).append(check)
                if current.get('state') != 'READY':
                    code='INPUT_PROFILE_CHANGED' if current.get('signature') != input_profile_signature else 'INPUT_PROFILE_INVALID'
                    diagnostics.error('INPUT_PROFILE',code,current.get('reason','profile is unavailable'))
                    raise RuntimeError(code+' — '+str(current.get('reason','profile is unavailable')))
                if current.get('signature') != input_profile_signature:
                    diagnostics.error('INPUT_PROFILE','INPUT_PROFILE_CHANGED',
                                      'required active Azahar mappings changed during this run')
                    raise RuntimeError('INPUT_PROFILE_CHANGED — required active Azahar mappings changed during this run')
                return current

            with WildGDBReadLock(timeout=5):
                with GDB(timeout=3) as g:
                    g.select()
                    # Resolve and validate the active game profile once for
                    # this single-owner run.  The bounded party/registration
                    # readers below close over this profile; leaving this
                    # value to the read-only battle-message probe caused the
                    # live X run to fail with a NameError only when the
                    # post-capture monitor first reread party data.
                    live_profile = load_profile(info.get('profile'))
                    validate_executable(g, live_profile)
                    from .battle_dialogue_recorder import BattleDialogueRecorder
                    dialogue_recorder=BattleDialogueRecorder(g.read, capture_dir)
                    report['battle_dialogue_recording']={
                        'enabled':True,
                        'raw_folder':str(dialogue_recorder.folder),
                        'started_before_throw':True,
                        'single_gdb_owner':True,
                    }
                    dialogue_recorder.sample('BATTLE_MENU_PRE_BAG')
                    def note_input(button, event, stage):
                        report['inputs'].append(event)
                        dialogue_recorder.record_input(button, event, stage=stage)
                        return event
                    reader=ActionSelectReader(g.read,lambda a:g.read(a,16))
                    def record_level_panel(stage):
                        """Capture bounded, current UI state around a level A.

                        EXPH alone stayed byte-identical across Quilladin's
                        observed announcement/stat-panel transition.  This
                        samples the already-authoritative battle app/UI chain
                        only at that guarded boundary; it is not a scan.
                        """
                        phase = reader.phase_pointers()
                        if phase is ACTION_UNKNOWN:
                            return dialogue_recorder.sample(stage)
                        return dialogue_recorder.sample(
                            stage, application_address=phase.application,
                            ui_owner_address=phase.ui_owner, capture_phase=True)
                    cursor=reader.sample()
                    if cursor is ACTION_UNKNOWN: raise RuntimeError('battle command menu is UNKNOWN')

                    def target_identity():
                        """Bounded current-opponent read used before any catch input."""
                        try:
                            raw_target=g.read(0x081FF744,2420)
                            for slot in range(5):
                                try:
                                    p=decode(raw_target[slot*484:slot*484+232])
                                except Exception:
                                    continue
                                if p.get('species'):
                                    return {'species':p.get('species'),'pid':p.get('pid'),'ec':p.get('ec')}
                        except Exception:
                            return None
                        return None

                    if capability.profile == 'XY_X_1.5':
                        # X and Y use separate profile mappings.  Keep the
                        # bounded X-specific reader checks before input even
                        # though X is now a normal READY profile.
                        cursor_again=reader.sample()
                        targets=(target_identity(), target_identity())
                        inventory_first=g.read(0x08C67564,0x640)
                        inventory_second=g.read(0x08C67564,0x640)
                        try:
                            inventory_records=parse_xy_items_pocket(inventory_first)
                        except Exception as exc:
                            raise RuntimeError('X15_ITEMS_UNVERIFIED — '+str(exc)) from exc
                        menu_stable=(cursor_again is not ACTION_UNKNOWN and cursor_again == cursor)
                        target_stable=(all(isinstance(item,dict) for item in targets)
                                       and targets[0] == targets[1])
                        inventory_stable=(inventory_first == inventory_second and bool(inventory_records))
                        report['x15_profile_preflight']={
                            'state':'PASS' if menu_stable and target_stable and inventory_stable else 'FAIL',
                            'menu_stable':menu_stable,
                            'target_reads':targets,
                            'inventory_stable':inventory_stable,
                            'inventory_record_count':len(inventory_records),
                            'main_executable_validated':True,
                            'input_sent':False,
                        }
                        if not (menu_stable and target_stable and inventory_stable):
                            raise RuntimeError('X15_PREFLIGHT_UNVERIFIED — no gameplay input sent')

                    if isinstance(handoff_target,dict):
                        fresh_target=target_identity()
                        keys=('species','pid','ec')
                        if not (isinstance(fresh_target,dict) and all(
                                fresh_target.get(key)==handoff_target.get(key) for key in keys)):
                            raise RuntimeError('WILD_HANDOFF_TARGET_MISMATCH — exact target was not revalidated before catch input')
                        report['verified_wild_handoff']={
                            'mode':'VERIFIED_WILD_HANDOFF','expected_target':dict(handoff_target),
                            'fresh_target':dict(fresh_target),
                            'pre_input_revalidation':'VERIFIED'}

                    def read_named_party():
                        """Two stable PK6 reads, enriched only with bounded nicknames."""
                        profile = live_profile
                        spec = profile['party']; size = spec['stride'] * spec['slots']
                        first = g.read(spec['address'], size)
                        second = g.read(spec['address'], size)
                        slots = stable_party_slots(first, second, info.get('trainer') or {}, profile)
                        for party_index, entry in enumerate(slots):
                            if entry.get('core_stable') and entry.get('status') == 'decoded_candidate':
                                core = second[party_index * spec['stride']:party_index * spec['stride'] + 232]
                                entry['nickname'] = decode_nickname(core)
                                # The stored PK6 core owns EXP; derive level from
                                # the profile's Gen-6 species growth curve. The
                                # volatile party tail is deliberately excluded.
                                from .party_level import read_party_level
                                entry['level_snapshot'] = read_party_level(core).as_dict()
                        return slots

                    def identify_active_command_menu(menu, encounter=None):
                        """Read the verified prompt argument and uniquely match party nickname.

                        The profile mapping was established by the supervised
                        Quilladin -> Bulbasaur command-menu switch comparison.
                        Duplicate/missing names remain UNKNOWN and never block
                        normal capture navigation by themselves.
                        """
                        try:
                            substitutions = read_battle_name_substitutions(
                                g.read, menu.application, samples=2)
                            party_slots = read_named_party()
                            identity = bind_command_menu_name(
                                menu, substitutions, party_slots, encounter,
                                command_name_mapping_verified=(
                                    XY_Y15_COMMAND_PROMPT_NAME_MAPPING_VERIFIED
                                    and info.get('profile') == 'XY_Y_1.5'))
                            return identity, substitutions, party_slots
                        except Exception as exc:
                            return (ActiveBattlerIdentity(reason=f'active command-menu identity read failed: {exc}'),
                                    None, None)

                    active_battler, initial_substitutions, initial_party = identify_active_command_menu(cursor)
                    from .capture_identity import TargetIdentity, party_identity_tuples, stable_new_party_target
                    party_capture_baseline = party_identity_tuples(initial_party)
                    report['active_battler_initial'] = active_battler.as_dict()
                    report['active_battler_initial_observation'] = {
                        'substitution': (initial_substitutions.as_dict() if initial_substitutions else None),
                        'party_slots': [
                            {'slot': item.get('slot'), 'status': item.get('status'),
                             'core_stable': item.get('core_stable'), 'nickname': item.get('nickname'),
                             'species': (item.get('pokemon') or {}).get('species'),
                             'pid': (item.get('pokemon') or {}).get('pid'),
                             'ec': (item.get('pokemon') or {}).get('ec')}
                            for item in (initial_party or [])],
                    }
                    active_identity_invalidated = not active_battler.identity_verified
                    if cursor.index != 1:
                        if cursor.index != 0: raise RuntimeError(f'expected FIGHT/BAG cursor, got {cursor.index}')
                        assert_input_profile('OPEN_BAG_DOWN')
                        with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                            ev=ctl.press('DOWN',hold=.10,abort=self.wild_test_stop.is_set)
                        note_input('DOWN',ev,'OPEN_BAG'); report['gameplay_input_sent']=True
                        cursor=reader.sample()
                        if cursor is ACTION_UNKNOWN or cursor.index != 1: raise RuntimeError('BAG cursor was not verified after DOWN')
                    assert_input_profile('OPEN_BAG_A')
                    with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                        ev=ctl.press('A',hold=.10,abort=self.wild_test_stop.is_set)
                    note_input('A',ev,'OPEN_BAG'); report['gameplay_input_sent']=True
                    assert_input_profile('OPEN_BALL_POCKET_RIGHT')
                    with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                        ev=ctl.press('RIGHT',hold=.10,abort=self.wild_test_stop.is_set)
                    note_input('RIGHT',ev,'OPEN_BAG')
                    assert_input_profile('OPEN_BALL_POCKET_A')
                    with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                        ev=ctl.press('A',hold=.10,abort=self.wild_test_stop.is_set)
                    note_input('A',ev,'OPEN_BAG')
                    raw=g.read(0x08C67564,0x640)
                    positions=calculate_positions(parse_xy_items_pocket(raw),allow_master_ball=False)
                    selected_candidate=(next((p for name in handoff_priority for p in positions
                                              if p.name==name and p.eligible and p.quantity >= 4),None)
                                        if isinstance(handoff_target,dict)
                                        else next((p for p in positions if p.name==selected),None))
                    if selected_candidate is not None:
                        selected=selected_candidate.name
                        report['selected_ball']=selected
                    if selected_candidate is None:
                        code='NO_ELIGIBLE_BALLS' if isinstance(handoff_target,dict) else 'selected ball is absent from inventory'
                        raise RuntimeError(code)
                    target=selected_candidate
                    if not isinstance(handoff_target,dict) and (target.quantity < 4 or not target.eligible):
                        target=next_reserve_ball(positions, selected_candidate.item_id)
                        if target is None:
                            raise RuntimeError('NO_ELIGIBLE_BALLS — selected ball is reserved and no fallback remains')
                        report['initial_ball_fallback_from']=selected_candidate.__dict__
                    selected_item_id=target.item_id
                    report['selected_item_id']=selected_item_id
                    if not positions: raise RuntimeError('no eligible positive-quantity Poké Balls found')
                    # The live Y 1.5 pocket opens on the first stored positive
                    # ball in the validated navigation sessions. This is a
                    # supervised test assumption; production Auto Catch still
                    # requires an independent cursor reader.
                    start=positions[0]
                    report['initial_cursor_basis']='first positive inventory ball (supervised test assumption)'
                    plan=plan_navigation(start,target)
                    report['target_position']=target.__dict__; report['start_position']=start.__dict__; report['planned_actions']=plan.actions
                    for action in plan.actions:
                        if action not in {'UP','DOWN','LEFT','RIGHT'}: raise RuntimeError('planner produced non-input action')
                        assert_input_profile('SELECT_BALL_'+action)
                        with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                            ev=ctl.press(action,hold=.10,abort=self.wild_test_stop.is_set)
                        note_input(action,ev,'SELECT_BALL')
                    bound_identity=target_identity()
                    if not bound_identity:
                        raise RuntimeError('current opponent identity could not be bound before throw')
                    report['bound_target']=bound_identity
                    if active_battler.identity_verified:
                        active_battler = replace(active_battler, encounter=dict(bound_identity))
                        active_identity_invalidated = False
                    report['active_battler_bound_to_encounter'] = active_battler.as_dict()

                    def snapshot_active_party_level(party_slots=None):
                        """Return a fresh stable PK6 level snapshot for the bound active identity."""
                        if not active_battler.identity_verified or active_identity_invalidated:
                            return None
                        slots = read_named_party() if party_slots is None else party_slots
                        for entry in slots or ():
                            snap = entry.get('level_snapshot') if isinstance(entry, dict) else None
                            pokemon = entry.get('pokemon') if isinstance(entry, dict) else None
                            if (isinstance(snap, dict) and isinstance(pokemon, dict)
                                    and entry.get('core_stable')
                                    and entry.get('slot') == active_battler.party_slot
                                    and all(snap.get(key) == getattr(active_battler, key)
                                            for key in ('species', 'pid', 'ec'))):
                                return snap
                        return None

                    active_level_baseline = snapshot_active_party_level(initial_party)
                    report['active_battler_level_baseline'] = {
                        'identity': active_battler.as_dict(),
                        'party_level': active_level_baseline,
                        'state': ('VERIFIED_STABLE_PK6' if active_level_baseline else 'UNKNOWN'),
                    }
                    emit('BATTLE_READY','VERIFIED',identity=bound_identity,evidence='opponent_buffer')

                    def press(button):
                        # Preserve a before/after RAM boundary around every
                        # guarded Auto Catch action. The recorder shares this
                        # GDB session and never performs input itself.
                        assert_input_profile('GUARDED_'+str(button).upper())
                        dialogue_recorder.sample('PRE_INPUT_'+str(button))
                        with KeyboardController(stop=self.wild_test_stop.is_set) as ctl:
                            event=ctl.press(button,hold=.10,abort=self.wild_test_stop.is_set)
                        note_input(button,event,'AUTO_CATCH')
                        dialogue_recorder.sample('POST_INPUT_'+str(button))
                        # Nickname helpers use the guarded event record as a
                        # success gate; do not discard it.
                        return event

                    def stable_ball_inventory(label):
                        """Return a double-read Items-pocket snapshot with provenance.

                        A key pulse reaching the focused Azahar window is not
                        proof that the game accepted a Ball selection.  The
                        existing Items-pocket reader gives us a small,
                        version-specific confirmation point without scanning
                        PC storage or adding another GDB owner.
                        """
                        first = g.read(0x08C67564, 0x640)
                        second = g.read(0x08C67564, 0x640)
                        observation = {
                            'label': label,
                            'timestamp': time.time(),
                            'address': '0x08C67564',
                            'length': 0x640,
                            'first_sha256': hashlib.sha256(first).hexdigest(),
                            'second_sha256': hashlib.sha256(second).hexdigest(),
                            'stable': first == second,
                        }
                        if first != second:
                            return None, observation
                        records = parse_xy_items_pocket(first)
                        observation['records'] = [
                            {'item_id': row['item_id'], 'name': row['name'],
                             'slot_index': row['slot_index'], 'quantity': row['quantity']}
                            for row in records]
                        return records, observation

                    def confirm_ball_throw(attempt_number):
                        """Send the existing select/throw A pair and prove consumption.

                        The outcome monitor is deliberately not entered until
                        the selected ball falls by exactly one in a fresh,
                        stable inventory read.  A failed proof is a precise
                        safe stop, never a fabricated breakout or capture.
                        """
                        before_records, before = stable_ball_inventory(
                            f'PRE_THROW_{attempt_number}')
                        evidence = {'attempt': attempt_number, 'before': before,
                                    'after': []}
                        if before_records is None:
                            evidence['state'] = 'INVENTORY_UNSTABLE_BEFORE_THROW'
                            return evidence
                        selection_event = press('A')
                        throw_event = press('A')
                        evidence['selection_input'] = selection_event
                        evidence['throw_input'] = throw_event
                        for probe in range(12):
                            if self.wild_test_stop.is_set():
                                evidence['state'] = 'STOP_REQUESTED'
                                return evidence
                            after_records, after = stable_ball_inventory(
                                f'POST_THROW_{attempt_number}_{probe}')
                            row = {'probe': probe, 'observation': after}
                            if after_records is None:
                                row['consumption'] = {'state': 'INVENTORY_UNSTABLE'}
                            else:
                                row['consumption'] = verify_ball_consumption(
                                    before_records, after_records, selected_item_id)
                                if row['consumption']['state'] == 'BALL_CONSUMPTION_VERIFIED':
                                    evidence['after'].append(row)
                                    evidence['state'] = 'BALL_THROW_VERIFIED'
                                    return evidence
                            evidence['after'].append(row)
                            time.sleep(0.10)
                        evidence['state'] = 'BALL_THROW_UNVERIFIED'
                        return evidence

                    def handle_move_learning_route(maximum_routes=6):
                        """Keep existing moves through the recorded XY Y 1.5 route.

                        Every transition is owned by the current EXPH/UI objects.  The
                        two information pages share 0x61A, so this bounded route sends
                        at most two guarded A inputs before it requires the separately
                        validated first-choice UI/cursor state.  A completion can lead
                        to another move-learning sequence; it is re-observed rather
                        than assumed to be the final one.
                        """
                        from .move_learning import (
                            UNKNOWN as MOVE_UNKNOWN,
                            XY_Y15_MOVE_MENU_VTABLE,
                            classify_xy_y15_live_move_stage,
                        )

                        def raw_observation(label):
                            exp = read_experience_dialogue(g.read)
                            phase = reader.phase_pointers()
                            if phase is ACTION_UNKNOWN:
                                return {'label': label, 'stage': MOVE_UNKNOWN,
                                        'reason': 'battle application/UI owner is unavailable',
                                        'experience': exp.as_dict()}
                            try:
                                app = g.read(phase.application, 0x98)
                                ui = g.read(phase.ui_owner, 0x24C)
                                menu = int.from_bytes(ui[0x23C:0x240], 'little')
                                menu_vtable = None
                                selected_row = None
                                selected_row_vtable = None
                                if 0x08000000 <= menu < 0x09000000 and menu % 4 == 0:
                                    menu_raw = g.read(menu, 0xE8)
                                    menu_vtable = int.from_bytes(menu_raw[:4], 'little')
                                    row = int.from_bytes(menu_raw[0xE4:0xE8], 'little')
                                    if 0x08000000 <= row < 0x09000000 and row % 4 == 0:
                                        row_raw = g.read(row, 0x15)
                                        selected_row_vtable = int.from_bytes(row_raw[:4], 'little')
                                        selected_row = row_raw[0x14]
                                ui_state = {
                                    'ui_3c': int.from_bytes(ui[0x3C:0x40], 'little'),
                                    'ui_246': int.from_bytes(ui[0x246:0x248], 'little'),
                                    'ui_248': int.from_bytes(ui[0x248:0x24A], 'little'),
                                }
                                substitution = read_battle_name_substitutions(
                                    g.read, phase.application, samples=2)
                                names = tuple(substitution.candidate_names or ())
                                party_names = {
                                    str(entry.get('nickname') or '') for entry in read_named_party()
                                    if isinstance(entry, dict) and entry.get('core_stable')
                                }
                                party_matches = tuple(name for name in names if name in party_names)
                                move_names = tuple(name for name in names
                                                   if name not in party_names and not name.isnumeric())
                                move_owner_verified = bool(
                                    substitution.state == 'CANDIDATE'
                                    and (substitution.evidence or {}).get('stable')
                                    and len(names) == 2 and len(party_matches) == 1
                                    and len(move_names) == 1)
                                stage = classify_xy_y15_live_move_stage(
                                    runtime_message_id=exp.runtime_message_id,
                                    message_kind=exp.message_kind,
                                    application_cursor=app[0x94],
                                    ui_state=ui_state,
                                    menu_vtable=menu_vtable,
                                    selected_row_index=selected_row,
                                ) if move_owner_verified else MOVE_UNKNOWN
                                return {
                                    'label': label, 'stage': stage,
                                    'experience': exp.as_dict(), 'application': hex(phase.application),
                                    'ui_owner': hex(phase.ui_owner), 'menu': hex(menu),
                                    'menu_vtable': (hex(menu_vtable) if menu_vtable is not None else None),
                                    'selected_row_index': selected_row,
                                    'selected_row_vtable': (hex(selected_row_vtable)
                                                            if selected_row_vtable is not None else None),
                                    'application_cursor': app[0x94], 'ui_state': ui_state,
                                    'substitution_names': list(names),
                                    'party_name_matches': list(party_matches),
                                    'move_owner_verified': move_owner_verified,
                                    'monotonic': time.monotonic(),
                                }
                            except Exception as exc:
                                return {'label': label, 'stage': MOVE_UNKNOWN,
                                        'reason': 'bounded move-learning UI read failed: '+str(exc),
                                        'experience': exp.as_dict()}

                        def stable_observation(label):
                            first = raw_observation(label)
                            time.sleep(.10)
                            second = raw_observation(label)
                            keys = ('stage', 'application', 'ui_owner', 'menu', 'menu_vtable',
                                    'selected_row_index', 'selected_row_vtable', 'ui_state')
                            stable = all(first.get(key) == second.get(key) for key in keys)
                            result = dict(second)
                            result['stable'] = stable
                            result['first'] = {key: first.get(key) for key in keys}
                            report.setdefault('move_learning_observations', []).append(result)
                            return result

                        def wait_for(expected, label, *, probes=20):
                            for probe in range(probes):
                                if self.wild_test_stop.is_set():
                                    return None
                                sample = stable_observation(label)
                                sample['probe'] = probe
                                if sample.get('stable') and sample.get('stage') in expected:
                                    return sample
                                time.sleep(.10)
                            return None

                        def send(button, stage, sample):
                            emit('MOVE_LEARNING_'+stage, 'INPUT', attempt=attempt,
                                 ball_id=selected_item_id, ball_name=selected,
                                 identity=bound_identity, evidence=sample,
                                 gameplay_input_sent=True)
                            event = press(button)
                            accepted = bool(event) and not bool(event.get('cancelled', False))
                            report.setdefault('move_learning_inputs', []).append({
                                'route': stage, 'button': button, 'accepted': accepted,
                                'input': event, 'pre_state': sample, 'monotonic': time.monotonic(),
                            })
                            return accepted

                        completed_routes = 0
                        entry = wait_for({'MOVE_LEARNING_INFORMATION'}, 'MOVE_ENTRY', probes=4)
                        if entry is None:
                            code = 'MOVE_LEARNING_UNVERIFIED'
                            reason = 'entry is not a stable owned move-learning information state'
                            diagnostics.error('MOVE_LEARNING', code, reason)
                            return {'state': code, 'reason': reason, 'routes_completed': completed_routes}

                        while completed_routes < maximum_routes:
                            # Information pages intentionally share their visible
                            # structure. Advance one owned page, then freshly
                            # classify; a bounded third observation is permitted,
                            # but a first-choice state must appear before any menu
                            # action is considered.
                            info = entry
                            choice = None
                            for page in range(1, 5):
                                if not send('A', 'INFO_PAGE_'+str(page), info):
                                    code = 'MOVE_LEARNING_INFORMATION_UNVERIFIED'
                                    reason = 'information page was not stably owned or its guarded A failed'
                                    diagnostics.error('MOVE_LEARNING', code, reason)
                                    return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                                following = wait_for({'MOVE_LEARNING_INFORMATION',
                                                      'SHOULD_DELETE_MOVE_CHOICE_FORGET',
                                                      'SHOULD_DELETE_MOVE_CHOICE_KEEP_OLD'},
                                                     'INFO_PAGE_'+str(page)+'_POST_A', probes=20)
                                if following is None:
                                    code = 'MOVE_LEARNING_INFORMATION_TRANSITION_UNVERIFIED'
                                    reason = 'information A did not reach a fresh information or first-choice state'
                                    diagnostics.error('MOVE_LEARNING', code, reason)
                                    return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                                if following.get('stage') != 'MOVE_LEARNING_INFORMATION':
                                    choice = following
                                    break
                                info = following
                            if choice is None:
                                code = 'MOVE_LEARNING_INFORMATION_ROUTE_LIMIT'
                                reason = 'bounded information pages did not reach a verified first-choice menu'
                                diagnostics.error('MOVE_LEARNING', code, reason)
                                return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                            if choice.get('stage') == 'SHOULD_DELETE_MOVE_CHOICE_FORGET':
                                if not send('DOWN', 'SELECT_KEEP_OLD', choice):
                                    code = 'MOVE_LEARNING_CURSOR_UNKNOWN'
                                    reason = 'guarded Down did not select Keep Old Moves'
                                    diagnostics.error('MOVE_LEARNING', code, reason)
                                    return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                                keep = wait_for({'SHOULD_DELETE_MOVE_CHOICE_KEEP_OLD'},
                                                'KEEP_OLD_CHOICE', probes=12)
                            else:
                                keep = choice
                            if keep is None or not send('A', 'CONFIRM_KEEP_OLD', keep):
                                code = 'MOVE_LEARNING_CURSOR_UNKNOWN'
                                reason = 'verified Keep Old Moves cursor did not accept guarded A'
                                diagnostics.error('MOVE_LEARNING', code, reason)
                                return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                            give_up = wait_for({'GIVE_UP_LEARNING_PROMPT_YES'},
                                               'GIVE_UP_YES', probes=20)
                            if give_up is None or not send('A', 'CONFIRM_GIVE_UP', give_up):
                                code = 'MOVE_LEARNING_GIVE_UP_UNVERIFIED'
                                reason = 'Keep Old Moves did not reach the verified Give Up Yes state'
                                diagnostics.error('MOVE_LEARNING', code, reason)
                                return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                            complete = wait_for({'MOVE_LEARNING_COMPLETE'},
                                                'COMPLETION', probes=20)
                            if complete is None or not send('A', 'DISMISS_COMPLETION', complete):
                                code = 'MOVE_LEARNING_COMPLETION_UNVERIFIED'
                                reason = 'Give Up confirmation did not reach the verified completion message'
                                diagnostics.error('MOVE_LEARNING', code, reason)
                                return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                            completed_routes += 1

                            # Another move can immediately begin. Otherwise return
                            # only after an existing verified post-capture screen.
                            for probe in range(30):
                                if self.wild_test_stop.is_set():
                                    return {'state': 'STOPPED', 'reason': 'STOP requested',
                                            'routes_completed': completed_routes}
                                screen = detect_postcapture_screen(g.read)
                                if screen.state in ('POKEDEX_REGISTRATION', 'NICKNAME_PROMPT', 'TRANSFER'):
                                    return {'state': screen.state, 'screen': screen,
                                            'routes_completed': completed_routes}
                                next_info = stable_observation('NEXT_ROUTE_OR_HANDOFF')
                                if next_info.get('stable') and next_info.get('stage') == 'MOVE_LEARNING_INFORMATION':
                                    # A new generic introduction starts a new route;
                                    # do not reuse the preceding learner, menu, or
                                    # information-page observation as action credit.
                                    entry = next_info
                                    break
                                time.sleep(.10)
                            else:
                                code = 'MOVE_LEARNING_HANDOFF_UNVERIFIED'
                                reason = 'completion did not reach a verified post-capture state or another move-learning introduction'
                                diagnostics.error('MOVE_LEARNING', code, reason)
                                return {'state': code, 'reason': reason, 'routes_completed': completed_routes}
                        code = 'MOVE_LEARNING_ROUTE_LIMIT'
                        reason = 'bounded move-learning route limit reached before post-capture handoff'
                        diagnostics.error('MOVE_LEARNING', code, reason)
                        return {'state': code, 'reason': reason, 'routes_completed': completed_routes}

                    def active_level_up_evidence(current_dialogue):
                        """Correlate owned 0x625 with one verified active-party level increase."""
                        from .party_level import active_level_increased, active_level_message_matches
                        current_party = snapshot_active_party_level()
                        level_increased = active_level_increased(
                            active_level_baseline, current_party, active_battler)
                        substitution = None
                        candidate_names = ()
                        try:
                            phase = reader.phase_pointers()
                            if phase is not ACTION_UNKNOWN:
                                substitution = read_battle_name_substitutions(
                                    g.read, phase.application, samples=2)
                                candidate_names = tuple(substitution.candidate_names or ())
                        except Exception as exc:
                            substitution_error = str(exc)
                        else:
                            substitution_error = None
                        message_matches_active = active_level_message_matches(
                            active_level_baseline, active_battler, candidate_names)
                        dialogue_verified = bool(current_dialogue and current_dialogue.active
                                                  and current_dialogue.verified
                                                  and current_dialogue.message_id == 'LEVEL_UP_DIALOGUE')
                        automatic_authorized = bool(dialogue_verified and
                                                    (level_increased or message_matches_active))
                        if level_increased:
                            reason = 'exact active PK6 identity already rose a derived level while owned EXPH 0x625 is current'
                            authorization_source = 'active_party_level_increase'
                        elif message_matches_active:
                            reason = ('owned EXPH 0x625 has stable substitution arguments matching the verified active '
                                      'nickname and its exact next derived level; XY party PK6 is still pre-level')
                            authorization_source = 'active_level_message_arguments'
                        else:
                            reason = ('active PK6 level did not rise and the current level-up arguments did not verify '
                                      'the bound active Pokémon plus its exact next level')
                            authorization_source = None
                        return {
                            'active_identity': active_battler.as_dict(),
                            'baseline': active_level_baseline,
                            'current': current_party,
                            'dialogue_verified': dialogue_verified,
                            'active_level_increased': level_increased,
                            'message_matches_active': message_matches_active,
                            'candidate_names': list(candidate_names),
                            'substitution': (substitution.as_dict() if substitution else None),
                            'substitution_error': substitution_error,
                            'authorization_source': authorization_source,
                            'automatic_authorized': automatic_authorized,
                            'reason': reason,
                        }

                    def move_learning_information_candidate(current, level_evidence):
                        """Recognize an owned generic move-information panel without input.

                        This is a handoff candidate only.  It deliberately uses
                        the cross-Pokémon EXPH/UI/substitution topology rather
                        than an EXPH runtime-ID allow-list; the route repeats the
                        same bounded checks before every actual press.
                        """
                        from .move_learning import classify_xy_y15_live_move_stage
                        if not (current and current.active):
                            return None
                        try:
                            phase = reader.phase_pointers()
                            if phase is ACTION_UNKNOWN:
                                return None
                            app = g.read(phase.application, 0x98)
                            ui = g.read(phase.ui_owner, 0x24C)
                            ui_state = {
                                'ui_3c': int.from_bytes(ui[0x3C:0x40], 'little'),
                                'ui_246': int.from_bytes(ui[0x246:0x248], 'little'),
                                'ui_248': int.from_bytes(ui[0x248:0x24A], 'little'),
                            }
                            stage = classify_xy_y15_live_move_stage(
                                runtime_message_id=current.runtime_message_id,
                                message_kind=current.message_kind,
                                application_cursor=app[0x94], ui_state=ui_state)
                            if stage != 'MOVE_LEARNING_INFORMATION':
                                return None
                        except Exception:
                            return None
                        names = tuple(str(name) for name in
                                      (level_evidence.get('candidate_names') or ()) if str(name))
                        if len(names) != 2 or not active_battler.identity_verified:
                            return None
                        try:
                            slots = read_named_party()
                        except Exception:
                            return None
                        matches = [entry for entry in slots if isinstance(entry, dict)
                                   and entry.get('core_stable')
                                   and str(entry.get('nickname') or '') in names]
                        if len(matches) != 1:
                            return None
                        recipient = matches[0]
                        nickname = str(recipient.get('nickname') or '')
                        other = next((name for name in names if name != nickname), '')
                        if (not nickname or nickname == active_battler.nickname
                                or not other or not any(char.isalpha() for char in other)):
                            return None
                        return {'recipient_slot': recipient.get('slot'),
                                'recipient_nickname': nickname,
                                'candidate_move_name': other,
                                'ui_state': ui_state,
                                'runtime_message_id': current.runtime_message_id,
                                'source': 'owned_EXPH_information_topology + stable_substitution_names + unique_nonactive_party_match'}

                    def handle_level_up_interruptions(maximum=6):
                        """Advance verified level-up pages and re-dispatch.

                        A repeated 0x625 page is considered fresh only after
                        either a verified intermediate EXPH message or a
                        stable, non-animation structural page change. This
                        prevents a missed A or transient read failure from
                        causing duplicate confirmation input.
                        """
                        actions=0
                        # This reader is substantially cheaper than resolving the
                        # separate post-capture child. Read the current owned EXPH
                        # state first so a new move-learning introduction cannot be
                        # lost while that unrelated resolver is running.
                        current=read_experience_dialogue(g.read)
                        if (current.active and current.message_id in
                                ('MOVE_LEARNING_INFORMATION', 'MOVE_LEARNING_CHOICE_AMBIGUOUS')):
                            return {'state': current.message_id, 'experience': current,
                                    'actions_sent': actions,
                                    'reason': 'fresh owned level-dispatch entry is a move-learning candidate'}
                        initial_screen = None
                        if not (current.active and current.message_id == 'LEVEL_UP_DIALOGUE'):
                            initial_screen=detect_postcapture_screen(g.read)
                            if initial_screen.state in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
                                return {'state':initial_screen.state,'screen':initial_screen,
                                        'actions_sent':actions}
                            # The process can change during the post-capture
                            # resolver; use only a fresh owned observation below.
                            current=read_experience_dialogue(g.read)
                            if (current.active and current.message_id in
                                    ('MOVE_LEARNING_INFORMATION', 'MOVE_LEARNING_CHOICE_AMBIGUOUS')):
                                return {'state': current.message_id, 'experience': current,
                                        'actions_sent': actions,
                                        'reason': 'fresh owned postcapture re-read is a move-learning candidate'}
                        handled_page_fingerprints=set()
                        if (current.evidence or {}).get('page_fingerprint'):
                            handled_page_fingerprints.add(
                                current.evidence['page_fingerprint'])
                        operator_confirmed_active = False
                        automatic_active_level = False
                        deferred_level_gate = None
                        active_level_evidence = active_level_up_evidence(current)
                        move_info_candidate = move_learning_information_candidate(
                            current, active_level_evidence)
                        active_level_evidence['move_information_candidate'] = move_info_candidate
                        report.setdefault('active_level_evidence', []).append({
                            **active_level_evidence, 'monotonic': time.monotonic()})
                        if move_info_candidate is not None and current.active:
                            return {'state': 'MOVE_LEARNING_SUBSTITUTION_CANDIDATE',
                                    'experience': current, 'actions_sent': actions,
                                    'reason': 'owned generic move-information topology and stable party/move substitutions match',
                                    'move_information_candidate': move_info_candidate}
                        if current.active and current.verified and current.message_id == 'LEVEL_UP_DIALOGUE':
                            if active_level_evidence['automatic_authorized']:
                                automatic_active_level = True
                                gate='AUTOMATIC_ACTIVE_PARTY_LEVEL_MATCH'
                                reason=active_level_evidence['reason']
                            else:
                                gate='ACTIVE_LEVEL_UNVERIFIED'
                                reason=active_level_evidence['reason']
                            report['level_up_supervision'] = {
                                'gate': gate,
                                'automatic_active_level': automatic_active_level,
                                'active_level_evidence': active_level_evidence,
                                'reason': reason,
                                'monotonic': time.monotonic(),
                            }
                            if not automatic_active_level:
                                # The previous iteration can still expose owned 0x625
                                # after its substitution arguments have already moved
                                # to a different party member / newly learned move.
                                # Do not authorize a level A. First give the strictly
                                # verified move-learning observer its bounded chance
                                # to catch up; if it does not, this exact gate still
                                # stops the run below.
                                deferred_level_gate = (gate, reason)
                        # A post-capture level-up can advance directly into a
                        # move-learning introduction between the outcome sample
                        # and this re-read. Re-observe briefly: the Pancham
                        # transition proved that the substitution owner can
                        # change one sample before the EXPH classifier stabilizes.
                        # This is still read-only; no level-up input is sent.
                        for handoff_probe in range(10):
                            candidate = current if handoff_probe == 0 else read_experience_dialogue(g.read)
                            if (candidate.active and candidate.message_id in
                                    ('MOVE_LEARNING_INFORMATION', 'MOVE_LEARNING_CHOICE_AMBIGUOUS')):
                                return {'state': candidate.message_id, 'experience': candidate,
                                        'actions_sent': actions,
                                        'reason': 'fresh owned post-level transition is a move-learning candidate',
                                        'handoff_probe': handoff_probe}
                            report.setdefault('level_up_move_handoff_observations', []).append({
                                'probe': handoff_probe, 'experience': candidate.as_dict(),
                                'monotonic': time.monotonic(),
                            })
                            time.sleep(.10)
                        if initial_screen is None:
                            initial_screen=detect_postcapture_screen(g.read)
                            if initial_screen.state in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
                                return {'state':initial_screen.state,'screen':initial_screen,
                                        'actions_sent':actions}
                        if deferred_level_gate is not None:
                            gate, reason = deferred_level_gate
                            diagnostics.error('LEVEL_UP_DIALOGUE', gate, reason)
                            return {'state': gate, 'reason': reason,
                                    'actions_sent': actions, 'experience': current}
                        while level_up_initial_action_authorized(
                                current,
                                active_battler_verified=automatic_active_level,
                                active_level_match=automatic_active_level,
                                operator_confirmed_active=operator_confirmed_active,
                                actions_sent=actions):
                            if self.wild_test_stop.is_set():
                                return {'state':'STOPPED','reason':'STOP requested'}
                            emit('LEVEL_UP_DIALOGUE','VERIFIED',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence=current.evidence)
                            record_level_panel('LEVEL_UP_PRE_INPUT')
                            event=press('A')
                            record_level_panel('LEVEL_UP_POST_INPUT')
                            accepted=bool(event) and not bool(event.get('cancelled',False))
                            report.setdefault('level_up_inputs',[]).append({
                                'input':event,'accepted':accepted,
                                'message_id':current.message_id,
                                'monotonic':time.monotonic()})
                            if not accepted:
                                return {'state':'UNKNOWN','reason':'guarded level-up A failed'}
                            actions += 1
                            emit('LEVEL_UP_ADVANCE_SENT','INPUT',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence=current.evidence,
                                 gameplay_input_sent=True)
                            gap_samples=0
                            unchanged_level_samples=0
                            for transition_probe in range(30):
                                if self.wild_test_stop.is_set():
                                    return {'state':'STOPPED','reason':'STOP requested'}
                                screen=detect_postcapture_screen(g.read)
                                exp=read_experience_dialogue(g.read)
                                route=classify_after_level_up(
                                    screen.state,exp,gap_samples=gap_samples)
                                report.setdefault('level_up_transitions',[]).append({
                                    'probe':transition_probe,'route':route,
                                    'postcapture_state':screen.state,
                                    'postcapture_reason':screen.reason,
                                    'experience':exp.as_dict(),
                                    'gap_samples':gap_samples,
                                    'monotonic':time.monotonic()})
                                if route in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
                                    return {'state':route,'screen':screen,
                                            'actions_sent':actions}
                                if route in ('MOVE_LEARNING_INFORMATION',
                                             'MOVE_LEARNING_CHOICE_AMBIGUOUS'):
                                    return {'state':route,'experience':exp,
                                            'actions_sent':actions}
                                # The announcement and the stat-increase
                                # panel may legitimately share 0x625.  An
                                # accepted A plus a fresh *stable* page hash
                                # is the evidence that this is a different
                                # actionable page; animation changes alone
                                # are deliberately excluded by the reader.
                                if level_up_page_advanced(
                                        current, exp,
                                        seen_fingerprints=handled_page_fingerprints):
                                    prior_page = (current.evidence or {}).get('page_fingerprint')
                                    current=exp
                                    handled_page_fingerprints.add(
                                        exp.evidence['page_fingerprint'])
                                    report.setdefault('level_up_page_advances', []).append({
                                        'probe': transition_probe,
                                        'from_page': prior_page,
                                        'to_page': exp.evidence.get('page_fingerprint'),
                                        'monotonic': time.monotonic(),
                                    })
                                    break
                                if (exp.verified and current.verified
                                        and exp.message_id == current.message_id == 'LEVEL_UP_DIALOGUE'
                                        and (exp.evidence or {}).get('page_fingerprint') ==
                                            (current.evidence or {}).get('page_fingerprint')):
                                    unchanged_level_samples += 1
                                    if unchanged_level_samples >= 2:
                                        # The stationary Quilladin experiment
                                        # proved the stat panel can retain an
                                        # identical owned EXPH page.  In this
                                        # explicitly operator-authorized path,
                                        # a successful first A plus two fresh
                                        # same-context reads is the bounded
                                        # sequence evidence for exactly one
                                        # second A. A move-learning candidate
                                        # always takes precedence.
                                        if active_level_two_a_authorized(
                                                first_input_accepted=True,
                                                current_level_context=True,
                                                move_learning_active=(exp.message_id in (
                                                    'MOVE_LEARNING_INFORMATION',
                                                    'MOVE_LEARNING_CHOICE_AMBIGUOUS')),
                                                active_battler_verified=automatic_active_level,
                                                active_level_match=automatic_active_level,
                                                operator_confirmed_active=operator_confirmed_active,
                                                actions_sent=actions):
                                            record_level_panel('LEVEL_UP_STAT_PANEL_PRE_SECOND_INPUT')
                                            second_event=press('A')
                                            record_level_panel('LEVEL_UP_STAT_PANEL_POST_SECOND_INPUT')
                                            second_accepted=bool(second_event) and not bool(second_event.get('cancelled', False))
                                            report.setdefault('level_up_inputs', []).append({
                                                'input': second_event, 'accepted': second_accepted,
                                                'message_id': exp.message_id,
                                                'sequence_step': 'ACTIVE_STAT_PANEL_SECOND_A',
                                                'monotonic': time.monotonic(),
                                            })
                                            if not second_accepted:
                                                return {'state':'UNKNOWN', 'reason':'guarded second level-up A failed',
                                                        'actions_sent':actions}
                                            emit('LEVEL_UP_STAT_PANEL_ADVANCE_SENT', 'INPUT', attempt=attempt,
                                                 ball_id=selected_item_id, ball_name=selected,
                                                 identity=bound_identity, evidence=exp.evidence,
                                                 gameplay_input_sent=True)
                                            return {'state':'LEVEL_UP_TWO_A_SENT',
                                                    'reason':'supervised active-battler two-A sequence completed; normal observation resumes',
                                                    'actions_sent':actions + 1,
                                                    'experience':exp}
                                        return {
                                            'state':'LEVEL_UP_STAT_PANEL_UNVERIFIED',
                                            'reason':('accepted level-up A retained an identical stable EXPH page; '
                                                      'active-battler identity was not verified and no supervised second A was authorized'),
                                            'actions_sent':actions,
                                            'experience':exp,
                                        }
                                # A read failure/UNKNOWN is not positive
                                # evidence that the prior level-up page was
                                # dismissed.  Only a separately valid EXPH
                                # owner with a different raw message can open
                                # the two-observation gap for another A.
                                if level_up_progression_gap(exp):
                                    gap_samples += 1
                                elif route == 'NEXT_LEVEL_UP':
                                    current=exp
                                    break
                                time.sleep(.10)
                            else:
                                return {'state':'UNKNOWN',
                                        'reason':'level-up A produced no verified next state',
                                        'actions_sent':actions}
                        return {'state':'UNKNOWN','reason':'level-up was not revalidated',
                                'actions_sent':actions}

                    def handle_verified_nickname():
                        from .nickname_cursor import (initialize_and_select_no,
                                                       confirm_no_and_exit, verify_nickname_exit)
                        report['post_capture_invoked']=True
                        init=initialize_and_select_no(
                            g.read, lambda: bool(press('DOWN')), screen_confirmed=True,
                            stop=self.wild_test_stop.is_set)
                        if init.get('state') != 'NO':
                            return {'state':'UNKNOWN','reason':'NICKNAME_CURSOR_UNINITIALIZED', 'init':init}
                        exit_observation={}
                        confirm_input={'sent': False, 'event': None}
                        def guarded_confirm_a():
                            # Keep the guarded input result separate from the
                            # resolver result.  The game can still be showing
                            # the nickname object for a short transition after
                            # an accepted A; that does not mean A failed.
                            event=press('A')
                            ok=bool(event) and not bool(event.get('cancelled', False))
                            confirm_input['sent']=ok
                            confirm_input['event']=event
                            report['nickname_confirm_input']=event
                            report['nickname_confirm_sent']=ok
                            return ok
                        def exited():
                            exit_observation.update(verify_nickname_exit(
                                g.read,stop=self.wild_test_stop.is_set))
                            return exit_observation.get('state') == 'NICKNAME_EXIT_CANDIDATE'
                        result=confirm_no_and_exit(
                            g.read, guarded_confirm_a, exited,
                            stop=self.wild_test_stop.is_set)
                        from .nickname_cursor import normalize_post_confirmation_transition
                        result=normalize_post_confirmation_transition(
                            result, confirm_sent=confirm_input['sent'],
                            exit_observation=exit_observation)
                        result['confirm_a_event']=confirm_input['event']
                        report['post_capture_nickname']=result
                        report['nickname_exit_observation']=exit_observation
                        return result

                    def verify_field_return(evidence_source):
                        result = verify_two_positive_field(
                            observe_field_return,
                            stop=self.wild_test_stop.is_set,
                            timeout=25.0,
                            sleep=lambda delay: time.sleep(min(float(delay), .10)),
                        )
                        report['field_return_result'] = result
                        observations = result.get('observations', [])
                        if observations:
                            emit('FIELD_POSITIVE_1','OBSERVED',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,
                                 evidence=observations[0].get('sample'))
                        if len(observations) >= 2:
                            emit('FIELD_POSITIVE_2','OBSERVED',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,
                                 evidence=observations[1].get('sample'))
                        if result.get('state') == 'FIELD_RETURN_VERIFIED':
                            emit('FIELD_RETURN_VERIFIED','RESULT',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence=evidence_source)
                            report['post_capture_complete'] = True
                            report['stop_stage'] = 'FIELD_RETURN_VERIFIED'
                        return result

                    def handle_verified_transfer_screen(evidence_source='verified_transfer_tuple'):
                        """Dismiss a directly observed Box-transfer message.

                        The A is authorized by fresh owned dialogue text.  A
                        transfer-like tuple alone previously raced the visible
                        nickname screen and accepted YES.
                        """
                        transfer_dialogue = read_current_dialogue(g.read)
                        report.setdefault('dialogue_observations', []).append(
                            transfer_dialogue.as_dict())
                        if not (transfer_dialogue.verified and
                                transfer_dialogue.message_id == 'TRANSFER_TO_BOX'):
                            diagnostics.error(
                                'TRANSFER_DISMISS', 'TRANSFER_DIALOGUE_UNVERIFIED',
                                'Box-transfer text was not verified; no A was sent')
                            return False
                        emit('POST_CAPTURE', 'TRANSFER_SCREEN_CONFIRMED',
                             attempt=attempt, ball_id=selected_item_id,
                             ball_name=selected, identity=bound_identity,
                             evidence=transfer_dialogue.evidence)
                        pre_transfer_field = None
                        try:
                            pre_transfer_field = observe_field_return()
                        except Exception as exc:
                            diagnostics.error('FIELD_RETURN', 'FIELD_OBSERVATION_ERROR', str(exc))
                        if transfer_message_action_needed(
                                pre_transfer_field,
                                already_sent=bool(report.get('transfer_dismiss_sent'))):
                            if self.wild_test_stop.is_set():
                                return False
                            if not report.get('transfer_dismiss_sent'):
                                report['transfer_dismiss_authorized'] = True
                                report['transfer_dismiss_authorization_reason'] = (
                                    'fresh owned Box-transfer dialogue text')
                                delay = getattr(self, 'autocatch_transfer_delay',
                                                 AUTO_CATCH_TRANSFER_DELAY)
                                time.sleep(max(0.0, min(float(delay), 1.0)))
                                transfer_event = press('A')
                                transfer_ok = bool(transfer_event) and not bool(
                                    transfer_event.get('cancelled', False))
                                report['transfer_dismiss_sent'] = transfer_ok
                                report['transfer_dismiss_input'] = transfer_event
                                emit('TRANSFER_MESSAGE_DISMISS_SENT', 'INPUT',
                                     attempt=attempt, ball_id=selected_item_id,
                                     ball_name=selected, identity=bound_identity,
                                     evidence=transfer_dialogue.evidence,
                                     gameplay_input_sent=transfer_ok)
                                if not transfer_ok:
                                    diagnostics.error(
                                        'TRANSFER_DISMISS', 'TRANSFER_MESSAGE_INPUT_FAILED',
                                        'guarded transfer-message A was not accepted')
                                    return False
                                time.sleep(.10)
                        else:
                            report['transfer_dismiss_skipped'] = True
                        result = verify_field_return(
                            'settled_overworld_two_fresh_samples_after_transfer_message')
                        return result.get('state') == 'FIELD_RETURN_VERIFIED'

                    field_sample_index = [0]
                    def observe_field_return():
                        """Take one fresh Wild Field observation on this GDB session.

                        The live Auto Catch worker already owns the selected GDB
                        connection.  Reuse it directly; this deliberately does
                        not construct a WildHuntSession or open another socket.
                        The normal Wild lightweight sampler supplies the exact
                        module/root/pointer evidence consumed by
                        ``settled_overworld`` and ``_enrich`` adds the fresh
                        emulator/window provenance.
                        """
                        if self.wild_test_stop.is_set():
                            return {'field_observation_status': 'STOPPED'}
                        index = field_sample_index[0]
                        field_sample_index[0] += 1
                        field_info = dict(info)
                        field_info['_wild_observation_label'] = 'AUTOCATCH_FIELD_RETURN'
                        row = sample_lightweight(
                            g, field_info, capture_dir, 'AUTOCATCH_FIELD_RETURN', index,
                            screenshot=False, focus=False, storage_base=capture_dir,
                            provenance=True)
                        row = dict(_enrich(row))
                        row['sample_monotonic'] = time.monotonic()
                        report.setdefault('field_observations', []).append({
                            'sample': row.get('sample'),
                            'sample_monotonic': row.get('sample_monotonic'),
                            'observation_mode': row.get('observation_mode'),
                            'battle_module': row.get('battle_module'),
                            'session_root': row.get('session_root'),
                            'application': row.get('application'),
                            'ui_owner': row.get('ui_owner'),
                            'action_select': row.get('action_select'),
                            'navigation_child': row.get('navigation_child'),
                            'game_identity': row.get('game_identity'),
                            'session_provenance': row.get('session_provenance'),
                            'emulator_process': row.get('emulator_process'),
                            'read_errors': row.get('read_errors', []),
                            'persisted_verified': all(
                                isinstance(item, dict) and item.get('persisted_verified') is True
                                for item in (row.get('reads') or [])
                            ),
                        })
                        return row

                    # The battle menu is the only expected pre-throw screen.
                    # Record the post-capture detector baseline so a stale
                    # registration/nickname/transfer object cannot prove a
                    # later throw.
                    prethrow_screen = detect_postcapture_screen(g.read)
                    report['prethrow_postcapture_screen'] = {
                        'state': prethrow_screen.state,
                        'reason': prethrow_screen.reason,
                        'evidence': prethrow_screen.evidence,
                        'monotonic': time.monotonic(),
                    }

                    def monitor_throw(sequence):
                        nonlocal active_battler, active_identity_invalidated, active_level_baseline
                        post_throw=[]; app_sequence=[]; ui_sequence=[]; nickname_evidence=None
                        postcapture_evidence=None; postcapture_streak=0; last_postcapture_state=None
                        party_capture_evidence=None
                        move_learning_candidate=None; level_up_evidence=None
                        battle_message_evidence=None
                        previous_app=None; previous_ui=None; menu_return=False; saw_menu_gap=False
                        retry_menu_evidence=None; retry_after_identity=None; retry_same_identity=False
                        transition_logged=False
                        for sample_index in range(60):
                            if self.wild_test_stop.is_set():
                                raise RuntimeError('STOP requested during post-throw observation')
                            observed=reader.sample()
                            row={'sample':sample_index,'monotonic':time.monotonic(),
                                 'menu_valid':observed is not ACTION_UNKNOWN}
                            # A returned ActionSelect menu is the only retry
                            # route.  Verify it immediately with a second fresh
                            # ActionSelect read and two fresh opponent PID/EC
                            # reads, before expensive dialogue/post-capture
                            # probes can delay or obscure the result.
                            if row['menu_valid'] and saw_menu_gap:
                                first_identity=target_identity()
                                confirmed_menu=reader.sample()
                                second_identity=target_identity()
                                matches=lambda item: bool(item and all(
                                    item.get(key)==bound_identity.get(key)
                                    for key in ('species','pid','ec')))
                                if (confirmed_menu is not ACTION_UNKNOWN and
                                        matches(first_identity) and matches(second_identity)):
                                    retry_after_identity=second_identity
                                    retry_same_identity=True
                                    menu_return=True
                                    refreshed_active, refreshed_substitutions, refreshed_party = identify_active_command_menu(
                                        confirmed_menu, bound_identity)
                                    report.setdefault('active_battler_refreshes', []).append({
                                        'attempt': sequence, 'identity': refreshed_active.as_dict(),
                                        'substitution': (refreshed_substitutions.as_dict() if refreshed_substitutions else None),
                                        'monotonic': row['monotonic'],
                                    })
                                    if refreshed_active.identity_verified:
                                        active_battler = refreshed_active
                                        active_identity_invalidated = False
                                        active_level_baseline = snapshot_active_party_level(refreshed_party)
                                        report.setdefault('active_battler_level_refreshes', []).append({
                                            'attempt': sequence, 'party_level': active_level_baseline,
                                            'identity': refreshed_active.as_dict(), 'monotonic': row['monotonic'],
                                        })
                                    else:
                                        # A breakout retry still uses the independently verified
                                        # wild target check, but no stale player identity may
                                        # later authorize a level-up decision.
                                        active_battler = refreshed_active
                                        active_identity_invalidated = True
                                    retry_menu_evidence={
                                        'sample':sample_index,
                                        'first_command':observed.index,
                                        'second_command':confirmed_menu.index,
                                        'first_target':first_identity,
                                        'second_target':second_identity,
                                        'active_battler': refreshed_active.as_dict(),
                                        'provenance':'two fresh ActionSelect samples plus two opponent-buffer reads; fresh active-command-name binding',
                                        'monotonic':row['monotonic'],
                                    }
                                    row['retry_menu_evidence']=retry_menu_evidence
                                    row['dialogue_timeline']=dialogue_recorder.sample('RETRY_MENU_VERIFIED')
                                    post_throw.append(row)
                                    emit('BROKE_FREE','VERIFIED_MENU_RETURN',attempt=sequence,
                                         identity=bound_identity,evidence=retry_menu_evidence)
                                    break
                            row['dialogue_timeline'] = dialogue_recorder.sample(
                                'POST_THROW_OBSERVE')
                            if not row['menu_valid']:
                                saw_menu_gap=True
                                if not transition_logged:
                                    emit('POST_BATTLE_TRANSITION','OBSERVING',attempt=sequence,
                                         identity=bound_identity,evidence='battle_command_menu_unavailable')
                                    transition_logged=True
                            if sample_index >= 6 and sample_index % 3 == 0:
                                # The EXPH owner can remain stale after the rendered
                                # capture message changes. Confirm capture from a
                                # small, independent six-slot party read instead.
                                party_observation = stable_new_party_target(
                                    TargetIdentity.from_mapping(bound_identity), party_capture_baseline,
                                    read_named_party(), read_named_party(),
                                    sequence=sequence, timestamp=time.time())
                                row['party_capture_observation'] = {
                                    'state': party_observation.status,
                                    'reason': party_observation.reason,
                                    'slot': party_observation.index,
                                    'evidence': party_observation.evidence,
                                }
                                report.setdefault('party_capture_observations', []).append(dict(row['party_capture_observation']))
                                if party_observation.status == 'VERIFIED_NEW_TARGET':
                                    party_capture_evidence = dict(row['party_capture_observation'])
                                    party_capture_evidence.update(source='stable_new_party_target', sample=sample_index)
                                    emit('CAUGHT', 'PARTY_IDENTITY_VERIFIED', attempt=sequence,
                                         identity=bound_identity, evidence=party_capture_evidence)
                            # Read the short-lived owned EXPH state before the
                            # slower post-capture child resolver. Pancham's live
                            # level-up lasted only two recorder samples; resolving
                            # the other child first allowed that actionable state to
                            # expire. This remains observation-only.
                            exp = None
                            try:
                                exp = read_experience_dialogue(g.read)
                                row['experience_state'] = exp.message_id
                                row['experience_reason'] = exp.reason
                                if exp.verified and exp.message_id == 'LEVEL_UP_DIALOGUE':
                                    if level_up_evidence is None:
                                        level_up_evidence = exp.as_dict()
                                        level_up_evidence.update(
                                            sample=sample_index,
                                            monotonic=row['monotonic'])
                                        emit('LEVEL_UP_DIALOGUE','OBSERVED',
                                             attempt=sequence,identity=bound_identity,
                                             evidence=exp.evidence)
                            except Exception as exc:
                                row['experience_error'] = str(exc)
                            screen=detect_postcapture_screen(g.read)
                            row['postcapture_state']=screen.state
                            row['postcapture_reason']=screen.reason
                            if screen.state in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
                                if screen.state == last_postcapture_state:
                                    postcapture_streak += 1
                                else:
                                    postcapture_streak = 1
                                    last_postcapture_state = screen.state
                                # Two consecutive fresh observations are required
                                # for every screen. Registration's detector also
                                # performs its own two-read tuple check.
                                if (postcapture_streak >= 2 and
                                        prethrow_screen.state != screen.state and
                                        postcapture_evidence is None):
                                    postcapture_evidence={'state':screen.state,
                                        'sample':sample_index,'sequence':sequence,
                                        'monotonic':row['monotonic'],
                                        'reason':screen.reason,
                                        'evidence':screen.evidence,
                                        'source':'verified_postcapture_tuple',
                                        'automatic_capture_proof':False}
                                    emit('CAPTURE_SUCCESS_CANDIDATE','SCREEN_OBSERVED',
                                         attempt=sequence,identity=bound_identity,
                                         evidence=postcapture_evidence)
                                if screen.state == 'NICKNAME_PROMPT' and nickname_evidence is None:
                                    nickname_evidence={'state':'NICKNAME_PROMPT','sample':sample_index,
                                                       'monotonic':row['monotonic'],'reason':screen.reason,
                                                       'evidence':screen.evidence}
                            # The EXPH process +0x34 child is shared by
                            # normal battle transitions.  Its mere presence
                            # previously created false move-learning prompts
                            # in the Abra and Furfrou runs.  Only the known
                            # owned EXPH IDs may enter the supervised route.
                            if (screen.state == 'UNKNOWN' and level_up_evidence is None
                                    and move_learning_candidate is None
                                    and move_learning_candidate_authorized(exp)):
                                move_learning_candidate = {
                                    'stage': exp.message_id,
                                    'runtime_message_id': exp.runtime_message_id,
                                    'message_kind': exp.message_kind,
                                    'provenance': exp.evidence,
                                    'sample': sample_index,
                                    'monotonic': row['monotonic'],
                                    'source': 'owned_EXPH_message',
                                }
                                emit('MOVE_LEARNING', 'CANDIDATE',
                                     attempt=sequence, identity=bound_identity,
                                     evidence=move_learning_candidate,
                                     explanation='owned EXPH move-learning candidate requires supervised confirmation')
                            # ActionSelect commonly disappears during a ball
                            # result, but the validated application/UI owners
                            # can remain alive. Resolve that shorter chain on
                            # every sample and read phase fields independently
                            # of menu validity.
                            phase = reader.phase_pointers()
                            if phase != ACTION_UNKNOWN:
                                try:
                                    battle_dialogue=read_active_battle_dialogue(
                                        g.read, application_address=phase.application)
                                    battle_event=classify_battle_event(
                                        battle_dialogue, postcapture=screen,
                                        command_menu_same_target=False)
                                    row['battle_dialogue']=battle_dialogue.as_dict()
                                    row['battle_event']=battle_event.as_dict()
                                    if (battle_event.event == 'CAPTURE_SUCCESS' and
                                            battle_event.verified and
                                            battle_message_evidence is None):
                                        battle_message_evidence={
                                            'event':battle_event.event,
                                            'sample':sample_index,
                                            'monotonic':row['monotonic'],
                                            'source':'verified_active_battle_text_resource',
                                            'evidence':battle_event.evidence,
                                        }
                                        emit('CAUGHT','BATTLE_MESSAGE_VERIFIED',attempt=sequence,
                                             identity=bound_identity,evidence=battle_message_evidence)
                                    app_value=int.from_bytes(g.read(phase.application+0x6B8,4),'little')
                                    app_phase=int.from_bytes(g.read(phase.application+0x6A4,4),'little')
                                    ui_phase=g.read(phase.ui_owner+0x41,1)[0]
                                    row.update({
                                        'root':phase.root,
                                        'application':phase.application,
                                        'ui_owner':phase.ui_owner,
                                        'phase_pointer_provenance': 'ActionSelectReader.phase_pointers',
                                        'app_6b8':app_value,
                                        'app_6a4':app_phase,
                                        'ui_41':ui_phase,
                                    })
                                    if observed is not ACTION_UNKNOWN:
                                        row.update({'command':observed.index,
                                                    'previous':observed.previous})
                                    if previous_app != app_value:
                                        app_sequence.append(app_value); previous_app=app_value
                                    if previous_ui != ui_phase:
                                        ui_sequence.append(ui_phase); previous_ui=ui_phase
                                except Exception as exc:
                                    row['phase_read_error']=str(exc)
                            post_throw.append(row)
                            if (postcapture_evidence is not None or battle_message_evidence is not None or
                                    party_capture_evidence is not None or
                                    level_up_evidence is not None or move_learning_candidate is not None or
                                    (menu_return and observed is not ACTION_UNKNOWN)):
                                break
                            time.sleep(AUTO_CATCH_POST_THROW_POLL_DELAY)
                        # A completed Field transition is terminal evidence,
                        # but never identifies *why* the battle ended.  This
                        # gives Teleport and other losses a precise
                        # fail-closed result instead of a generic UNKNOWN;
                        # TARGET_FLED still requires a separately verified
                        # opponent move event, which the live worker does not
                        # yet possess.
                        terminal_field = None
                        if (postcapture_evidence is None and battle_message_evidence is None
                                and not menu_return and saw_menu_gap):
                            try:
                                terminal_field = verify_two_positive_field(
                                    observe_field_return,
                                    stop=self.wild_test_stop.is_set,
                                    timeout=4.0,
                                    sleep=lambda delay: time.sleep(min(float(delay), .10)),
                                )
                                row = {
                                    'state': terminal_field.get('state'),
                                    'reason': terminal_field.get('reason'),
                                    'observations': terminal_field.get('observations', []),
                                }
                                post_throw.append({'sample': 'terminal_field',
                                                   'monotonic': time.monotonic(),
                                                   'field_return': row})
                            except Exception as exc:
                                post_throw.append({'sample': 'terminal_field',
                                                   'monotonic': time.monotonic(),
                                                   'field_return_error': str(exc)})
                        field_verified = bool(terminal_field and
                                              terminal_field.get('state') == 'FIELD_RETURN_VERIFIED')
                        after_identity=retry_after_identity if menu_return else None
                        same_identity=bool(retry_same_identity)
                        candidate=(2,3,1,2,3,4,8,1,2)
                        candidate_seen=any(app_sequence[i:i+len(candidate)]==list(candidate)
                                          for i in range(max(1,len(app_sequence)-len(candidate)+1)))
                        contradictory_postcapture = bool(menu_return and postcapture_evidence)
                        if contradictory_postcapture:
                            adjudicated = classify_catch_outcome(
                                encounter_identity='unbound', throw_sequence=sequence,
                                contradictory=True)
                        elif battle_message_evidence:
                            adjudicated = CatchOutcome(
                                'CAUGHT', 'verified current battle text resource announced capture success')
                        elif postcapture_evidence:
                            adjudicated = CatchOutcome(
                                'CAUGHT',
                                f"fresh verified {postcapture_evidence['state']} screen followed the thrown encounter")
                        elif party_capture_evidence:
                            adjudicated = CatchOutcome(
                                'CAUGHT', 'exact target newly checksum-validated in party after verified ball consumption')
                        else:
                            adjudicated = classify_catch_outcome(
                                encounter_identity=f"{bound_identity['pid']:08X}:{bound_identity['ec']:08X}",
                                throw_sequence=sequence, battle_verified=menu_return,
                                same_target_active=same_identity,
                                same_target_identity_verified=same_identity,
                                new_command_menu_ready=menu_return,
                                field_verified=field_verified)
                        if adjudicated.status == 'BROKE_FREE' and not same_identity:
                            adjudicated=classify_catch_outcome(
                                encounter_identity='unbound',throw_sequence=sequence)
                        return adjudicated, {'samples':post_throw,'app_6b8_sequence':app_sequence,
                            'ui_41_sequence':ui_sequence,'capture_candidate':candidate_seen,
                            'menu_return':menu_return,'retry_menu_evidence':retry_menu_evidence,
                            'after_target':after_identity,
                            'same_target_identity':same_identity,
                            'nickname_evidence':nickname_evidence,
                            'level_up_evidence':level_up_evidence,
                            'move_learning_candidate':move_learning_candidate,
                            'battle_message_evidence':battle_message_evidence,
                            'postcapture_evidence':postcapture_evidence,
                            'terminal_field':terminal_field,
                            'capture_evidence_source':(postcapture_evidence.get('state') if postcapture_evidence else None)}

                    max_throws=max(1,min(5,int(run_options.get('max_throws',2))))
                    retry_enabled=bool(run_options.get('retry_verified_breakouts',False))
                    report['retry_policy']={
                        'enabled':retry_enabled,
                        'catch_all':bool(run_options.get('catch_all')),
                        'maximum_throws':max_throws,
                        'requirement':'two fresh ActionSelect observations and two same PID/EC reads',
                    }
                    attempt=0; all_outcomes=[]
                    while True:
                        attempt += 1
                        dialogue_recorder.sample('PRE_THROW_ATTEMPT')
                        emit('THROW_SENT','INPUT_PENDING',attempt=attempt,ball_id=selected_item_id,
                             ball_name=selected,identity=bound_identity,gameplay_input_sent=True)
                        throw_evidence = confirm_ball_throw(attempt)
                        report.setdefault('throw_verification', []).append(throw_evidence)
                        if throw_evidence.get('state') != 'BALL_THROW_VERIFIED':
                            report['throw_sent'] = False
                            report['stop_stage'] = 'BALL_THROW_VERIFICATION'
                            diagnostics.error(
                                'BALL_THROW', throw_evidence.get('state', 'BALL_THROW_UNVERIFIED'),
                                'selected ball quantity did not decrease by exactly one after guarded A/A')
                            raise RuntimeError(
                                'BALL_THROW_UNVERIFIED — no exact selected-ball inventory decrement was observed')
                        report['throw_sent'] = True
                        dialogue_recorder.sample('THROW_VERIFIED')
                        emit('OUTCOME_MONITOR','START',attempt=attempt,ball_id=selected_item_id,
                             ball_name=selected,identity=bound_identity,gameplay_input_sent=True)
                        adjudicated,evidence=monitor_throw(attempt)
                        post_capture_complete = False
                        if evidence.get('level_up_evidence') and adjudicated.status == 'UNKNOWN':
                            level_result=handle_level_up_interruptions()
                            report['level_up_result']={
                                'state':level_result.get('state'),
                                'reason':level_result.get('reason'),
                                'actions_sent':level_result.get('actions_sent'),
                                'screen':({
                                    'state':level_result['screen'].state,
                                    'reason':level_result['screen'].reason,
                                    'automatic':level_result['screen'].automatic,
                                    'evidence':level_result['screen'].evidence,
                                } if level_result.get('screen') is not None else None),
                                'experience':(
                                    level_result['experience'].as_dict()
                                    if level_result.get('experience') is not None else None),
                            }
                            next_state=level_result.get('state')
                            if next_state in ('POKEDEX_REGISTRATION','NICKNAME_PROMPT','TRANSFER'):
                                screen=level_result.get('screen')
                                evidence['postcapture_evidence']={
                                    'state':next_state,
                                    'source':'post_level_up_resample',
                                    'evidence':getattr(screen,'evidence',None),
                                    'monotonic':time.monotonic()}
                                if next_state == 'NICKNAME_PROMPT':
                                    evidence['nickname_evidence']={
                                        'state':'NICKNAME_PROMPT',
                                        'source':'post_level_up_resample',
                                        'evidence':getattr(screen,'evidence',None)}
                                adjudicated=CatchOutcome(
                                    'CAUGHT','verified post-capture screen appeared after level-up dialogue')
                            elif next_state in ('MOVE_LEARNING_INFORMATION',
                                               'MOVE_LEARNING_CHOICE_AMBIGUOUS',
                                               'MOVE_LEARNING_SUBSTITUTION_CANDIDATE'):
                                evidence['move_learning_candidate']={
                                    'stage':next_state,
                                    'source':'post_level_up_experience_dispatch',
                                    'evidence':getattr(level_result.get('experience'),'evidence',None)}
                            elif next_state == 'LEVEL_UP_TWO_A_SENT':
                                # The supervised Quilladin experiment showed
                                # the second stat-panel A changes EXPH 0x625
                                # to 0x614 and then tears down battle before a
                                # stable post-capture child appears. Re-enter
                                # only the existing owned screen detector; no
                                # further level-up or generic dialogue input
                                # is authorized here.
                                resumed_screen = None
                                for post_level_probe in range(30):
                                    if self.wild_test_stop.is_set():
                                        break
                                    resumed_screen = detect_postcapture_screen(g.read)
                                    report.setdefault('level_up_post_second_a_observations', []).append({
                                        'probe': post_level_probe,
                                        'state': resumed_screen.state,
                                        'reason': resumed_screen.reason,
                                        'automatic': resumed_screen.automatic,
                                        'evidence': resumed_screen.evidence,
                                        'monotonic': time.monotonic(),
                                    })
                                    if resumed_screen.state in ('POKEDEX_REGISTRATION', 'NICKNAME_PROMPT', 'TRANSFER'):
                                        evidence['postcapture_evidence'] = {
                                            'state': resumed_screen.state,
                                            'source': 'post_supervised_level_up_two_a',
                                            'evidence': resumed_screen.evidence,
                                            'monotonic': time.monotonic(),
                                        }
                                        if resumed_screen.state == 'NICKNAME_PROMPT':
                                            evidence['nickname_evidence'] = {
                                                'state': 'NICKNAME_PROMPT',
                                                'source': 'post_supervised_level_up_two_a',
                                                'evidence': resumed_screen.evidence,
                                            }
                                        adjudicated = CatchOutcome(
                                            'CAUGHT',
                                            'verified post-capture screen appeared after supervised active level-up sequence')
                                        break
                                    time.sleep(.10)
                                else:
                                    diagnostics.error(
                                    'LEVEL_UP_DIALOGUE', 'LEVEL_UP_POST_SECOND_A_UNVERIFIED',
                                    'second supervised level-up A did not reach a recognized post-capture screen; no further input was sent')
                                    report['stop_stage']='LEVEL_UP_POST_SECOND_A_UNVERIFIED'
                                    raise RuntimeError(
                                    'LEVEL_UP_POST_SECOND_A_UNVERIFIED — no recognized post-capture state after guarded level-up input')
                            elif next_state == 'LEVEL_UP_STAT_PANEL_UNVERIFIED':
                                report['stop_stage'] = next_state
                                diagnostics.error(
                                    'LEVEL_UP_DIALOGUE', next_state,
                                    level_result.get('reason',
                                        'level-up page did not provide a distinct actionable state'))
                                raise RuntimeError(next_state+' — '+str(level_result.get('reason','unverified stat panel')))
                            elif next_state in ('ACTIVE_LEVEL_UNVERIFIED', 'UNKNOWN'):
                                report['stop_stage'] = next_state
                                diagnostics.error(
                                    'LEVEL_UP_DIALOGUE', next_state,
                                    level_result.get('reason','level-up context was not verified'))
                                raise RuntimeError(next_state+' — '+str(level_result.get('reason','level-up context was not verified')))
                        if evidence.get('move_learning_candidate') and adjudicated.status == 'UNKNOWN':
                            move_learning_result = handle_move_learning_route()
                            report['move_learning_result'] = move_learning_result
                            report['move_learning_handled'] = move_learning_result.get('state') in (
                                'POKEDEX_REGISTRATION', 'NICKNAME_PROMPT', 'TRANSFER')
                            handoff_state = move_learning_result.get('state')
                            if handoff_state in ('POKEDEX_REGISTRATION', 'NICKNAME_PROMPT', 'TRANSFER'):
                                handoff_screen = move_learning_result.get('screen')
                                evidence['postcapture_evidence'] = {
                                    'state': handoff_state,
                                    'source': 'verified_move_learning_handoff',
                                    'evidence': getattr(handoff_screen, 'evidence', None),
                                    'monotonic': time.monotonic(),
                                }
                                if handoff_state == 'NICKNAME_PROMPT':
                                    evidence['nickname_evidence'] = dict(evidence['postcapture_evidence'])
                                adjudicated = CatchOutcome(
                                    'CAUGHT', 'verified move-learning route reached a post-capture screen')
                            else:
                                report['stop_stage'] = handoff_state or 'MOVE_LEARNING_UNVERIFIED'
                                raise RuntimeError(
                                    str(handoff_state or 'MOVE_LEARNING_UNVERIFIED')+' — '+
                                    str(move_learning_result.get('reason', 'move-learning route was not verified')))
                        if adjudicated.status == 'UNKNOWN':
                            report['stop_stage']='OUTCOME_UNKNOWN'
                            diagnostics.error(
                                'OUTCOME_MONITOR', 'OUTCOME_UNKNOWN',
                                'bounded observation did not verify capture, breakout, flee, or another terminal outcome')
                            raise RuntimeError('OUTCOME_UNKNOWN — bounded observation did not establish a safe next action')
                        confirmed_caught = adjudicated.status == 'CAUGHT'
                        nickname_verified = bool(evidence.get('nickname_evidence'))
                        if confirmed_caught and not nickname_verified:
                            registration = detect_pokedex(g.read)
                            report.setdefault('registration_observations', []).append({
                                'state': registration.state,
                                'reason': registration.reason,
                                'automatic': registration.automatic,
                                'evidence': registration.evidence,
                                'monotonic': time.monotonic(),
                            })
                            emit('POKEDEX_REGISTRATION', 'OBSERVED_ONLY', attempt=attempt,
                                 ball_id=selected_item_id, ball_name=selected,
                                 identity=bound_identity, evidence=registration.evidence,
                                 explanation=registration.reason)
                            registration_ready = True
                            if registration_advance_authorized(registration):
                                # Two stable, dynamically-owned registration
                                # observations are the complete authorization
                                # for this single advancement A.  Unknown or
                                # unchanged observations never authorize a
                                # second press.
                                emit('POKEDEX_REGISTRATION', 'ADVANCE_PENDING',
                                     attempt=attempt, ball_id=selected_item_id,
                                     ball_name=selected, identity=bound_identity,
                                     evidence=registration.evidence)
                                if self.wild_test_stop.is_set():
                                    registration_ready = False
                                else:
                                    registration_event = press('A')
                                    registration_ok = bool(registration_event) and not bool(
                                        registration_event.get('cancelled', False))
                                    report['registration_advance_sent'] = registration_ok
                                    report['registration_advance_input'] = registration_event
                                    emit('POKEDEX_REGISTRATION_ADVANCE_SENT', 'INPUT',
                                         attempt=attempt, ball_id=selected_item_id,
                                         ball_name=selected, identity=bound_identity,
                                         evidence='two_fresh_matching_registration_observations',
                                         gameplay_input_sent=registration_ok)
                                    if not registration_ok:
                                        registration_ready = False
                                        diagnostics.error(
                                            'POKEDEX_REGISTRATION',
                                            'POKEDEX_REGISTRATION_INPUT_FAILED',
                                            'guarded registration A was not accepted')
                                    else:
                                        # Require a fresh recognized state after
                                        # the input. A still-matching registration
                                        # tuple is transitional; it does not
                                        # authorize another input.
                                        for transition_probe in range(30):
                                            if self.wild_test_stop.is_set():
                                                registration_ready = False
                                                break
                                            next_screen = detect_postcapture_screen(g.read)
                                            report.setdefault(
                                                'registration_transition_observations', []).append({
                                                    'attempt': transition_probe,
                                                    'state': next_screen.state,
                                                    'reason': next_screen.reason,
                                                    'automatic': next_screen.automatic,
                                                    'evidence': next_screen.evidence,
                                                    'monotonic': time.monotonic(),
                                                })
                                            if registration_transition_valid(next_screen):
                                                break
                                            time.sleep(.10)
                                        else:
                                            registration_ready = False
                                        if not registration_ready:
                                            report['stop_stage']='REGISTRATION_UNVERIFIED'
                                            diagnostics.error(
                                                'POKEDEX_REGISTRATION',
                                                'POKEDEX_REGISTRATION_TRANSITION_UNKNOWN',
                                                'registration did not reach a recognized post-capture state; no further A was sent')
                            elif registration.state not in ('NICKNAME_PROMPT', 'TRANSFER'):
                                # A missing or contradictory registration tuple
                                # is not permission to guess at the next screen.
                                registration_ready = False
                                report['stop_stage']='REGISTRATION_UNVERIFIED'
                                diagnostics.error(
                                    'POKEDEX_REGISTRATION',
                                    'POKEDEX_REGISTRATION_UNVERIFIED',
                                    'post-capture screen was not a verified registration, nickname or transfer state')
                            for nickname_probe in range(30):
                                if not registration_ready or self.wild_test_stop.is_set():
                                    break
                                # Screen identity comes from the validated
                                # process/child tuple.  The legacy cursor
                                # resolver intentionally reports UNKNOWN for
                                # 0/0, so do not confuse an uninitialized
                                # cursor with an absent nickname screen. The
                                # cursor helper below still gates every input.
                                screen = detect_postcapture_screen(g.read)
                                report.setdefault('operator_nickname_checks', []).append({
                                    'attempt': nickname_probe,
                                    'state': screen.state,
                                    'reason': screen.reason,
                                    'automatic': screen.automatic,
                                    'evidence': screen.evidence,
                                    'monotonic': time.monotonic(),
                                })
                                if screen.state == 'NICKNAME_PROMPT':
                                    nickname_verified = True
                                    evidence['nickname_evidence'] = {
                                        'state':'NICKNAME_PROMPT',
                                        'source':'post_confirmation_resample',
                                        'reason':screen.reason,
                                    }
                                    break
                                time.sleep(.10)
                        postcapture_state = evidence.get('postcapture_evidence') or {}
                        transfer_verified = bool(postcapture_state.get('state') == 'TRANSFER')
                        if confirmed_caught and transfer_verified and not nickname_verified:
                            # Recheck the dynamic nickname owner immediately
                            # before authorizing transfer dismissal. A
                            # transfer-like child tuple may be visible while
                            # the actual nickname cursor is still active.
                            try:
                                nickname_recheck = detect_nickname(g.read)
                            except Exception:
                                nickname_recheck = None
                            if nickname_recheck and nickname_recheck.state == 'NICKNAME_PROMPT':
                                nickname_verified = True
                                evidence['nickname_evidence'] = {
                                    'state': 'NICKNAME_PROMPT',
                                    'source': 'dynamic_recheck_before_transfer',
                                    'evidence': nickname_recheck.evidence,
                                }
                            else:
                                # A transfer-like tuple is not sufficient to
                                # authorize A: the live run proved it can be
                                # observed while the nickname cursor is still
                                # on screen. Preserve the evidence and stop
                                # rather than opening the keyboard with YES.
                                if nickname_recheck is None:
                                    report['nickname_recheck_before_transfer'] = None
                                else:
                                    report['nickname_recheck_before_transfer'] = {
                                        'state': getattr(nickname_recheck, 'state', None),
                                        'reason': getattr(nickname_recheck, 'reason', None),
                                        'automatic': getattr(nickname_recheck, 'automatic', None),
                                        'evidence': getattr(nickname_recheck, 'evidence', None),
                                    }
                                transfer_verified = False
                                diagnostics.error(
                                    'POST_CAPTURE', 'NICKNAME_PROMPT_UNVERIFIED',
                                    'transfer-like tuple lacked independent dynamic nickname ownership; no transfer A sent')
                        if confirmed_caught and transfer_verified and not nickname_verified:
                            transfer_complete = handle_verified_transfer_screen(
                                'fresh_stable_transfer_tuple_without_nickname_poll')
                            report['post_capture_complete'] = bool(transfer_complete)
                            if not transfer_complete:
                                report['stop_stage'] = 'FIELD_RETURN'
                                diagnostics.error(
                                    'FIELD_RETURN', 'FIELD_RETURN_TIMEOUT',
                                    'direct transfer screen did not reach verified Field')
                        if confirmed_caught and nickname_verified:
                            emit('POST_CAPTURE','NICKNAME_SCREEN_CONFIRMED',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence='dynamic_nickname_resolver')
                            post_capture_result=handle_verified_nickname()
                            if not isinstance(post_capture_result, dict):
                                # A helper failure must preserve the actual
                                # stage and stop safely, never turn into an
                                # opaque ``NoneType.get`` worker exception.
                                post_capture_result={
                                    'state':'UNKNOWN',
                                    'reason':'nickname helper returned no structured result',
                                }
                                diagnostics.error(
                                    'NICKNAME_PROMPT', 'NICKNAME_HANDLER_UNSTRUCTURED_RESULT',
                                    post_capture_result['reason'])
                            evidence['post_capture_result']=post_capture_result
                            transition_state = post_capture_result.get('state')
                            # FIELD_PENDING is the fully observed path.  A
                            # valid guarded first A can also leave the
                            # nickname object readable while the game has
                            # already advanced to the transfer-to-Box
                            # message.  The registered-Pokémon path is
                            # deterministic, so continue through a bounded
                            # transition without asking the operator.
                            if transition_state == 'POST_NICKNAME_TRANSITION':
                                transition_state='POST_NICKNAME_TRANSITION'
                                emit('POST_NICKNAME_TRANSITION','AUTOMATIC',attempt=attempt,
                                     ball_id=selected_item_id,ball_name=selected,
                                     identity=bound_identity,evidence='verified_first_nickname_A')
                            transition_ready = automatic_transfer_transition_allowed(
                                transition_state,
                                first_a_sent=bool(report.get('nickname_confirm_sent')),
                                stop_requested=self.wild_test_stop.is_set())
                            if transition_ready:
                                emit('NICKNAME_NO_SELECTED','VERIFIED',attempt=attempt,
                                     ball_id=selected_item_id,ball_name=selected,
                                     identity=bound_identity,evidence='dynamic_nickname_cursor')
                            emit('NICKNAME_SELECT_NO','RESULT',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence='nickname_cursor',
                                 gameplay_input_sent=bool(report.get('nickname_confirm_sent')))
                            if report.get('nickname_confirm_sent'):
                                emit('NICKNAME_CONFIRM_SENT','INPUT',attempt=attempt,
                                     ball_id=selected_item_id,ball_name=selected,
                                     identity=bound_identity,evidence='single_guarded_A',
                                     gameplay_input_sent=True)
                            if transition_ready:
                                emit('NICKNAME_EXIT_CANDIDATE','VERIFIED',attempt=attempt,
                                     ball_id=selected_item_id,ball_name=selected,
                                     identity=bound_identity,evidence='repeated_nickname_exit_probe')
                            emit('NICKNAME_EXIT_PENDING','RESULT',attempt=attempt,
                                 ball_id=selected_item_id,ball_name=selected,
                                 identity=bound_identity,evidence='repeated_nickname_exit_probe')
                            if transition_ready:
                                emit('FIELD_RETURN_PENDING','START',attempt=attempt,
                                     ball_id=selected_item_id,ball_name=selected,
                                     identity=bound_identity,evidence='nickname_exit_verified')
                                # The first guarded A already dismissed the
                                # nickname question. Check for Field once, then
                                # require the owned Box-transfer text before
                                # sending the single transfer-message A.
                                pre_transfer_field = None
                                try:
                                    pre_transfer_field = observe_field_return()
                                except Exception as exc:
                                    diagnostics.error('FIELD_RETURN', 'FIELD_OBSERVATION_ERROR', str(exc))
                                transfer_needed = transfer_message_action_needed(
                                    pre_transfer_field,
                                    already_sent=bool(report.get('transfer_dismiss_sent')))
                                transfer_dialogue = None
                                if transfer_needed:
                                    for dialogue_probe in range(20):
                                        if self.wild_test_stop.is_set():
                                            break
                                        candidate_dialogue = read_current_dialogue(g.read)
                                        report.setdefault('dialogue_observations', []).append(
                                            candidate_dialogue.as_dict())
                                        if (candidate_dialogue.verified and
                                                candidate_dialogue.message_id == 'TRANSFER_TO_BOX'):
                                            transfer_dialogue = candidate_dialogue
                                            break
                                        if (candidate_dialogue.verified and
                                                candidate_dialogue.message_id not in
                                                ('NICKNAME_PROMPT', 'TRANSFER_TO_BOX')):
                                            break
                                        time.sleep(.10)
                                    if transfer_dialogue is None:
                                        report['stop_stage'] = 'TRANSFER_MESSAGE_UNVERIFIED'
                                        diagnostics.error(
                                            'TRANSFER_MESSAGE_DISMISS',
                                            'TRANSFER_DIALOGUE_UNVERIFIED',
                                            'owned Box-transfer text did not appear; no second A was sent')
                                        transition_ready = False
                                if transition_ready and transfer_needed:
                                    if self.wild_test_stop.is_set():
                                        raise RuntimeError('STOP requested before transfer-message A')
                                    if not report.get('transfer_dismiss_sent'):
                                        report['transfer_dismiss_authorized'] = True
                                        report['transfer_dismiss_authorization_reason'] = (
                                            'verified first nickname A followed by owned Box-transfer text')
                                        delay = getattr(self, 'autocatch_transfer_delay',
                                                         AUTO_CATCH_TRANSFER_DELAY)
                                        time.sleep(max(0.0, min(float(delay), 1.0)))
                                        transfer_event = press('A')
                                        transfer_ok = bool(transfer_event) and not bool(
                                            transfer_event.get('cancelled', False))
                                        report['transfer_dismiss_sent'] = transfer_ok
                                        report['transfer_dismiss_input'] = transfer_event
                                        report.setdefault('post_capture_manual_advances', []).append({
                                            'stage': 'TRANSFER_TO_BOX_MESSAGE',
                                            'input': transfer_event,
                                            'monotonic': time.monotonic(),
                                        })
                                        emit('TRANSFER_MESSAGE_DISMISS_SENT','INPUT',attempt=attempt,
                                             ball_id=selected_item_id,ball_name=selected,
                                             identity=bound_identity,evidence=transfer_dialogue.evidence,
                                             gameplay_input_sent=transfer_ok)
                                        if not transfer_ok:
                                            report['stop_stage']='TRANSFER_MESSAGE_DISMISS'
                                            diagnostics.error(
                                                'TRANSFER_MESSAGE_DISMISS',
                                                'TRANSFER_MESSAGE_INPUT_FAILED',
                                                'guarded transfer-message A was not accepted')
                                            raise RuntimeError('guarded transfer-message A failed')
                                        time.sleep(.10)
                                else:
                                    report['transfer_dismiss_skipped'] = True
                                if transition_ready:
                                    field_result = verify_field_return(
                                        'settled_overworld_two_fresh_samples_after_transfer_message')
                                    if field_result.get('state') != 'FIELD_RETURN_VERIFIED':
                                        report['stop_stage'] = 'FIELD_RETURN'
                                        diagnostics.error(
                                            'FIELD_RETURN',
                                            'STOP_REQUESTED' if field_result.get('state') == 'STOPPED'
                                            else 'FIELD_RETURN_TIMEOUT',
                                            field_result.get('reason', 'two fresh Field observations were not verified'),
                                        )
                            else:
                                diagnostics.error(
                                    'NICKNAME_PROMPT', 'NICKNAME_EXIT_UNVERIFIED',
                                    post_capture_result.get('reason', 'nickname confirmation did not produce a verified exit'),
                                )
                                report['stop_stage']='NICKNAME_PROMPT_UNVERIFIED'
                        elif confirmed_caught:
                            report['stop_stage'] = 'NICKNAME_PROMPT_UNVERIFIED'
                            diagnostics.error(
                                'POST_CAPTURE', 'NICKNAME_NOT_VERIFIED',
                                'capture confirmed but the nickname menu was not positively identified')
                        if confirmed_caught and not report.get('post_capture_complete'):
                            stop_code=report.get('stop_stage') or 'POST_CAPTURE_UNVERIFIED'
                            diagnostics.error(
                                'POST_CAPTURE', stop_code,
                                'verified catch did not reach a complete verified post-capture route')
                            raise RuntimeError(stop_code+' — verified catch did not reach a complete verified post-capture route')
                        # Post-capture helpers publish completion to the
                        # persistent report. The local variable was initialized
                        # before those helpers ran and could remain false even
                        # after two verified Field observations. Use the
                        # authoritative report value for the worker result so
                        # the controller and GUI do not overwrite a completed
                        # live run with UNKNOWN.
                        post_capture_complete = bool(report.get('post_capture_complete'))
                        display_status=('COMPLETE' if post_capture_complete else adjudicated.status)
                        display_reason=('capture completed and overworld return verified' if post_capture_complete
                                        else adjudicated.reason)
                        if evidence.get('capture_candidate') and display_status == 'UNKNOWN':
                            display_status='CAPTURE_CANDIDATE'
                            display_reason='capture-path sequence observed, but no verified catch evidence'
                        display_outcome=dict(adjudicated.as_dict(),status=display_status,reason=display_reason)
                        all_outcomes.append({'attempt':attempt,'outcome':display_outcome,'evidence':evidence})
                        emit(display_status,'RESULT',attempt=attempt,ball_id=selected_item_id,
                             ball_name=selected,identity=bound_identity,evidence='monitor_throw',
                             gameplay_input_sent=True)
                        report['outcome_attempts']=all_outcomes
                        report['post_throw_observation']=evidence
                        if not (retry_enabled and adjudicated.status == 'BROKE_FREE' and attempt < max_throws):
                            break
                        # The verified return is a fresh command menu and the
                        # same PID/EC. Re-read inventory before a supervised
                        # retry; the pocket cursor basis is recorded explicitly.
                        cursor=reader.sample()
                        if cursor is ACTION_UNKNOWN:
                            adjudicated=classify_catch_outcome(encounter_identity='unbound',throw_sequence=attempt)
                            all_outcomes.append({'attempt':attempt,'outcome':adjudicated.as_dict(),'reason':'command menu lost before retry'})
                            break
                        raw=g.read(0x08C67564,0x640)
                        positions=calculate_positions(parse_xy_items_pocket(raw),allow_master_ball=False)
                        previous_target=next((p for p in positions if p.item_id==selected_item_id),None)
                        if previous_target is None:
                            raise RuntimeError('SELECTED_BALL_DEPLETED — selected item is unavailable before retry')
                        if previous_target.quantity >= 4 and previous_target.eligible:
                            target=previous_target
                        else:
                            target=next_reserve_ball(positions, selected_item_id)
                            if target is None:
                                raise RuntimeError('NO_ELIGIBLE_BALLS — no reserve-safe fallback remains')
                            report['fallback_from']=previous_target.__dict__
                        if cursor.index == 0:
                            press('DOWN'); cursor=reader.sample()
                        if cursor is ACTION_UNKNOWN or cursor.index != 1:
                            raise RuntimeError('battle command menu was not ready before supervised retry')
                        # Reopen the Bag and Poké Balls pocket, but do not
                        # replay ball-to-ball navigation. Y 1.5 preserves the
                        # last highlighted ball after a breakout; the previous
                        # successful selection is the retained-cursor proof.
                        press('A'); press('RIGHT'); press('A')
                        # Y 1.5 preserves the last highlighted ball when the
                        # Bag is reopened after a breakout.  The first entry
                        # used the validated target position, so use that
                        # position as the retry origin instead of assuming
                        # the pocket resets to the first inventory item.
                        start=previous_target
                        report['retry_start_position']=start.__dict__
                        switched=(target.item_id != previous_target.item_id)
                        if switched:
                            report['stop_stage']='BALL_SWITCH_CURSOR_UNVERIFIED'
                            diagnostics.error(
                                'BALL_SWITCH', 'BALL_SWITCH_CURSOR_UNVERIFIED',
                                'fallback ball differs from the retained cursor, and no RAM cursor reader verifies its highlight')
                            raise RuntimeError(
                                'BALL_SWITCH_CURSOR_UNVERIFIED — fallback ball cursor cannot be verified')
                        plan=plan_navigation(start,target)
                        report['retry_planned_actions']=list(plan.actions)
                        for action in plan.actions: press(action)
                        report['retry_cursor_basis']='previous verified target position (Bag cursor persistence)'
                    outcome=display_status
                    report['throw_count']=attempt; report['outcome_adjudication']=display_outcome
                    report['diagnostics']=diagnostics.as_dict()
                    if not report.get('post_capture_complete'):
                        report['stop_stage'] = report.get('stop_stage') or 'OUTCOME_MONITOR'
                    report['ended_at']=time.time()
                    report['battle_dialogue_recording']=dialogue_recorder.close()
            (capture_dir/'report.json').write_text(json.dumps(report,indent=2,sort_keys=True)+'\n')
            self._autocatch_last_result={'status':outcome,'reason':display_reason,
                'evidence':str(capture_dir/'report.json'),'gameplay_input_sent':True,'throw_sent':True,
                'post_capture_invoked':bool(report.get('post_capture_invoked')),
                'post_capture_complete':bool(report.get('post_capture_complete'))}
            if publish_result:
                self.wild_test_queue.put({'autocatch_test_result':self._autocatch_last_result,
                    'gameplay_input_sent':True,'throw_sent':True,
                    'evidence':str(capture_dir/'report.json'),'test_done':True})
            return self._autocatch_last_result
        except Exception as exc:
            if capture_dir is not None:
                dialogue_summary=None
                if dialogue_recorder is not None:
                    try:
                        dialogue_summary=dialogue_recorder.close()
                        report['battle_dialogue_recording']=dialogue_summary
                    except Exception:
                        pass
                import traceback
                error_data={'error':str(exc),'traceback':traceback.format_exc(),
                            'ended_at':time.time()}
                if 'report' in locals():
                    error_data['partial_run'] = {
                        key: report.get(key) for key in (
                            'worker_build', 'bound_target', 'selected_ball',
                            'selected_item_id', 'throw_sent', 'stop_stage',
                            'inputs', 'input_profile_preflight', 'input_profile_checks',
                            'input_profile_launch_signature_changed', 'throw_verification', 'post_throw_observation',
                            'active_battler_initial', 'active_battler_bound_to_encounter',
                            'active_battler_level_baseline', 'active_battler_refreshes',
                            'active_battler_level_refreshes', 'active_level_evidence',
                            'level_up_result')
                    }
                if dialogue_summary is not None:
                    error_data['battle_dialogue_recording']=dialogue_summary
                if 'diagnostics' in locals():
                    diagnostics.error('UNKNOWN','LIVE_WORKER_EXCEPTION',str(exc))
                    error_data['diagnostics']=diagnostics.as_dict()
                (capture_dir/'error.json').write_text(json.dumps(error_data,indent=2)+'\n')
            sent=bool(locals().get('report',{}).get('inputs'))
            thrown=bool(locals().get('report',{}).get('throw_sent'))
            self._autocatch_last_result={'status':'STOPPED_UNCERTAIN','reason':str(exc),
                'gameplay_input_sent':sent,'throw_sent':thrown}
            if publish_result:
                self.wild_test_queue.put({'autocatch_test_result':self._autocatch_last_result,
                    'status':'STOPPED_UNCERTAIN','reason':str(exc),'gameplay_input_sent':sent,
                    'throw_sent':thrown,'test_done':True})
            return self._autocatch_last_result

    def _autocatch_test_worker(self):
        """Run the existing verified live session through the coordinator.

        The delegated legacy session owns the established ActionSelectReader,
        KeyboardController, GDB lock, inventory reader and guarded throw path;
        this wrapper makes its structured result an AutoCatchController result.
        The delegated path performs the guarded ``press('A', ...)`` stages
        (BAG ``press('A'``, select ``press('A'``, throw ``press('A'``).
        It also records ``initial_cursor_basis`` and uses ``plan_navigation``
        for the live inventory-derived route, returning ``throw_sent`` and
        the evidence path in its structured result.
        It delegates ``parse_xy_items_pocket`` and
        ``classify_catch_outcome`` while retaining ``post_throw_observation``
        and ``same_target_identity_verified`` evidence.
        Retry evidence includes ``selected_item_id``,
        ``SELECTED_BALL_DEPLETED`` and ``RETRY_CURSOR_CHANGED`` fail-closed
        outcomes. Reserve-safe fallback uses ``NO_ELIGIBLE_BALLS`` and stops
        with ``BALL_SWITCH_CURSOR_UNVERIFIED`` before any unverified switch.
        """
        from .autocatch_controller import AutoCatchController
        self._autocatch_last_result=None
        def live_session(stop):
            self._legacy_autocatch_test_worker()
            result=self._autocatch_last_result or {'status':'UNKNOWN','reason':'no live result'}
            status=str(result.get('status','UNKNOWN'))
            complete=(status == 'COMPLETE' and bool(result.get('post_capture_complete')))
            if status == 'CAUGHT' and not complete:
                result=dict(result)
                result['reason']='CAUGHT evidence received, but post-capture completion is not verified'
                result['error_code']=('FIELD_RETURN_UNVERIFIED' if result.get('post_capture_invoked')
                                      else 'POST_CAPTURE_NOT_CONNECTED')
            return {'state':'COMPLETE' if complete else 'UNKNOWN', **result}
        controller=AutoCatchController({'live_session':live_session}, max_attempts=1,
                                       stop=self.wild_test_stop.is_set)
        run=controller.execute()
        evidence=run.history[-1].get('evidence') if run.history else None
        if evidence:
            try:
                diag_path=Path(evidence).with_name('controller_diagnostics.json')
                diag_path.write_text(json.dumps(run.diagnostics.as_dict(),indent=2,sort_keys=True)+'\n')
            except OSError:
                pass
        self.wild_test_queue.put({'autocatch_controller_result':{
            'state':run.state.value,'reason':run.reason,'error_code':
                (run.history[-1].get('error_code') if run.history else None),
            'history':run.history,
            'diagnostics':run.diagnostics.as_dict()},'test_done':True})
        # Never carry a Catch All authorization/retry policy into another run.
        self._autocatch_run_options=None

    def test_wild_three_cycles(self):
        self._start_wild_run('REPEATING_HUNT', 'STARTING — Wild diagnostic (maximum 3 ordinary encounters)')

    def _start_wild_run(self, mode, status):
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_status.set('RUNNING — Wild Encounter worker is already active'); return
        # X uses the same guarded profile admission as Y. Its version-specific
        # module/PK6 checks still run before movement; unknown X structures stop
        # before the first keypress.
        try:
            capability=require_y15_autocatch_profile(self.detect_status())
        except RuntimeError as exc:
            self.wild_status.set('ERROR — Auto Catch profile is not ready')
            self.wild_test_result.set('Stop/error reason: '+str(exc))
            return
        self._wild_config_changed()
        config_error=getattr(self,'wild_config_error',None)
        if config_error:
            self.wild_status.set('ERROR — invalid Wild Encounter settings')
            self.wild_test_result.set('Stop/error reason: '+str(config_error)); return
        self.wild_test_stop.clear(); self.wild_stop_event.clear()
        self.wild_status.set(status)
        self.wild_test_mode.set('Mode: FAST SHINY HUNT' if mode == 'FAST_CONTINUOUS_SHINY_HUNT'
                                else 'Mode: STANDARD SHINY HUNT')
        self.wild_test_result.set('Stop/error reason: none')
        self.wild_test_state.set('State: INITIALISING')
        self.wild_test_encounters.set('Pokémon found: 0')
        self.wild_test_completed.set('Completed cycles: 0')
        self.wild_test_battles.set('Encounters: 0 | Singles: 0 | Hordes: 0')
        self.wild_test_shinies.set('Shinies found: 0')
        self.wild_horde_shinies=0
        self.wild_test_pokemon.set('Latest Pokémon: Unknown species | Shiny: UNKNOWN')
        self.wild_test_rate.set('Pokémon/hour: — | Encounters/hour: —')
        try:
            max_throws=int(str(self.wild_max_throws.get()).strip())
        except (TypeError,ValueError):
            max_throws=2
        if not 1 <= max_throws <= 5:
            self.wild_status.set('ERROR — invalid Auto Catch maximum throws')
            self.wild_test_result.set('Stop/error reason: maximum throws must be 1–5'); return
        # This is the complete immutable policy for this hunt session.  A
        # later GUI edit must not alter a shiny already found by this run.
        # Catch Every is an explicit supervised Auto Catch exercise mode.  It
        # transfers only an already verified single target to the same guarded
        # worker; ordinary non-targets still follow the normal RUN cycle.
        effective_catch_config=self.wild_backend_config
        plan = {'mode': mode, 'sprint': self.wild_sprint.get(),
                'direction': self.wild_direction.get(), 'speed_target': self.wild_speed_target.get(),
                'title_id': self.detect_status().get('title_id'),
                'catch_config': effective_catch_config,
                'auto_catch_handoff': {
                    'enabled': bool(self.wild_backend_config.auto_catch),
                    'max_throws': max_throws,
                    'ball_priority': tuple(self.wild_backend_config.ball_priority),
                    'source_mode': mode,
                    'catch_every_test': bool(effective_catch_config.catch_every_encounter),
                    # IV-target stops use the same exact-identity handoff as
                    # an explicit Catch Every test, only when Auto Catch is
                    # enabled for this frozen run.
                    'iv_target_handoff': bool(
                        effective_catch_config.minimum_iv_per_stat is not None
                        or effective_catch_config.minimum_iv_total is not None),
                },
                'profile_capability': capability.as_dict(),
                'x15_profile': capability.profile == 'XY_X_1.5'}
        self.wild_test_worker = threading.Thread(target=self._wild_test_execution_worker,
                                                  args=(plan,), daemon=True)
        self.wild_test_worker.start(); self.update_wild_diag_controls()

    def stop_wild(self):
        self.wild_stop_event.set(); self.wild_diag_stop.set()
        wild_test_stop=getattr(self,'wild_test_stop',None)
        if wild_test_stop is not None:wild_test_stop.set()
        # Cancellation is intentionally confined to the Wild owner.  Finish it
        # off the Tk thread so STOP never blocks or reaches Starter Shiny.
        owner_lock=getattr(self,'wild_test_owner_lock',None)
        owner=getattr(self,'wild_test_owner',None)
        if owner_lock is not None:
            with owner_lock: owner=self.wild_test_owner
        if owner is not None:
            threading.Thread(target=lambda: owner.cancel('ABORTED'),daemon=True).start()
        # The worker publishes USER_STOPPED only after releasing input,
        # shutting down its owner, and completing speed cleanup.
        self.wild_status.set('STOPPING — releasing Wild controls and closing the observation owner')
        if hasattr(self,'wild_test_state'):self.wild_test_state.set('State: STOP REQUESTED')

    def _wild_config_changed(self):
        from .wild_encounter import WildEncounterConfig
        def get(name,default):
            value=getattr(self,name,None)
            return value.get() if value is not None and hasattr(value,'get') else default
        def threshold(enabled_name,value_name,minimum,maximum,label):
            if not bool(get(enabled_name,False)): return None
            raw=str(get(value_name,'')).strip()
            try:value=int(raw)
            except ValueError:raise ValueError(label+' must be a whole number')
            if not minimum<=value<=maximum:raise ValueError(f'{label} must be {minimum}..{maximum}')
            return value
        try:
            per_stat=threshold('wild_iv_min_enabled','wild_iv_min',0,31,'Minimum IV per stat')
            total=threshold('wild_iv_total_enabled','wild_iv_total',0,186,'Minimum total IV')
            from .ball_priority import effective_priority
            ball_order,ball_enabled=self._wild_ball_order_and_enabled()
            priorities=effective_priority(ball_order,ball_enabled,
                                         allow_master_ball=bool(get('wild_allow_master',False)))
            if not priorities:
                raise ValueError('enable at least one non-Master Ball priority')
            config=WildEncounterConfig(method='Automatic walking/spinning',
                target='Any Pokémon', auto_catch=bool(get('wild_auto_catch',False)),
                stop_perfect_ivs=bool(get('wild_perfect',False)),
                catch_every_encounter=bool(get('wild_catch_every',False)),
                minimum_iv_per_stat=per_stat,minimum_iv_total=total,
                create_pre_catch_state=bool(get('wild_pre_save',True)),
                save_after_catch=False,ball_priority=priorities,
                prefer_quick_ball_first_turn=bool(get('wild_quick_first',True)),
                allow_master_ball=bool(get('wild_allow_master',False)),
                sprint=bool(get('wild_sprint',True)),movement_direction=get('wild_direction','Horizontal — 4 Left → 4 Right'))
            from .wild_encounter import validate_config
            validate_config(config)
            self.wild_backend_config=config;self.wild_config_error=None
            if hasattr(self,'wild_speed_target'):
                self._persist_wild_settings({
                    'auto_catch':config.auto_catch,
                    'catch_every_encounter':config.catch_every_encounter,
                    'minimum_iv_per_stat_enabled':per_stat is not None,'minimum_iv_per_stat':int(get('wild_iv_min',30)),
                    'minimum_iv_total_enabled':total is not None,'minimum_iv_total':int(get('wild_iv_total',180)),
                    'create_pre_catch_state':config.create_pre_catch_state,
                    'ball_order':list(ball_order),
                    'ball_enabled':dict(ball_enabled),
                    # Keep an enabled-only list for an older build to read;
                    # current launches use ball_order + ball_enabled above.
                    'ball_priority':list(config.ball_priority),
                    'prefer_quick_ball_first_turn':config.prefer_quick_ball_first_turn,
                    'allow_master_ball':config.allow_master_ball,'sprint':config.sprint,
                    'movement_direction':config.movement_direction,'speed_target':get('wild_speed_target','Unchanged — existing speed (legacy working hunt)'),
                    'supervised_retry_failed_throw':bool(get('wild_retry_failed',False)),
                    'supervised_max_throws':str(get('wild_max_throws',2))})
        except (ValueError,OSError) as exc:
            self.wild_config_error=str(exc)

    @staticmethod
    def wild_projected_hourly_rate(completed_encounters, elapsed_seconds):
        """Return a completed-encounter projection, never an attempt rate."""
        if (not isinstance(completed_encounters, int) or isinstance(completed_encounters, bool)
                or completed_encounters <= 0
                or not isinstance(elapsed_seconds, (int, float))
                or isinstance(elapsed_seconds, bool) or elapsed_seconds <= 0):
            return None
        return completed_encounters * 3600.0 / elapsed_seconds

    def update_wild_diag_controls(self):
        busy=self.wild_diag_worker is not None or self.wild_test_worker is not None
        state='normal' if self.wild_screen_confirmed.get() and not busy else 'disabled'
        for button in (getattr(self, 'wild_down_button', None), getattr(self, 'wild_up_button', None)):
            if button is not None:
                button.configure(state=state)
        if hasattr(self,'wild_test_button'):
            self.wild_test_button.configure(state='disabled' if busy else 'normal')
        if hasattr(self, 'wild_fast_start_button'):
            self.wild_fast_start_button.configure(state='disabled' if busy else 'normal')
        for button in (getattr(self, 'wild_autocatch_refresh', None),
                       getattr(self, 'wild_autocatch_test_button', None),
                       getattr(self, 'wild_catch_all_test_button', None),
                       getattr(self, 'wild_read_battle_message_button', None)):
            if button is not None:
                button.configure(state='disabled' if busy else 'normal')
        for button in (getattr(self,'wild_speed_apply_button',None),getattr(self,'wild_speed_confirm_button',None)):
            if button is not None:
                button.configure(state='disabled' if busy else 'normal')

    @staticmethod
    def _screenshot(path):
        import subprocess
        subprocess.run(['spectacle','-b','-n','-o',str(path)],check=True,timeout=10,
                       stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)

    def _wild_read_cursor(self):
        info=self.detect_status()
        require_y15_autocatch_profile(info)
        candidates=window(focus=True)
        if len(candidates)!=1: raise RuntimeError('expected exactly one Pokémon Y Azahar window')
        if 'Pokémon Y' not in candidates[0].get('caption',''): raise RuntimeError('unexpected Azahar title')
        wins=window(all_azahar=True)
        if len(wins)!=1 or not wins[0].get('active') or wins[0].get('id')!=candidates[0].get('id'):
            raise RuntimeError('Azahar focus is not confirmed')
        with GDB(timeout=3) as g:
            session=g.select()
            reader=ActionSelectReader(g.read,lambda address:g.read(address,16))
            cursor=reader.sample()
            self._wild_candidate_last=self._decode_wild_candidate(g, info)
        return info,wins[0],session,cursor

    @staticmethod
    def _decode_wild_candidate(g, info):
        """Decode the profile candidate through the same live GDB session."""
        try:
            profile=load_profile(info.get('profile')); address=int(profile['optional']['wild']['address'])
            raw=g.read(address,232); decoded=decode(raw,encrypted=True)
            species=decoded.get('species','?'); shiny=decoded.get('shiny','UNKNOWN')
            display_name=species_name(species)
            shiny_text = 'Yes' if shiny is True else 'No' if shiny is False else 'UNKNOWN'
            return {'status':'CANDIDATE','address':hex(address),'decoded':decoded,
                    'text':f"resident candidate {display_name} | Shiny: {shiny_text} | ownership/freshness UNRESOLVED"}
        except Exception as exc:
            return {'status':'UNKNOWN','text':f"candidate read unavailable: {exc}"}

    def refresh_wild_cursor(self):
        if self.wild_diag_worker and self.wild_diag_worker.is_alive():return
        self.wild_diag_status.set('CHECKING — read-only fingerprint, focus and pointer chain')
        self.wild_diag_worker=threading.Thread(target=self._wild_refresh_worker,daemon=True);self.wild_diag_worker.start();self.update_wild_diag_controls()

    def test_wild_startup(self):
        if self.wild_diag_worker and self.wild_diag_worker.is_alive(): return
        self.wild_startup_diag.set('STARTING — checking game state (read only)')
        self.wild_diag_worker=threading.Thread(target=self._wild_startup_worker,daemon=True);self.wild_diag_worker.start();self.update_wild_diag_controls()

    def test_wild_encounter(self):
        """Create a fresh read-only test proposal; input needs a later GUI confirmation."""
        if ((self.wild_diag_worker and self.wild_diag_worker.is_alive())
                or (self.wild_test_worker and self.wild_test_worker.is_alive())):
            return
        self.wild_test_stop.clear(); self.wild_stop_event.clear()
        self.wild_test_state.set('Test stage: STARTING')
        self.wild_test_pokemon.set('Latest Pokémon: Unknown species | Shiny: UNKNOWN')
        self.wild_test_encounters.set('Pokémon found: 0')
        self.wild_test_completed.set('Completed cycles: 0')
        self.wild_test_result.set('Test result: running one bounded cycle')
        self.wild_test_state.set('Test state: CHECKING — fresh game, module, session and Pokémon evidence')
        self.wild_test_result.set('Test result: no input has been requested')
        self.wild_test_worker=threading.Thread(target=self._wild_test_prepare_worker,daemon=True)
        self.wild_test_worker.start(); self.update_wild_diag_controls()

    def _wild_test_prepare_worker(self):
        try:
            from .wild_gui_test import capture_gui_test_recheck, plan_from_recheck
            root=Path(__file__).resolve().parent/'captures'/'gui_wild_test'
            run,report=capture_gui_test_recheck(root)
            plan=plan_from_recheck(report).as_dict()
            screenshot=report.get('screenshot')
            if screenshot:plan['screenshot_path']=str((root/'proposal'/screenshot).resolve())
            self.wild_test_queue.put({'proposal':plan,'preflight':str(run/'v36_live_recheck.json')})
        except Exception as exc:
            self.wild_test_queue.put({'test_error':str(exc),'test_done':True})

    def _show_wild_test_proposal(self, plan, preflight):
        """Run only from Tk's poll callback, never from the read-only worker."""
        self.wild_test_plan=plan
        self.wild_test_state.set('Test state: '+plan.get('state','UNKNOWN'))
        self.wild_test_pokemon.set(self._wild_pokemon_text(
            plan.get('current_species','UNKNOWN'), plan.get('shiny','UNKNOWN')))
        # Wild TEST is RAM-only. No screenshot is required or captured; the
        # live code/module, pointer chain, cursor and stable PK6 reads are the
        # review context.
        plan['preview_loaded'] = False
        self.wild_diag_screenshot.set('RAM-only mode — no screenshot captured')
        if self.wild_test_stop.is_set():
            self.wild_test_result.set('Test result: CANCELLED — STOP was requested before confirmation')
            self.wild_test_worker=None; self.update_wild_diag_controls(); return
        if not plan.get('requires_confirmation'):
            self.wild_test_result.set('Test result: INPUT DISABLED — '+plan.get('reason','state is unknown'))
            self.wild_test_worker=None; self.update_wild_diag_controls(); return
        # Pressing TEST is the single authorization for this bounded cycle.
        # All per-input and encounter gates remain in the coordinator; there
        # are no worker-thread popups or repeated Yes/No dialogs.
        self.wild_test_state.set('Test state: STARTING — taking a fresh preflight')
        execution_plan=dict(plan)
        # Snapshot Tk state on the main thread before handing work to the
        # background coordinator.
        execution_plan['sprint']=self.wild_sprint.get(); execution_plan['direction']=self.wild_direction.get()
        execution_plan['speed_target']=self.wild_speed_target.get()
        execution_plan['title_id']=self.detect_status().get('title_id')
        self.wild_test_worker=threading.Thread(target=self._wild_test_execution_worker,args=(execution_plan,),daemon=True)
        self.wild_test_worker.start(); self.update_wild_diag_controls()

    def _show_wild_screenshot_preview(self, path):
        """Display the reviewed, window-captured image in the Wild tab."""
        try:
            image=tk.PhotoImage(file=str(path))
            # Keep the GUI compact while retaining an inspectable image.
            factor=max(1, (image.width()+799)//800)
            if factor > 1:
                image=image.subsample(factor, factor)
            self._wild_screenshot_image=image
            self.wild_screenshot_preview.configure(image=image, text='')
            return True
        except Exception as exc:
            self._wild_screenshot_image=None
            self.wild_screenshot_preview.configure(image='', text=f'Image preview unavailable: {exc}')
            return False

    def _set_wild_test_owner(self, owner):
        with self.wild_test_owner_lock:self.wild_test_owner=owner

    def _queue_wild_event(self, item):
        """Keep continuous-hunt GUI publication bounded without blocking RAM work.

        Progress is advisory; immutable capture files and the final result are
        authoritative. If the Tk queue is momentarily full, discard its oldest
        stale progress item and retain the newest state.
        """
        try:
            self.wild_test_queue.put_nowait(item)
        except queue.Full:
            try:
                self.wild_test_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.wild_test_queue.put_nowait(item)
            except queue.Full:
                pass

    @staticmethod
    def _manual_speed_value(value, label):
        try:
            percent=int(str(value).strip().rstrip('%'))
        except ValueError as exc:
            raise RuntimeError(f'{label} must be one of 100%, 200%, 300%, or 400%') from exc
        if percent not in (100,200,300,400):
            raise RuntimeError(f'{label} must be one of 100%, 200%, 300%, or 400%')
        return percent

    def apply_wild_speed_preset(self):
        """Apply one finite, manually observed speed transition; never opens GDB."""
        if self.wild_test_worker is not None and self.wild_test_worker.is_alive():
            self.wild_test_result.set('Test result: a Wild Encounter worker is already active'); return
        target_label=self.wild_speed_target.get()
        if target_label.startswith('Unchanged'):
            self.wild_test_result.set('Test result: UNCHANGED — no host shortcut was requested'); return
        if not self.wild_speed_initial_confirmed.get():
            self.wild_test_result.set('Test result: REFUSED — check and enter Azahar General’s current configured speed first'); return
        try:
            initial=self._manual_speed_value(self.wild_speed_initial_observed.get(),'Current configured speed')
            target=self._manual_speed_value(target_label,'Selected target')
        except RuntimeError as exc:
            self.wild_test_result.set('Test result: REFUSED — '+str(exc)); return
        self.wild_test_stop.clear(); self.wild_stop_event.clear()
        self.wild_test_state.set('Test stage: SPEED PRESET')
        self.wild_test_result.set(f'Test result: applying bounded {initial}% → {target}% host shortcut plan; no gameplay or GDB access')
        self.wild_test_worker=threading.Thread(target=self._wild_speed_preset_worker,args=(initial,target),daemon=True)
        self.wild_test_worker.start(); self.update_wild_diag_controls()

    def _wild_speed_preset_worker(self, initial, target):
        try:
            from .azahar_speed_hotkeys import AzaharSpeedHotkeys
            result=AzaharSpeedHotkeys(stop=self.wild_test_stop.is_set).transition(initial,target)
            folder=Path(__file__).resolve().parent/'captures'/'azahar_hotkeys_gui'
            folder.mkdir(parents=True,exist_ok=True)
            path=folder/(time.strftime('%Y%m%dT%H%M%S')+f'_{initial}_to_{target}.json')
            path.write_text(json.dumps(result,indent=2,sort_keys=True)+'\n')
            result['evidence']=str(path)
            self.wild_test_queue.put({'speed_preset_result':result,'test_done':True})
        except Exception as exc:
            self.wild_test_queue.put({'test_error':'speed preset aborted: '+str(exc),'test_done':True})

    def confirm_wild_speed_preset(self):
        """Record, but never fabricate, the operator's General-settings readback."""
        pending=self.wild_speed_preset_pending
        if not isinstance(pending,dict):
            self.wild_test_result.set('Test result: REFUSED — no bounded preset is awaiting manual confirmation'); return
        if not self.wild_speed_target_confirmed.get():
            self.wild_test_result.set('Test result: REFUSED — check Azahar General and confirm the observed target first'); return
        try:
            observed=self._manual_speed_value(self.wild_speed_target_observed.get(),'Observed target speed')
        except RuntimeError as exc:
            self.wild_test_result.set('Test result: REFUSED — '+str(exc)); return
        if observed != pending.get('requested_percent'):
            self.wild_test_result.set('Test result: UNVERIFIED — General reports '+str(observed)+'%, requested '+str(pending.get('requested_percent'))+'%; no hunt will use this preset')
            return
        pending['manual_target_confirmation']={'observed_percent':observed,'confirmed_at':time.time(),
                                               'automatic_speed_readback':False}
        self.wild_test_result.set('Test result: MANUALLY CONFIRMED — target '+str(observed)+'%; Wild TEST/START integration remains disabled pending restoration wiring')

    def _run_wild_plan_without_speed(self, plan, root, run_id, startup_timing=None,
                                     persistent_session=None):
        from .wild_gui_test import run_single_encounter_generation, run_supervised_battle_escape, run_combined_cycle
        if plan.get('mode')=='SUPERVISED_BATTLE_ESCAPE':
            return run_supervised_battle_escape(capture_root=root,run_id=run_id,
                cancel=self.wild_test_stop.is_set,owner_sink=self._set_wild_test_owner,
                reviewed_plan=plan)
        if plan.get('mode')=='SINGLE_ENCOUNTER_GENERATION' and plan.get('combined_cycle'):
            def visual_review(result):
                return (isinstance(result, dict) and result.get('shiny') is False
                        and not self.wild_test_stop.is_set())
            return run_combined_cycle(capture_root=root,run_id=run_id,
                sprint=plan['sprint'],direction=plan['direction'],grass_confirmed=True,
                previous_identity=plan.get('previous_identity'),cancel=self.wild_test_stop.is_set,
                visual_review=visual_review,owner_sink=self._set_wild_test_owner,
                progress_sink=lambda progress: self.wild_test_queue.put({'wild_progress': progress}),
                fast=True, startup_timing=startup_timing)
        if plan.get('mode')=='SINGLE_ENCOUNTER_GENERATION':
            return run_single_encounter_generation(capture_root=root,run_id=run_id,
                sprint=plan['sprint'],direction=plan['direction'],grass_confirmed=True,
                previous_identity=plan.get('previous_identity'),cancel=self.wild_test_stop.is_set,
                owner_sink=self._set_wild_test_owner)
        if plan.get('mode') in {'REPEATING_HUNT', 'CONTINUOUS_SHINY_HUNT'}:
            from .wild_gui_test import run_repeating_hunt
            return run_repeating_hunt(capture_root=root, run_prefix=run_id,
                sprint=plan['sprint'], direction=plan['direction'],
                cancel=self.wild_test_stop.is_set, owner_sink=self._set_wild_test_owner,
                progress_sink=lambda progress: self._queue_wild_event({'wild_progress': progress}),
                startup_timing=startup_timing, persistent_session=persistent_session,
                continuous=plan.get('mode') == 'CONTINUOUS_SHINY_HUNT',
                max_encounters=None if plan.get('mode') == 'CONTINUOUS_SHINY_HUNT' else 3)
        raise RuntimeError('proposal does not authorize input')

    def _run_one_unified_wild_segment(self, plan):
        """Run one Standard/FAST segment from the immutable hunt plan."""
        # The unified GUI handoff owns shiny Auto Catch.  Do not let the
        # lower-level Wild runner invoke its legacy CatchController first:
        # that backend intentionally reports AUTO_CATCH_UNAVAILABLE for the
        # unresolved X/Y signals and would terminate the hunt before this
        # method can return SHINY_FOUND to _run_unified_hunt_with_autocatch_handoff.
        # Every GUI-managed handoff, including Catch Every and IV-target
        # handoffs, must defer Auto Catch to the proven GUI worker.  The
        # orchestrator extracts either the verified shiny or the verified
        # target before invoking that worker; allowing the legacy catcher here
        # would stop the segment with AUTO_CATCH_UNAVAILABLE first.
        from .wild_encounter import WildEncounterConfig
        segment_catch_config = plan.get('catch_config')
        handoff = plan.get('auto_catch_handoff') or {}
        if (isinstance(segment_catch_config, WildEncounterConfig)
                and bool(handoff.get('enabled'))):
            from dataclasses import replace
            segment_catch_config = replace(segment_catch_config, auto_catch=False)
        startup_timing={'wild_start_requested_monotonic': time.monotonic()}
        if plan.get('mode') == 'FAST_CONTINUOUS_SHINY_HUNT':
            from .wild_fast_hunt import run_fast_unified_wild_hunt
            return run_fast_unified_wild_hunt(
                root=Path(__file__).resolve().parent/'captures'/'wild_fast_hunt',
                route=plan['direction'], sprint=plan['sprint'],
                speed_target=plan.get('speed_target', 'Unchanged — existing speed (legacy working hunt)'),
                stop=self.wild_test_stop.is_set,
                progress=lambda event: self._queue_wild_event({'unified_wild_progress': event}),
                owner_sink=self._set_wild_test_owner, max_encounters=None,
                timing_context=startup_timing, catch_config=segment_catch_config)
        from .wild_horde_runner import run_unified_wild_hunt
        return run_unified_wild_hunt(
            root=Path(__file__).resolve().parent/'captures'/'wild_horde',
            route=plan['direction'], sprint=plan['sprint'],
            speed_target=plan.get('speed_target', 'Unchanged — existing speed (legacy working hunt)'),
            stop=self.wild_test_stop.is_set,
            progress=lambda event: self._queue_wild_event({'unified_wild_progress': event}),
            owner_sink=self._set_wild_test_owner, max_encounters=None,
            timing_context=startup_timing, catch_config=segment_catch_config)

    def _create_pre_catch_save_state(self, plan, report, lifecycle, *, require_shiny):
        """Checkpoint a verified target before a possible catch handoff."""
        from .shiny_autocatch_handoff import extract_verified_single_target
        target,reason=extract_verified_single_target(report,require_shiny=require_shiny)
        if target is None:
            lifecycle.stop(reason,report_status=(report.get('result') or {}).get('status'))
            return None
        config=plan.get('catch_config')
        if not bool(getattr(config,'create_pre_catch_state',False)):
            lifecycle.mark('PRE_CATCH_SAVE_STATE_DISABLED',target=dict(target))
            return target
        owner_lock=getattr(self,'wild_test_owner_lock',None)
        owner=getattr(self,'wild_test_owner',None)
        if owner_lock is not None:
            with owner_lock:
                owner=self.wild_test_owner
        if owner is not None:
            lifecycle.stop('WILD_GDB_OWNER_NOT_RELEASED')
            return None
        try:
            from .azahar_save_state_hotkey import AzaharSaveStateHotkey
            checkpoint=AzaharSaveStateHotkey(stop=self.wild_test_stop.is_set).create()
        except Exception as exc:
            lifecycle.stop('PRE_CATCH_SAVE_STATE_FAILED',detail=str(exc),target=dict(target))
            return None
        lifecycle.mark('PRE_CATCH_SAVE_STATE_SHORTCUT_DELIVERED',
                       target=dict(target),checkpoint=dict(checkpoint))
        return target

    def _run_verified_shiny_handoff(self, plan, report, lifecycle, *, target=None):
        """Invoke the existing guarded catch worker after Wild ownership ends.

        The Wild runner has already released its movement controller and closed
        its GDB owner when it returns this report.  This method deliberately
        does not set ``wild_test_stop``: that is a user STOP signal and would
        cancel the catch before its fresh identity check.
        """
        handoff = dict(plan.get('auto_catch_handoff') or {})
        if target is None:
            target=self._create_pre_catch_save_state(
                plan,report,lifecycle,
                require_shiny=(report.get('result') or {}).get('status') == 'SHINY_FOUND')
            if target is None:
                return None
        with self.wild_test_owner_lock:
            owner = self.wild_test_owner
        if owner is not None:
            lifecycle.stop('WILD_GDB_OWNER_NOT_RELEASED')
            return None
        if self.wild_test_stop.is_set():
            lifecycle.stop('USER_STOPPED_BEFORE_AUTO_CATCH')
            return None
        lifecycle.mark('WILD_OWNER_RELEASED', owner=None,
                       detail='Wild movement/controller and observation owner closed before Auto Catch')
        lifecycle.begin_handoff(target)
        # The normal CATCH ALL worker is reused as-is.  The immutable target
        # changes only its pre-input identity gate and choice of configured
        # ball; all guarded navigation/outcome/post-capture behavior remains
        # in that worker.
        prior_options=getattr(self, '_autocatch_run_options', None)
        self._autocatch_run_options={
            'catch_all': True,
            'retry_verified_breakouts': True,
            'max_throws': int(handoff.get('max_throws', 2)),
            'ball_priority': tuple(handoff.get('ball_priority') or ()),
            'verified_shiny_handoff_target': dict(target),
            'source_mode': handoff.get('source_mode'),
        }
        lifecycle.catch_started()
        try:
            catch_result=self._legacy_autocatch_test_worker(publish_result=False)
        finally:
            self._autocatch_run_options=prior_options
        if self.wild_test_stop.is_set():
            lifecycle.stop('USER_STOPPED_DURING_AUTO_CATCH', catch_result=catch_result)
            return None
        if lifecycle.catch_complete(catch_result or {}):
            # Discovery was written by the Wild tracker exactly once. Mark
            # that same immutable event as caught only after the catch worker
            # completed its Field gate; never create another shiny row.
            cycle=((report.get('result') or {}).get('last_cycle') or {})
            decision=cycle.get('five_slot_decision') if isinstance(cycle,dict) else {}
            event_ids=[row.get('event_id') for row in (decision.get('new_shiny_events') or ())
                       if isinstance(row,dict) and isinstance(row.get('event_id'),str)] if isinstance(decision,dict) else []
            try:
                from .wild_horde_state import HordeHistory
                history=HordeHistory(Path(__file__).resolve().parent/'data'/'wild_horde_shiny_history.json')
                updated=[history.update_catch_status(event_id,'CAUGHT — VERIFIED') for event_id in event_ids]
                lifecycle.events[-1]['history_updates']=[row.get('event_id') for row in updated]
            except (OSError, ValueError, KeyError) as exc:
                lifecycle.stop('SHINY_HISTORY_UPDATE_FAILED', detail=str(exc), catch_result=catch_result)
                return None
            return dict(catch_result)
        return None

    def _run_unified_hunt_with_autocatch_handoff(self, plan):
        """Continue the same Standard/FAST session only after a full catch.

        Each resumed segment deliberately obtains a new Wild observer.  This
        avoids retaining an owner or FAST publication from the preserved shiny
        battle.  The frozen plan, lifecycle history and persistent shiny log
        provide the user-visible continuity.
        """
        from .shiny_autocatch_handoff import ShinyAutoCatchLifecycle
        handoff=dict(plan.get('auto_catch_handoff') or {})
        lifecycle=ShinyAutoCatchLifecycle(str(plan.get('mode')), dict(plan))
        segments=[]; caught=0
        def publish_handoff(report):
            """Persist the GUI handoff result beside the Wild evidence."""
            payload=report.get('shiny_autocatch_handoff')
            capture=report.get('capture_directory')
            if isinstance(payload, dict) and isinstance(capture, str):
                try:
                    (Path(capture)/'unified_handoff_report.json').write_text(
                        json.dumps(payload, indent=2, sort_keys=True)+'\n')
                except OSError:
                    pass
            return report
        while True:
            report=self._run_one_unified_wild_segment(plan)
            # The runner normally publishes owner=None in its finally block.
            # Clear the GUI-side lease once more at this return boundary so a
            # late observer cleanup callback cannot block the save-state and
            # Auto Catch handoff with a stale owner reference.
            self._set_wild_test_owner(None)
            segments.append({
                'run_id':report.get('run_id'), 'capture_directory':report.get('capture_directory'),
                'status':(report.get('result') or {}).get('status'),
                'completed_cycles':(report.get('result') or {}).get('completed_cycles',0),
            })
            status=(report.get('result') or {}).get('status')
            allow_nonshiny_target=bool(handoff.get('catch_every_test')
                                       or handoff.get('iv_target_handoff'))
            eligible_status = ('SHINY_FOUND', 'TARGET_FOUND') if allow_nonshiny_target else ('SHINY_FOUND',)
            target=None
            if status in eligible_status:
                target=self._create_pre_catch_save_state(
                    plan,report,lifecycle,require_shiny=status == 'SHINY_FOUND')
                if target is None:
                    report['shiny_autocatch_handoff']={
                        'enabled':bool(handoff.get('enabled')), 'events':list(lifecycle.events),
                        'segments':segments, 'caught_shinies':caught, 'resumed':False,
                        'stop_reason':lifecycle.events[-1].get('reason') if lifecycle.events else 'PRE_CATCH_SAVE_STATE_FAILED'}
                    return publish_handoff(report)
            if status not in eligible_status or not handoff.get('enabled'):
                report['shiny_autocatch_handoff']={
                    'enabled':bool(handoff.get('enabled')), 'events':list(lifecycle.events),
                    'segments':segments, 'caught_shinies':caught,
                    'resumed':False if status in eligible_status else caught > 0}
                return publish_handoff(report)
            catch_result=self._run_verified_shiny_handoff(plan, report, lifecycle, target=target)
            if catch_result is None:
                report['shiny_autocatch_handoff']={
                    'enabled':True, 'events':list(lifecycle.events), 'segments':segments,
                    'caught_shinies':caught, 'resumed':False,
                    'stop_reason':lifecycle.events[-1].get('reason') if lifecycle.events else 'AUTO_CATCH_STOPPED'}
                return publish_handoff(report)
            caught += 1
            # The old Wild record remains immutable.  A new owner/session is
            # created only after the catch worker reports COMPLETE plus its
            # existing two-positive Field verification.
            self._queue_wild_event({'unified_wild_progress':{
                'stage':'HUNT_RESUMED','caught_shinies':caught,
                'target':dict(lifecycle.target or {}), 'source_mode':plan.get('mode')}})

    def _wild_test_execution_worker(self, plan):
        try:
            if plan.get('mode') in {'FAST_CONTINUOUS_SHINY_HUNT', 'REPEATING_HUNT', 'CONTINUOUS_SHINY_HUNT'}:
                report=self._run_unified_hunt_with_autocatch_handoff(plan)
                self._queue_wild_event({'unified_wild_result': report, 'test_done': True})
                return
            from .wild_speed_adapter import parse_target, run_at_speed, speed_test, persist_encounter_summaries
            root=Path(__file__).resolve().parent/'captures'/'gui_wild_test'
            run_id='gui_'+time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex[:8]
            target=parse_target(plan.get('speed_target','100%'))
            # Explicit presets are intentionally not connected to gameplay
            # until the corresponding manual target and restoration workflow
            # has been confirmed.  Unchanged retains the proven V37.21 path.
            from .speed import UNTHROTTLED
            if target is not None and target != UNTHROTTLED:
                raise RuntimeError('selected speed preset is host-only until its manual target and restoration checks are completed')
            if plan.get('mode') == 'SPEED_TEST':
                result=speed_test(target,cancel=self.wild_test_stop.is_set)
            else:
                startup_timing={'wild_start_requested_monotonic': time.monotonic()}
                prepare = None
                prepared_cleanup = None
                if plan.get('mode') in {'REPEATING_HUNT', 'CONTINUOUS_SHINY_HUNT'}:
                    from .wild_gui_test import prepare_repeating_hunt_session
                    prepare = lambda: prepare_repeating_hunt_session(
                        capture_root=root, run_prefix=run_id, cancel=self.wild_test_stop.is_set,
                        owner_sink=self._set_wild_test_owner, startup_timing=startup_timing,
                        continuous=plan.get('mode') == 'CONTINUOUS_SHINY_HUNT')
                    prepared_cleanup = lambda session: session.close(complete=False)
                result=run_at_speed(
                    target,
                    (lambda session=None: self._run_wild_plan_without_speed(
                        plan, root, run_id, startup_timing, persistent_session=session)),
                    cancel=self.wild_test_stop.is_set, title_id=plan.get('title_id'),
                    timing_context=startup_timing, prepare=prepare,
                    prepared_cleanup=prepared_cleanup)
                persist_encounter_summaries(result,root)
            self._queue_wild_event({'test_result':result,'test_done':True})
        except Exception as exc:
            self._queue_wild_event({'test_error':str(exc),'test_done':True})

    def _wild_startup_worker(self):
        try:
            info,win,session,cursor=self._wild_read_cursor()
            candidate=self._wild_read_candidate(info)
            folder=Path(__file__).resolve().parent/'captures'/'gui_v29';folder.mkdir(parents=True,exist_ok=True)
            screenshot=folder/f'startup_{time.time_ns()}.png'; self._screenshot(screenshot)
            command='UNKNOWN'
            if cursor is not ACTION_UNKNOWN: command=('FIGHT','BAG','POKÉMON','RUN')[cursor.index]
            text=(f"Startup diagnostic: game {info.get('game','?')} {info.get('version','?')} / {info.get('profile','?')} | "
                  f"battle state UNKNOWN (no independently verified lifecycle observer) | cursor {command} | "
                  "opponents/slot count UNKNOWN; PK6 freshness UNKNOWN; grass position UNKNOWN | "
                  "Prerequisite: current-enemy ownership, battle lifecycle and grass-position observers remain unverified | "
                  f"screenshot {screenshot}")
            self.wild_diag_queue.put({'startup':text,'screenshot':screenshot,'cursor':cursor,'candidate':candidate,
                                      'status':f"LIVE — {info.get('game','?')} {info.get('version','?')} | Azahar focus confirmed"})
        except Exception as exc:self.wild_diag_queue.put({'startup':'UNKNOWN — '+str(exc)})
        finally:self.wild_diag_worker=None

    def _wild_read_candidate(self, info):
        """Read the profile's resident wild candidate for diagnostics only.

        A decoded record is deliberately labelled a candidate: this address is
        known to persist after battle exit and has no current-encounter owner
        or lifecycle proof.
        """
        return getattr(self,'_wild_candidate_last',
                       {'status':'UNKNOWN','text':'candidate read unavailable: no shared GDB sample'})

    def _wild_refresh_worker(self):
        try:
            info,win,session,cursor=self._wild_read_cursor()
            folder=Path(__file__).resolve().parent/'captures'/'gui_v26';folder.mkdir(parents=True,exist_ok=True)
            screenshot=folder/f'gui_refresh_{time.time_ns()}.png'; self._screenshot(screenshot)
            self.wild_diag_queue.put({'status':f"LIVE — {info.get('game','?')} {info.get('version','?')} | Azahar focus confirmed",'cursor':cursor,'screenshot':screenshot})
        except Exception as exc:self.wild_diag_queue.put({'error':str(exc)})
        finally:self.wild_diag_worker=None

    def wild_direction_test(self,button):
        if not self.wild_screen_confirmed.get():
            self.wild_diag_result.set('REFUSED — inspect and confirm the current battle-menu screenshot first');return
        if self.wild_diag_worker and self.wild_diag_worker.is_alive():return
        self.wild_screen_confirmed.set(False)
        self.wild_diag_stop.clear(); self.wild_diag_result.set('CHECKING — screenshot and cursor baseline before input')
        self.wild_diag_worker=threading.Thread(target=self._wild_direction_worker,args=(button,),daemon=True);self.wild_diag_worker.start();self.update_wild_diag_controls()

    def _wild_direction_worker(self,button):
        from pathlib import Path
        folder=Path(__file__).resolve().parent/'captures'/'gui_v26';folder.mkdir(parents=True,exist_ok=True)
        try:
            _,_,_,pre=self._wild_read_cursor()
            before=folder/f'before_{button.lower()}_{time.time_ns()}.png'; self._screenshot(before)
            if pre==ACTION_UNKNOWN:raise RuntimeError('cursor baseline UNKNOWN')
            expected={'DOWN':0,'UP':1}[button]
            if pre.index!=expected:raise RuntimeError(f'unexpected baseline command index {pre.index}; expected {expected}')
            with KeyboardController(stop=self.wild_diag_stop.is_set) as ctl:
                event=ctl.press(button,hold=.1,abort=self.wild_diag_stop.is_set)
            after=folder/f'after_{button.lower()}_{time.time_ns()}.png'; self._screenshot(after)
            _,_,_,post=self._wild_read_cursor()
            self.wild_diag_queue.put({'status':'INPUT COMPLETE — controls released; inspect the new screenshot before any next action','cursor':post,'screenshot':after,
                'result':{'button':button,'before':pre.index,'after':getattr(post,'index',None),'event':event,'before_screenshot':str(before),'after_screenshot':str(after)}})
        except Exception as exc:self.wild_diag_queue.put({'error':str(exc),'result':{'button':button,'after_screenshot':str(locals().get('after',''))}})
        finally:self.wild_diag_worker=None

    def view_wild_screenshot(self):
        path=self.wild_diag_screenshot.get().replace('Fresh screenshot: ','').strip()
        if path and Path(path).exists(): subprocess.Popen(['xdg-open',path],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

    @staticmethod
    def calibration_text(stats):
        count=stats.get('sample_count',0);minimum=stats.get('minimum');maximum=stats.get('maximum')
        observed='none' if minimum is None else f'+{minimum}' if minimum==maximum else f'+{minimum}..+{maximum}'
        return (f"Calibration: {stats.get('status','NOT CALIBRATED')} | Samples: {count} | "
                f"Observed range: {observed} advances | Manual diagnostic history; automatic calibration uses its own scoped epoch")

    @staticmethod
    def automatic_rng_text(data):
        intrinsic=data.get('intrinsic') or {};execution=data.get('execution') or {}
        predicted=data.get('predicted') or {}
        predicted_ivs=predicted.get('ivs') or {}
        iv_text='/'.join(str(predicted_ivs.get(k,'?')) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed')) if predicted_ivs else 'n/a'
        perfect=predicted.get('perfect_iv_count','?')
        derived=intrinsic.get('selected_intrinsic_delay') if intrinsic.get('targetable') else 'not derived'
        sample_count=intrinsic.get('sample_count',0)
        sample_limit=data.get('maximum_calibration_attempts',2)
        fast_used=data.get('fast_approach_used',False)
        fast_allowed=data.get('fast_approach_allowed')
        fast_label=('ACTIVE/USED' if fast_used else
                    'disabled by encounter policy' if fast_allowed is False else 'not needed')
        fast=(f"Fast approach: {fast_label} | "
              f"Target remaining: {data.get('target_remaining','?')} advances | "
              f"Return to 100% at: {data.get('fast_exit_threshold',5000):,} | "
              f"Largest fast gap: {data.get('largest_fast_observed_gap',0)}\n")
        return (f"Calibration: FRESH {sample_count}/{sample_limit} | Model: {intrinsic.get('status','NO_DATA')} | Status: {data.get('status','NO_DATA')}\n"
                f"Targetability: {intrinsic.get('targetability','NOT ASSESSED')} | Shared reference live verified: {data.get('reference_live_verified',False)} | Reconstruction: {intrinsic.get('model_reconstruction','NOT ASSESSED')}\n"
                f"Modal intrinsic: {derived} | Range: {intrinsic.get('minimum')}..{intrinsic.get('maximum')} | "
                f"Execution bias: {execution.get('estimate','AUTO')} ({execution.get('sample_count',0)} samples)\n"
                f"{fast}"
                f"Target attempt: {data.get('target_attempt',0)}/{data.get('maximum_target_attempts','?')} | "
                f"Trigger remaining: {data.get('trigger_remaining',data.get('remaining_advances','?'))} | "
                f"Target EC: {data.get('target_advance','?')} | Planned A: {data.get('planned_trigger','?')}\n"
                f"Trigger state: {data.get('trigger_state','TRACKING')} | "
                f"Target EC remaining: {data.get('target_remaining','?')} | Last error: {data.get('advance_error','?')} | "
                f"Perfect IV requirement: {data.get('perfect_iv_requirement', '?')} | "
                f"Predicted IVs: {iv_text} | Perfect IVs: {perfect} | "
                f"Target qualifies: {'YES' if predicted else '?'}")

    def reset_auto_rng_display(self):
        self.auto_rng_status.set('Calibration: FRESH 0/2 | Status: CALIBRATING\n'
            'Historical evidence is preserved for diagnostics and ignored by the active hunt.')

    def toggle_advanced(self):
        if self.advanced_visible.get():self.advanced_frame.pack(fill='x',pady=8)
        else:self.advanced_frame.pack_forget()

    def start_shiny(self,mode):
        self.hunt_method.set('Soft Reset');self.start_hunt(mode)

    def start_rng(self,mode):
        self.hunt_method.set('RNG Manipulation');self.start_hunt(mode)

    def start_shiny_hunt(self):self.start_shiny('hunt')

    def start_rng_hunt(self):
        self.force_fresh_calibration.set(False)
        # Clear stale historical/displayed values before the worker starts.
        self.reset_auto_rng_display()
        self.start_rng('rng_start')

    def refresh_identity(self):
        try:
            info=self.detect_status();self.active_info=info
            self.identity.set(f"Pokémon {info.get('game','?')} | {info.get('version','?')} | {info.get('profile') or 'No verified profile'}")
            t=info.get('trainer')
            if t:
                self.trainer.set(f"{t['name']} | TID {t['tid']} | SID {t['sid']} | TSV {t['tsv']}")
            elif info.get('game') in ('Omega Ruby', 'Alpha Sapphire'):
                self.trainer.set('Trainer: reading TID/SID from AS/OR RAM…')
                self._refresh_oras_trainer()
            else:
                self.trainer.set('Trainer: not available for this profile')
            self.update_game_tabs(info.get('profile') or info.get('game'), info.get('game'))
        except Exception as exc:
            self.update_game_tabs(None)
            self.identity.set('No verified game detected — '+str(exc))
            self.hunt_help.set(str(exc))
        self.update_hunt_controls()

    def _refresh_oras_trainer(self):
        """Read the bounded ORAS trainer record without sending input."""
        if self._oras_trainer_refresh_active or (self.oras_capture_worker and self.oras_capture_worker.is_alive()):
            return
        self._oras_trainer_refresh_active=True
        def worker():
            result=None
            try:
                from .oras_wild import ORAS_CANDIDATE_ADDRESSES
                from .rsp import GDB
                with GDB() as gdb:
                    gdb.select()
                    raw=gdb.read(ORAS_CANDIDATE_ADDRESSES['trainer_tid_sid'],4)
                    from .oras_wild_profile import verify_as_wild_identity
                    from .oras_ball_position import read_live_snapshot
                    identity = verify_as_wild_identity(gdb.read, self.active_info, include_battle=False)
                    stock = (read_live_snapshot(gdb.read) if identity['status'] ==
                             'ORAS_WILD_IDENTITY_VERIFIED' else {})
                    self._oras_publish_ball_inventory(stock)
                tid=int.from_bytes(raw[:2],'little'); sid=int.from_bytes(raw[2:4],'little')
                result=f'TID {tid} | SID {sid} | TSV {(tid ^ sid) >> 4}'
            except Exception as exc:
                result='Trainer: AS/OR TID/SID unavailable — '+str(exc)
                self._oras_publish_ball_inventory({})
            def apply():
                self._oras_trainer_refresh_active=False
                self.trainer.set(result)
            try: self.root.after(0,apply)
            except tk.TclError: self._oras_trainer_refresh_active=False
        threading.Thread(target=worker,daemon=True).start()

    def update_game_tabs(self, profile, game=None):
        """Expose only the tab family matching the detected game.

        A title ID is enough to identify which game's research page to show,
        but it is not enough to authorize RAM reads or gameplay.  ORAS and
        Alola therefore show their own clearly marked, disabled research tabs
        until their profiles are independently verified.
        """
        # X 1.0 has a verified XY profile for the existing Starter/Wild
        # tooling.  Breeding remains gated by its own 1.5 checks.
        xy_ready = profile in ('X', 'Y', 'XY_X_1.0', 'XY_X_1.5', 'XY_Y_1.5')
        def game_key(value):
            if value in self._game_tab_ids:
                return value
            if isinstance(value, str):
                for name in self._game_tab_ids:
                    if value.startswith(name.replace(' ', '_') + '_') or value.startswith(name + '_'):
                        return name
                # Detection profiles may use compact title/profile names
                # (for example ORAS_AS_UPDATE_7280) rather than the GUI's
                # human-readable game label.  Map those verified prefixes
                # to the matching game family without exposing XY tabs.
                upper = value.upper()
                if upper.startswith(('ORAS_AS', 'AS_')):
                    return 'Alpha Sapphire'
                if upper.startswith(('ORAS_OR', 'OR_')):
                    return 'Omega Ruby'
                if upper.startswith(('USUM_US', 'US_')):
                    return 'Ultra Sun'
                if upper.startswith(('USUM_UM', 'UM_')):
                    return 'Ultra Moon'
            return None
        detected_game=game_key(profile) or game_key(game)
        tabs = self.main_tabs
        visibility = {tab_id: xy_ready for tab_id in self._xy_tab_ids}
        for game, tab_ids in self._game_tab_ids.items():
            for tab_id in tab_ids:
                visibility[tab_id] = visibility.get(tab_id, False) or game == detected_game
        if detected_game in ('Omega Ruby', 'Alpha Sapphire'):
            if hasattr(self, 'oras_page_title'):
                self.oras_page_title.set(f'{detected_game} Wild Hunt')
                self.oras_profile_description.set(
                    'Alpha Sapphire live-tested route; runtime state checks remain required.'
                    if detected_game == 'Alpha Sapphire' else
                    'Omega Ruby update 7280: shared route ported and offline-tested; first live test pending.')
                tabs.tab(self._game_tab_ids[detected_game][1], text=f'{detected_game} Wild Hunt')
        for tab_id, visible_state in visibility.items():
            # ttk Notebook supports a real hidden tab state; unlike hide/add
            # this keeps the tab identity stable across repeated refreshes.
            try:
                tabs.tab(tab_id, state='normal' if visible_state else 'hidden')
            except tk.TclError:
                # Older Tk builds may not expose the hidden state.  Preserve
                # the same behavior with the portable hide/add fallback.
                visible = set(str(tab) for tab in tabs.tabs())
                if visible_state and tab_id not in visible:
                    tabs.add(tab_id)
                elif not visible_state and tab_id in visible:
                    tabs.hide(tab_id)
        if xy_ready:
            tabs.select(self._xy_tab_ids[1])
        elif detected_game:
            tabs.select(self._game_tab_ids[detected_game][0])

    def _build_unverified_game_tab(self, parent, family, feature):
        """Render a safe per-game research page with no gameplay controls."""
        if feature == 'Wild Hunt' and family in ('Omega Ruby', 'Alpha Sapphire'):
            self._build_unverified_oras_wild_tab(parent, family)
            return
        ttk.Label(parent, text=f'{family} {feature}', font=('', 16, 'bold')).pack(anchor='w', pady=(4, 10))
        status=ttk.LabelFrame(parent, text='Profile status', padding=10)
        status.pack(fill='x', pady=4)
        ttk.Label(status, text='PROFILE NOT VERIFIED', foreground='#a00000',
                  font=('', 11, 'bold')).pack(anchor='w')
        ttk.Label(status, text=(
            f'{family} {feature} is detected as a separate game page, but its '
            'RAM profile and readers are not verified yet. XY addresses and '
            'gameplay controls are intentionally unavailable.'),
            wraplength=760, justify='left').pack(anchor='w', pady=(5, 0))
        ttk.Label(parent, text='Research only — no gameplay input will be sent.',
                  foreground='#555').pack(anchor='w', pady=(12, 0))

    def _build_unverified_oras_wild_tab(self, parent, game):
        """Show the Wild layout with the verified supervised ORAS route.

        The controls intentionally mirror the XY Wild page so settings and
        operator expectations stay consistent.  They are local variables and
        are not connected to the XY worker until an AS/OR profile passes live
        PID/EC and trainer TID/SID validation.
        """
        self.oras_page_title = tk.StringVar(value=f'{game} Wild Hunt')
        ttk.Label(parent, textvariable=self.oras_page_title, font=('', 16, 'bold')).pack(anchor='w', pady=(4, 8))
        # The AS update, trainer source, wild record, battle ActionSelect,
        # ball order and two-A consumption path are live verified.  The
        # button below intentionally runs one guarded single encounter;
        # hordes and unknown post-capture dialogue remain fail-closed.
        ttk.Label(parent, text='ORAS Wild Hunt — runtime profile validation required',
                  foreground='#176b2c', font=('', 11, 'bold')).pack(anchor='w')
        identity = ttk.LabelFrame(parent, text='Encounter settings', padding=10)
        identity.pack(fill='x', pady=6)
        self.oras_profile_description = tk.StringVar(value='Checking current ORAS game profile')
        ttk.Label(identity, textvariable=self.oras_profile_description,
                  wraplength=820).pack(anchor='w', pady=(0, 6))
        battle_status = tk.StringVar(value='Battle state: automatic during hunt')
        ttk.Label(identity, textvariable=battle_status).pack(anchor='w')
        def refresh_battle_state():
            battle_status.set('Battle state: reading…')
            def worker():
                result = None
                try:
                    from .control import window
                    from .rsp import GDB
                    from .oras_wild import read_verified_as_battle_snapshot
                    window(focus=True, all_azahar=True)
                    with GDB() as gdb:
                        gdb.select()
                        result = read_verified_as_battle_snapshot(gdb.read)
                except Exception as exc:
                    result = {'status': 'ERROR', 'reason': str(exc)}
                def apply():
                    if result.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                        valid = result.get('candidate', {}).get('slots', [])
                        rows = [s for s in valid if s.get('checksum_valid')]
                        details = ', '.join(
                            f"slot {s['slot']} species {s.get('decoded', {}).get('species')} "
                            f"PID {int(s.get('decoded', {}).get('pid', 0)):08X} "
                            f"EC {int(s.get('decoded', {}).get('ec', 0)):08X}"
                            for s in rows)
                        battle_status.set(
                            f"Battle state: VERIFIED — ActionSelect "
                            f"{result['action_select'].get('selected_index')} "
                            f"(FIGHT 0 / BAG 1 / POKÉMON 2 / RUN 3); {details}")
                    else:
                        battle_status.set(f"Battle state: {result.get('status')} — {result.get('reason', '')}")
                try: self.root.after(0, apply)
                except tk.TclError: pass
            threading.Thread(target=worker, daemon=True).start()
        self.oras_ball_status = tk.StringVar(value='Ball stock: waiting for verified inventory')
        ttk.Label(identity, textvariable=self.oras_ball_status, wraplength=650).pack(anchor='w')
        from .ball_priority import normalize_enabled, normalize_order
        from .encounter_catching import ORAS_BALLS
        saved = self._load_wild_settings()
        legacy_oras = saved.get('oras_ball_priority', saved.get('ball_priority',
                                        ('Quick Ball', 'Ultra Ball', 'Great Ball', 'Poké Ball')))
        self.oras_ball_order = list(normalize_order(saved.get('oras_ball_order', legacy_oras), game='ORAS'))
        self.oras_ball_enabled = {
            name: tk.BooleanVar(value=value) for name, value in
            normalize_enabled(saved.get('oras_ball_enabled'), self.oras_ball_order,
                              legacy_priority=legacy_oras).items()}
        self.oras_ball_quantities = {}
        self.oras_ball_used = {}
        self.oras_quick_first = tk.BooleanVar(value=bool(saved.get('oras_quick_first',
                                                                     saved.get('prefer_quick_ball_first_turn', True))))
        self.oras_allow_master = tk.BooleanVar(value=bool(saved.get('oras_allow_master',
                                                                    saved.get('allow_master_ball', False))))
        self.oras_auto_catch=tk.BooleanVar(value=bool(saved.get("oras_auto_catch", True)))
        self.oras_catch_every=tk.BooleanVar(value=bool(saved.get("oras_catch_every", False)))
        self.oras_iv_enabled=tk.BooleanVar(value=False)
        self.oras_total_enabled=tk.BooleanVar(value=False)
        self.oras_iv_min=tk.StringVar(value='31')
        self.oras_total_min=tk.StringVar(value='180')
        ttk.Checkbutton(identity, text='Auto Catch selected targets (Singles only)',
                        variable=self.oras_auto_catch).pack(anchor='w', pady=(3, 0))
        ttk.Checkbutton(identity, text='Catch Every Encounter',
                        variable=self.oras_catch_every).pack(anchor='w', pady=(3, 0))
        for variable in (self.oras_auto_catch, self.oras_catch_every):
            variable.trace_add('write', lambda *_: self._persist_oras_target_settings())
        iv_row=ttk.Frame(identity); iv_row.pack(anchor='w', pady=(3, 0))
        ttk.Checkbutton(iv_row, text='Minimum IV per stat:', variable=self.oras_iv_enabled).pack(side='left')
        ttk.Entry(iv_row, textvariable=self.oras_iv_min, width=5).pack(side='left', padx=5)
        total_row=ttk.Frame(identity); total_row.pack(anchor='w', pady=(3, 0))
        ttk.Checkbutton(total_row, text='Minimum total IV:', variable=self.oras_total_enabled).pack(side='left')
        ttk.Entry(total_row, textvariable=self.oras_total_min, width=5).pack(side='left', padx=5)
        balls=ttk.LabelFrame(identity, text='Poké Ball priority', padding=6);balls.pack(fill='x', pady=(7, 0))
        ttk.Label(balls, text='Use     Priority / Ball                       Order').pack(anchor='w')
        self.oras_ball_priority_rows = ttk.Frame(balls); self.oras_ball_priority_rows.pack(anchor='w', pady=(2, 0))
        self._refresh_oras_ball_priority_rows()
        ttk.Checkbutton(identity, text='Use Quick Ball on first turn when available',
                        variable=self.oras_quick_first,
                        command=self._persist_oras_ball_settings).pack(anchor='w', pady=(4, 0))
        ttk.Checkbutton(identity, text='Allow Master Ball', variable=self.oras_allow_master,
                        command=self._persist_oras_ball_settings).pack(anchor='w')
        for variable in self.oras_ball_enabled.values():
            variable.trace_add('write', lambda *_: (self._refresh_oras_ball_priority_rows(),
                                                     self._persist_oras_ball_settings()))
        movement=ttk.LabelFrame(identity, text='Wild Hunt movement', padding=6);movement.pack(fill='x', pady=(8, 0))
        from .wild_movement import DIRECTIONS
        self.oras_sprint=tk.BooleanVar(value=True)
        # ORAS breeding/wild testing starts with the short horizontal lane
        # and the proven accelerated input profile.  These are GUI defaults
        # only; the operator can still choose another route or Normal speed.
        self.oras_direction=tk.StringVar(value='Horizontal — 1 Left → 1 Right')
        self.oras_speed=tk.StringVar(value='Unthrottled (Experimental)')
        ttk.Checkbutton(movement, text='Sprint while hunting', variable=self.oras_sprint).pack(anchor='w')
        direction_row=ttk.Frame(movement); direction_row.pack(fill='x', pady=(3, 0))
        ttk.Label(direction_row, text='Direction').pack(side='left')
        ttk.Combobox(direction_row, textvariable=self.oras_direction,
                     values=DIRECTIONS, state='readonly', width=58).pack(side='left', padx=6)
        speed_row=ttk.Frame(movement); speed_row.pack(fill='x', pady=(3, 0))
        ttk.Label(speed_row, text='Speed').pack(side='left')
        ttk.Combobox(speed_row, textvariable=self.oras_speed,
                     values=('Normal', 'Unthrottled (Experimental)'),
                     state='readonly', width=27).pack(side='left', padx=6)
        ttk.Label(movement, text='The hunt starts in the overworld, repeats the selected pulses, and stops only on a verified battle or STOP.').pack(anchor='w', pady=(4, 0))
        actions=ttk.Frame(parent);actions.pack(fill='x', pady=10)
        self.oras_start_button = ttk.Button(
            actions, text='SHINY HUNT START', command=self.start_oras_wild,
            state='normal')
        self.oras_start_button.pack(side='left')
        self.oras_stop_button = ttk.Button(
            actions, text='STOP', command=self.stop_oras_supervised_capture,
            state='normal')
        self.oras_stop_button.pack(side='left', padx=8)
        oras_status=tk.StringVar(value='ORAS status: ready for a supervised single encounter')
        self.oras_status=oras_status
        ttk.Label(parent, textvariable=oras_status, foreground='#555', wraplength=820).pack(anchor='w', pady=(4, 0))
        self.oras_error_detail = tk.StringVar(value='')
        ttk.Label(parent, textvariable=self.oras_error_detail, foreground='#a00000',
                  wraplength=820, justify='left').pack(anchor='w', pady=(2, 0))
        ttk.Label(parent, text='Horde encounters stop safely for manual handling. Nickname prompts remain supervised until an ORAS dialogue reader is verified.',
                  foreground='#555', wraplength=820).pack(anchor='w', pady=(4, 0))

        self._build_oras_discoveries(parent)

    def _build_oras_discoveries(self, parent):
        from .oras_hunt_stats import HuntStats
        self.oras_stats = HuntStats(Path(__file__).resolve().parent/'data'/'oras_discoveries.json')
        self.oras_rate = tk.StringVar(value='Pokémon seen: 0 | Pokémon/hour: — | Shinies found: 0 | Shiny rate: 0/0 encounters (—)')
        ttk.Label(parent, textvariable=self.oras_rate, wraplength=650).pack(anchor='w', pady=4)
        box = ttk.LabelFrame(parent, text='MATCHING POKÉMON FOUND', padding=8)
        box.pack(fill='both', expand=True, pady=8)
        columns=('found','pokemon','ivs','shiny_value','ability','nature','reason','status')
        self.oras_found_tree=ttk.Treeview(box, columns=columns, show='headings', height=7)
        for column,title,width in (('found','Date',82),('pokemon','Pokémon',120),
                ('ivs','IVs (HP/Atk/Def/SpA/SpD/Spe)',190),('shiny_value','Shiny value',86),
                ('ability','Ability',125),('nature','Nature',86),('reason','Match',85),('status','Status',145)):
            self.oras_found_tree.heading(column,text=title)
            self.oras_found_tree.column(column,width=width,stretch=column in ('pokemon','ivs','status'))
        self.oras_found_tree.grid(row=0,column=0,sticky='nsew')
        vertical=ttk.Scrollbar(box,orient='vertical',command=self.oras_found_tree.yview)
        horizontal=ttk.Scrollbar(box,orient='horizontal',command=self.oras_found_tree.xview)
        self.oras_found_tree.configure(yscrollcommand=vertical.set,xscrollcommand=horizontal.set)
        vertical.grid(row=0,column=1,sticky='ns');horizontal.grid(row=1,column=0,sticky='ew')
        box.columnconfigure(0,weight=1);box.rowconfigure(0,weight=1)
        self._oras_history_rendered=None
        self._refresh_oras_discoveries()

    def _refresh_oras_discoveries(self):
        from .oras_hunt_stats import history_date
        snapshot=self.oras_stats.snapshot()
        rate=snapshot['rate']
        self.oras_rate.set(f"Pokémon seen: {snapshot['seen']} | Pokémon/hour: " +
                           (f'{rate:.1f}' if rate is not None else '—') +
                           f" | Shinies found: {snapshot['shinies']} | Shiny rate: {snapshot['shinies']}/{snapshot['seen']} encounters (" +
                           (f"{snapshot['shiny_rate']:.2%}" if snapshot['shiny_rate'] is not None else '—') + ')')
        events=snapshot['events']
        if events != self._oras_history_rendered:
            self._oras_history_rendered=events
            tree=self.oras_found_tree
            for item in tree.get_children():tree.delete(item)
            for event in events:
                p=event['pokemon'];ivs=p.get('ivs') or {}
                tree.insert('', 'end', values=(history_date(event['found_at']),
                    species_name(p.get('species')),
                    '/'.join(str(ivs.get(k,'?')) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed')),
                    p.get('shiny_xor','Unknown'),ability_name(p.get('ability_id')),p.get('nature','Unknown'),
                    event['reason'],event['status']))
        self.root.after(1000,self._refresh_oras_discoveries)

    def _oras_record_encounter(self, gdb, encounter):
        stats=getattr(self,'oras_stats',None)
        if stats is None:return
        from .oras_hunt_policy import should_catch
        matched=should_catch(shiny=encounter.get('player_shiny'),auto_catch=True,catch_every=False,
            ivs=encounter['decoded'].get('ivs'),
            minimum_iv=int(self.oras_iv_min.get()) if self.oras_iv_enabled.get() else None,
            minimum_total=int(self.oras_total_min.get()) if self.oras_total_enabled.get() else None)
        pokemon=dict(encounter['decoded'],shiny_xor=encounter.get('player_shiny_xor'))
        if matched:
            from .pokemon import decode,decode_ability_id
            raw=gdb.read(int(encounter['address'],16),232)
            fresh=decode(raw)
            if all(fresh[k]==pokemon[k] for k in ('species','pid','ec')):
                pokemon['ability_id']=decode_ability_id(raw)
        stats.encounter(pokemon,matched,'SHINY' if encounter.get('player_shiny') else 'IV')

    def start_oras_supervised_capture(self):
        """Run one guarded ORAS single-encounter capture from the GUI."""
        if self.oras_capture_worker and self.oras_capture_worker.is_alive():
            self.oras_status.set('ORAS status: capture already running'); return
        self.oras_capture_stop.clear()
        if hasattr(self, 'oras_start_button'):
            self.oras_start_button.state(['disabled'])
        self.oras_status.set('ORAS status: preflighting battle, target and inventory…')
        self.oras_capture_worker=threading.Thread(target=self._oras_supervised_capture_worker, daemon=True)
        self.oras_capture_worker.start()

    def stop_oras_supervised_capture(self):
        self.oras_capture_stop.set()
        self.oras_status.set('ORAS status: STOP requested')

    def start_oras_wild(self):
        """Start the real ORAS overworld -> battle -> catch/run worker."""
        if self.oras_capture_worker and self.oras_capture_worker.is_alive():
            self.oras_status.set('ORAS status: hunt already running')
            return
        # Dashboard startup may still be finishing its one-shot ORAS
        # trainer read.  Do not create a second GDB owner in that window;
        # defer the same callback until the read-only refresh has released
        # the listener.
        if self._oras_trainer_refresh_active:
            self.oras_status.set('ORAS status: waiting for trainer read to release GDB')
            self.root.after(250, self.start_oras_wild)
            return
        from .wild_movement import pattern
        try:
            route = pattern(self.oras_direction.get())
            pulses = len(route) // 2
        except ValueError as exc:
            self._oras_record_error('ORAS_ROUTE_INVALID', exc)
            self.oras_status.set('ORAS status: STOPPED — ' + str(exc))
            return
        self.oras_capture_stop.clear()
        self._oras_begin_capture_ledger()
        self.oras_ball_used = {}
        self.oras_ball_quantities = {}
        self._refresh_oras_ball_priority_rows()
        if hasattr(self, "oras_stats"): self.oras_stats.start()
        self.oras_start_button.state(['disabled'])
        self.oras_status.set('ORAS status: starting in overworld — walking')
        self.oras_capture_worker = threading.Thread(
            target=self._oras_wild_worker, args=(pulses,), daemon=True)
        self.oras_capture_worker.start()

    def _oras_begin_capture_ledger(self):
        """Start a durable per-run ledger of verified captures."""
        import datetime
        root = (Path(__file__).resolve().parents[1] if Path(__file__).parent.name in ('tests', 'research') else Path(__file__).resolve().parent) / 'captures/oras_runtime_errors'
        try:
            root.mkdir(parents=True, exist_ok=True)
            self._oras_ledger_path = root / 'capture_success_history.jsonl'
            stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self._oras_ledger_path.write_text(json.dumps({'event': 'RUN_STARTED', 'timestamp': stamp}) + '\n')
        except Exception:
            self._oras_ledger_path = None

    def _oras_record_capture_success(self, result):
        if hasattr(self, 'oras_stats'):
            self.oras_stats.caught(result.get('target') or result.get('capture_evidence', {}).get('target', {}))
        import datetime
        path = getattr(self, '_oras_ledger_path', None)
        if path is None:
            return
        try:
            payload = {'event': 'CAPTURE_VERIFIED',
                       'timestamp': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                       'target': result.get('target'),
                       'location': result.get('location')}
            with path.open('a') as fh:
                fh.write(json.dumps(payload, sort_keys=True) + '\n')
        except Exception:
            pass

    def _oras_set_status(self, text):
        try:
            self.root.after(0, lambda: self.oras_status.set('ORAS status: ' + str(text)))
        except tk.TclError:
            pass

    def _oras_record_error(self, code, detail):
        """Persist the latest ORAS error and keep it visible after a reload.

        Errors are diagnostic state, not permission to send another game input.
        In particular, an UNKNOWN/connection/focus error may leave Azahar on an
        arbitrary screen, so the worker must stop and report it rather than
        auto-acknowledging it with Enter.
        """
        import datetime
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat()
        payload = {'timestamp': stamp, 'code': str(code), 'detail': str(detail)}
        try:
            root = (Path(__file__).resolve().parents[1] if Path(__file__).parent.name in ('tests', 'research') else Path(__file__).resolve().parent) / 'captures/oras_runtime_errors'
            root.mkdir(parents=True, exist_ok=True)
            (root / 'latest_error.json').write_text(json.dumps(payload, indent=2) + '\n')
            with (root / 'error_history.jsonl').open('a') as fh:
                fh.write(json.dumps(payload, sort_keys=True) + '\n')
        except Exception:
            pass
        # Give the operator a desktop notification while they are away.  This
        # is deliberately notification-only: it never sends Enter or any
        # other input to Azahar after an unknown state.
        try:
            subprocess.Popen([
                'notify-send', '--urgency=critical', 'Pokémon 3DS ORAS stopped',
                f'{code}: {detail}'
            ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        try:
            self.root.after(0, lambda: self.oras_error_detail.set(
                'Last ORAS error: ' + str(code) + (' — ' + str(detail) if detail else '')))
        except tk.TclError:
            pass

    def _oras_wild_worker(self, pulses):
        """Bounded-state ORAS Wild loop; no input is sent from a battle state."""
        speed_session = None
        try:
            from .control import KeyboardController, window
            from .rsp import GDB
            from .oras_wild import (read_as_runtime_state, read_verified_as_battle_snapshot,
                                    read_oras_party_snapshot, read_oras_pc_snapshot,
                                    verify_oras_capture,
                                    read_as_fainted_menu_candidate,
                                    read_as_replacement_selection_candidate,
                                    read_as_postcapture_candidate,
                                    read_as_registration_candidate)
            from .oras_position import read_position
            from .oras_ball_position import (read_live_snapshot, ORASPocketCursor,
                                             ORASBallPocketNavigator)
            from .oras_ball_position import ORASBallPosition
            from .speed import UnthrottledShortcutSession
            window(focus=True, all_azahar=True)
            # Azahar briefly tears down and recreates its read-only GDB
            # listener when a prior observation owner disconnects.  A single
            # refused socket must not turn into a hunt failure; retry the
            # connection before any gameplay input is considered.  We still
            # fail closed if the listener does not return.
            gdb = None
            last_gdb_error = None
            # After an F6 restore Azahar can take several seconds to
            # recreate its debug listener.  Keep retrying before declaring a
            # transport failure, while still failing closed and sending no
            # gameplay input if it never returns.
            for _ in range(30):
                try:
                    gdb = GDB()
                    break
                except OSError as exc:
                    last_gdb_error = exc
                    time.sleep(.5)
            if gdb is None:
                raise RuntimeError('GDB_CONNECT_RETRY_EXHAUSTED: ' + str(last_gdb_error))
            with gdb:
                gdb.select()
                from .oras_wild_profile import verify_as_wild_identity
                run_identity = self.detect_status()
                identity_gate = verify_as_wild_identity(gdb.read, run_identity, include_battle=False)
                if identity_gate.get('status') != 'ORAS_WILD_IDENTITY_VERIFIED':
                    raise RuntimeError('GAME_IDENTITY_INVALID — ' + identity_gate.get('reason', ''))
                def observe(release_walk=None):
                    if int.from_bytes(gdb.read(0x08C69214,4),'little') == 0x007FA2DC:
                        pos=read_position(gdb.read)
                        return {'state':'OVERWORLD','position_valid':pos.get('position_valid') is True}
                    if release_walk is not None:
                        release_walk()
                    # The generic runtime reader can retain a one-frame
                    # faint-menu publication while the verified battle owner
                    # is already back in ActionSelect.  Battle ownership is
                    # the stronger observation and must win before any
                    # party-health/replacement decision is made.
                    battle = read_verified_as_battle_snapshot(gdb.read)
                    if battle.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                        return {'state': 'BATTLE', 'battle': battle}
                    runtime = read_as_runtime_state(gdb.read)
                    if runtime.get('status') == 'AS_FAINTED_MENU_CANDIDATE':
                        return {'state': 'FAINTED_MENU', 'fainted': runtime}
                    if runtime.get('status') != 'AS_FIELD_VERIFIED':
                        return {'state': 'UNKNOWN', 'reason': runtime.get('reason', runtime.get('status'))}
                    pos = read_position(gdb.read)
                    return {'state': 'OVERWORLD', 'position': (pos['position'][0], pos['position'][2]),
                            'position_valid': pos.get('position_valid') is True,
                            'location_valid': pos.get('position_valid') is True,
                            'raw_position': pos}
                initial = observe()
                if initial.get('state') != 'OVERWORLD' or not initial.get('position_valid'):
                    raise RuntimeError('ORAS_START_REQUIRES_VERIFIED_OVERWORLD')
                info = self.detect_status()
                self._oras_publish_ball_inventory(read_live_snapshot(gdb.read))
                if str(self.oras_speed.get()).startswith('Unthrottled'):
                    self._oras_set_status('speed preflight — verifying Ctrl+Z and AS per-game profile')
                    speed_session = UnthrottledShortcutSession(
                        stop=self.oras_capture_stop.is_set, title_id=info.get('title_id'))
                    try:
                        speed_session.enter()
                    except Exception as exc:
                        raise RuntimeError('UNTHROTTLED_PREFLIGHT_FAILED: ' + str(exc)) from exc
                with KeyboardController(stop=self.oras_capture_stop.is_set) as controls:
                    controls.begin_walking(abort=self.oras_capture_stop.is_set)
                    direction = self.oras_direction.get()
                    if direction.startswith('Vertical'):
                        axes = ('UP', 'DOWN')
                    else:
                        axes = ('LEFT', 'RIGHT')
                    phase = 0
                    oras_ball_anchor = None
                    sprint_held = False
                    def release_sprint():
                        nonlocal sprint_held
                        if sprint_held:
                            controls.release('B')
                            sprint_held = False
                    while not self.oras_capture_stop.is_set():
                        for button in (axes[phase % 2],) * pulses:
                            if self.oras_capture_stop.is_set():
                                raise RuntimeError('USER_STOPPED')
                            if self.oras_sprint.get() and not sprint_held:
                                controls.hold('B', walking_session=True, abort=self.oras_capture_stop.is_set)
                                sprint_held = True
                            controls.fast_pulse(button, hold=.06, gap=.005,
                                                abort=self.oras_capture_stop.is_set)
                            state = observe(release_sprint)
                            if state.get('state') == 'FAINTED_MENU':
                                # The walking poll can see the generic
                                # faint-menu publication one frame before the
                                # battle owner is republished.  Recheck the
                                # stronger battle owner before entering any
                                # replacement path.
                                battle_recheck = read_verified_as_battle_snapshot(gdb.read)
                                if battle_recheck.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                                    state = {'state': 'BATTLE', 'battle': battle_recheck}
                            if state.get('state') in ('BATTLE', 'FAINTED_MENU'):
                                identity_gate = verify_as_wild_identity(gdb.read, run_identity)
                                if identity_gate.get('status') != 'ORAS_WILD_IDENTITY_VERIFIED':
                                    raise RuntimeError('GAME_IDENTITY_INVALID — ' + identity_gate.get('reason', ''))
                            if state.get('state') == 'FAINTED_MENU':
                                self._oras_set_status('fainted Pokémon — verifying live HP and replacement cursor')
                                replacement = self._oras_replace_fainted(gdb, controls)
                                state = {'state': 'BATTLE', 'battle': replacement}
                            if state.get('state') == 'BATTLE':
                                self._oras_set_status('battle verified — inspecting target')
                                battle = state['battle']
                                # Bind trainer identity from every verified
                                # battle snapshot before any party-health or
                                # post-capture read.  The fainted replacement
                                # branch can run before capture setup, so it
                                # cannot rely on _oras_capture_from_battle's
                                # local trainer binding.
                                trainer = battle.get('candidate', {}).get('trainer')
                                if not isinstance(trainer, dict) or not all(
                                        key in trainer for key in ('tid', 'sid')):
                                    raise RuntimeError('ORAS_TRAINER_UNVERIFIED')
                                valid = [s for s in battle.get('candidate', {}).get('slots', ())
                                         if s.get('checksum_valid') is True]
                                if len(valid) != 1:
                                    raise RuntimeError('AUTO_CATCH_HORDE_UNSUPPORTED')
                                target = valid[0].get('decoded') or {}
                                self._oras_record_encounter(gdb, valid[0])
                                keep = self._oras_should_catch_target(valid[0])
                                if keep:
                                    # Keep the same verified encounter in
                                    # battle and retry after every breakout.
                                    # XY's Catch All does this as a dedicated
                                    # loop; ORAS must not resume overworld
                                    # walking after the first failed ball.
                                    retry_number = 0
                                    while True:
                                        capture_before_party = read_oras_party_snapshot(
                                            gdb.read, tid=trainer['tid'], sid=trainer['sid'])
                                        capture_before_pc = (read_oras_pc_snapshot(
                                            gdb.read, tid=trainer['tid'], sid=trainer['sid'])
                                            if sum(r.get('checksum_valid') is True for r in capture_before_party.get('slots', ())) == 6 else None)
                                        result = self._oras_capture_from_battle(
                                            gdb, controls, battle, target, valid[0],
                                            bag_anchor=(result.get('bag_anchor') if retry_number else oras_ball_anchor),
                                            before_party_override=capture_before_party)
                                        if isinstance(getattr(self, '_oras_last_ball_anchor', None), dict):
                                            oras_ball_anchor = dict(self._oras_last_ball_anchor)
                                        if isinstance(result.get('bag_anchor'), dict):
                                            oras_ball_anchor = result['bag_anchor']
                                        status = result.get('status')
                                        if status == 'CAUGHT_PK6_VERIFIED':
                                            result['capture_evidence'] = self._oras_verify_capture_delta(
                                                gdb, trainer, target, capture_before_party, capture_before_pc)
                                            self._oras_record_capture_success(result)
                                            self._oras_set_status(
                                                'CAUGHT_PK6_VERIFIED — returning to hunt')
                                            # A successful catch tears down the
                                            # battle/post-capture UI.  Do not
                                            # immediately feed a movement
                                            # pulse through the old battle
                                            # focus lease: wait for verified
                                            # Field, then re-establish the
                                            # walking lease and continue the
                                            # same hunt session.
                                            field_ready = False
                                            for _ in range(50):
                                                if self.oras_capture_stop.is_set():
                                                    raise RuntimeError('USER_STOPPED')
                                                runtime_after = read_as_runtime_state(gdb.read)
                                                if runtime_after.get('status') == 'AS_FIELD_VERIFIED':
                                                    field_ready = True
                                                    break
                                                time.sleep(.1)
                                            if not field_ready:
                                                raise RuntimeError('POSTCAPTURE_FIELD_UNVERIFIED')
                                            controls.begin_walking(
                                                abort=self.oras_capture_stop.is_set)
                                            self._oras_set_status(
                                                'capture verified — hunting next encounter')
                                            break
                                        if status == 'FAINTED_MENU':
                                            self._oras_set_status('fainted Pokémon — verifying live HP and replacement cursor')
                                            replacement = self._oras_replace_fainted(gdb, controls)
                                            refreshed = [r for r in replacement['candidate']['slots'] if r.get('checksum_valid')]
                                            if len(refreshed) != 1 or any(refreshed[0]['decoded'][k] != target[k] for k in ('species','pid','ec')):
                                                raise RuntimeError('BREAKOUT_TARGET_CHANGED')
                                            battle = replacement
                                            valid = refreshed
                                            retry_number += 1
                                            continue
                                        if status != 'BROKE_FREE':
                                            raise RuntimeError(status or 'ORAS_CAPTURE_UNKNOWN')
                                        retry_number += 1
                                        self._oras_set_status(
                                            'BROKE_FREE — retrying throw %d' % (retry_number + 1))
                                        time.sleep(.15)
                                        refreshed = read_verified_as_battle_snapshot(gdb.read)
                                        if refreshed.get('status') != 'AS_WILD_BATTLE_VERIFIED':
                                            raise RuntimeError('BREAKOUT_BATTLE_NOT_REVERIFIED')
                                        refreshed_valid = [s for s in refreshed.get('candidate', {}).get('slots', ())
                                                           if s.get('checksum_valid') is True]
                                        if len(refreshed_valid) != 1:
                                            raise RuntimeError('AUTO_CATCH_HORDE_UNSUPPORTED')
                                        refreshed_target = refreshed_valid[0].get('decoded') or {}
                                        old_identity = (int(target.get('species', -1)),
                                                         int(target.get('pid', -1)),
                                                         int(target.get('ec', -1)))
                                        new_identity = (int(refreshed_target.get('species', -1)),
                                                        int(refreshed_target.get('pid', -1)),
                                                        int(refreshed_target.get('ec', -1)))
                                        if new_identity != old_identity:
                                            raise RuntimeError('BREAKOUT_TARGET_CHANGED')
                                        battle = refreshed
                                        valid = refreshed_valid
                                        target = refreshed_target
                                else:
                                    self._oras_run_from_battle(gdb, controls, battle)
                                    self._oras_set_status('target rejected — returned to overworld')
                                phase += 1
                                break
                        else:
                            phase += 1
                            continue
                        # A battle was handled; resume the overworld cycle.
                        continue
                    if self.oras_capture_stop.is_set():
                        raise RuntimeError('USER_STOPPED')
        except Exception as exc:
            self._oras_record_error('ORAS_WILD_WORKER_ERROR', exc)
            self._oras_set_status('STOPPED — ' + str(exc))
        finally:
            if hasattr(self, "oras_stats"): self.oras_stats.finish()
            try:
                if speed_session is not None and speed_session.active:
                    speed_session.restore()
            except Exception as exc:
                self._oras_set_status('STOPPED — UNTHROTTLED_RESTORE_UNVERIFIED: ' + str(exc))
            try:
                self.root.after(0, lambda: self.oras_start_button.state(['!disabled']))
            except tk.TclError:
                pass
            self.oras_capture_worker = None

    def _oras_replace_fainted(self, gdb, controls):
        from .oras_battle_party import replace_fainted
        path = (Path(__file__).resolve().parents[1] if Path(__file__).parent.name in ('tests', 'research') else Path(__file__).resolve().parent) / 'captures/oras_runtime_errors/replacement_events.jsonl'
        def record(event):
            with path.open('a') as output:
                output.write(json.dumps({'timestamp':time.time(), **event}) + '\n')
        return replace_fainted(gdb.read, controls.press, self.oras_capture_stop.is_set,
                               sleep=time.sleep, record=record)

    @staticmethod
    def _oras_party_slot_steps(slot):
        """Return navigation pulses for the native two-column party grid."""
        slot = int(slot)
        if slot < 0 or slot > 5:
            raise RuntimeError('PARTY_SLOT_UNVERIFIED')
        # Replacement selection opens at the top-left row.  ORAS lays the
        # six party entries out as 0/1, 2/3, 4/5; horizontal movement selects
        # the partner in a row and DOWN advances one row.
        row, column = divmod(slot, 2)
        return ('DOWN',) * row + (('RIGHT',) if column else ())

    @staticmethod
    def _oras_replacement_owner_ready(fainted_owner, replacement_owner):
        """Require a complete replacement-list marker before input."""
        return (isinstance(replacement_owner, dict) and
                replacement_owner.get('status') == 'AS_REPLACEMENT_SELECTION_CANDIDATE' and
                bool(replacement_owner.get('rows')))

    @staticmethod
    def _oras_action_steps(current, target):
        if current not in (0, 1, 2, 3) or target not in (0, 1, 2, 3):
            raise RuntimeError('ACTION_SELECT_UNVERIFIED')
        # The verified AS command labels are FIGHT=0, BAG=1, POKEMON=2,
        # RUN=3, but the live keyboard navigation is not the apparent
        # row-major grid.  On the active Y-button/keyboard profile the
        # measured transitions are 0 --LEFT--> 1, 2 --UP--> 0 and
        # 3 --UP--> 0.  Keep routes explicit and conservative; a wrong
        # pulse can open POKEMON or RUN instead of the Bag.
        routes = {
            (0, 1): ('LEFT',),
            (0, 2): ('RIGHT',),
            (0, 3): ('LEFT', 'RIGHT'),
            (1, 0): ('UP',),
            (1, 2): ('RIGHT',),
            (1, 3): ('RIGHT',),
            (2, 0): ('UP',),
            (2, 1): ('UP', 'LEFT'),
            (2, 3): ('LEFT',),
            (3, 0): ('UP',),
            (3, 1): ('UP', 'LEFT'),
            (3, 2): ('LEFT',),
        }
        if current == target:
            return ()
        try:
            return routes[(current, target)]
        except KeyError as exc:
            raise RuntimeError('ACTION_SELECT_ROUTE_UNVERIFIED') from exc

    def _oras_run_from_battle(self, gdb, controls, battle):
        current = battle.get('action_select', {}).get('selected_index')
        for button in self._oras_action_steps(current, 3):
            controls.press(button, hold=.1, abort=self.oras_capture_stop.is_set)
        controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
        for _ in range(30):
            state = __import__('pokemon3ds_support.oras_wild', fromlist=['read_as_runtime_state']).read_as_runtime_state(gdb.read)
            if state.get('status') == 'AS_FIELD_VERIFIED':
                return
            time.sleep(.1)
        raise RuntimeError('RUN_TO_FIELD_UNVERIFIED')

    @staticmethod
    def _oras_verify_capture_delta(gdb, trainer, target, before_party, before_pc=None):
        """Count only a fresh exact target PK6 and verified Field return."""
        from .oras_wild import (read_as_runtime_state, read_oras_party_snapshot,
                                read_oras_pc_snapshot, verify_oras_capture)
        if read_as_runtime_state(gdb.read).get('status') != 'AS_FIELD_VERIFIED':
            raise RuntimeError('POSTCAPTURE_FIELD_UNVERIFIED')
        after = read_oras_party_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
        proof = verify_oras_capture(before_party, after, target)
        if proof.get('status') == 'ORAS_CAPTURE_VERIFIED':
            return {**proof, 'storage': 'party'}
        if before_pc is not None:
            after = read_oras_pc_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
            proof = verify_oras_capture(before_pc, after, target)
            if proof.get('status') == 'ORAS_CAPTURE_VERIFIED':
                return {**proof, 'storage': 'pc'}
        raise RuntimeError('ORAS_CAPTURE_DELTA_UNVERIFIED')

    def _oras_finish_postcapture(self, gdb, controls, target, trainer,
                                 before_party):
        """Finish a verified post-capture prompt after a stale battle race.

        A capture can commit the new PK6 and replace the battle owner before
        the throw loop observes the party delta.  In that narrow window the
        old fainted-menu publication can win one poll.  Once the post-capture
        owner is positively present, resume only the guarded nickname path.
        """
        from .oras_wild import (read_as_postcapture_candidate,
                                read_as_nickname_cursor_candidate,
                                read_as_runtime_state, read_as_transfer_candidate,
                                read_oras_party_snapshot, verify_oras_capture)
        prompt = read_as_postcapture_candidate(gdb.read)
        cursor = read_as_nickname_cursor_candidate(gdb.read)
        if prompt.get('status') != 'AS_NICKNAME_PROMPT_CANDIDATE' or \
                cursor.get('status') != 'AS_NICKNAME_CURSOR_CANDIDATE':
            raise RuntimeError('ORAS_POSTCAPTURE_OWNER_UNVERIFIED')
        for confirm_attempt in range(2):
            cursor = read_as_nickname_cursor_candidate(gdb.read)
            if cursor.get('status') != 'AS_NICKNAME_CURSOR_CANDIDATE':
                raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
            if cursor.get('selected') == 'YES':
                controls.press('B', hold=.1, abort=self.oras_capture_stop.is_set)
            elif cursor.get('selected') != 'NO':
                raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
            no_seen = 0
            for _ in range(80):
                if self.oras_capture_stop.is_set():
                    raise RuntimeError('USER_STOPPED')
                if read_as_runtime_state(gdb.read).get('status') == 'AS_FIELD_VERIFIED':
                    after_party = read_oras_party_snapshot(
                        gdb.read, tid=trainer['tid'], sid=trainer['sid'])
                    verified = verify_oras_capture(before_party, after_party, target)
                    if verified.get('status') != 'ORAS_CAPTURE_VERIFIED':
                        raise RuntimeError('ORAS_CAPTURE_DELTA_UNVERIFIED')
                    return {**verified, 'status': 'CAUGHT_PK6_VERIFIED',
                            'nickname': {'input': 'B', 'field_verified': True}}
                cursor = read_as_nickname_cursor_candidate(gdb.read)
                if (cursor.get('status') == 'AS_NICKNAME_CURSOR_CANDIDATE' and
                        cursor.get('selected') == 'NO'):
                    no_seen += 1
                    if no_seen >= 5:
                        break
                else:
                    no_seen = 0
                time.sleep(.1)
            if no_seen < 5:
                raise RuntimeError('ORAS_NICKNAME_CURSOR_MOVE_UNVERIFIED')
            time.sleep(.2)
            controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
            for _ in range(120):
                runtime = read_as_runtime_state(gdb.read)
                if runtime.get('status') == 'AS_FIELD_VERIFIED':
                    after_party = read_oras_party_snapshot(
                        gdb.read, tid=trainer['tid'], sid=trainer['sid'])
                    verified = verify_oras_capture(before_party, after_party, target)
                    if verified.get('status') == 'ORAS_CAPTURE_VERIFIED':
                        return {**verified, 'status': 'CAUGHT_PK6_VERIFIED',
                                'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                             'input': 'B_then_A',
                                             'recovered_postcapture_race': True}}
                    raise RuntimeError('ORAS_CAPTURE_DELTA_UNVERIFIED')
                if (read_as_postcapture_candidate(gdb.read).get('status') ==
                        'AS_NICKNAME_PROMPT_CANDIDATE'):
                    # The first confirmation can re-publish the same prompt
                    # while the new PK6 commits.  Re-enter only after the
                    # exact owner/cursor is observed again.
                    break
                time.sleep(.1)
        transfer = read_as_transfer_candidate(gdb.read)
        raise RuntimeError('ORAS_POSTCAPTURE_EXIT_UNVERIFIED:' +
                           str(transfer.get('status')))

    def _oras_capture_from_battle(self, gdb, controls, battle, target, slot,
                                  bag_anchor=None, before_party_override=None):
        from .oras_wild import (read_oras_party_snapshot, read_oras_pc_snapshot,
                                verify_oras_capture, read_as_postcapture_candidate,
                                read_as_registration_candidate,
                                read_as_transfer_candidate,
                                read_as_nickname_cursor_candidate,
                                verify_as_nickname_no_transition,
                                read_as_fainted_menu_candidate)
        from .oras_ball_position import read_live_snapshot, ORASPocketCursor, ORASBallPocketNavigator
        from .oras_ball_position import ORASBallPosition
        trainer = battle['candidate']['trainer']
        before_party = before_party_override or read_oras_party_snapshot(
            gdb.read, tid=trainer['tid'], sid=trainer['sid'])
        inventory = read_live_snapshot(
            gdb.read,
            allow_master_ball=bool(self.oras_allow_master.get()))
        self._oras_publish_ball_inventory(inventory)
        if inventory.get('status') != 'ORAS_BALL_INVENTORY_STABLE':
            raise RuntimeError('ORAS_BALL_INVENTORY_UNVERIFIED')
        from .ball_priority import effective_priority
        order, enabled = self._oras_ball_order_and_enabled()
        priority = effective_priority(order, enabled,
                                      allow_master_ball=bool(self.oras_allow_master.get()))
        by_name = {str(p.get('name')): p for p in inventory.get('positions', ())
                   if p.get('eligible')}
        eligible = [by_name[name] for name in priority if name in by_name]
        if not eligible:
            raise RuntimeError('NO_ELIGIBLE_ORAS_BALL')
        selected = battle.get('action_select', {}).get('selected_index')
        # Re-read after each directional pulse.  A single missed pulse can
        # leave the grid on FIGHT/POKÉMON while the old one-shot route then
        # reports BAG_MENU_SELECTION_UNVERIFIED.  Retry only from a fresh
        # verified action row and stop if the menu cannot be re-read.
        routed = False
        for _ in range(5):
            current = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
            if (current.get('status') == 'AS_WILD_BATTLE_VERIFIED' and
                    current.get('action_select', {}).get('selected_index') == 1):
                routed = True
                break
            if current.get('status') != 'AS_WILD_BATTLE_VERIFIED':
                time.sleep(.1)
                continue
            current_index = current.get('action_select', {}).get('selected_index')
            steps = self._oras_action_steps(current_index, 1)
            if not steps:
                routed = True
                break
            controls.press(steps[0], hold=.1, abort=self.oras_capture_stop.is_set)
            time.sleep(.12)
        if not routed:
            raise RuntimeError('BAG_MENU_SELECTION_UNVERIFIED')
        # Directional input can leave ActionSelect in a short transition
        # frame.  Require a fresh, stable verified BAG row before opening it;
        # a single immediate read falsely produced BAG_MENU_SELECTION_UNVERIFIED
        # in live AS runs while the visible cursor was already on BAG.
        checked = None
        for _ in range(20):
            if self.oras_capture_stop.is_set():
                raise RuntimeError('USER_STOPPED')
            candidate = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
            if (candidate.get('status') == 'AS_WILD_BATTLE_VERIFIED' and
                    candidate.get('action_select', {}).get('selected_index') == 1):
                checked = candidate
                break
            time.sleep(.05)
        if checked is None:
            raise RuntimeError('BAG_MENU_SELECTION_UNVERIFIED')
        controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
        # Every battle-menu BAG open presents the category screen. A retained
        # ball-row anchor is not evidence that the pocket itself is open.
        # Skipping this route sent grid-normalization inputs into HP/PP RESTORE.
        for button in ('UP', 'UP', 'RIGHT'):
            controls.press(button, hold=.1, abort=self.oras_capture_stop.is_set)
        controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
        # Normalize the native Poké Ball grid to its top-left boundary before
        # applying the inventory-derived row/page plan.  The game retains a
        # visual cursor between battles, but that cursor is not a verified RAM
        # fact and can be stale after registration/transfer overlays.
        for button in ('UP', 'UP', 'UP', 'LEFT', 'LEFT', 'LEFT'):
            controls.press(button, hold=.1, abort=self.oras_capture_stop.is_set)
        target_position = eligible[0]
        anchor = ORASPocketCursor(1, 1, 0, inventory['positions'][0]['item_id'])
        nav = ORASBallPocketNavigator(send_direction=lambda a: controls.press(a, hold=.1) is not None,
                                      observe_cursor=lambda: None, pocket_ready=lambda: True,
                                      stop_requested=self.oras_capture_stop.is_set)
        nav_result = nav.navigate_from_verified_anchor(ORASBallPosition(**target_position), anchor=anchor)
        if nav_result.get('status') != 'HIGHLIGHTED_BY_ORDER':
            raise RuntimeError('ORAS_BALL_POSITION_UNVERIFIED')
        selected_anchor = ORASPocketCursor(
            int(target_position.get('page', 1)),
            int(target_position.get('row', 1)),
            int(target_position.get('column', 0)),
            int(target_position.get('item_id', -1)))
        self._oras_last_ball_anchor = selected_anchor.__dict__
        before_qty = inventory['inventory'].get(target_position['name'], 0)
        consumed = False
        throw_trace = {'target': dict(target_position), 'before_qty': before_qty,
                       'bag_anchor': bag_anchor, 'attempts': []}
        # Only the established detail-open and USE inputs are permitted.
        # Unchanged inventory does not authorize extra confirmations or a
        # guessed back-out/reopen route: that could use medicine or a move.
        from .oras_ball_position import exact_ball_consumption
        for use_attempt in range(2):
            controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
            time.sleep(.50)
            attempt_counts = []
            for _ in range(30):
                after = read_live_snapshot(gdb.read)
                attempt_counts.append(after.get('inventory', {}).get(target_position['name']))
                if exact_ball_consumption(inventory, after, target_position['item_id']):
                    consumed = True
                    self._oras_publish_ball_inventory(after, target_position['name'])
                    break
                time.sleep(.10)
            throw_trace['attempts'].append(attempt_counts)
            if consumed:
                break
        if not consumed:
            self._oras_publish_ball_inventory(after)
            trace_root = (Path(__file__).resolve().parents[1] if Path(__file__).parent.name in ('tests', 'research') else Path(__file__).resolve().parent) / 'captures/oras_runtime_errors'
            trace_root.mkdir(parents=True, exist_ok=True)
            (trace_root / 'ball_throw_debug.json').write_text(
                json.dumps(throw_trace, indent=2), encoding='utf-8')
            raise RuntimeError('BALL_THROW_UNVERIFIED')
        prompt = None
        breakout_streak = 0
        def confirmed_fainted_menu():
            """Require a settled faint menu, never a one-frame stale overlay."""
            from .oras_battle_party import read_battle_party
            live_party = read_battle_party(gdb.read)
            if (live_party.get('status') != 'AS_BATTLE_PARTY_VERIFIED' or
                    live_party['rows'][0]['current_hp'] != 0):
                return None
            first = read_as_fainted_menu_candidate(gdb.read)
            if first.get('status') != 'AS_FAINTED_MENU_CANDIDATE':
                return None
            # Bag/post-battle overlays can temporarily expose the same native
            # two-option object.  Require the complete owner tuple to remain
            # unchanged across several observations while the normal battle
            # owner is still absent.
            last = first
            for _ in range(5):
                time.sleep(.10)
                battle_check = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
                last = read_as_fainted_menu_candidate(gdb.read)
                if battle_check.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                    return None
                if (last.get('status') != 'AS_FAINTED_MENU_CANDIDATE' or
                        last.get('action') != first.get('action') or
                        last.get('ui_root') != first.get('ui_root')):
                    return None
            return first
        from .oras_level import advance_level_stats
        level_pages = set()
        for _ in range(50):
            if self.oras_capture_stop.is_set():
                raise RuntimeError('USER_STOPPED')
            if advance_level_stats(gdb.read, controls.press,
                                   self.oras_capture_stop.is_set, time.sleep, level_pages):
                self._oras_set_status('level-up stats verified — continuing capture dialogue')
                continue
            after_party = read_oras_party_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
            verified = verify_oras_capture(before_party, after_party, target)
            if verified.get('status') == 'ORAS_CAPTURE_VERIFIED':
                # AS may show the Pokédex registration card after the new PK6
                # is already committed to the party.  Advance that verified
                # registration state once, then let the following iteration
                # resolve nickname/transfer normally.  This prevents the
                # stale battle reader from classifying registration as a
                # breakout while keeping the input gated by the owned tuple.
                registration = read_as_registration_candidate(gdb.read)
                if registration.get('status') == 'AS_REGISTRATION_CANDIDATE':
                    # The registration tuple can persist for one or more
                    # polls after the visible nickname prompt has replaced
                    # it.  Never send registration A while the post-capture
                    # owner identifies nickname.
                    visible = read_as_postcapture_candidate(gdb.read)
                    if visible.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                        prompt = visible
                        break
                    controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                    time.sleep(.25)
                    continue
                # Registration reads can briefly be unavailable while the
                # Pokédex card is settling.  Recheck before allowing the
                # shared post-capture owner to be treated as nickname.
                time.sleep(.05)
                registration = read_as_registration_candidate(gdb.read)
                if registration.get('status') == 'AS_REGISTRATION_CANDIDATE':
                    visible = read_as_postcapture_candidate(gdb.read)
                    if visible.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                        prompt = visible
                        break
                    controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                    time.sleep(.25)
                    continue
                nickname_after_registration = read_as_postcapture_candidate(gdb.read)
                if nickname_after_registration.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                    prompt = nickname_after_registration
                    break
                return {**verified, 'status': 'CAUGHT_PK6_VERIFIED',
                        'bag_anchor': selected_anchor.__dict__}
            # The battle reader can briefly retain the old battle process while
            # AS has already advanced to registration/nickname handling.  A
            # newly-created exact PK6 and a verified post-capture owner take
            # precedence over that stale battle publication.
            prompt_now = read_as_postcapture_candidate(gdb.read)
            # If the active party Pokémon fainted while repeated throws were
            # being attempted, AS shows the native Use Next Pokémon / Run
            # menu.  This is neither a nickname prompt nor a breakout; return
            # a typed result so the outer hunt loop can select a replacement
            # and continue the same verified encounter.
            # Prefer a complete battle-owner read.  The two-option fainted
            # structure can remain stale for a short interval after a normal
            # breakout, so it is only accepted when the battle snapshot is
            # not simultaneously verified.
            # A capture can commit the PK6 while the old battle/faint menu
            # publication is still settling.  Give the exact identity check
            # priority before considering a fainted transition.
            settled_after = read_oras_party_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
            settled_capture = verify_oras_capture(before_party, settled_after, target)
            if settled_capture.get('status') == 'ORAS_CAPTURE_VERIFIED':
                time.sleep(.08)
                continue
            battle_now = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
            fainted_now = confirmed_fainted_menu()
            if (battle_now.get('status') != 'AS_WILD_BATTLE_VERIFIED' and
                    fainted_now is not None):
                fainted_confirm = fainted_now
                battle_confirm = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
                post_confirm = read_as_postcapture_candidate(gdb.read)
                registration_confirm = read_as_registration_candidate(gdb.read)
                if (battle_confirm.get('status') != 'AS_WILD_BATTLE_VERIFIED' and
                        post_confirm.get('status') != 'AS_NICKNAME_PROMPT_CANDIDATE' and
                        registration_confirm.get('status') != 'AS_REGISTRATION_CANDIDATE' and
                        fainted_confirm.get('status') == 'AS_FAINTED_MENU_CANDIDATE' and
                        fainted_confirm.get('action') == fainted_now.get('action') and
                        fainted_confirm.get('ui_root') == fainted_now.get('ui_root')):
                    return {'status': 'FAINTED_MENU', 'fainted': fainted_now,
                            'bag_anchor': (bag_anchor or {})}
            if prompt_now.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                registration_now = read_as_registration_candidate(gdb.read)
                if registration_now.get('status') == 'AS_REGISTRATION_CANDIDATE':
                    # A stale registration tuple is not permission to press
                    # A once the nickname owner is visible.
                    visible = read_as_postcapture_candidate(gdb.read)
                    if visible.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                        prompt = visible
                        break
                    controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                    time.sleep(.25)
                    continue
                prompt = prompt_now
                break
            # The post-capture process can be present for several polls before
            # its child dialogue is readable.  A stale battle publication in
            # this interval is not evidence of a breakout and must never
            # authorize another throw.
            if prompt_now.get('observed_vtable') == hex(0x00739044):
                breakout_streak = 0
                time.sleep(.10)
                continue
            current = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
            if current.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                breakout_streak += 1
                if breakout_streak >= 3:
                    selected_anchor = ORASPocketCursor(
                        int(target_position.get('page', 1)),
                        int(target_position.get('row', 1)),
                        int(target_position.get('column', 0)),
                        int(target_position.get('item_id', -1)))
                    return {'status': 'BROKE_FREE', 'bag_anchor': selected_anchor.__dict__,
                            'evidence': {'consecutive_verified_battle_observations': breakout_streak}}
            else:
                breakout_streak = 0
            time.sleep(.2)
        # ORAS replaces the battle process with a distinct post-capture
        # process for the nickname question.  Use the verified three-field
        # cursor tuple; never rely on the animated highlight byte.
        if prompt is None:
            settled_after = read_oras_party_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
            settled_capture = verify_oras_capture(before_party, settled_after, target)
            if settled_capture.get('status') == 'ORAS_CAPTURE_VERIFIED':
                time.sleep(.08)
                prompt = read_as_postcapture_candidate(gdb.read)
                if prompt.get('status') != 'AS_NICKNAME_PROMPT_CANDIDATE':
                    prompt = None
            battle_now = __import__('pokemon3ds_support.oras_wild', fromlist=['read_verified_as_battle_snapshot']).read_verified_as_battle_snapshot(gdb.read)
            fainted_now = confirmed_fainted_menu()
            if (battle_now.get('status') != 'AS_WILD_BATTLE_VERIFIED' and
                    fainted_now is not None):
                fainted_confirm = fainted_now
                post_confirm = read_as_postcapture_candidate(gdb.read)
                registration_confirm = read_as_registration_candidate(gdb.read)
                if (post_confirm.get('status') != 'AS_NICKNAME_PROMPT_CANDIDATE' and
                        registration_confirm.get('status') != 'AS_REGISTRATION_CANDIDATE' and
                        fainted_confirm.get('status') == 'AS_FAINTED_MENU_CANDIDATE' and
                        fainted_confirm.get('action') == fainted_now.get('action') and
                        fainted_confirm.get('ui_root') == fainted_now.get('ui_root')):
                    return {'status': 'FAINTED_MENU', 'fainted': fainted_now,
                            'bag_anchor': (bag_anchor or {})}
            prompt = read_as_postcapture_candidate(gdb.read)
        # Registration and nickname objects can overlap in AS.  The
        # registration candidate is not an input owner: a live retest showed
        # that it can remain published after the screen has already advanced
        # to the nickname YES/NO prompt.  Never press A on that candidate.
        registration_now = read_as_registration_candidate(gdb.read)
        if registration_now.get('status') == 'AS_REGISTRATION_CANDIDATE':
            if prompt.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                # The registration EXPH publication is stale on the live AS
                # path.  The visible nickname prompt is authoritative here:
                # B declines the nickname without opening the keyboard.  A
                # transfer message may follow when the party is full; it is
                # dismissed only after its bounded text marker is observed.
                controls.press('B', hold=.1, abort=self.oras_capture_stop.is_set)
                transfer = None
                last_runtime_status = None
                last_transfer_status = None
                nickname_no_seen = False
                # On the live AS path the first B moves YES -> NO.  Require
                # that verified selection before the second B confirmation;
                # never use an animated/stale cursor tuple as permission.
                for _ in range(100):
                    if self.oras_capture_stop.is_set():
                        raise RuntimeError('USER_STOPPED')
                    runtime_after = __import__('pokemon3ds_support.oras_wild', fromlist=['read_as_runtime_state']).read_as_runtime_state(gdb.read)
                    last_runtime_status = runtime_after.get('status')
                    if runtime_after.get('status') == 'AS_FIELD_VERIFIED':
                        return {'status': 'CAUGHT_PK6_VERIFIED',
                                'target': {'species': int(target.get('species', -1)),
                                           'pid': int(target.get('pid', -1)),
                                           'ec': int(target.get('ec', -1))},
                                'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                             'input': 'B'}}
                    transfer = read_as_transfer_candidate(gdb.read)
                    last_transfer_status = transfer.get('status')
                    if transfer.get('status') == 'AS_TRANSFER_CANDIDATE':
                        break
                    cursor_now = read_as_nickname_cursor_candidate(gdb.read)
                    if cursor_now.get('status') == 'AS_NICKNAME_CURSOR_CANDIDATE' and cursor_now.get('selected') == 'NO':
                        nickname_no_seen = True
                        break
                    time.sleep(.1)
                if not transfer or transfer.get('status') != 'AS_TRANSFER_CANDIDATE':
                    if not nickname_no_seen:
                        raise RuntimeError('ORAS_POSTCAPTURE_B_TRANSITION_UNVERIFIED '
                                           f'runtime={last_runtime_status} transfer={last_transfer_status}')
                    controls.press('B', hold=.1, abort=self.oras_capture_stop.is_set)
                    for _ in range(100):
                        if self.oras_capture_stop.is_set():
                            raise RuntimeError('USER_STOPPED')
                        runtime_after = __import__('pokemon3ds_support.oras_wild', fromlist=['read_as_runtime_state']).read_as_runtime_state(gdb.read)
                        if runtime_after.get('status') == 'AS_FIELD_VERIFIED':
                            return {'status': 'CAUGHT_PK6_VERIFIED',
                                    'target': {'species': int(target.get('species', -1)),
                                               'pid': int(target.get('pid', -1)),
                                               'ec': int(target.get('ec', -1))},
                                    'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                                 'input': 'B', 'confirmations': 2}}
                        transfer = read_as_transfer_candidate(gdb.read)
                        if transfer.get('status') == 'AS_TRANSFER_CANDIDATE':
                            break
                        time.sleep(.1)
                    if not transfer or transfer.get('status') != 'AS_TRANSFER_CANDIDATE':
                        raise RuntimeError('ORAS_NICKNAME_NO_EXIT_UNVERIFIED')
                controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                for _ in range(100):
                    if self.oras_capture_stop.is_set():
                        raise RuntimeError('USER_STOPPED')
                    runtime_after = __import__('pokemon3ds_support.oras_wild', fromlist=['read_as_runtime_state']).read_as_runtime_state(gdb.read)
                    if runtime_after.get('status') == 'AS_FIELD_VERIFIED':
                        return {'status': 'CAUGHT_PK6_VERIFIED',
                                'target': {'species': int(target.get('species', -1)),
                                           'pid': int(target.get('pid', -1)),
                                           'ec': int(target.get('ec', -1))},
                                'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                             'input': 'B'},
                                'transfer': {'status': 'ORAS_TRANSFER_CONFIRMED'}}
                    time.sleep(.1)
                raise RuntimeError('ORAS_TRANSFER_EXIT_UNVERIFIED')
            raise RuntimeError('ORAS_REGISTRATION_UNVERIFIED')

        if prompt.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
            cursor = read_as_nickname_cursor_candidate(gdb.read)
            if cursor.get('status') != 'AS_NICKNAME_CURSOR_CANDIDATE':
                raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
            cursor_before = dict(cursor)
            # The prompt opens with YES selected.  Move down exactly once
            # only when the verified tuple says YES; the old UP->DOWN
            # normalization wrapped back to YES and opened the keyboard.
            if cursor.get('selected') == 'YES':
                # The post-capture owner can become readable a few polls
                # before its menu starts accepting directional input.  Require
                # a short settled YES observation so the guarded DOWN pulse is
                # not lost during that initialization window.
                settled_yes = 0
                for _ in range(40):
                    ready = read_as_nickname_cursor_candidate(gdb.read)
                    if (ready.get('status') == 'AS_NICKNAME_CURSOR_CANDIDATE' and
                            ready.get('selected') == 'YES' and
                            ready.get('tuple') == cursor_before.get('tuple')):
                        settled_yes += 1
                        if settled_yes >= 3:
                            cursor = ready
                            break
                    else:
                        settled_yes = 0
                    time.sleep(.05)
                else:
                    raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
                controls.press('DOWN', hold=.12, abort=self.oras_capture_stop.is_set)
                time.sleep(.18)
            elif cursor.get('selected') != 'NO':
                raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
            stable_no = 0
            transitioned = cursor_before.get('selected') == 'NO'
            cursor_observations = []
            # Some AS post-capture menus finish their cursor transition well
            # after the owner becomes readable.  Keep the check bounded, but
            # allow the observed delayed transition to settle.
            for _ in range(300):
                cursor = read_as_nickname_cursor_candidate(gdb.read)
                cursor_observations.append(cursor)
                if cursor.get('status') == 'AS_NICKNAME_CURSOR_CANDIDATE' and cursor.get('selected') == 'NO':
                    if cursor_before.get('selected') == 'YES':
                        transitioned = True
                    stable_no += 1
                    # Require a settled, repeated NO tuple.  A single stale
                    # read after DOWN can otherwise authorize A while YES is
                    # still highlighted, which opens the nickname keyboard.
                    if stable_no >= 3 and transitioned:
                        break
                else:
                    stable_no = 0
                time.sleep(.04)
            else:
                if not verify_as_nickname_no_transition(cursor_before, cursor_observations,
                                                        stable_required=3):
                    raise RuntimeError('ORAS_NICKNAME_CURSOR_MOVE_UNVERIFIED '
                                       f'before={cursor_before.get("tuple")} '
                                       f'after={cursor.get("tuple")}')
            if cursor.get('selected') != 'NO':
                raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
            controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
            for _ in range(40):
                if self.oras_capture_stop.is_set():
                    raise RuntimeError('USER_STOPPED')
                after_party = read_oras_party_snapshot(gdb.read, tid=trainer['tid'], sid=trainer['sid'])
                verified = verify_oras_capture(before_party, after_party, target)
                if verified.get('status') == 'ORAS_CAPTURE_VERIFIED':
                    registration = read_as_registration_candidate(gdb.read)
                    if registration.get('status') == 'AS_REGISTRATION_CANDIDATE':
                        visible = read_as_postcapture_candidate(gdb.read)
                        if visible.get('status') == 'AS_NICKNAME_PROMPT_CANDIDATE':
                            raise RuntimeError('ORAS_NICKNAME_CURSOR_UNVERIFIED')
                        # The party PK6 can be committed before the Pokédex
                        # card disappears.  Advance registration first; do
                        # not report completion while that screen remains.
                        controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                        time.sleep(.25)
                        continue
                    runtime_after = __import__('pokemon3ds_support.oras_wild', fromlist=['read_as_runtime_state']).read_as_runtime_state(gdb.read)
                    if runtime_after.get('status') != 'AS_FIELD_VERIFIED':
                        time.sleep(.2)
                        continue
                    return {**verified, 'status': 'CAUGHT_PK6_VERIFIED',
                            'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                         'screen': prompt}}
                time.sleep(.2)
            # A full party takes the transfer branch immediately after the
            # nickname answer.  In that branch the new PK6 is committed to PC
            # storage before the visible "transferred to Box" message.  Read
            # the bounded PC records and require the exact target identity;
            # this avoids treating the nickname/transfer screen as an error.
            pc_after = read_oras_pc_snapshot(gdb.read, tid=trainer['tid'],
                                             sid=trainer['sid'])
            matches = []
            wanted = (int(target.get('species', -1)), int(target.get('pid', -1)),
                      int(target.get('ec', -1)))
            for row in pc_after.get('slots', ()):
                decoded = row.get('decoded') or {}
                if row.get('checksum_valid') is True and (
                        int(decoded.get('species', -1)), int(decoded.get('pid', -1)),
                        int(decoded.get('ec', -1))) == wanted:
                    matches.append(row)
            if len(matches) == 1:
                # Dismiss only the verified transfer message.  If it is still
                # the ordinary party path this branch is not reached because
                # the party delta above already returned success.
                controls.press('A', hold=.1, abort=self.oras_capture_stop.is_set)
                return {'status': 'CAUGHT_PK6_VERIFIED',
                        'location': {'storage': 'pc', 'box': matches[0].get('box'),
                                     'slot': matches[0].get('slot')},
                        'target': wanted,
                        'nickname': {'status': 'ORAS_NICKNAME_NO_CONFIRMED',
                                     'screen': prompt},
                        'transfer': {'status': 'ORAS_TRANSFER_CONFIRMED',
                                     'match_count': len(matches)}}
            return {'status': 'NICKNAME_EXIT_UNVERIFIED',
                    'reason': 'post-capture prompt did not commit the new PK6',
                    'screen': prompt}
        return {'status': 'NICKNAME_PROMPT_UNVERIFIED',
                'reason': 'ball consumed but ORAS post-capture owner was not verified',
                'screen': prompt}

    def _oras_supervised_capture_worker(self):
        result={}
        try:
            from .oras_wild import (read_verified_as_battle_snapshot, read_oras_party_snapshot,
                                    verify_oras_capture)
            from .oras_ball_position import (read_live_snapshot, ORASPocketCursor,
                                             ORASBallPocketNavigator)
            from .control import KeyboardController, window
            from .rsp import GDB
            window(focus=True, all_azahar=True)
            with GDB() as gdb:
                gdb.select()
                battle=read_verified_as_battle_snapshot(gdb.read)
                if battle.get('status') != 'AS_WILD_BATTLE_VERIFIED':
                    raise RuntimeError('ORAS_BATTLE_UNVERIFIED')
                valid=[s for s in battle.get('candidate',{}).get('slots',()) if s.get('checksum_valid')]
                if len(valid) != 1:
                    raise RuntimeError('AUTO_CATCH_HORDE_UNSUPPORTED')
                target=valid[0].get('decoded') or {}
                trainer=battle['candidate']['trainer']
                party_before=read_oras_party_snapshot(gdb.read,tid=trainer['tid'],sid=trainer['sid'])
                inventory=read_live_snapshot(gdb.read)
                if inventory.get('status') != 'ORAS_BALL_INVENTORY_STABLE':
                    raise RuntimeError('ORAS_BALL_INVENTORY_UNVERIFIED')
                eligible=[p for p in inventory.get('positions',()) if p.get('eligible')]
                if not eligible:
                    raise RuntimeError('NO_ELIGIBLE_ORAS_BALL')
                selected = battle.get('action_select', {}).get('selected_index')
                if selected not in (0, 1, 2, 3):
                    raise RuntimeError('ACTION_SELECT_UNVERIFIED')
                with KeyboardController(stop=self.oras_capture_stop.is_set) as controls:
                    if self.oras_capture_stop.is_set(): raise RuntimeError('USER_STOPPED')
                    # ActionSelect is a verified four-row cyclic menu:
                    # FIGHT=0, BAG=1, POKÉMON=2, RUN=3.  Move only from the
                    # observed row to BAG, then re-read the menu before A.
                    steps = self._oras_action_steps(selected, 1)
                    for direction in steps:
                        controls.press(direction, hold=.1)
                    checked = read_verified_as_battle_snapshot(gdb.read)
                    if checked.get('status') != 'AS_WILD_BATTLE_VERIFIED' or \
                       checked.get('action_select', {}).get('selected_index') != 1:
                        raise RuntimeError('BAG_MENU_SELECTION_UNVERIFIED')
                    controls.press('A',hold=.1) # open Bag
                    for direction in ('UP','UP','RIGHT'):
                        controls.press(direction,hold=.1)
                    controls.press('A',hold=.1) # open Poké Balls
                    # The verified AS pocket opens on the first displayed item.
                    anchor=ORASPocketCursor(1,1,0,inventory['positions'][0]['item_id'])
                    target_position=next((p for p in eligible),None)
                    nav=ORASBallPocketNavigator(send_direction=lambda a: controls.press(a,hold=.1) is not None,
                                                observe_cursor=lambda: None,
                                                pocket_ready=lambda: True,
                                                stop_requested=self.oras_capture_stop.is_set)
                    from .oras_ball_position import ORASBallPosition
                    nav_result=nav.navigate_from_verified_anchor(ORASBallPosition(**target_position),anchor=anchor)
                    if nav_result.get('status') != 'HIGHLIGHTED_BY_ORDER':
                        raise RuntimeError('ORAS_BALL_POSITION_UNVERIFIED')
                    if not controls.press('A',hold=.1) or not controls.press('A',hold=.1):
                        raise RuntimeError('ORAS_THROW_INPUT_FAILED')
                consumed=False
                for _ in range(20):
                    if self.oras_capture_stop.is_set(): raise RuntimeError('USER_STOPPED')
                    after=read_live_snapshot(gdb.read)
                    before_qty=inventory['inventory'].get(target_position['name'],0)
                    after_qty=after.get('inventory',{}).get(target_position['name'],0)
                    if after_qty < before_qty: consumed=True; break
                    time.sleep(.15)
                if not consumed: raise RuntimeError('BALL_THROW_UNVERIFIED')
                result={'status':'BALL_CONSUMPTION_VERIFIED','ball':target_position['name'],
                        'target':target,'party_before':party_before}
                for _ in range(40):
                    if self.oras_capture_stop.is_set(): raise RuntimeError('USER_STOPPED')
                    current=read_verified_as_battle_snapshot(gdb.read)
                    if current.get('status') == 'AS_WILD_BATTLE_VERIFIED':
                        result['status']='BROKE_FREE'; break
                    party_after=read_oras_party_snapshot(gdb.read,tid=trainer['tid'],sid=trainer['sid'])
                    checked=verify_oras_capture(party_before,party_after,target)
                    if checked.get('status') == 'ORAS_CAPTURE_VERIFIED':
                        result.update(checked); result['status']='CAUGHT_PK6_VERIFIED'; break
                    time.sleep(.2)
                else: result['status']='OUTCOME_UNKNOWN'
        except Exception as exc:
            result={'status':'STOPPED','reason':str(exc)}
            self._oras_record_error('ORAS_CAPTURE_WORKER_ERROR', exc)
        try:
            self.root.after(0,lambda: self.oras_status.set('ORAS status: '+str(result.get('status'))+' — '+str(result.get('reason',''))))
        except tk.TclError: pass
        finally:
            try:
                self.root.after(0, lambda: self.oras_start_button.state(['!disabled']))
            except tk.TclError: pass
            self.oras_capture_worker=None

    def update_hunt_controls(self):
        busy=bool(self.hunt_process and self.hunt_process.poll() is None) or bool(getattr(self,'pending_hunt',False))
        predicting=bool(self.prediction_worker and self.prediction_worker.is_alive())
        from .speed import AVAILABLE_SPEEDS
        profile_ready=is_xy_starter_profile(self.active_info.get('profile'))
        ready=profile_ready
        calibration_ready=calibration_control_ready(self.active_info,'RNG Manipulation',self.hunt_speed.get(),
                           busy,predicting,bool(self.worker and self.worker.is_alive()))
        from .speed import HUNT_SPEED_OPTIONS
        speed_ready=self.hunt_speed.get() in HUNT_SPEED_OPTIONS
        self.shiny_hunt_button.state(['!disabled'] if ready and speed_ready and not busy and not predicting else ['disabled'])
        for b in (self.test_button,self.hunt_button):b.state(['!disabled'] if ready and speed_ready and not busy and not predicting else ['disabled'])
        if hasattr(self,'rng_predict_button'):
            prediction_ready=is_xy_starter_profile(self.active_info.get('profile')) and not busy and not predicting and not (self.worker and self.worker.is_alive())
            self.rng_predict_button.state(['!disabled'] if prediction_ready else ['disabled'])
        if hasattr(self,'rng_calibration_button'):
            self.rng_calibration_button.state(['!disabled'] if calibration_ready else ['disabled'])
        if hasattr(self,'rng_audit_button'):
            self.rng_audit_button.state(['!disabled'] if calibration_ready else ['disabled'])
        try:target_reference_ready=load_profile(self.active_info.get('profile')).get('automatic_rng',{}).get('trigger_reference_live_verified') is True
        except ValueError:target_reference_ready=False
        rng_target_ready=rng_target_control_ready(self.active_info,'RNG Manipulation',self.hunt_speed.get(),
            busy,predicting,bool(self.worker and self.worker.is_alive()))
        self.rng_hunt_button.state(['!disabled'] if rng_target_ready and target_reference_ready else ['disabled'])
        for name in ('rng_target_button','rng_start_button'):
            if hasattr(self,name):getattr(self,name).state(['!disabled'] if rng_target_ready and target_reference_ready else ['disabled'])
        if hasattr(self,'force_calibration_check'):
            self.force_calibration_check.state(['disabled'] if busy else ['!disabled'])
        for c in self.option_widgets:c.configure(state='disabled' if busy else 'readonly')
        if not ready:self.hunt_help.set('Starter automation requires the supported Aquacorde starter route/state for Pokémon X/Y 1.5. Live RAM Reader still supports X 1.0.')
        elif not speed_ready:self.hunt_help.set('Unsupported speed selection.')
        elif self.last_result.get('failure'):self.hunt_help.set(self.last_result['failure'])
        elif not busy:self.hunt_help.set(('RNG HUNT calibrates twice at Normal, then uses tracked Ctrl+Z only above 20,000 MT advances. '
                                          if self.hunt_speed.get()=='Unthrottled' else
                                          'Ready. RNG HUNT performs two fresh Normal calibrations and is bounded to 10 target attempts. ')
                                         +'No screenshot/OCR speed verification is used during active runs.')

    def start_rng_prediction(self):
        """Start the fingerprinted read-only MT search; never launch hunt_runtime."""
        if self.prediction_worker and self.prediction_worker.is_alive():return
        self.refresh_identity()
        if not is_xy_starter_profile(self.active_info.get('profile')):
            self.rng_prediction.set('RNG prediction unavailable: a supported Pokémon X/Y 1.5 starter profile is required.')
            return
        if (self.hunt_process and self.hunt_process.poll() is None) or (self.worker and self.worker.is_alive()):return
        identity=dict(self.active_info);target=self.hunt_target.get()
        self.rng_prediction.set('Reading one MT snapshot and searching 100,000 future outputs…\nNo gameplay input will be sent.')
        def work():
            try:
                from .rng_prediction import read_only_prediction
                self.publish({'prediction':read_only_prediction(100000,target,identity)})
            except Exception as exc:self.publish({'prediction_error':str(exc)})
        self.prediction_worker=threading.Thread(target=work,daemon=True);self.prediction_worker.start();self.update_hunt_controls()

    def start_hunt(self,mode):
        if self.hunt_process and self.hunt_process.poll() is None:return
        self.refresh_identity()
        if not is_xy_starter_profile(self.active_info.get('profile')):return
        if mode in ('calibration','rng_test','rng_start','rng_audit'):
            if self.hunt_method.get()!='RNG Manipulation':
                self.hunt_help.set('RNG controls require RNG Manipulation.');return
            if mode in ('calibration','rng_audit') and self.hunt_speed.get()!='Normal':
                self.hunt_help.set('Fresh RNG calibration passes require Normal speed.');return
            if self.hunt_speed.get() not in ('Normal','Unthrottled'):
                self.hunt_help.set('RNG target speed is unsupported.');return
            if mode in ('rng_test','rng_start') and not load_profile(self.active_info['profile']).get('automatic_rng',{}).get('trigger_reference_live_verified'):
                self.hunt_help.set('Target execution disabled pending TEST RNG REFERENCE AUDIT.');return
        elif self.hunt_method.get()!='Soft Reset':return
        from .speed import HUNT_SPEED_OPTIONS
        if self.hunt_speed.get() not in HUNT_SPEED_OPTIONS:return
        self.pending_hunt=True;self.stop_event.set();self.update_hunt_controls()
        def start_when_reader_closed():
            if not self.pending_hunt:return
            if self.worker and self.worker.is_alive():self.root.after(50,start_when_reader_closed);return
            self.pending_hunt=False
            base=Path(__file__).resolve().parent;run_id=time.strftime('%Y%m%dT%H%M%S')+'_'+uuid.uuid4().hex[:8]
            requests=base/'gui_requests';requests.mkdir(exist_ok=True)
            selected_speed=self.hunt_speed.get()
            # Keep the established worker token separate from the concise GUI
            # presentation label; this is not a speed-control behavior change.
            request=dict(run_id=run_id,mode=mode,starter=self.hunt_target.get(),method=self.hunt_method.get(),speed=('Unthrottled (Experimental)' if selected_speed=='Unthrottled' else selected_speed),
                         perfect_iv_requirement=int(self.perfect_iv_requirement.get()),
                         enable_verified_action_retries=self.hunt_method.get()=='Soft Reset',
                         stop_file=str(requests/(run_id+'.stop')),parent_pid=os.getpid(),initiator='Starter Shiny GUI button',
                         # Normal RNG HUNT/TEST runs always use a hunt-local
                         # epoch.  The checkbox remains useful for developer
                         # modes, while historical evidence stays diagnostic.
                         force_fresh_calibration=bool(self.force_fresh_calibration.get()) or mode in ('rng_start','rng_test'))
            path=requests/(run_id+'.json');path.write_text(json.dumps(request))
            self.hunt_request=request;self.hunt_status.set('STARTING');self.hunt_started=time.monotonic();self.last_result={}
            self.hunt_status_label.configure(fg='black',bg=self.root.cget('bg'))
            try:
                self.hunt_process=subprocess.Popen(['/usr/bin/python3','-m','pokemon3ds_support.hunt_runtime','--request',str(path)],cwd=str(base.parent),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,bufsize=1)
            except Exception as exc:self.hunt_status.set('ERROR');self.hunt_help.set(str(exc));return
            self.start_button.state(['disabled']);self.update_hunt_controls()
            process=self.hunt_process
            def collect():
                lines=[]
                for line in process.stdout:
                    try:self.hunt_queue.put(json.loads(line))
                    except ValueError:lines.append(line)
                code=process.wait();self.hunt_queue.put({'worker_exit':code,'worker_error':''.join(lines)[-3000:]})
            threading.Thread(target=collect,daemon=True).start()
        start_when_reader_closed()

    def stop_hunt(self):
        if self.hunt_process and self.hunt_process.poll() is None and self.hunt_request:
            Path(self.hunt_request['stop_file']).touch()
            self.hunt_status.set('STOPPING — releasing inputs / restoring speed')
        self.pending_hunt=False
        self.stop_event.set()

    def poll_hunt(self):
        while True:
            try:item=self.hunt_queue.get_nowait()
            except queue.Empty:break
            if 'worker_exit' in item:
                if item['worker_exit'] or not self.last_result.get('finished_utc'):
                    reason=item.get('worker_error') or 'Controller exited unexpectedly before cleanup confirmation.'
                    self.hunt_status.set('ERROR');self.hunt_help.set(reason)
                    cleanup={'verified':False,'cleanup_target':100,'error':'No final cleanup confirmation'}
                    self.last_result.update(status='ERROR',failure=reason,speed_cleanup_target=100,
                                            speed_cleanup_verified=False,speed_cleanup=cleanup,
                                            speed_restoration=cleanup)
                    base=Path(__file__).resolve().parent
                    try:
                        persisted=json.loads((base/'latest_run.json').read_text())
                        if persisted.get('run_id')==(self.hunt_request or {}).get('run_id'):
                            persisted.update(self.last_result);(base/'latest_run.json').write_text(json.dumps(persisted,indent=2))
                            with (base/'latest_run.log').open('a') as log:log.write(json.dumps({'kind':'gui_worker_failure','data':reason})+'\n')
                    except (OSError,ValueError):pass
                self.start_button.state(['!disabled']);self.update_hunt_controls();continue
            self.last_result=item;self.hunt_status.set(item.get('status','RUNNING'))
            if item.get('auto_rng'):self.auto_rng_status.set(self.automatic_rng_text(item['auto_rng']))
            if item.get('calibration_summary'):
                self.rng_prediction.set('RNG Prediction: READY\n'+self.calibration_text(item['calibration_summary']))
            if item.get('failure'):self.hunt_help.set(item['failure'])
            p=item.get('pokemon')
            if p:
                ivs='/'.join(str(p['ivs'][k]) for k in ('HP','Attack','Defense','SpAttack','SpDefense','Speed'))
                self.hunt_result.set(f"Species {p['species']}    EC {p['ec']:08X}    PID {p['pid']:08X}    {p['nature']}\nIVs HP/Atk/Def/SpA/SpD/Spe: {ivs}\nShiny XOR: {p['shiny_xor']}    SHINY {'YES' if p['shiny'] else 'NO'}")
                if p['shiny']:
                    self.hunt_status_label.configure(fg='white',bg='#08783c');self.root.title('SHINY FOUND — PRESERVED UNSAVED');self.root.lift();self.root.bell()
        if self.last_result:
            r=self.last_result;elapsed=r.get('elapsed_seconds',0)
            if self.hunt_process and self.hunt_process.poll() is None and self.hunt_started:elapsed=time.monotonic()-self.hunt_started
            completed=r.get('completed_generated_pokemon',r.get('completed_attempts',0))
            rate=completed*3600/elapsed if completed and elapsed>0 else 0
            from .speed import format_limit
            current=r.get('current_speed','?')
            displayed=(format_limit(current) if current!='?' else '?')
            self.hunt_stats.set(f"Pokémon: {completed} generated / {r.get('attempt',0)} attempts started | Elapsed: {elapsed:.0f}s | Rate: {rate:.0f}/hr | Selected: {r.get('speed','?')} | Configured limit: {displayed} | Measured: {r.get('measured_speed_percent','?')}% | Target: {r.get('starter','?')}")

    def copy_result(self):
        from .hunt_runtime_summary import summary
        base=Path(__file__).resolve().parent
        try:r=json.loads((base/'latest_run.json').read_text())
        except (OSError,ValueError):r=self.last_result
        text=summary(r);self.root.clipboard_clear();self.root.clipboard_append(text);self.root.update_idletasks()
        return text

    def open_logs(self):
        subprocess.Popen(['xdg-open',str(Path(__file__).resolve().parent)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)

def launch(detect_status,smoke_test=False,auto_start_oras=False):
    root=tk.Tk();dashboard=Dashboard(root,detect_status)
    if auto_start_oras:
        # This is the same callback bound to the Alpha Sapphire Wild Hunt
        # button.  Delay until Tk has rendered; the worker performs its own
        # live profile/overworld preflight and remains fail-closed.
        root.after(1200, dashboard.start_oras_wild)
    if smoke_test:
        root.after(300,dashboard.start)
        def finish():
            print(json.dumps({'identity':dashboard.identity.get(),'trainer':dashboard.trainer.get(),
                              'rng':{k:v.get() for k,v in dashboard.rng.items()},
                              'party':[dashboard.table.item(str(i+1),'values') for i in range(6)],
                              'hunt_stats':dashboard.hunt_stats.get(),
                              'rng_prediction':dashboard.rng_prediction.get(),
                              'rng_prediction_button_present':bool(dashboard.rng_predict_button.winfo_exists()),
                              'rng_calibration_button_present':bool(dashboard.rng_calibration_button.winfo_exists()),
                              'rng_calibration_button_state':dashboard.rng_calibration_button.state(),
                              'rng_target_button_state':dashboard.rng_target_button.state(),
                              'message':dashboard.message.get()},indent=2),flush=True)
            dashboard.close()
        root.after(6000,finish)
    root.mainloop()
