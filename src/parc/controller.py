"""The parallel-job resource controller.

Responsibilities
----------------
* Reconcile a desired slot count against active allocations and open scheduler
  requests, issuing scale requests and accepting partial grants.
* Validate every asynchronous grant receipt by correlation id, receipt
  idempotency, job generation (fencing epoch), and current demand budget.
  Receipts that fail ownership are rejected and their quota is returned to the
  scheduler.
* Scale in gracefully: release executors that have not claimed a shard now;
  mark busy executors to exit after their current shard commits.
* Revocation strategies:

  - :meth:`revoke_whole_kill` — "整次撤销": bump the job generation, hard-kill
    every executor, release every commitment, fence all claims and restart the
    desired capacity in a new attempt.  Late receipts fail generation/ownership
    checks.
  - :meth:`revoke_return_unused_drain` — "退回未用承诺": immediately return
    quotas backed by STARTING/IDLE executors and cancel open requests; mark
    busy executors DRAINING so they finish and commit their current shard
    exactly once before exiting.  The job generation is preserved.
* Terminal :meth:`cancel_terminal` for the explicit "cancelled job + late
  receipts" ownership check.
"""

from __future__ import annotations

import itertools
from collections import Counter
from typing import TYPE_CHECKING, Any

from .model import (
    AllocState,
    Allocation,
    CompletionReceipt,
    ExecState,
    Executor,
    GrantReceipt,
    JobState,
    RequestStatus,
    ScaleRequest,
)

if TYPE_CHECKING:
    from .engine import Engine
    from .ledger import ShardLedger
    from .scheduler import SchedulerSim


class ResourceController:
    def __init__(self, engine: "Engine", ledger: "ShardLedger",
                 scheduler: "SchedulerSim", rng, start_delay=(0.35, 0.95),
                 ack_delay=(0.05, 0.5), ack_slow=(0.6, 1.5), ack_slow_prob=0.18) -> None:
        self.engine = engine
        self.ledger = ledger
        self.scheduler = scheduler
        self.rng = rng
        self.start_delay = start_delay
        self.ack_delay = ack_delay
        self.ack_slow = ack_slow
        self.ack_slow_prob = ack_slow_prob

        self.job_id = "parallel-job"
        self.generation = 1
        self.state = JobState.ACTIVE
        self.desired = 0

        self.requests: dict[str, ScaleRequest] = {}
        self.allocations: dict[str, Allocation] = {}
        self.executors: dict[str, Executor] = {}
        self.seen_grant_receipts: set[str] = set()

        self.counters: Counter[str] = Counter()
        self.audit: list[dict[str, Any]] = []
        self.wasted_work_seconds = 0.0
        self.revoke_count = 0
        self.last_revoke: str | None = None
        self.revoke_time: float | None = None
        self.revoke_reclaimed_sids: list[int] = []

        self._req_seq = itertools.count(1)
        self._alloc_seq = itertools.count(1)
        self._exec_seq = itertools.count(1)
        self._completion_seq = itertools.count(1)

    # ------------------------------------------------------------------ #
    # Audit / accounting helpers
    # ------------------------------------------------------------------ #
    def log(self, event: str, **fields: Any) -> None:
        self.audit.append({"t": round(self.engine.clock.now, 4), "event": event, **fields})

    def active_alloc_count(self) -> int:
        return sum(1 for a in self.allocations.values() if a.state == AllocState.ACTIVE)

    def alive_executors(self) -> list[Executor]:
        return [e for e in self.executors.values()
                if e.state not in (ExecState.EXITED, ExecState.KILLED)]

    # ------------------------------------------------------------------ #
    # Desired capacity & reconciliation
    # ------------------------------------------------------------------ #
    def set_desired(self, now: float, desired: int, note: str = "") -> None:
        old = self.desired
        self.desired = max(0, int(desired))
        self.counters["desired_changes"] += 1
        self.log("desired", old=old, new=self.desired, note=note)
        self._scale_in(now)
        self.reconcile(now)

    def reconcile(self, now: float) -> None:
        """Issue scheduler requests for the slot deficit."""
        if self.state != JobState.ACTIVE:
            return
        active = self.active_alloc_count()
        open_slots = sum(r.slots for r in self.requests.values()
                         if r.status == RequestStatus.OPEN)
        need = self.desired - active - open_slots
        if need > 0:
            self._issue_request(now, need)

    def _issue_request(self, now: float, slots: int) -> ScaleRequest:
        rid = f"R{next(self._req_seq):04d}"
        req = ScaleRequest(
            req_id=rid, issued_at=now, slots=slots,
            desired_at_issue=self.desired, generation=self.generation,
        )
        self.requests[rid] = req
        self.scheduler.submit(req)  # decides partial grant + schedules delivery
        self.counters["requests_issued"] += 1
        self.log("request_issued", req=rid, slots=slots,
                 generation=self.generation, desired=self.desired)
        return req

    def _scale_in(self, now: float) -> None:
        """Graceful scale-down: return unused slots now; mark busy ones to exit."""
        # 1) STARTING / IDLE executors hold no shard -> their commitment is unused.
        for e in sorted(self.alive_executors(), key=lambda x: x.eid):
            if self.active_alloc_count() <= self.desired:
                break
            if e.state in (ExecState.STARTING, ExecState.IDLE):
                self.release_executor(now, e, "scale_in_unused")
                self.counters["scale_in_unused_returned"] += 1

        # 2) Busy executors beyond target finish their current shard then exit.
        excess = self.active_alloc_count() - self.desired
        busy = [e for e in sorted(self.alive_executors(), key=lambda x: x.eid)
                if e.state == ExecState.WORKING and not getattr(e, "pending_exit", False)]
        for e in busy[:max(0, excess)]:
            e.pending_exit = True  # type: ignore[attr-defined]
            self.counters["scale_in_busy_marked"] += 1
            self.log("scale_in_mark_drain", executor=e.eid, shard=e.current_shard)

    # ------------------------------------------------------------------ #
    # Grant receipt handling — ownership validation
    # ------------------------------------------------------------------ #
    def on_grant(self, now: float, receipt: GrantReceipt) -> None:
        self.counters["grant_receipts_total"] += 1
        if receipt.receipt_id in self.seen_grant_receipts:
            self.counters["grant_duplicate_receipt"] += 1
            self.log("grant_duplicate", receipt=receipt.receipt_id, req=receipt.req_id)
            return
        self.seen_grant_receipts.add(receipt.receipt_id)

        accepted, reason = self._classify_grant(now, receipt)
        self.counters[f"grant_{reason}"] += 1
        self.log("grant_decision", receipt=receipt.receipt_id, req=receipt.req_id,
                 granted=receipt.slots, accepted=accepted, reason=reason,
                 receipt_generation=receipt.generation,
                 current_generation=self.generation)

        if accepted > 0:
            req = self.requests.get(receipt.req_id)
            if req is not None and req.status == RequestStatus.OPEN:
                req.status = RequestStatus.SETTLED
                req.granted_slots = receipt.slots
                req.settled_at = now
            self._materialize(now, receipt, accepted)

        unaccepted = receipt.slots - accepted
        if unaccepted > 0:
            # Return quota that belongs to no live, accepted commitment.
            self.scheduler.release_slots(unaccepted, reason)
            self.counters["grant_slots_returned"] += unaccepted

        self.drive_claims(now)
        self.reconcile(now)

    def _classify_grant(self, now: float, receipt: GrantReceipt) -> tuple[int, str]:
        """Return ``(slots_to_accept, reason)`` after ownership validation."""
        if self.state == JobState.CANCELED:
            return 0, "late_grant_after_cancel"
        if receipt.generation != self.generation:
            return 0, "stale_generation_grant"
        req = self.requests.get(receipt.req_id)
        if req is None:
            return 0, "unknown_request_grant"
        if req.status == RequestStatus.CANCELED:
            return 0, "canceled_request_late_grant"

        # The receipt is owned by a live, current request.  Accept only up to
        # the capacity the current desired level still needs — a grant that
        # arrives after scale-down yields excess quota that is returned.
        budget = max(0, self.desired - self.active_alloc_count())
        accepted = min(receipt.slots, budget)
        if accepted == receipt.slots:
            if receipt.slots < req.slots:
                return accepted, "accepted_scheduler_partial"
            return accepted, "accepted_full"
        if accepted == 0:
            return 0, "grant_beyond_current_demand"
        return accepted, "accepted_after_scale_down"

    def _materialize(self, now: float, receipt: GrantReceipt, slots: int) -> None:
        """Create one Allocation + STARTING Executor per accepted slot."""
        for i in range(slots):
            alloc = Allocation(
                alloc_id=f"A{next(self._alloc_seq):05d}",
                grant_receipt_id=receipt.receipt_id,
                req_id=receipt.req_id,
                generation=self.generation,
                slot_index=i,
                granted_at=now,
            )
            self.allocations[alloc.alloc_id] = alloc

            eid = f"E{next(self._exec_seq):05d}"
            executor = Executor(eid=eid, alloc=alloc, state=ExecState.STARTING,
                                started_at=now)
            delay = self.rng.uniform(*self.start_delay)
            executor.start_event = self.engine.clock.schedule(
                delay, "exec_start", eid)
            self.executors[eid] = executor
            self.counters["executors_spawned"] += 1

    # ------------------------------------------------------------------ #
    # Executor lifecycle
    # ------------------------------------------------------------------ #
    def on_exec_start(self, now: float, eid: str) -> None:
        e = self.executors.get(eid)
        if e is None or e.state != ExecState.STARTING:
            return  # start was cancelled (unused commitment returned)
        e.state = ExecState.IDLE
        e.ready_at = now
        self.drive_claims(now)

    def release_executor(self, now: float, e: Executor, reason: str,
                         *, hard: bool = False) -> None:
        """Release the executor's commitment.

        Graceful release cancels startup/work timers but leaves an already
        in-flight completion receipt alive so it can be ownership-checked.
        """
        if e.state in (ExecState.EXITED, ExecState.KILLED):
            return
        self.engine.clock.cancel(e.start_event)
        self.engine.clock.cancel(e.work_event)

        e.alloc.state = AllocState.RELEASED
        e.alloc.released_at = now
        e.alloc.release_reason = reason
        self.scheduler.release_slots(1, reason)

        if hard:
            if e.work_started_at is not None:
                self.wasted_work_seconds += max(0.0, now - e.work_started_at)
            e.state = ExecState.KILLED
            e.kill_at = now
            self.counters["executors_killed"] += 1
        else:
            e.state = ExecState.EXITED
            e.exits_at = now
            self.counters["executors_exited_gracefully"] += 1
        self.log("executor_release", executor=e.eid, reason=reason,
                 hard=hard, shard=e.current_shard)

    def on_work_done(self, now: float, eid: str, ticket: Any) -> None:
        """An executor finished processing its shard; emit a delayed receipt."""
        e = self.executors.get(eid)
        if e is None or e.state in (ExecState.KILLED, ExecState.EXITED):
            return  # timer survived? guard anyway
        receipt = CompletionReceipt(
            receipt_id=f"C{next(self._completion_seq):06d}",
            shard_id=ticket.shard_id,
            ticket=ticket,
            executor_id=eid,
            produced_at=now,
        )
        if self.rng.random() < self.ack_slow_prob:
            ack = self.rng.uniform(*self.ack_delay) + self.rng.uniform(*self.ack_slow)
        else:
            ack = self.rng.uniform(*self.ack_delay)
        e.completion_event = self.engine.clock.schedule(ack, "completion", receipt)
        self.counters["completion_receipts_emitted"] += 1

    def on_completion(self, now: float, receipt: CompletionReceipt) -> None:
        e = self.executors.get(receipt.executor_id)
        result = self.ledger.commit(receipt, now, self.generation)
        self.counters[f"completion_{result.reason}"] += 1

        if result.accepted:
            if e is not None and e.state in (ExecState.WORKING, ExecState.DRAINING):
                e.current_ticket = None
                e.current_shard = None
                e.claims_done += 1
                should_exit = e.state == ExecState.DRAINING or getattr(e, "pending_exit", False)
                if should_exit:
                    reason = "drain_complete" if e.state == ExecState.DRAINING else "scale_in_complete"
                    self.release_executor(now, e, reason)
                    self.reconcile(now)
                else:
                    e.state = ExecState.IDLE
                    self.drive_claims(now)
            if self.ledger.all_committed():
                self.engine.mark_finished(now)
            return

        # Rejected receipt: the claim was fenced (reshuffle migration, whole
        # revoke, or stale generation).  Account the wasted work and return the
        # surviving executor to the claim pool if it is still working.
        stale_reasons = {
            "stale_ticket_completion", "claim_fenced_completion",
            "stale_generation_completion",
        }
        if result.reason in stale_reasons and e is not None and e.state == ExecState.WORKING:
            self.wasted_work_seconds += e.work_duration or 0.0
        if e is not None and e.state == ExecState.WORKING:
            e.current_ticket = None
            e.current_shard = None
            e.state = ExecState.IDLE
            self.drive_claims(now)
        # KILLED / EXITED / DRAINING executors need no further action; the
        # rejection itself is the ownership-validation result.

    # ------------------------------------------------------------------ #
    # Claim dispatch
    # ------------------------------------------------------------------ #
    def drive_claims(self, now: float) -> None:
        """Give every ready (IDLE) executor a pending shard."""
        for e in sorted(self.executors.values(), key=lambda x: x.eid):
            if e.state != ExecState.IDLE or e.current_ticket is not None:
                continue
            ticket = self.ledger.claim(now, e.eid, self.generation)
            if ticket is None:
                break
            e.current_ticket = ticket
            e.current_shard = ticket.shard_id
            e.state = ExecState.WORKING
            e.work_started_at = now
            e.work_duration = self.ledger.shards[ticket.shard_id].work
            e.work_event = self.engine.clock.schedule(
                e.work_duration, "work_done", (e.eid, ticket))
            self.counters["shard_claims_dispatched"] += 1

    # ------------------------------------------------------------------ #
    # Revocation strategies
    # ------------------------------------------------------------------ #
    def _cancel_open_requests(self, reason: str) -> int:
        slots = 0
        for req in self.requests.values():
            if req.status == RequestStatus.OPEN:
                req.status = RequestStatus.CANCELED
                req.cancel_reason = reason
                slots += req.slots
                self.counters["open_requests_canceled"] += 1
        return slots

    def revoke_whole_kill(self, now: float, revoke_id: str = "revoke") -> None:
        """Policy A — 整次撤销: tear the whole job attempt down and restart."""
        self.revoke_count += 1
        self.last_revoke = "whole_kill"
        old_generation = self.generation
        self.generation += 1  # fence every old ticket and echoed grant generation

        killed = 0
        for e in list(self.executors.values()):
            if e.state in (ExecState.EXITED, ExecState.KILLED):
                continue
            self.release_executor(now, e, f"whole_revoke:{revoke_id}", hard=True)
            killed += 1

        canceled_req_slots = self._cancel_open_requests(f"whole_revoke:{revoke_id}")
        reclaimed = self.ledger.fence_all_claims(now, f"whole_revoke:{revoke_id}")

        self.counters["revoke_whole_kill"] += 1
        self.counters["shards_reclaimed_by_revoke"] += len(reclaimed)
        self.counters["pending_request_slots_canceled_at_revoke"] += canceled_req_slots
        self.counters["open_requests_canceled_at_revoke_kill"] += 1
        self.revoke_time = now
        self.revoke_reclaimed_sids = list(reclaimed)
        self.log("revoke_whole_kill", revoke=revoke_id, old_generation=old_generation,
                 new_generation=self.generation, killed_executors=killed,
                 reclaimed_shards=reclaimed, canceled_request_slots=canceled_req_slots)

        self.drive_claims(now)   # no alive executors -> no-op
        self.reconcile(now)             # fresh attempt requests current desired

    def revoke_return_unused_drain(self, now: float, revoke_id: str = "revoke") -> None:
        """Policy B — 退回未用承诺 + 安全退出 busy executors."""
        self.revoke_count += 1
        self.last_revoke = "return_unused_drain"

        unused_slots = 0
        drained = 0
        for e in list(self.executors.values()):
            if e.state in (ExecState.EXITED, ExecState.KILLED):
                continue
            if e.state in (ExecState.STARTING, ExecState.IDLE) or e.current_ticket is None:
                # Quota that never backed a claimed shard -> return now.
                self.release_executor(now, e, f"revoke_unused:{revoke_id}")
                unused_slots += 1
            elif e.state == ExecState.WORKING:
                # Holds a claimed shard -> safe drain: finish & commit, then exit.
                e.state = ExecState.DRAINING
                e.pending_exit = True  # type: ignore[attr-defined]
                e.drain_since = now
                drained += 1
                self.counters["executors_draining"] += 1

        canceled_req_slots = self._cancel_open_requests(f"revoke_drain:{revoke_id}")

        self.counters["revoke_return_unused_drain"] += 1
        self.counters["unused_alloc_slots_returned_at_revoke"] += unused_slots
        self.counters["drained_executors_at_revoke"] += drained
        self.counters["pending_request_slots_canceled_at_revoke"] += canceled_req_slots
        self.revoke_time = now
        self.revoke_reclaimed_sids = []
        self.log("revoke_return_unused_drain", revoke=revoke_id,
                 unused_alloc_slots=unused_slots, drained_executors=drained,
                 canceled_request_slots=canceled_req_slots)

        self.drive_claims(now)
        self.reconcile(now)  # replace returned capacity; draining slots still counted

    def cancel_terminal(self, now: float, reason: str = "cancel") -> None:
        """Terminal job cancellation: everything is fenced; late receipts checked."""
        self.state = JobState.CANCELED
        old_generation = self.generation
        self.generation += 1
        killed = 0
        for e in list(self.executors.values()):
            if e.state in (ExecState.EXITED, ExecState.KILLED):
                continue
            self.release_executor(now, e, f"terminal_cancel:{reason}", hard=True)
            killed += 1
        canceled = self._cancel_open_requests(f"terminal_cancel:{reason}")
        reclaimed = self.ledger.fence_all_claims(now, f"terminal_cancel:{reason}")
        self.counters["terminal_cancel"] += 1
        self.revoke_time = now
        self.revoke_reclaimed_sids = list(reclaimed)
        self.log("terminal_cancel", reason=reason, old_generation=old_generation,
                 new_generation=self.generation, killed=killed,
                 reclaimed=len(reclaimed), canceled_slots=canceled)
