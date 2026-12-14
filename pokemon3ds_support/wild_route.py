"""Fail-closed supervised single wild encounter escape route."""
from dataclasses import dataclass

@dataclass(frozen=True)
class RouteResult:
    status: str
    reason: str=''
    actions: tuple=()

class SupervisedWildRoute:
    def __init__(self, observer, send, identity, stop=lambda:False, release=lambda:None):
        self.observer=observer; self.send=send; self.identity=identity; self.stop=stop; self.release=release; self.actions=[]
    def _sample(self):
        if self.stop(): return None
        try: s=self.observer()
        except BaseException: return None
        if not isinstance(s,dict) or s.get('identity')!=self.identity: return None
        return s
    def _fail(self, reason): return RouteResult('HANDOFF',reason,tuple(self.actions))
    def run_once(self):
      try:
        s=self._sample()
        if s is None: return self._fail('STOP, timeout, or session identity changed')
        if s.get('state')!='ACTIVE_WILD_BATTLE' or s.get('encounter_type')!='SINGLE' or s.get('ownership')!='WILD':
            return self._fail('battle is not independently verified as a single wild encounter')
        p=s.get('pokemon')
        if not isinstance(p,dict) or p.get('stable') is not True or p.get('valid') is not True or not isinstance(p.get('shiny'),bool):
            return self._fail('current Pokémon is unknown, stale, incomplete or unstable')
        if p['shiny']: return self._fail('shiny Pokémon preserved for manual handoff')
        if s.get('menu')!='RUN_READY': return self._fail('battle menu/Run state is not verified')
        if self.stop(): return self._fail('STOP requested before Run')
        try: self.send('RUN')
        except BaseException: return self._fail('Run input failed')
        self.actions.append('RUN')
        post=self._sample()
        if post is None or post.get('state') not in ('RUN_CONFIRM','OVERWORLD'):
            return self._fail('Run confirmation did not produce a verified state')
        if post.get('state')=='RUN_CONFIRM':
            if self.stop(): return self._fail('STOP requested before Run confirmation')
            try: self.send('A')
            except BaseException: return self._fail('Run confirmation input failed')
            self.actions.append('A')
            post=self._sample()
        if post is None or post.get('state')!='OVERWORLD': return self._fail('escape was not verified to return overworld')
        return RouteResult('ESCAPED',actions=tuple(self.actions))
      except BaseException:
        return self._fail('unexpected route error')
      finally:
        try: self.release()
        except BaseException: pass
