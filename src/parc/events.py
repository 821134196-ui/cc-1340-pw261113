"""Discrete-event clock with a min-heap and cancellable events."""

from __future__ import annotations

import heapq
import itertools
from dataclasses import dataclass, field
from typing import Any


@dataclass(order=True)
class Event:
    """A scheduled occurrence on the virtual clock.

    Ordering is ``(time, seq)`` so events at the same timestamp fire in the
    order they were scheduled (setup events first, then events generated while
    the simulation runs).
    """

    time: float
    seq: int
    kind: str = field(compare=False)
    payload: Any = field(default=None, compare=False)
    cancelled: bool = field(default=False, compare=False)


class Clock:
    """Virtual-time event queue."""

    def __init__(self) -> None:
        self._heap: list[Event] = []
        self._seq = itertools.count()
        self.now: float = 0.0

    def schedule(
        self,
        delay: float,
        kind: str,
        payload: Any = None,
        *,
        at: float | None = None,
    ) -> Event:
        """Schedule an event ``delay`` from now, or at absolute time ``at``."""
        t = float(self.now + delay if at is None else at)
        ev = Event(time=t, seq=next(self._seq), kind=kind, payload=payload)
        heapq.heappush(self._heap, ev)
        return ev

    def cancel(self, event: Event | None) -> None:
        """Mark an event cancelled; it is skipped when popped."""
        if event is not None:
            event.cancelled = True

    def pop(self) -> Event | None:
        """Pop the next non-cancelled event, advancing ``now``."""
        while self._heap:
            ev = heapq.heappop(self._heap)
            if ev.cancelled:
                continue
            self.now = ev.time
            return ev
        return None

    def pending(self) -> int:
        return len(self._heap)
