"""Guarded preservation interfaces. Save-state I/O is intentionally disabled."""
from dataclasses import dataclass

@dataclass(frozen=True)
class PreservationResult:
    ok: bool
    state_id: str|None = None
    reason: str = ''

class EncounterPreserver:
    def __init__(self, profile, save_state=None):
        self.profile=profile; self.save_state=save_state
        self.protected_state=None

    def create(self, observation):
        if not getattr(observation,'verified',False):
            return PreservationResult(False,reason='encounter is not verified')
        if self.save_state is None:
            return PreservationResult(False,reason='Azahar save-state adapter is not enabled')
        raise NotImplementedError('Save-state adapter requires live validation')

    def restore(self):
        if self.protected_state is None: return PreservationResult(False,reason='no protected state')
        raise NotImplementedError('Recovery requires pointer invalidation and live revalidation')
