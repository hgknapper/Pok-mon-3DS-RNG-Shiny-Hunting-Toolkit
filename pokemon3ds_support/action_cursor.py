"""Read-only diagnostic reader for the Gen 6 ActionSelect menu.

The addresses in this module are module/global roots and structure offsets, not
session-specific heap addresses.  Every heap pointer is read from the current
session and checked before it is followed.  This helper deliberately does not
decide whether the menu is active; a separate lifecycle observer is required.
"""

from dataclasses import dataclass


UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class ActionCursor:
    index: int
    previous: int
    root: int
    application: int
    ui_owner: int
    action_select: int
    navigation_child: int
    menu_active: bool = False


@dataclass(frozen=True)
class BattlePhasePointers:
    """Validated battle application/UI owners independent of ActionSelect."""
    root: int
    application: int
    ui_owner: int


class ActionSelectReader:
    """Resolve and validate the live ActionSelect pointer chain.

    ``read(address, size)`` must be a read-only callable returning exactly
    ``size`` bytes.  ``fingerprint`` must return the two live module signature
    byte strings.  A failed read, unstable sample, invalid pointer or unknown
    fingerprint returns ``UNKNOWN`` rather than an actionable cursor.
    """

    ROOT = 0x08156410
    BATTLE_SIGNATURE = (0x00736D44, bytes.fromhex("70402de908d04de2b010d1e10040a0e1"))
    COMMAND_SIGNATURE = (0x00737784, bytes.fromhex("f8402de90040a0e1d45084e20d0091e8"))
    APP_VPTR = 0x00783FC0
    ACTION_VPTR = 0x00784284
    POINTER_MIN, POINTER_MAX = 0x08000000, 0x09000000

    def __init__(self, read, fingerprint=None):
        self.read = read
        self.fingerprint = fingerprint

    @staticmethod
    def _u32(data, offset=0):
        if len(data) < offset + 4:
            raise ValueError("short word")
        return int.from_bytes(data[offset:offset + 4], "little")

    @classmethod
    def _pointer(cls, value):
        if not (cls.POINTER_MIN <= value < cls.POINTER_MAX and value % 4 == 0):
            raise ValueError("invalid guest pointer")
        return value

    def _read(self, address, size):
        data = self.read(address, size)
        if not isinstance(data, (bytes, bytearray)) or len(data) != size:
            raise ValueError("short or invalid memory read")
        return bytes(data)

    def _check_fingerprints(self):
        if self.fingerprint is None:
            return False
        for address, expected in (self.BATTLE_SIGNATURE, self.COMMAND_SIGNATURE):
            if self.fingerprint(address) != expected:
                return False
        return True

    def _sample_once(self):
        phase = self._phase_once()
        if phase == UNKNOWN:
            return UNKNOWN
        root, app, ui = phase.root, phase.application, phase.ui_owner
        owner = self._read(ui, 0x90)
        action = self._pointer(self._u32(owner, 0x7C))
        if action != self._u32(owner, 0x88):
            return UNKNOWN
        action_header = self._read(action, 0x120)
        if self._u32(action_header) != self.ACTION_VPTR:
            return UNKNOWN
        child = self._pointer(self._u32(action_header, 0x11C))
        nav = self._read(child, 0x18)
        index, previous = nav[0x14], nav[0x15]
        if index > 3 or previous > 3:
            return UNKNOWN
        if self._read(child + 0x14, 2) != bytes((index, previous)):
            return UNKNOWN
        return ActionCursor(index, previous, root, app, ui, action, child)

    def _phase_once(self):
        """Resolve only the application/UI chain, without ActionSelect."""
        if not self._check_fingerprints():
            return UNKNOWN
        root = self._pointer(self._u32(self._read(self.ROOT, 4)))
        app = self._pointer(self._u32(self._read(root + 0x14, 4)))
        app_header = self._read(app, 0x1B4)
        if self._u32(app_header) != self.APP_VPTR:
            return UNKNOWN
        if self._u32(app_header, 0x0C) != root:
            return UNKNOWN
        ui = self._pointer(self._u32(self._read(app + 0x190, 4)))
        owner = self._read(ui, 0x90)
        if self._u32(owner) != app:
            return UNKNOWN
        return BattlePhasePointers(root, app, ui)

    def phase_pointers(self):
        """Return two matching fresh application/UI resolutions or UNKNOWN."""
        try:
            first = self._phase_once()
            second = self._phase_once()
            if first == UNKNOWN or second == UNKNOWN or first != second:
                return UNKNOWN
            return first
        except Exception:
            return UNKNOWN

    def sample(self):
        try:
            first = self._sample_once()
            if first == UNKNOWN:
                return UNKNOWN
            second = self._sample_once()
            if second == UNKNOWN or first != second:
                return UNKNOWN
            return first
        except Exception:
            return UNKNOWN
