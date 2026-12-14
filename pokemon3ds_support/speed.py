"""Host-only speed limits and a RAM-only-hunt Ctrl+Z session primitive.

The legacy numeric controller below retains its OCR implementation for its
separate diagnostic tool.  Active Starter/RNG/Wild hunt paths use
``UnthrottledShortcutSession`` instead: it never calls ``read``/``capture``
and consequently never captures an image or invokes OCR.
"""
import sys
import json,re,subprocess,tempfile,time
from collections import Counter
from statistics import median
from pathlib import Path
from .control import window
BASE=Path(__file__).resolve().parent
UNTHROTTLED='UNTHROTTLED'
# Availability is distinct from route validation. Only Normal is route-verified.
RELIABLE_SPEEDS={'Normal':100}
AVAILABLE_SPEEDS={'Normal':100,'2x (Experimental)':200,
                  '3x (Experimental)':300,'4x (Experimental)':400,
                  'Unthrottled (Experimental)':UNTHROTTLED}
SPEED_OPTIONS=tuple(AVAILABLE_SPEEDS)
# Active Starter/RNG paths are deliberately narrower than the preserved
# diagnostic numeric controller: numeric limits need the retired OCR readback.
# Presentation labels for Starter/RNG controls.  The runtime retains its
# historical request token so saved requests and speed behavior remain intact.
HUNT_SPEED_OPTIONS=('Normal','Unthrottled')


class UnthrottledShortcutSession:
    """One tracked Ctrl+Z entry/restore pair with no runtime-speed readback.

    Azahar does not expose an authoritative stock-AppImage configured-speed
    reader without the retired image path.  Callers therefore must establish
    the known-normal precondition outside this class.  A returned record proves
    shortcut configuration, unique-window focus, host key delivery and key
    release only; it deliberately does *not* claim that the emulator setting
    was read back.
    """
    def __init__(self, *, stop=lambda: False, title_id=None, control_factory=None):
        self.stop=stop
        self.title_id=title_id
        self.control=(control_factory or SpeedControl)(stop=stop,title_id=title_id)
        self.active=False
        self.entered=False
        # An exception while delivering Ctrl+Z is deliberately not repaired by
        # guessing with a second toggle.  The caller must surface an
        # unverified restore and refuse further gameplay instead.
        self.entry_uncertain=False
        self.handoff_restored=False
        self.last_transition=None
        self.reset_invalidations=0

    def _record(self, phase, control):
        self.last_transition={
            'phase':phase,
            'shortcut_delivery_confirmed':bool(isinstance(control,dict) and control.get('keys_released')),
            'runtime_speed_readback':'UNAVAILABLE_NO_SCREENSHOT_OCR',
            'configured_speed_claim':'TRACKED_BOT_OWNED_TOGGLE_ONLY',
            'control':dict(control or {}),
        }
        return dict(self.last_transition)

    def enter(self):
        if self.active:
            return self._record('already_unthrottled',getattr(self.control,'last_control',None))
        if self.stop():
            raise RuntimeError('Stop before Unthrottled shortcut entry')
        # The helper checks Ctrl+Z, an unbound Turbo action, title-specific
        # config, unique Azahar focus, and releases both host keys.
        self.control._verify_unthrottled_setup()
        try:
            self.control._toggle_per_application_speed(restoring=False)
        except BaseException as exc:
            self.entry_uncertain=True
            raise RuntimeError('UNTHROTTLED ENTRY UNVERIFIED: '+str(exc)) from exc
        record=self._record('entered_unthrottled',getattr(self.control,'last_control',None))
        if not record['shortcut_delivery_confirmed']:
            raise RuntimeError('Unthrottled shortcut delivery is uncertain')
        self.active=True
        self.entered=True
        return record

    def restore(self, *, release_all=None):
        """Return to the tracked normal side; STOP intentionally does not veto it."""
        if self.entry_uncertain:
            raise RuntimeError('UNTHROTTLED RESTORE UNVERIFIED: entry shortcut outcome is uncertain')
        if not self.active:
            return self._record('normal_already_tracked',getattr(self.control,'last_control',None))
        if release_all is not None:
            release_all()
        try:
            self.control._toggle_per_application_speed(restoring=True)
            record=self._record('restored_normal_tracked',getattr(self.control,'last_control',None))
            if not record['shortcut_delivery_confirmed']:
                raise RuntimeError('Ctrl+Z release/delivery was not confirmed')
            self.active=False
            self.handoff_restored=True
            return record
        except BaseException as exc:
            raise RuntimeError('UNTHROTTLED RESTORE UNVERIFIED: '+str(exc)) from exc

    def invalidate_after_reset(self):
        """Record the established F6-to-Normal contract for one Starter attempt.

        It is a user-tested precondition, not a configured-speed readback.  It
        is called only after F6 returned; an F6 exception leaves ``active``
        intact so the outer cleanup can attempt the one tracked restoration.
        """
        self.reset_invalidations+=1
        was_active=self.active
        self.active=False
        self.entered=False
        self.handoff_restored=False
        record=self._record('reset_invalidated_to_tested_normal',getattr(self.control,'last_control',None))
        record.update(was_attempt_unthrottled=was_active,
                      reset_invalidations=self.reset_invalidations,
                      normal_precondition='USER_TESTED_F6_RESETS_NORMAL')
        return record

# Azahar 2126.1.1's live Main Window +/- actions use 5% steps and refuse to
# increase once the active limit is 995.  The desktop settings slider's final
# position means unthrottled (0), not 1000.  Keep 1000 parseable below so a
# future build's live status can be observed/restored, but never fake exact 10x
# with either 995 or unthrottled mode.
AZAHAR_RELATIVE_STEP=5
AZAHAR_RELATIVE_MIN=5
AZAHAR_RELATIVE_MAX=995
NUMERIC_CHECKPOINT_STEPS=20
EXACT_10X_PERCENT=1000
EXACT_10X_UNAVAILABLE=(
    'Exact 1000% speed is unavailable in Azahar 2126.1.1: its live +/- speed '
    'actions are relative 5% steps capped at 995%, while the next GUI slider '
    'state is unthrottled rather than 1000%. No speed action was sent.')

def requested_limit(label):
    if label not in AVAILABLE_SPEEDS:raise RuntimeError('Unsupported speed selection: '+str(label))
    return AVAILABLE_SPEEDS[label]

def format_limit(value):
    return 'Unthrottled' if value==UNTHROTTLED else str(value)+'%'

def valid_numeric_limit(value):
    return (isinstance(value,int) and not isinstance(value,bool)
            and AZAHAR_RELATIVE_MIN<=value<=AZAHAR_RELATIVE_MAX
            and value%AZAHAR_RELATIVE_STEP==0)

def normalize_configured_token(token):
    """Decode one configured-limit token under Azahar's 5..995 step model."""
    raw=token.strip()
    core=raw.strip('%°?)(')
    substitutions=[];translated=[]
    zero_confusions={'O':'0','o':'0','D':'0','Q':'0'}
    for index,seen in enumerate(core):
        replacement=zero_confusions.get(seen)
        if seen=='c' and index==len(core)-1:replacement='0'
        if replacement is not None:
            translated.append(replacement);substitutions.append(f'{seen}->0')
        else:translated.append(seen)
    normalized=''.join(translated);trailing=None
    if normalized.isdigit() and not valid_numeric_limit(int(normalized)):
        # RapidOCR commonly turns the configured field's trailing percent sign
        # into a 9. Accept that one source-observed artifact only when removing
        # it yields one valid numeric limit; never turn 1000 into 100.
        if normalized.endswith('9') and normalized[:-1].isdigit() and valid_numeric_limit(int(normalized[:-1])):
            trailing='9';normalized=normalized[:-1]
    if not normalized.isdigit() or not valid_numeric_limit(int(normalized)):
        raise ValueError(f'Ambiguous/unrelated configured-limit token: {raw!r}')
    limit=int(normalized)
    reasons=[]
    if substitutions:
        reasons.append('OCR '+', '.join(dict.fromkeys(substitutions))+' substitution')
    if trailing is not None:reasons.append('trailing OCR artifact removed')
    if not reasons and raw!=str(limit):reasons.append('punctuation/percent artifact removed')
    return limit,('; '.join(reasons) or 'exact digits'),str(limit)

def _row_bounds(row):
    box=row.get('box')
    if not isinstance(box,list) or len(box)<2:return None
    try:
        xs=[float(point[0]) for point in box];ys=[float(point[1]) for point in box]
    except (TypeError,ValueError,IndexError):return None
    return min(xs),min(ys),max(xs),max(ys)

def _speed_candidate_texts(rows):
    """Return full or tightly reconstructed Speed-field strings only."""
    candidates=[]
    for index,row in enumerate(rows):
        raw=str(row.get('text','')).strip()
        if re.search(r'\bS(?:peed|pee[dc]l?)\b',raw,re.I):
            candidates.append(raw)
            bounds=_row_bounds(row)
            if bounds:
                _,top,right,bottom=bounds;height=max(1,bottom-top)
                adjacent=[]
                for other in rows:
                    ob=_row_bounds(other)
                    if not ob or other is row:continue
                    left,otop,oright,obottom=ob
                    vertical_overlap=min(bottom,obottom)-max(top,otop)
                    if vertical_overlap>=.35*min(height,max(1,obottom-otop)) and left>=right-height and left-right<=height*18:
                        adjacent.append((left,str(other.get('text','')).strip()))
                if adjacent:candidates.append(' '.join([raw]+[text for _,text in sorted(adjacent)]))
            # Bounded fallback for OCR engines which omit geometry and split
            # the exact field into Speed:, measured%, /, configured% tokens.
            if re.fullmatch(r'S(?:peed|pee[dc]l?)\s*[:;]?',raw,re.I):
                tail=[str(item.get('text','')).strip() for item in rows[index+1:index+5]]
                if tail:candidates.append(' '.join([raw]+tail))
    return list(dict.fromkeys(candidates))

def parse_speed(rows):
    """Parse only a confidently recognized Azahar ``Speed: measured / limit`` row."""
    matches=[]
    candidates=_speed_candidate_texts([row for row in rows if row.get('confidence',0)>=.55])
    for raw in candidates:
        # RapidOCR can score the small status-bar text below .80 when the
        # emulator is partially occluded.  The complete Speed:/slash/known
        # configured-limit grammar remains the authority; confidence alone
        # must not turn arbitrary text into a speed reading.
        # The Speed label and slash are mandatory. The configured token ends at
        # whitespace/App, but punctuation OCR around that token is tolerated.
        # Permit only common OCR damage to the fixed Azahar label.  The
        # numeric configured token is still validated against the bounded
        # known-limit matcher below.
        match=re.search(r'S(?:peed|pee[dc]l?)\s*[:;]?\s*(\d+)\s*[%°?) ]*\s*/\s*([^\s]+)',raw,re.I)
        if not match:
            # Exact Azahar source renders GetFrameLimit()==0 without the
            # ``/ configured%`` suffix. A clean measured-only Speed row is
            # therefore the authoritative live UNTHROTTLED grammar.
            unlimited=re.fullmatch(
                r'\s*S(?:peed|pee[dc]l?)\s*[:;]?\s*(\d+)\s*[%°?) ]*'
                r'(?:App\s*:\s*\d+(?:\.\d+)?\s*FPS)?\s*',raw,re.I)
            if not unlimited:continue
            matches.append(dict(configured_limit=UNTHROTTLED,
                                measured_percent=int(unlimited.group(1)),raw_ocr=raw,
                                configured_token='UNTHROTTLED',raw_configured_token=None,
                                normalized_token='UNTHROTTLED',
                                normalization='Azahar measured-only unthrottled status',
                                confidence=None))
            continue
        token=re.split(r'(?i)App:|FPS',match.group(2),maxsplit=1)[0]
        try:limit,normalization,normalized_token=normalize_configured_token(token)
        except ValueError:continue
        matches.append(dict(configured_limit=limit,measured_percent=int(match.group(1)),
                            raw_ocr=raw,configured_token=token,
                            raw_configured_token=token,normalized_token=normalized_token,
                            normalization=normalization,confidence=None))
    unique={}
    for parsed in matches:
        unique.setdefault((parsed['configured_limit'],parsed['measured_percent']),parsed)
    matches=list(unique.values())
    if len(matches)!=1:
        raise RuntimeError('Cannot unambiguously parse Azahar Speed status: '+str(rows))
    return matches[0]

def parse_limit(rows):
    return parse_speed(rows)['configured_limit']

class SpeedControl:
    def __init__(self,stop=lambda:False,title_id=None):
        self.stop=stop;self.original=None;self.restore_result=None
        self.restoring=False;self.measured_percent=None;self.last_read=None
        self.title_id=title_id;self.last_control=None
    def focus_host(self):
        # Cleanup may start with the bot GUI focused. Reacquire the host window;
        # never require gameplay focus or honor gameplay cancellation here.
        for _ in range(3 if self.restoring else 1):
            # Speed control is shared by XY and ORAS.  The old filter in
            # ``window()`` only recognized Pokémon X/Y captions, which made
            # a valid Ctrl+Z setup fail as soon as Alpha Sapphire was active.
            candidates=window(focus=True, all_azahar=True)
            if len(candidates)!=1:raise RuntimeError('Need one uniquely identified Azahar game window for speed control')
            time.sleep(.05)
            active=[w for w in window(all_azahar=True) if w['active']]
            if len(active)==1 and active[0]['id']==candidates[0]['id']:return candidates
        raise RuntimeError('Cannot acquire Azahar host focus for speed control')
    def read_once(self):
        windows=self.focus_host()
        # Host window settling only; gameplay synchronization never uses screenshots.
        time.sleep(.15)
        with tempfile.TemporaryDirectory(prefix='pokemon_speed_') as tmp:
            path=Path(tmp)/'status.png'
            subprocess.run(['spectacle','-b','-n','-o',str(path)],check=True,timeout=10,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
            result=subprocess.run([sys.executable,str(BASE/'speed_ocr.py'),str(path),json.dumps(windows[0]['geometry'])],check=True,timeout=20,capture_output=True,text=True)
            rows=json.loads(result.stdout)
            parsed=parse_speed(rows);parsed['rows']=rows
            return parsed
    def read(self,attempts=3,required=2):
        readings=[];errors=[]
        for _ in range(attempts):
            try:readings.append(self.read_once())
            except Exception as exc:errors.append(str(exc))
        counts=Counter(r['configured_limit'] for r in readings)
        winners=[limit for limit,count in counts.items() if count>=required]
        if len(winners)!=1:
            self.last_read=dict(configured_limit=None,measured_percent=None,
                                confirmation=f'{max(counts.values(),default=0)}-of-{attempts}',
                                readings=readings,errors=errors,verified=False,
                                source='live Azahar status text',
                                reason='no unique configured-limit consensus')
            raise RuntimeError(f'Cannot verify configured speed limit ({required}-of-{attempts}); '
                               f'readings={readings}; errors={errors}')
        limit=winners[0];accepted=[r for r in readings if r['configured_limit']==limit]
        measured=int(median(r['measured_percent'] for r in accepted))
        self.measured_percent=measured
        self.last_read=dict(configured_limit=limit,measured_percent=measured,
                            confirmation=f'{len(accepted)}-of-{attempts}',
                            accepted_reads=accepted,errors=errors,verified=True,
                            source='live Azahar status text')
        return limit
    def capture(self):
        first=self.read();second=self.read()
        if first!=second:raise RuntimeError('Speed setting changed during capture')
        self.original=first;return {'effective_limit':self.original,'measured_percent':self.measured_percent,
                                    'verification':self.last_read,'source':'live Azahar status text',
                                    'turbo_or_global_toggle_sent':False}
    def _verify_unthrottled_setup(self):
        """Verify the source-backed ordinary per-application speed toggle."""
        from .keyboard_mapping import DEFAULT_CONFIG
        text=Path(DEFAULT_CONFIG).read_text().splitlines()
        required='Shortcuts\\Main%20Window\\Toggle%20Per-Application%20Speed\\KeySeq=Ctrl+Z'
        turbo='Shortcuts\\Main%20Window\\Toggle%20Turbo%20Mode\\KeySeq='
        if required not in text:raise RuntimeError('Azahar per-application speed hotkey is not verified Ctrl+Z')
        if turbo not in text:raise RuntimeError('Azahar Turbo hotkey must remain empty for Ctrl+Z speed switching')
        if not self.title_id:raise RuntimeError('Current title ID is required for unthrottled speed control')
        custom=Path(DEFAULT_CONFIG).parent/'custom'/f'{self.title_id}.ini'
        if not custom.exists():raise RuntimeError('Current application has no Azahar per-game configuration')
        rows=custom.read_text().splitlines()
        if 'frame_limit\\use_global=true' not in rows:
            raise RuntimeError('Current application must start on its global 100% speed setting')
        return dict(mechanism='ordinary per-application frame_limit toggle',hotkey='Ctrl+Z',
                    title_id=self.title_id,per_game_config=str(custom))
    def _toggle_per_application_speed(self,restoring=False):
        setup=self._verify_unthrottled_setup()
        if self.stop() and not restoring:raise RuntimeError('Stop before speed toggle')
        from evdev import UInput,ecodes
        keys=[ecodes.KEY_LEFTCTRL,ecodes.KEY_Z]
        windows=self.focus_host()
        with UInput({ecodes.EV_KEY:keys},name='Pokemon3DS Speed') as device:
            try:
                for key in keys:device.write(ecodes.EV_KEY,key,1)
                device.syn();time.sleep(.05)
            finally:
                for key in keys:device.write(ecodes.EV_KEY,key,0)
                device.syn()
        self.last_control=dict(setup,action='Toggle Per-Application Speed',keys_released=True,
                               window_id=windows[0]['id'])
    def set_unthrottled(self,restoring=False):
        current=self.read()
        if current==UNTHROTTLED:return current
        if current!=100:raise RuntimeError(f'Unthrottled entry requires verified 100%, read {format_limit(current)}')
        self._toggle_per_application_speed(restoring=restoring)
        try:actual=self.read()
        except BaseException as exc:
            # One bounded inverse toggle restores the known starting side.
            try:self._toggle_per_application_speed(restoring=True);restored=self.read()
            except BaseException as restore_exc:
                raise RuntimeError(f'Unthrottled verification failed; SPEED RESTORE UNVERIFIED: {restore_exc}') from exc
            raise RuntimeError(f'Unthrottled verification failed; restored {format_limit(restored)}') from exc
        if actual!=UNTHROTTLED:
            self._toggle_per_application_speed(restoring=True);restored=self.read()
            raise RuntimeError(f'Unthrottled verification failed: read {format_limit(actual)}; restored {format_limit(restored)}')
        return actual

    @staticmethod
    def numeric_transition(current,target):
        if not valid_numeric_limit(current) or not valid_numeric_limit(target):
            raise RuntimeError('Unsupported exact speed adjustment')
        delta=target-current
        return dict(direction=('increase' if delta>0 else 'decrease' if delta<0 else 'none'),
                    steps=abs(delta)//AZAHAR_RELATIVE_STEP)

    def _verify_relative_shortcuts(self):
        from .keyboard_mapping import DEFAULT_CONFIG
        text=Path(DEFAULT_CONFIG).read_text().splitlines()
        for action,key in [('Increase','+'),('Decrease','-')]:
            expected=f'Shortcuts\\Main%20Window\\{action}%20Speed%20Limit\\KeySeq={key}'
            if expected not in text:raise RuntimeError('Speed hotkeys differ from verified + / - bindings')

    def _send_relative_steps(self,direction,count,restoring=False):
        """Send one bounded batch and always release every speed-control key."""
        if direction not in ('increase','decrease') or not 1<=count<=NUMERIC_CHECKPOINT_STEPS:
            raise RuntimeError('Invalid bounded speed-action batch')
        self._verify_relative_shortcuts()
        from evdev import UInput,ecodes
        keys=[ecodes.KEY_EQUAL,ecodes.KEY_LEFTSHIFT,ecodes.KEY_MINUS]
        windows=self.focus_host()
        with UInput({ecodes.EV_KEY:keys},name='Pokemon3DS Speed') as device:
            try:
                time.sleep(.5)
                if restoring:
                    if self.focus_host()[0]['id']!=windows[0]['id']:raise RuntimeError('Azahar window changed during restoration')
                else:
                    active=[w for w in window(all_azahar=True) if w['active']]
                    if len(active)!=1 or active[0]['id']!=windows[0]['id']:raise RuntimeError('Speed window focus lost')
                for _ in range(count):
                    if self.stop() and not restoring:raise RuntimeError('Stop during speed change')
                    if direction=='increase':device.write(ecodes.EV_KEY,ecodes.KEY_LEFTSHIFT,1)
                    key=ecodes.KEY_EQUAL if direction=='increase' else ecodes.KEY_MINUS
                    device.write(ecodes.EV_KEY,key,1);device.syn();time.sleep(.03)
                    for held in keys:device.write(ecodes.EV_KEY,held,0)
                    device.syn();time.sleep(.03)
            finally:
                for held in keys:device.write(ecodes.EV_KEY,held,0)
                device.syn()

    def set_limit(self,target,restoring=False):
        if target==UNTHROTTLED:return self.set_unthrottled(restoring=restoring)
        if target==EXACT_10X_PERCENT:raise RuntimeError(EXACT_10X_UNAVAILABLE)
        if not valid_numeric_limit(target):raise RuntimeError('Unsupported exact speed adjustment')
        current=self.read()
        if target==current:
            self.last_control=dict(mechanism='live verification; no speed action required',
                requested_target=target,initial_state=current,initial_configured_limit=current,
                measured_percent=self.measured_percent,direction='none',calculated_steps=0,
                actions_sent=0,checkpoint_readings=[],final_configured_limit=current,
                final_verification=self.last_read,verified=True,keys_released=True)
            return current
        if current==UNTHROTTLED:
            # Ctrl+Z returns to the preserved global ordinary speed. Verify it
            # before any optional numeric +/- adjustment.
            self._toggle_per_application_speed(restoring=restoring)
            current=self.read()
            if current==UNTHROTTLED:raise RuntimeError('Per-application speed toggle did not leave Unthrottled')
            if target==current:return current
        transition=self.numeric_transition(current,target)
        direction=transition['direction'];total=transition['steps'];sent=0;checkpoints=[]
        self.last_control=dict(mechanism='Azahar relative 5% speed-limit actions',
            requested_target=target,initial_state=current,initial_configured_limit=current,
            measured_percent=self.measured_percent,direction=direction,
            calculated_steps=total,actions_sent=0,checkpoint_readings=checkpoints,
            final_configured_limit=None,verified=False,keys_released=True)
        while sent<total:
            batch=min(NUMERIC_CHECKPOINT_STEPS,total-sent)
            self._send_relative_steps(direction,batch,restoring=restoring)
            sent+=batch;self.last_control['actions_sent']=sent
            expected=current+(AZAHAR_RELATIVE_STEP*batch if direction=='increase' else -AZAHAR_RELATIVE_STEP*batch)
            actual=self.read()
            checkpoints.append(dict(actions_sent=sent,batch_actions=batch,
                expected_configured=expected,observed_configured=actual,
                verification=self.last_read))
            if actual==UNTHROTTLED:
                raise RuntimeError('Numeric speed transition unexpectedly entered Unthrottled')
            if not valid_numeric_limit(actual):
                raise RuntimeError(f'Numeric speed transition produced invalid configured state: {actual!r}')
            if actual!=expected:
                movement='unchanged' if actual==current else 'wrong direction/impossible amount'
                raise RuntimeError(f'Speed checkpoint failed ({movement}): expected {expected}%, read {actual}%')
            current=actual
        self.last_control.update(final_configured_limit=current,
                                 final_verification=self.last_read,verified=current==target)
        if current!=target:raise RuntimeError(f'Speed verification failed: wanted {target}%, read {current}%')
        return current
    def restore(self):
        if self.original is None:
            self.restore_result={'verified':True,'changed':False,'reason':'Speed never captured or changed'}
        else:
            errors=[];self.restoring=True
            try:
                for attempt in range(3):
                    try:
                        # Re-read the actual limit on each attempt: never replay a
                        # stale +/- count after a partially completed adjustment.
                        actual=self.set_limit(self.original,restoring=True)
                        if actual!=self.original:raise RuntimeError('Original speed not restored')
                        self.restore_result={'verified':True,'original_limit':self.original,
                                             'restored_limit':actual,'measured_percent':self.measured_percent,
                                             'verification':self.last_read,
                                             'control':self.last_control,
                                             'attempts':attempt+1,'prior_errors':errors}
                        break
                    except Exception as exc:errors.append(str(exc))
                else:raise RuntimeError('SPEED RESTORE UNVERIFIED: Speed restoration failed: '+'; '.join(errors))
            finally:self.restoring=False
        return self.restore_result

if __name__=='__main__':
    import argparse,fcntl
    parser=argparse.ArgumentParser(description='Host speed-only test; never starts a hunt or sends gameplay controls.')
    parser.add_argument('--target',type=int,choices=(100,200,300,400),default=200)
    parser.add_argument('--unthrottled',action='store_true',help='test ordinary 100% -> Unthrottled -> original restoration')
    parser.add_argument('--title-id',default='0004000000055D00')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    target=UNTHROTTLED if args.unthrottled else args.target
    # Do not interfere with an independently running GUI attempt.
    with (BASE/'runtime.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        s=SpeedControl(title_id=args.title_id);report={'experiment':'speed setting only','requested_limit':target}
        try:
            report['original']=s.capture();report['actual_limit']=s.set_limit(target)
            report['entry_verification']=s.last_read;report['control']=s.last_control
        except BaseException as exc:
            report['error']=str(exc)
            raise
        finally:
            report['restore']=s.restore()
            if args.output:args.output.write_text(json.dumps(report,indent=2))
            print(json.dumps(report),flush=True)
