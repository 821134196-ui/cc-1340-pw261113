"""Metrics extraction and cross-seed aggregation."""

from __future__ import annotations

import math
import statistics
from typing import Any

from .engine import Engine


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (p / 100.0)
    lo = math.floor(k)
    hi = math.ceil(k)
    if lo == hi:
        return float(xs[int(k)])
    return float(xs[lo] * (hi - k) + xs[hi] * (k - lo))


def _mean(xs: list[float]) -> float:
    return statistics.fmean(xs) if xs else 0.0


def extract_summary(engine: Engine, *, seed: int, policy: str,
                    scenario: str, label: str = "") -> dict[str, Any]:
    c = engine.controller
    L = engine.ledger

    wait_samples = [float(rec["wait_seconds"])
                    for s in L.shards.values() for rec in s.claims]
    first_claim_waits = [float(s.claims[0]["wait_seconds"])
                         for s in L.shards.values() if s.claims]
    total_queue_wait = sum(wait_samples)
    shard_latencies = [
        float(s.committed_at - s.first_available_at)
        for s in L.shards.values() if s.committed_at is not None
    ]
    # Extra queueing delay imposed by the revoke on the shards it reclaimed.
    revoke_recovery_wait = 0.0
    rt = c.revoke_time
    if rt is not None:
        for sid in c.revoke_reclaimed_sids:
            shard = L.shards.get(sid)
            if shard is None:
                continue
            post = [float(r["wait_seconds"]) for r in shard.claims
                    if float(r["claimed_at"]) >= rt - 1e-9]
            if post:
                revoke_recovery_wait += post[0]
    # Per-shard wall time from its first availability to commit (includes work).
    grant_decisions = {k: v for k, v in c.counters.items() if k.startswith("grant_")}
    completion_outcomes = {k: v for k, v in c.counters.items()
                           if k.startswith("completion_")}
    rejection_kinds = {k: v for k, v in L.stats.items()
                       if k in {
                           "duplicate_completion_receipt", "unknown_shard",
                           "already_committed", "stale_generation_completion",
                           "claim_fenced_completion", "stale_ticket_completion",
                           "ownership_mismatch",
                       } or k.startswith("requeue:")}

    stale_completion_rejected = sum(
        v for k, v in completion_outcomes.items()
        if k in ("completion_stale_ticket_completion",
                 "completion_claim_fenced_completion",
                 "completion_stale_generation_completion",
                 "completion_ownership_mismatch"))
    stale_grant_rejected = sum(
        v for k, v in grant_decisions.items()
        if k in ("grant_late_grant_after_cancel", "grant_stale_generation_grant",
                 "grant_unknown_request_grant", "grant_canceled_request_late_grant"))

    return {
        "seed": seed,
        "policy": policy,
        "label": label,
        "scenario": scenario,
        "verify_ownership": engine.cfg.verify_ownership,
        "stop_reason": engine.stop_reason,
        "num_shards": engine.cfg.num_shards,
        "committed": L.committed_count(),
        "finish_time": round(engine.finish_time or 0.0, 3),
        # Waiting time (PENDING episode -> claim), per claim attempt.
        "queue_wait_mean": round(_mean(wait_samples), 4),
        "queue_wait_p50": round(percentile(wait_samples, 50), 4),
        "queue_wait_p95": round(percentile(wait_samples, 95), 4),
        "queue_wait_max": round(max(wait_samples) if wait_samples else 0.0, 4),
        "wait_samples_n": len(wait_samples),
        # Fairer waiting measures: total queue-wait work-seconds across all
        # pending episodes, and the first-claim wait per shard (comparable
        # across policies because both start from the same t=0).
        "total_queue_wait_s": round(total_queue_wait, 3),
        "mean_shard_queue_wait_s": round(total_queue_wait / max(1, engine.cfg.num_shards), 4),
        "first_claim_wait_mean": round(_mean(first_claim_waits), 4),
        "first_claim_wait_p95": round(percentile(first_claim_waits, 95), 4),
        "revoke_recovery_wait_s": round(revoke_recovery_wait, 3),
        "revoke_fired": c.revoke_count > 0,
        "revoke_time": rt,
        # End-to-end shard latency (first available -> committed).
        "shard_latency_mean": round(_mean(shard_latencies), 4),
        "shard_latency_p95": round(percentile(shard_latencies, 95), 4),
        # Duplication / rework.
        "claims_total": sum(s.claim_count for s in L.shards.values()),
        "duplicate_attempts": L.duplicate_attempts(),
        "duplicate_output_records": L.duplicate_output_records(),
        "stale_completion_rejected": stale_completion_rejected,
        "stale_grant_rejected": stale_grant_rejected,
        # Resource / revocation accounting.
        "requests_issued": c.counters.get("requests_issued", 0),
        "executors_spawned": c.counters.get("executors_spawned", 0),
        "executors_killed": c.counters.get("executors_killed", 0),
        "executors_draining": c.counters.get("executors_draining", 0),
        "executors_exited_gracefully": c.counters.get("executors_exited_gracefully", 0),
        "shards_reclaimed_by_revoke": c.counters.get("shards_reclaimed_by_revoke", 0),
        "unused_alloc_slots_returned_at_revoke": c.counters.get(
            "unused_alloc_slots_returned_at_revoke", 0),
        "pending_request_slots_canceled_at_revoke": c.counters.get(
            "pending_request_slots_canceled_at_revoke", 0),
        "open_requests_canceled": c.counters.get("open_requests_canceled", 0),
        "grant_slots_returned": c.counters.get("grant_slots_returned", 0),
        "wasted_work_seconds": round(c.wasted_work_seconds, 3),
        "scheduler_released_slots": c.scheduler.released_slots,
        "scheduler_granted_slots": c.scheduler.total_granted_slots,
        "grant_decisions": grant_decisions,
        "completion_outcomes": completion_outcomes,
        "rejection_kinds": rejection_kinds,
        "series": engine.series,
        "audit": c.audit,
    }


AGGREGATE_FIELDS = [
    "committed", "finish_time",
    "queue_wait_mean", "queue_wait_p50", "queue_wait_p95", "queue_wait_max",
    "total_queue_wait_s", "mean_shard_queue_wait_s",
    "first_claim_wait_mean", "first_claim_wait_p95",
    "revoke_recovery_wait_s",
    "shard_latency_mean", "shard_latency_p95",
    "claims_total", "duplicate_attempts", "duplicate_output_records",
    "stale_completion_rejected", "stale_grant_rejected",
    "executors_killed", "executors_draining", "executors_exited_gracefully",
    "shards_reclaimed_by_revoke",
    "unused_alloc_slots_returned_at_revoke",
    "pending_request_slots_canceled_at_revoke",
    "grant_slots_returned", "wasted_work_seconds",
    "scheduler_released_slots",
]


def aggregate(runs: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    by_policy: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        by_policy.setdefault(r["policy"], []).append(r)
    for policy, rs in by_policy.items():
        agg: dict[str, float] = {"n": len(rs)}
        for f in AGGREGATE_FIELDS:
            vals = [float(r[f]) for r in rs if isinstance(r.get(f), (int, float))]
            if not vals:
                continue
            agg[f"{f}__mean"] = round(_mean(vals), 4)
            agg[f"{f}__median"] = round(statistics.median(vals), 4)
            agg[f"{f}__p95"] = round(percentile(vals, 95), 4)
            agg[f"{f}__sum"] = round(sum(vals), 4)
        out[policy] = agg
    return out
