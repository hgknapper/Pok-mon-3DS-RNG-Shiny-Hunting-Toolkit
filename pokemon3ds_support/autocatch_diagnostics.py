"""Structured, reusable diagnostics for supervised Auto Catch runs."""
from __future__ import annotations
from dataclasses import dataclass, field
import time, uuid

class ErrorClass:
    RETRYABLE_TRANSIENT = 'RETRYABLE_TRANSIENT'
    WAITING_FOR_OPERATOR = 'WAITING_FOR_OPERATOR'
    STOPPED_UNCERTAIN = 'STOPPED_UNCERTAIN'
    UNSUPPORTED_STATE = 'UNSUPPORTED_STATE'
    FATAL = 'FATAL'

@dataclass
class AutoCatchDiagnostics:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    events: list[dict] = field(default_factory=list)
    _stage: str = ''

    def emit(self, stage, event, *, attempt=0, ball_id=None, ball_name=None,
             identity=None, evidence=None, error_code=None, explanation='',
             gameplay_input_sent=False, retry_safe=False):
        row={'timestamp':time.time(),'run_id':self.run_id,'stage':str(stage),
             'previous_stage':self._stage or None,'event':str(event),
             'attempt':int(attempt),'active_ball_id':ball_id,
             'active_ball_name':ball_name,'identity':identity,
             'evidence_source':evidence,'error_code':error_code,
             'explanation':str(explanation),'gameplay_input_sent':bool(gameplay_input_sent),
             'retry_safe':bool(retry_safe)}
        self.events.append(row); self._stage=str(stage)
        return row

    def error(self, stage, code, explanation, *, error_class=ErrorClass.STOPPED_UNCERTAIN,
              **kwargs):
        row=self.emit(stage,'ERROR',error_code=code,explanation=explanation,**kwargs)
        row['error_class']=error_class
        return row

    def as_dict(self):
        return {'run_id':self.run_id,'events':list(self.events),'last_stage':self._stage}
