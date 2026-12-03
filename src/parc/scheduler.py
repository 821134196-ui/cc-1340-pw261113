"""Simulated cluster scheduler.

Models the asynchronous side of resource allocation:

* requests take a random delivery latency (with a slow tail that produces
  receipts arriving after scale-down / revocation);
* grants may be *partial* (the scheduler hands out fewer slots than asked,
  constrained by the free pool and a grant ratio);
* quota is reserved when a grant is decided and returned when the controller
  releases accepted-but-excess or rejected late grants.

The scheduler is deliberately dumb about job epochs: it echoes the
``generation`` carried on the request so the controller can perform
ownership validation on the receipt.
"""

from __future__ import annotations

import random
from dataclasses import dataclass

from .events import Clock
from .model import GrantReceipt, ScaleRequest


@dataclass
class SchedulerConfig:
    pool_slots: int = 64
    latency_lo: float = 0.8
    latency_hi: float = 3.4
    slow_prob: float = 0.25
    slow_lo: float = 6.0
    slow_hi: float = 12.0
    partial_ratio_lo: float = 0.55
    partial_ratio_hi: float = 1.0


class SchedulerSim:
    def __init__(self, clock: Clock, rng: random.Random, config: SchedulerConfig | None = None,
                 event_kind: str = "grant") -> None:
        self.clock = clock
        self.rng = rng
        self.cfg = config or SchedulerConfig()
        self.event_kind = event_kind
        self.allocated_slots = 0          # slots currently held by decided grants
        self.total_granted_slots = 0
        self.total_requested_slots = 0
        self.release_events = 0
        self.released_slots = 0
        self.grants_sent = 0
        self._receipt_seq = 0
        self._nonce = 0

    def submit(self, req: ScaleRequest) -> GrantReceipt:
        """Decide a (possibly partial) grant and schedule its late delivery."""
        cfg = self.cfg
        self.total_requested_slots += req.slots

        if self.rng.random() < cfg.slow_prob:
            latency = self.rng.uniform(cfg.slow_lo, cfg.slow_hi)
        else:
            latency = self.rng.uniform(cfg.latency_lo, cfg.latency_hi)

        free = max(0, cfg.pool_slots - self.allocated_slots)
        ceiling = min(req.slots, free)
        ratio = self.rng.uniform(cfg.partial_ratio_lo, cfg.partial_ratio_hi)
        granted = int(ceiling * ratio)
        if req.slots > 0 and free > 0:
            granted = max(1, min(granted, ceiling))
        granted = max(0, granted)

        # Quota is reserved at grant decision time; the controller returns it
        # for rejected/excess receipts via release_slots().
        self.allocated_slots += granted
        self.total_granted_slots += granted
        self.grants_sent += 1
        self._receipt_seq += 1
        self._nonce += 1
        receipt = GrantReceipt(
            receipt_id=f"GR{self._receipt_seq:05d}",
            req_id=req.req_id,
            grant_nonce=self._nonce,
            slots=granted,
            decided_at=self.clock.now,
            generation=req.generation,
        )
        self.clock.schedule(latency, self.event_kind, receipt)
        return receipt

    def release_slots(self, slots: int, reason: str) -> None:
        """Return granted-but-unwanted quota to the scheduler pool."""
        if slots <= 0:
            return
        self.allocated_slots = max(0, self.allocated_slots - slots)
        self.released_slots += slots
        self.release_events += 1
