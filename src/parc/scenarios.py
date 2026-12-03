"""Scenario scripts: concurrent scale up/down, reshuffles and revocation.

A script is a deterministic timeline of :class:`ScriptEvent` s.  The revocation
event's mode is supplied by the experiment policy so the *same* timeline is
replayed under every strategy (paired comparison).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ScriptEvent:
    t: float
    kind: str                      # "desired" | "reshuffle" | "revoke" | "inject_grant"
    desired: int | None = None
    migrate_prob: float = 0.0
    revoke_id: str = "revoke-1"
    note: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def churn_revoke_script(revoke_mode: str = "whole_kill",
                        revoke_at: float = 31.0) -> list[ScriptEvent]:
    """Main comparison scenario.

    Capacity is churned up and down with overlapping requests and slow
    scheduler receipts; two reshuffles happen before the revocation and three
    after it; the final burst (desired 13 at t=29) leaves requests and freshly
    started executors in flight exactly at revocation time.
    """
    return [
        ScriptEvent(0.0, "desired", desired=4, note="initial footprint"),
        ScriptEvent(3.0, "desired", desired=8, note="scale up +4"),
        ScriptEvent(7.0, "desired", desired=12, note="scale up +4 while previous in flight"),
        ScriptEvent(11.0, "desired", desired=7, note="scale down -5; slow grants may be late"),
        ScriptEvent(15.0, "reshuffle", migrate_prob=0.35, note="rebalance + migrate some claims"),
        ScriptEvent(17.0, "desired", desired=10, note="scale up +3"),
        ScriptEvent(21.0, "desired", desired=5, note="scale down -5"),
        ScriptEvent(25.0, "reshuffle", migrate_prob=0.35, note="reshuffle during churn"),
        ScriptEvent(27.0, "desired", desired=9, note="scale up +4"),
        ScriptEvent(29.0, "desired", desired=13, note="last burst before revocation"),
        ScriptEvent(revoke_at, "revoke", revoke_id="revoke-preempt-1",
                    note=f"revocation handled as {revoke_mode}"),
        ScriptEvent(35.0, "desired", desired=6, note="post-revoke scale down"),
        ScriptEvent(40.0, "reshuffle", migrate_prob=0.30, note="post-revoke reshuffle"),
        ScriptEvent(42.0, "desired", desired=10, note="post-revoke scale up"),
        ScriptEvent(47.0, "desired", desired=4, note="scale down -6"),
        ScriptEvent(52.0, "reshuffle", migrate_prob=0.30, note="reshuffle"),
        ScriptEvent(55.0, "desired", desired=8, note="scale up"),
        ScriptEvent(62.0, "desired", desired=6, note="scale down"),
        ScriptEvent(68.0, "reshuffle", migrate_prob=0.30, note="final reshuffle"),
        ScriptEvent(72.0, "desired", desired=9, note="steady capacity to finish"),
    ]


def terminal_cancel_script(cancel_at: float = 14.0) -> list[ScriptEvent]:
    """Correctness scenario: scale out, then terminal cancel; late receipts flow.

    Two explicit injections guarantee the ownership-check paths even when the
    scheduler's random slow lane is fast: a late grant for a request that was
    cancelled by the terminal cancel, and a redelivery of the same receipt id
    (idempotency check).
    """
    return [
        ScriptEvent(0.0, "desired", desired=4, note="initial"),
        ScriptEvent(2.0, "desired", desired=10, note="big scale-up, slow lane likely"),
        ScriptEvent(6.0, "desired", desired=7, note="scale down before grants arrive"),
        ScriptEvent(cancel_at, "revoke", revoke_id="cancel-job-1",
                    note="terminal cancellation; no restart"),
        ScriptEvent(16.0, "inject_grant",
                    extra={"slots": 3, "match": "latest",
                           "receipt_id": "GR-INJ-LATE-CANCEL-1"},
                    note="late grant after cancellation -> ownership check"),
        ScriptEvent(17.0, "inject_grant",
                    extra={"slots": 3, "match": "latest",
                           "receipt_id": "GR-INJ-LATE-CANCEL-1"},
                    note="redelivered duplicate receipt -> idempotency"),
    ]


SCENARIOS = {
    "churn_revoke": churn_revoke_script,
    "terminal_cancel": terminal_cancel_script,
}

POLICIES = {
    "whole_kill": {
        "label": "整次撤销 (whole-job kill + restart)",
        "revoke_mode": "whole_kill",
        "verify_ownership": True,
    },
    "return_unused_drain": {
        "label": "退回未用承诺 + 安全退出 (return unused commitments, drain)",
        "revoke_mode": "return_unused_drain",
        "verify_ownership": True,
    },
    "unsafe_no_check": {
        "label": "对照: 整次撤销但不做归属校验 (ablation)",
        "revoke_mode": "whole_kill",
        "verify_ownership": False,
    },
}
