"""Simulation engine: wires the clock, scheduler, ledger and controller.

The engine owns the virtual-time event loop and dispatches event kinds:

``script``     -> scenario timeline (desired / reshuffle / revoke)
``grant``      -> scheduler GrantReceipt delivery
``exec_start`` -> executor boot finished
``work_done``  -> executor finished shard work (emits a completion receipt)
``completion`` -> delayed CompletionReceipt delivery to the ledger
``sample``     -> periodic time-series snapshot
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from .controller import ResourceController
from .events import Clock, Event
from .ledger import ShardLedger
from .model import ExecState, GrantReceipt
from .scheduler import SchedulerConfig, SchedulerSim


@dataclass
class SimConfig:
    num_shards: int = 48
    work_lo: float = 1.2
    work_hi: float = 4.5
    pool_slots: int = 64
    max_time: float = 200.0
    sample_interval: float = 1.0
    verify_ownership: bool = True
    auto_finish: bool = True


class Engine:
    def __init__(self, seed: int, script: list[Any], revoke_mode: str,
                 config: SimConfig | None = None) -> None:
        self.seed = seed
        self.script = script
        self.revoke_mode = revoke_mode
        self.cfg = config or SimConfig()

        # Independent named RNG streams -> reproducible, decoupled draws.
        self.rng_work = random.Random(seed + 101)
        self.rng_sched = random.Random(seed + 202)
        self.rng_ctrl = random.Random(seed + 303)
        self.rng_reshuffle = random.Random(seed + 404)

        self.clock = Clock()
        work_durations = [
            round(self.rng_work.uniform(self.cfg.work_lo, self.cfg.work_hi), 4)
            for _ in range(self.cfg.num_shards)
        ]
        self.ledger = ShardLedger(
            self.cfg.num_shards, work_durations=work_durations,
            verify_ownership=self.cfg.verify_ownership)
        self.scheduler = SchedulerSim(
            self.clock, self.rng_sched,
            SchedulerConfig(pool_slots=self.cfg.pool_slots))
        self.controller = ResourceController(
            self, self.ledger, self.scheduler, self.rng_ctrl)

        self.handlers = {
            "script": self.on_script,
            "grant": self.on_grant,
            "exec_start": self.on_exec_start,
            "work_done": self.on_work_done,
            "completion": self.on_completion,
            "sample": self.on_sample,
        }

        self.series: list[dict[str, Any]] = []
        self.finished = False
        self.finish_time: float | None = None
        self.stop_reason = "not_run"
        self._script_index = 0
        self._inject_nonce = 0

        self._load_script()
        self._snapshot(0.0)
        self.clock.schedule(self.cfg.sample_interval, "sample")

    # ------------------------------------------------------------------ #
    # Setup / loop
    # ------------------------------------------------------------------ #
    def _load_script(self) -> None:
        for se in self.script:
            self.clock.schedule(0.0, "script", se, at=se.t)

    def run(self) -> "Engine":
        while not self.finished:
            ev = self.clock.pop()
            if ev is None:
                self.stop_reason = "queue_empty"
                break
            if ev.time > self.cfg.max_time:
                self.stop_reason = "max_time"
                break
            handler = self.handlers.get(ev.kind)
            if handler is not None:
                handler(ev)
        if self.finished:
            # Terminal snapshot at the finishing event: the last periodic
            # sample can lag the final commit by up to one interval.
            self._snapshot(self.clock.now)
        if self.finish_time is None:
            self.finish_time = self.clock.now
        if self.stop_reason == "not_run":
            self.stop_reason = "all_committed" if self.finished else "ended"
        return self

    def mark_finished(self, now: float) -> None:
        if self.cfg.auto_finish and not self.finished:
            self.finished = True
            self.finish_time = now
            self.stop_reason = "all_committed"

    # ------------------------------------------------------------------ #
    # Event handlers
    # ------------------------------------------------------------------ #
    def on_script(self, ev: Event) -> None:
        se = ev.payload
        now = self.clock.now
        if se.kind == "desired":
            self.controller.set_desired(now, se.desired, note=se.note)
        elif se.kind == "reshuffle":
            protected = {e.eid for e in self.controller.executors.values()
                         if e.state == ExecState.DRAINING}
            info = self.ledger.reshuffle(now, self.rng_reshuffle,
                                         se.migrate_prob, protected)
            self.controller.log("reshuffle", time=now,
                                migrated=info["migrated"],
                                protected=sorted(protected))
            self.controller.drive_claims(now)
        elif se.kind == "revoke":
            self._dispatch_revoke(now, se.revoke_id)
        elif se.kind == "inject_grant":
            self._inject_grant(now, se.extra or {})

    def _inject_grant(self, now: float, extra: dict[str, Any]) -> None:
        """Synthesize an asynchronous grant receipt arriving on the timeline.

        Used to make ownership-check races deterministic (e.g. a receipt for a
        request cancelled by terminal cancellation).  The scheduler's pool
        accounting is reserved up front, exactly as a real grant decision
        would be.
        """
        c = self.controller
        slots = int(extra.get("slots", 1))
        receipt_id = str(extra.get("receipt_id") or f"GR-INJ-{now:.2f}-{self._inject_nonce}")
        self._inject_nonce += 1

        req_id = extra.get("req_id")
        req = c.requests.get(str(req_id)) if req_id else None
        if req is None and extra.get("match", "latest") == "latest":
            req = max(c.requests.values(), key=lambda r: r.issued_at, default=None)
        generation = extra.get("generation")
        if generation is None:
            generation = req.generation if req is not None else c.generation

        # A redelivered receipt is the same grant decision: reserve only for
        # a receipt id the controller has not seen before.
        if receipt_id not in c.seen_grant_receipts:
            self.scheduler.allocated_slots += slots
            self.scheduler.total_granted_slots += slots
            self.scheduler.grants_sent += 1
        receipt = GrantReceipt(
            receipt_id=receipt_id,
            req_id=req.req_id if req is not None else str(req_id or "R-UNKNOWN"),
            grant_nonce=self._inject_nonce,
            slots=slots,
            decided_at=now,
            generation=int(generation),
        )
        c.on_grant(now, receipt)

    def _dispatch_revoke(self, now: float, revoke_id: str) -> None:
        c = self.controller
        if self.revoke_mode == "whole_kill":
            c.revoke_whole_kill(now, revoke_id)
        elif self.revoke_mode == "return_unused_drain":
            c.revoke_return_unused_drain(now, revoke_id)
        elif self.revoke_mode == "terminal_cancel":
            c.cancel_terminal(now, revoke_id)
        else:  # pragma: no cover - guarded by scenario registry
            raise ValueError(f"unknown revoke_mode: {self.revoke_mode}")

    def on_grant(self, ev: Event) -> None:
        self.controller.on_grant(self.clock.now, ev.payload)

    def on_exec_start(self, ev: Event) -> None:
        self.controller.on_exec_start(self.clock.now, ev.payload)

    def on_work_done(self, ev: Event) -> None:
        eid, ticket = ev.payload
        self.controller.on_work_done(self.clock.now, eid, ticket)

    def on_completion(self, ev: Event) -> None:
        self.controller.on_completion(self.clock.now, ev.payload)

    def on_sample(self, ev: Event) -> None:
        self._snapshot(self.clock.now)
        if not self.finished:
            self.clock.schedule(self.cfg.sample_interval, "sample")

    def _snapshot(self, t: float) -> None:
        c = self.controller
        busy = sum(1 for e in c.executors.values()
                   if e.state in (ExecState.WORKING, ExecState.DRAINING))
        starting = sum(1 for e in c.executors.values() if e.state == ExecState.STARTING)
        idle = sum(1 for e in c.executors.values() if e.state == ExecState.IDLE)
        draining = sum(1 for e in c.executors.values() if e.state == ExecState.DRAINING)
        self.series.append({
            "t": round(t, 3),
            "desired": c.desired,
            "active_slots": c.active_alloc_count(),
            "busy": busy,
            "draining": draining,
            "starting": starting,
            "idle": idle,
            "pending": self.ledger.pending_count(),
            "claimed": self.ledger.claimed_count(),
            "committed": self.ledger.committed_count(),
            "scheduler_allocated": self.scheduler.allocated_slots,
        })
