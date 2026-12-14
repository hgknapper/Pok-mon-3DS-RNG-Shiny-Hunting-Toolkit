"""Bounded supervised Auto Catch orchestration.

This coordinator keeps production hunting separate.  Adapters supply the
already-verified battle, Bag, throw, outcome, nickname and Field operations;
unknown or failed gates stop the run without advancing the game.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Mapping
from .autocatch_diagnostics import AutoCatchDiagnostics, ErrorClass

class CatchState(str, Enum):
    BATTLE_READY='BATTLE_READY'; OPEN_BAG='OPEN_BAG'; SELECT_BALL='SELECT_BALL'
    THROW_BALL='THROW_BALL'; WAIT_FOR_RESULT='WAIT_FOR_RESULT'; BROKE_FREE='BROKE_FREE'
    POST_CAPTURE='POST_CAPTURE'; POKEDEX_REGISTRATION='POKEDEX_REGISTRATION'
    MOVE_LEARNING='MOVE_LEARNING'
    NICKNAME_PROMPT='NICKNAME_PROMPT'; SELECT_NO='SELECT_NO'; FIELD_RETURN='FIELD_RETURN'
    COMPLETE='COMPLETE'; UNKNOWN='UNKNOWN'; STOPPED='STOPPED'

@dataclass
class CatchRun:
    max_attempts: int = 2
    state: CatchState = CatchState.BATTLE_READY
    attempts: int = 0
    history: list[dict] = field(default_factory=list)
    reason: str = ''
    diagnostics: AutoCatchDiagnostics = field(default_factory=AutoCatchDiagnostics)
    def record(self, state, **evidence):
        self.state=CatchState(state); self.history.append({'state':self.state.value,**evidence})
        self.diagnostics.emit(self.state.value, 'STATE', attempt=self.attempts,
                              evidence=evidence.get('evidence'), explanation=evidence.get('reason',''))
    def stop_unknown(self, reason): self.reason=reason; self.record(CatchState.UNKNOWN,reason=reason); return self

class AutoCatchController:
    """Run one supervised catch using callback adapters and bounded retries."""
    def __init__(self, adapters: Mapping[str,Callable], *, max_attempts=2, stop=None):
        self.a=dict(adapters); self.run=CatchRun(max(1,min(5,int(max_attempts)))); self.stop=stop or (lambda:False)
    def _call(self,name,*args,**kw):
        if self.stop(): self.run.record(CatchState.STOPPED,reason='STOP requested'); return None
        fn=self.a.get(name)
        if not callable(fn):
            self.run.diagnostics.error(self.run.state.value, 'MISSING_ADAPTER',
                                       f'missing adapter: {name}', error_class=ErrorClass.UNSUPPORTED_STATE)
            self.run.stop_unknown(f'missing adapter: {name}'); return None
        try:
            value=fn(*args,**kw)
        except Exception as exc:
            self.run.diagnostics.error(self.run.state.value, 'ADAPTER_EXCEPTION',
                                       f'{name} failed: {exc}', error_class=ErrorClass.FATAL)
            self.run.stop_unknown(f'{name} failed: {exc}'); return None
        if value is None or value is False:
            self.run.stop_unknown(f'{name} returned no verified result'); return None
        return value
    def execute(self):
        # A live adapter bundle may expose the already-verified supervised
        # session as one callback while its internal stages remain owned by
        # the existing worker. This keeps controller ownership explicit during
        # the migration without duplicating GDB/input implementations.
        live_session = self.a.get('live_session')
        if callable(live_session):
            try:
                result = live_session(self.stop)
            except Exception as exc:
                self.run.stop_unknown(f'live session failed: {exc}'); return self.run
            if not isinstance(result, Mapping):
                self.run.stop_unknown('live session returned no structured result'); return self.run
            payload=dict(result)
            state=payload.pop('state', CatchState.UNKNOWN)
            self.run.record(state, **payload)
            return self.run
        identity=self._call('battle_ready');
        if identity is None:return self.run
        self.run.record(CatchState.BATTLE_READY,identity=identity)
        # Optional read-only storage baseline. Missing adapter preserves the
        # existing supervised behavior; a failed baseline is a hard stop.
        if callable(self.a.get('storage_baseline')):
            baseline = self._call('storage_baseline', identity)
            if baseline is None: return self.run
            self.run.record(CatchState.BATTLE_READY, storage_baseline=baseline)
        while self.run.attempts < self.run.max_attempts:
            if self._call('open_bag') is None:return self.run
            self.run.record(CatchState.OPEN_BAG)
            ball=self._call('select_ball');
            if ball is None:return self.run
            self.run.record(CatchState.SELECT_BALL,ball=ball)
            if self._call('throw_ball',identity,ball) is None:return self.run
            self.run.attempts += 1; self.run.record(CatchState.THROW_BALL,attempt=self.run.attempts)
            outcome=self._call('wait_result',identity,self.run.attempts)
            if outcome is None:return self.run
            status=str(outcome.get('status') if isinstance(outcome,Mapping) else outcome)
            self.run.record(CatchState.WAIT_FOR_RESULT,outcome=status)
            if status=='BROKE_FREE' and self.run.attempts < self.run.max_attempts:
                if self._call('recheck_identity',identity) is None:return self.run
                self.run.record(CatchState.BROKE_FREE); continue
            if status == 'CAPTURE_SUCCESS_CANDIDATE':
                # A post-capture screen is only a candidate. Promote it only
                # when the optional exact party/PC identity verifier returns
                # fresh evidence for this throw.
                verified = self._call('verify_storage_identity', identity, self.run.attempts)
                if not isinstance(verified, Mapping) or verified.get('status') not in ('CAUGHT', 'VERIFIED_NEW_TARGET'):
                    return self.run.stop_unknown('post-capture candidate lacks fresh target storage identity')
                status = 'CAUGHT'
                self.run.record(CatchState.WAIT_FOR_RESULT, outcome=status, evidence=verified)
            if status!='CAUGHT':
                self.run.reason=f'outcome {status} requires supervised stop'; self.run.record(CatchState.UNKNOWN,reason=self.run.reason); return self.run
            self.run.record(CatchState.POST_CAPTURE)
            post=self._call('post_capture')
            if post is None:return self.run
            # Optional interruption adapter.  The live adapter must return a
            # verified next post-capture state; no default path guesses that a
            # move-learning screen is present.
            if post == 'MOVE_LEARNING':
                self.run.record(CatchState.MOVE_LEARNING)
                resumed = self._call('move_learning')
                if isinstance(resumed, Mapping):
                    post = resumed.get('state')
                else:
                    post = resumed
                if post is None or post is False:
                    return self.run.stop_unknown('move-learning interruption did not complete')
            if post=='POKEDEX_REGISTRATION': self.run.record(CatchState.POKEDEX_REGISTRATION); post=self._call('registration_gate')
            if post=='NICKNAME_PROMPT':
                self.run.record(CatchState.NICKNAME_PROMPT)
                post=self._call('nickname_initialize') if callable(self.a.get('nickname_initialize')) else self._call('nickname_gate')
                if post is None:return self.run
                if isinstance(post,Mapping) and post.get('state') not in ('YES','NO','NICKNAME_PROMPT'):
                    return self.run.stop_unknown('nickname cursor was not initialized')
                post='SELECT_NO'
            if post=='SELECT_NO':
                self.run.record(CatchState.SELECT_NO)
                post=self._call('nickname_confirm_no') if callable(self.a.get('nickname_confirm_no')) else self._call('select_no')
                if isinstance(post,Mapping):
                    post=post.get('state')
            # FIELD_PENDING means the nickname menu exited; it is not proof of
            # overworld.  The authoritative two-positive Field adapter must
            # still run below.
            if post not in ('FIELD','FIELD_RETURN','FIELD_PENDING',True): return self.run.stop_unknown('post-capture screen not positively resolved')
            self.run.record(CatchState.FIELD_RETURN); field=self._call('field_return')
            if not field:return self.run.stop_unknown('two-positive Field gate failed')
            self.run.record(CatchState.COMPLETE); return self.run
        self.run.stop_unknown('maximum supervised throws reached'); return self.run
