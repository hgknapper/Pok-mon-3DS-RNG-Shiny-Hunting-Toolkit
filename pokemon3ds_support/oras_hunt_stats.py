"""Session rate and durable ORAS discoveries, independent of RAM/input."""
import copy
import json
import threading
import time
import uuid
from datetime import datetime,timezone

def history_date(value):
    """Display ORAS ISO timestamps locally; retain numeric timestamp compatibility."""
    try:
        if isinstance(value, str) and not value.replace('.', '', 1).isdigit():
            stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
        else:
            stamp = datetime.fromtimestamp(float(value), timezone.utc)
        return stamp.astimezone().strftime('%d/%m/%y')
    except (TypeError, ValueError, OverflowError, OSError):
        return 'Unknown date'


class HuntStats:
    def __init__(self,path,clock=time.monotonic):
        self.path=path;self.clock=clock;self.lock=threading.RLock()
        self.started=None;self.ended=None;self.seen=0;self.shinies=0;self.events=[];self.run=None;self.current=None
        try:self.events=json.loads(path.read_text())
        except (OSError,ValueError):pass
        if not isinstance(self.events,list):self.events=[]
    def start(self):
        with self.lock:
            self.started=self.clock();self.ended=None;self.seen=0;self.shinies=0;self.run=uuid.uuid4().hex;self.current=None
    def finish(self):
        with self.lock:self.ended=self.clock()
    def encounter(self,pokemon,matched,reason):
        with self.lock:
            self.seen+=1;self.current=None
            if matched and reason == "SHINY":self.shinies+=1
            if matched:
                self.current=f'{self.run}:{self.seen}'
                self.events.append(dict(id=self.current,found_at=datetime.now(timezone.utc).isoformat(),
                                        pokemon=copy.deepcopy(pokemon),reason=reason,status='SEEN'))
                self._save()
    def caught(self,target):
        with self.lock:
            for e in reversed(self.events):
                if e['id']==self.current and all(e['pokemon'].get(k)==target.get(k) for k in ('species','pid','ec')):
                    e['status']='CAUGHT — VERIFIED';self._save();break
    def snapshot(self):
        with self.lock:
            elapsed=max(0,(self.ended if self.ended is not None else self.clock())-self.started) if self.started is not None else 0
            return dict(seen=self.seen,elapsed=elapsed,rate=self.seen*3600/elapsed if elapsed>0 else None,
                        shinies=self.shinies,shiny_rate=self.shinies/self.seen if self.seen else None,
                        events=copy.deepcopy(self.events))
    def _save(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.path.with_suffix('.tmp');tmp.write_text(json.dumps(self.events,indent=2));tmp.replace(self.path)
