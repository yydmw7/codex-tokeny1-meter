"""Smooth only the provisional display, never counters or calibrated results."""
import math
import time

class StableRate:
    def __init__(self,tau=2.0):
        self.tau=tau;self.key=None;self.value=None;self.at=None

    def update(self,key,raw,kind,now=None):
        now=time.monotonic() if now is None else now
        valid=raw is not None and math.isfinite(raw) and raw>=0
        if key!=self.key or not valid or kind!='recorded_lower_bound':
            self.key=key;self.value=raw if valid else None;self.at=now
        elif self.value is None:
            self.value=raw;self.at=now
        elif now>self.at:
            weight=-math.expm1(-(now-self.at)/self.tau)
            self.value+=weight*(raw-self.value);self.at=now
        return self.value
