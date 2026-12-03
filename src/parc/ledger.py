"""Shard ownership ledger.

The ledger is the authority on *who owns a shard right now*.  Claims are
issued as :class:`ClaimTicket` fencing tokens; completion receipts are
accepted only when the token matches the shard's current owner and the job
generation is current.

Reshuffling reorders the pending queue and may migrate a small fraction of
in-flight claims: migrating fences the old ticket and returns the shard to
PENDING, so the old executor's late completion is rejected instead of
producing a duplicate result.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field

from .model import (
    ClaimTicket,
    CompletionReceipt,
    OutputRecord,
    Rejection,
    Shard,
    ShardState,
)


@dataclass
class CommitResult:
    accepted: bool
    reason: str
    output: OutputRecord | None = None


class ShardLedger:
    def __init__(self, num_shards: int, work_durations: list[float] | None = None,
                 verify_ownership: bool = True) -> None:
        self.verify_ownership = verify_ownership
        if work_durations is None:
            work_durations = [2.0 + (i * 0.37) % 4.0 for i in range(num_shards)]
        self.shards: dict[int, Shard] = {
            i: Shard(sid=i, work=work_durations[i], available_at=0.0,
                     first_available_at=0.0)
            for i in range(num_shards)
        }
        # Pending queue as an ordered list of shard ids (FIFO unless reshuffled).
        self.pending_queue: list[int] = list(range(num_shards))
        self.outputs: list[OutputRecord] = []
        self.rejections: list[Rejection] = []
        self._claim_seq: dict[int, int] = {i: 0 for i in range(num_shards)}
        self._nonce = 0
        self._completion_ids_seen: set[str] = set()
        self.stats: Counter[str] = Counter()

    # ------------------------------------------------------------------ #
    # Claims
    # ------------------------------------------------------------------ #
    def claim(self, now: float, executor_id: str, generation: int) -> ClaimTicket | None:
        """Hand the next pending shard to ``executor_id`` under a new ticket."""
        while self.pending_queue:
            sid = self.pending_queue.pop(0)
            shard = self.shards[sid]
            if shard.state != ShardState.PENDING:
                continue  # stale queue entry
            self._claim_seq[sid] += 1
            self._nonce += 1
            ticket = ClaimTicket(
                shard_id=sid,
                generation=generation,
                claim_seq=self._claim_seq[sid],
                executor_id=executor_id,
                nonce=self._nonce,
                claimed_at=now,
            )
            shard.state = ShardState.CLAIMED
            shard.ticket = ticket
            shard.claims.append({
                "claimed_at": now,
                "wait_seconds": round(max(0.0, now - shard.available_at), 4),
                "executor_id": executor_id,
                "generation": generation,
                "claim_seq": ticket.claim_seq,
                "nonce": ticket.nonce,
            })
            self.stats["claims"] += 1
            return ticket
        return None

    def requeue(self, sid: int, now: float, reason: str) -> ClaimTicket | None:
        """Invalidate the current claim and return the shard to PENDING."""
        shard = self.shards[sid]
        old = shard.ticket
        if shard.state == ShardState.CLAIMED:
            self.stats[f"requeue:{reason}"] += 1
            shard.state = ShardState.PENDING
            shard.ticket = None
            shard.available_at = now
            if sid not in self.pending_queue:
                self.pending_queue.append(sid)
        return old

    def fence_all_claims(self, now: float, reason: str) -> list[int]:
        """Requeue every claimed shard (whole-job revocation / generation bump)."""
        sids = [sid for sid, s in self.shards.items() if s.state == ShardState.CLAIMED]
        for sid in sids:
            self.requeue(sid, now, reason)
        return sids

    # ------------------------------------------------------------------ #
    # Reshuffle
    # ------------------------------------------------------------------ #
    def reshuffle(self, now: float, rng: random.Random, migrate_prob: float,
                  protected_executors: set[str] | None = None) -> dict:
        """Reorder pending data and possibly migrate in-flight claims.

        ``protected_executors`` (e.g. draining processes) keep their claims.
        """
        protected_executors = protected_executors or set()
        before_pending = list(self.pending_queue)
        rng.shuffle(self.pending_queue)

        migrated: list[int] = []
        for sid, shard in self.shards.items():
            if shard.state != ShardState.CLAIMED or shard.ticket is None:
                continue
            if shard.ticket.executor_id in protected_executors:
                continue
            if rng.random() < migrate_prob:
                self.requeue(sid, now, "reshuffle_migration")
                migrated.append(sid)
        self.stats["reshuffles"] += 1
        return {
            "time": now,
            "pending_before": before_pending,
            "pending_after": list(self.pending_queue),
            "migrated": migrated,
        }

    # ------------------------------------------------------------------ #
    # Completion / ownership validation
    # ------------------------------------------------------------------ #
    def commit(self, receipt: CompletionReceipt, now: float,
               current_generation: int) -> CommitResult:
        # Idempotency for a redelivered receipt.
        if receipt.receipt_id in self._completion_ids_seen:
            self._reject("duplicate_completion_receipt", receipt.receipt_id, now,
                         "completion receipt id already processed")
            return CommitResult(False, "duplicate_completion_receipt")
        self._completion_ids_seen.add(receipt.receipt_id)

        shard = self.shards.get(receipt.shard_id)
        if shard is None:
            self._reject("unknown_shard", receipt.receipt_id, now,
                         f"shard {receipt.shard_id} does not exist")
            return CommitResult(False, "unknown_shard")

        if not self.verify_ownership:
            # Unsafe baseline: no fencing, every delivered result is recorded.
            dup_index = sum(1 for o in self.outputs if o.sid == shard.sid)
            out = OutputRecord(
                sid=shard.sid, executor_id=receipt.executor_id,
                generation=receipt.ticket.generation,
                claim_seq=receipt.ticket.claim_seq,
                receipt_id=receipt.receipt_id, committed_at=now,
                duplicate_index=dup_index,
            )
            self.outputs.append(out)
            shard.state = ShardState.COMMITTED
            shard.committed_at = now
            self.stats["unsafe_outputs"] += 1
            if dup_index > 0:
                self.stats["unsafe_duplicate_outputs"] += 1
            return CommitResult(True, "accepted_unsafe", out)

        if shard.state == ShardState.COMMITTED:
            self._reject("already_committed", receipt.receipt_id, now,
                         f"shard {shard.sid} already committed")
            return CommitResult(False, "already_committed")

        current = shard.ticket
        mismatch = (
            shard.state != ShardState.CLAIMED
            or current is None
            or current.identity() != receipt.ticket.identity()
            or receipt.ticket.generation != current_generation
        )
        if mismatch:
            why = self._stale_reason(shard, receipt, current_generation)
            self._reject(why, receipt.receipt_id, now,
                         f"shard {shard.sid} ownership validation failed")
            return CommitResult(False, why)

        out = OutputRecord(
            sid=shard.sid, executor_id=receipt.executor_id,
            generation=receipt.ticket.generation,
            claim_seq=receipt.ticket.claim_seq,
            receipt_id=receipt.receipt_id, committed_at=now,
        )
        self.outputs.append(out)
        shard.state = ShardState.COMMITTED
        shard.committed_at = now
        self.stats["committed"] += 1
        return CommitResult(True, "accepted", out)

    def _stale_reason(self, shard: Shard, receipt: CompletionReceipt,
                      current_generation: int) -> str:
        if receipt.ticket.generation != current_generation:
            return "stale_generation_completion"
        if shard.state == ShardState.PENDING or shard.ticket is None:
            return "claim_fenced_completion"
        if shard.ticket is not None and shard.ticket.identity() != receipt.ticket.identity():
            return "stale_ticket_completion"
        return "ownership_mismatch"

    def _reject(self, kind: str, ref_id: str, now: float, detail: str) -> None:
        self.rejections.append(Rejection(kind=kind, ref_id=ref_id, time=now, detail=detail))
        self.stats[kind] += 1

    # ------------------------------------------------------------------ #
    # Aggregates
    # ------------------------------------------------------------------ #
    def all_committed(self) -> bool:
        return all(s.state == ShardState.COMMITTED for s in self.shards.values())

    def committed_count(self) -> int:
        return sum(1 for s in self.shards.values() if s.state == ShardState.COMMITTED)

    def claimed_count(self) -> int:
        return sum(1 for s in self.shards.values() if s.state == ShardState.CLAIMED)

    def pending_count(self) -> int:
        return sum(1 for s in self.shards.values() if s.state == ShardState.PENDING)

    def duplicate_attempts(self) -> int:
        """Claims beyond the first per shard = redundant (re)processing attempts."""
        return sum(max(0, s.claim_count - 1) for s in self.shards.values())

    def duplicate_output_records(self) -> int:
        """Output records beyond one per shard (only possible without fencing)."""
        per_shard: Counter[int] = Counter(o.sid for o in self.outputs)
        return sum(max(0, n - 1) for n in per_shard.values())
