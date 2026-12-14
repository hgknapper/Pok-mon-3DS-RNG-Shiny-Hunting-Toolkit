"""Fail-closed, reusable semantic action transactions.

An adapter supplies observations and a classifier.  The executor never infers
that a timeout means an input was lost: only an explicit NO_EFFECT_RETRYABLE
decision can authorize another send.
"""
from dataclasses import dataclass, field
from enum import Enum


class ActionResult(str, Enum):
    SUCCESS = 'SUCCESS'
    NO_EFFECT_RETRYABLE = 'NO_EFFECT_RETRYABLE'
    AMBIGUOUS = 'AMBIGUOUS'
    UNEXPECTED_STATE = 'UNEXPECTED_STATE'
    UNSAFE_TO_RETRY = 'UNSAFE_TO_RETRY'
    STOPPED = 'STOPPED'
    ERROR = 'ERROR'


@dataclass(frozen=True)
class ActionDecision:
    result: ActionResult
    reason: str = ''
    post_state: object = None


@dataclass
class ActionRecord:
    action: str
    attempt: int
    maximum_attempts: int
    pre_state: object
    result: ActionResult
    post_state: object = None
    reason: str = ''
    context: dict = field(default_factory=dict)
    settling: dict = field(default_factory=dict)


@dataclass
class VerifiedActionResult:
    result: ActionResult
    attempts: int
    records: list
    post_state: object = None
    reason: str = ''


@dataclass(frozen=True)
class SettlingResult:
    observation: object
    samples: list = field(default_factory=list)
    elapsed: float = 0.0
    stopped: bool = False


class VerifiedActionExecutor:
    """Execute one semantic action, retrying only an explicit no-effect result."""
    def __init__(self, stop=lambda: False, maximum_attempts=3, release=lambda: None,
                 record=lambda _record: None):
        if maximum_attempts < 1:
            raise ValueError('maximum_attempts must be positive')
        self.stop = stop
        self.maximum_attempts = maximum_attempts
        self.release = release
        self.record = record

    def execute(self, action, precondition, send, observe, classify, context=None,
                settle=None, settle_on=None):
        context = dict(context or {})
        records = []
        for attempt in range(1, self.maximum_attempts + 1):
            if self.stop():
                return self._finish(action, attempt - 1, records, ActionResult.STOPPED,
                                    reason='stop requested', context=context)
            try:
                pre = precondition()
            except BaseException as exc:
                self.release()
                return self._finish(action, attempt - 1, records, ActionResult.ERROR,
                                    reason=f'precondition error: {exc}', context=context)
            if pre is None or getattr(pre, 'valid', True) is False:
                return self._finish(action, attempt - 1, records, ActionResult.UNSAFE_TO_RETRY,
                                    reason='precondition was not positively verified', context=context)
            if self.stop():
                return self._finish(action, attempt - 1, records, ActionResult.STOPPED,
                                    reason='stop requested before input', context=context)
            try:
                send(pre)
            except BaseException as exc:
                self.release()
                return self._finish(action, attempt, records, ActionResult.ERROR,
                                    pre_state=pre, reason=f'action error: {exc}', context=context)
            finally:
                self.release()
            if self.stop():
                return self._finish(action, attempt, records, ActionResult.STOPPED,
                                    pre_state=pre, reason='stop requested after input', context=context)
            try:
                settling = {}
                stopped_during_settle = False
                post = observe(pre)
                settled = None
                if settle is not None and (settle_on is None or settle_on(post)):
                    settled = settle(pre, post)
                    if isinstance(settled, SettlingResult):
                        post = settled.observation
                        settling = dict(samples=settled.samples, elapsed=settled.elapsed)
                        if settled.stopped:
                            decision = ActionDecision(ActionResult.STOPPED, 'stop requested during settling')
                            stopped_during_settle = True
                    if isinstance(settled, tuple) and len(settled) == 2 and isinstance(settled[1], dict):
                        post, settling = settled
                    elif settled is not None and not isinstance(settled, SettlingResult):
                        post = settled
                if not stopped_during_settle:
                    decision = classify(pre, post)
                if not isinstance(decision, ActionDecision):
                    decision = ActionDecision(*decision) if isinstance(decision, tuple) else ActionDecision(decision)
            except BaseException as exc:
                # A missing/late observation is ambiguous, never retryable.
                decision = ActionDecision(ActionResult.AMBIGUOUS, f'observation error: {exc}')
            rec = ActionRecord(action, attempt, self.maximum_attempts, pre,
                               decision.result, decision.post_state, decision.reason, context,
                               settling)
            records.append(rec)
            self.record(rec)
            if decision.result is ActionResult.SUCCESS:
                return VerifiedActionResult(decision.result, attempt, records,
                                            decision.post_state, decision.reason)
            if decision.result is not ActionResult.NO_EFFECT_RETRYABLE:
                return VerifiedActionResult(decision.result, attempt, records,
                                            decision.post_state, decision.reason)
        return VerifiedActionResult(ActionResult.NO_EFFECT_RETRYABLE, self.maximum_attempts,
                                    records, reason='retry limit exhausted')

    def _finish(self, action, attempts, records, result, pre_state=None, reason='', context=None):
        rec = ActionRecord(action, attempts + 1, self.maximum_attempts, pre_state, result,
                           reason=reason, context=dict(context or {}))
        records.append(rec)
        self.record(rec)
        return VerifiedActionResult(result, attempts, records, reason=reason)
