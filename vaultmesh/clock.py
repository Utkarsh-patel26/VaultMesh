"""Hybrid logical clock.

Stamps are fixed-width strings, so comparing them as text gives a total order that respects
causality even when two computers disagree about the time of day.
"""

import time

MAX_DRIFT_MS = 24 * 3600 * 1000


class Clock:
    def __init__(self, device: str, last: str = "", now=lambda: int(time.time() * 1000)):
        self.device = device
        self._now = now
        self._ms, self._n = 0, 0
        if last:
            self.observe(last)

    @staticmethod
    def millis(stamp: str) -> int:
        return int(stamp[:12], 16) if stamp else 0

    def observe(self, stamp: str) -> None:
        """Move past a stamp seen from elsewhere. Absurdly futuristic stamps are not followed."""
        ms, n = self.millis(stamp), int(stamp[13:17], 16)
        if ms > self._now() + MAX_DRIFT_MS:
            return
        if (ms, n) > (self._ms, self._n):
            self._ms, self._n = ms, n

    def tick(self) -> str:
        now = self._now()
        if now > self._ms:
            self._ms, self._n = now, 0
        else:
            self._n += 1
            if self._n > 0xFFFF:
                self._ms, self._n = self._ms + 1, 0
        return f"{self._ms:012x}-{self._n:04x}-{self.device}"
