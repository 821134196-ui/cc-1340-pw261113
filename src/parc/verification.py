"""Deterministic ownership-validation probes.

These probes replay the exact late-receipt race described in the task with
fixed tokens and compare the controller's fenced ledger against an
unvalidated baseline.  They are also exercised by the unit-test suite.
"""

from __future__ import annotations

from .ledger import ShardLedger
from .model import CompletionReceipt


def completion_race_probe() -> dict:
    """Late completion receipt after whole-job revocation + restart.

    Timeline (virtual seconds):

    * t=0.0  executor E-old claims shard 0 under generation 1 (ticket T1);
    * t=2.0  E-old finishes; its completion receipt C-old is delayed;
    * t=3.0  whole-job revocation fences the claim and requeues the shard;
    * t=3.1  replacement executor E-new claims under generation 2 (T2);
    * t=6.0  E-new's valid completion C-new commits;
    * t=6.2  the stale C-old arrives — ownership validation must reject it.

    The same race is run with ``verify_ownership=False`` to show the duplicate
    output that an unvalidated late receipt would cause.
    """
    arms: dict[str, dict] = {}
    for verify in (True, False):
        ledger = ShardLedger(num_shards=1, work_durations=[2.0],
                             verify_ownership=verify)
        t1 = ledger.claim(now=0.0, executor_id="E-old", generation=1)
        assert t1 is not None
        old = CompletionReceipt(
            receipt_id="C-old", shard_id=0, ticket=t1,
            executor_id="E-old", produced_at=2.0)

        requeued = ledger.requeue(0, now=3.0, reason="whole_revoke")
        assert requeued is not None
        t2 = ledger.claim(now=3.1, executor_id="E-new", generation=2)
        assert t2 is not None
        new = CompletionReceipt(
            receipt_id="C-new", shard_id=0, ticket=t2,
            executor_id="E-new", produced_at=6.0)

        r_old = ledger.commit(old, now=6.0, current_generation=2)
        r_new = ledger.commit(new, now=6.2, current_generation=2)

        arms["validated" if verify else "unvalidated"] = {
            "new_attempt_accepted": r_new.accepted,
            "new_attempt_reason": r_new.reason,
            "late_receipt_accepted": r_old.accepted,
            "late_receipt_reason": r_old.reason,
            "output_records": len(ledger.outputs),
            "duplicate_outputs": ledger.duplicate_output_records(),
            "rejection_kinds": [r.kind for r in ledger.rejections],
        }

    validated = arms["validated"]
    unvalidated = arms["unvalidated"]
    return {
        "race": "late_completion_after_whole_revoke_restart",
        "arms": arms,
        "ownership_check_prevents_duplicate": (
            validated["duplicate_outputs"] == 0
            and unvalidated["duplicate_outputs"] == 1
            and not validated["late_receipt_accepted"]
        ),
    }
