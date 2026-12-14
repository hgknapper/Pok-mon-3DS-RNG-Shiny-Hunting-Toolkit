"""Gameplay pulse policy. Host F6/focus/speed hotkeys are deliberately excluded."""
import math

def gameplay_hold(speed_percent=100, base_hold=.1, effective_percent=None):
    speed=effective_percent if speed_percent==0 else speed_percent
    if speed is None or not math.isfinite(speed) or speed<=0:
        raise ValueError('A positive measured speed is required for unthrottled pulses')
    if not .02<=base_hold<=.2:raise ValueError('Unsupported base gameplay hold')
    return max(.020,min(.2,base_hold*100/speed))
