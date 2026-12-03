"""Domain model: jobs, scale requests, grants, allocations, executors, shards.

Every asynchronous receipt carries enough identity to perform *ownership
validation*: the request id it correlates with, the job generation (bumped by
whole-job revocation / restart), and — for shard completions — the exact
``ClaimTicket`` the ledger issued.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class JobState(str, Enum):
    ACTIVE = "active"
    CANCELED = "canceled"  # terminal cancellation; no restart


class RequestStatus(str, Enum):
    OPEN = "open"                # requested, grant receipt not yet processed
    SETTLED = "settled"          # a grant receipt was processed for it
    CANCELED = "canceled"        # controller withdrew it; a late grant may still arrive


class AllocState(str, Enum):
    ACTIVE = "active"
    RELEASED = "released"


class ExecState(str, Enum):
    STARTING = "starting"    # grant accepted, process booting, has not claimed
    IDLE = "idle"            # ready, no shard currently held
    WORKING = "working"      # holds a claimed shard, processing it
    DRAINING = "draining"    # revocation asked it to finish the current shard, then exit
    EXITED = "exited"        # graceful exit after releasing its commitment
    KILLED = "killed"       # hard-terminated by whole-job revocation


class ShardState(str, Enum):
    PENDING = "pending"
    CLAIMED = "claimed"
    COMMITTED = "committed"


# --------------------------------------------------------------------------- #
# Resource side
# --------------------------------------------------------------------------- #


@dataclass
class ScaleRequest:
    req_id: str
    issued_at: float
    slots: int
    desired_at_issue: int
    generation: int
    status: RequestStatus = RequestStatus.OPEN
    granted_slots: int = 0
    settled_at: float | None = None
    cancel_reason: str | None = None


@dataclass(frozen=True)
class GrantReceipt:
    """Asynchronous scheduler allocation result.

    ``generation`` is the job generation the request was issued under; the
    scheduler echoes it so a receipt from a pre-revocation generation can be
    detected even if request records were torn down.
    """

    receipt_id: str
    req_id: str
    grant_nonce: int
    slots: int
    decided_at: float
    generation: int


@dataclass
class Allocation:
    """One granted slot = one commitment lease backing one executor."""

    alloc_id: str
    grant_receipt_id: str
    req_id: str | None
    generation: int
    slot_index: int
    granted_at: float
    state: AllocState = AllocState.ACTIVE
    released_at: float | None = None
    release_reason: str | None = None


@dataclass
class Executor:
    """An execution process backed by one Allocation slot."""

    eid: str
    alloc: Allocation
    state: ExecState
    started_at: float
    ready_at: float | None = None
    current_ticket: ClaimTicket | None = None
    current_shard: int | None = None
    work_started_at: float | None = None
    work_duration: float | None = None
    start_event: Any = None
    work_event: Any = None
    completion_event: Any = None
    pending_exit: bool = False   # scale-in/drain marked: exit after current shard
    drain_since: float | None = None
    kill_at: float | None = None
    exits_at: float | None = None
    claims_done: int = 0


# --------------------------------------------------------------------------- #
# Data side
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ClaimTicket:
    """Fencing token for a shard claim.

    A completion receipt is only accepted when it presents the exact ticket
    currently recorded by the ledger for that shard *and* the current job
    generation.  Re-queueing (whole revoke, reshuffle migration) invalidates
    the old ticket by clearing/replacing the shard's current ticket.
    """

    shard_id: int
    generation: int
    claim_seq: int
    executor_id: str
    nonce: int
    claimed_at: float

    def identity(self) -> tuple[Any, ...]:
        return (self.shard_id, self.generation, self.claim_seq, self.executor_id, self.nonce)


@dataclass(frozen=True)
class CompletionReceipt:
    receipt_id: str
    shard_id: int
    ticket: ClaimTicket
    executor_id: str
    produced_at: float


@dataclass
class Shard:
    sid: int
    work: float
    state: ShardState = ShardState.PENDING
    ticket: ClaimTicket | None = None
    available_at: float = 0.0       # when the current PENDING episode started
    first_available_at: float = 0.0
    committed_at: float | None = None
    claims: list[dict[str, Any]] = field(default_factory=list)

    @property
    def claim_count(self) -> int:
        return len(self.claims)


@dataclass
class OutputRecord:
    """A delivered shard result."""

    sid: int
    executor_id: str
    generation: int
    claim_seq: int
    receipt_id: str
    committed_at: float
    duplicate_index: int = 0  # >0 means a second/third delivery for the shard


@dataclass
class Rejection:
    kind: str
    ref_id: str
    time: float
    detail: str
