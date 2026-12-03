"""Run the comparison suite and persist results (JSON + CSV).

Main paired arms (same scenario timeline, same seed streams):

1. ``whole_kill``          — 整次撤销 + 新世代重启 (policy A).
2. ``return_unused_drain`` — 退回未用承诺 + 安全退出 (policy B).

Supporting verification:

* ``terminal_cancel`` arm — outright cancellation with injected and natural
  late grant receipts; asserts quota is fully returned and the controller
  reaches CANCELED.
* :func:`parc.verification.completion_race_probe` — deterministic late
  completion race with ownership validation on/off.
"""

from __future__ import annotations

import csv
import json
import os
from typing import Any

from .engine import Engine, SimConfig
from .metrics import aggregate, extract_summary
from .scenarios import POLICIES, churn_revoke_script, terminal_cancel_script
from .verification import completion_race_probe


def run_one(seed: int, policy_key: str, *, num_shards: int = 96,
            max_time: float = 260.0, scenario: str = "churn_revoke") -> dict[str, Any]:
    spec = POLICIES[policy_key]
    if scenario == "churn_revoke":
        script = churn_revoke_script(revoke_mode=spec["revoke_mode"])
    elif scenario == "terminal_cancel":
        script = terminal_cancel_script()
    else:  # pragma: no cover
        raise ValueError(scenario)

    cfg = SimConfig(
        num_shards=num_shards,
        max_time=max_time,
        sample_interval=1.0,
        verify_ownership=spec["verify_ownership"],
        auto_finish=spec["verify_ownership"],
    )
    engine = Engine(seed=seed, script=script, revoke_mode=spec["revoke_mode"], config=cfg)
    engine.run()
    return extract_summary(
        engine, seed=seed, policy=policy_key, scenario=scenario,
        label=spec["label"],
    )


def run_cancel_verification(seeds: list[int]) -> list[dict[str, Any]]:
    out = []
    for seed in seeds:
        script = terminal_cancel_script()
        cfg = SimConfig(num_shards=24, max_time=45.0, sample_interval=1.0)
        engine = Engine(seed=seed, script=script,
                        revoke_mode="terminal_cancel", config=cfg)
        engine.run()
        s = extract_summary(engine, seed=seed, policy="terminal_cancel",
                            scenario="terminal_cancel",
                            label="终态取消 + 迟到回执归属校验")
        s["pool_allocated_at_end"] = engine.scheduler.allocated_slots
        s["controller_state"] = engine.controller.state.value
        out.append(s)
    return out


def select_showcase(runs: list[dict[str, Any]]) -> int:
    """Pick a seed with a strong, fully-completed policy contrast."""
    by_seed: dict[int, dict[str, dict[str, Any]]] = {}
    for r in runs:
        by_seed.setdefault(r["seed"], {})[r["policy"]] = r
    best_seed = None
    best_score = -1.0
    for seed, arms in by_seed.items():
        k = arms.get("whole_kill")
        d = arms.get("return_unused_drain")
        if not k or not d:
            continue
        if k["stop_reason"] != "all_committed" or d["stop_reason"] != "all_committed":
            continue
        if not k["revoke_fired"] or not d["revoke_fired"]:
            continue
        score = (k["shards_reclaimed_by_revoke"]
                 + max(0, k["finish_time"] - d["finish_time"]) * 0.5
                 + (k["duplicate_attempts"] - d["duplicate_attempts"]))
        if score > best_score:
            best_score = score
            best_seed = seed
    return best_seed if best_seed is not None else runs[0]["seed"]


def write_results(outdir: str, main_runs: list[dict[str, Any]],
                  cancel_runs: list[dict[str, Any]],
                  probe: dict[str, Any]) -> dict[str, str]:
    os.makedirs(outdir, exist_ok=True)
    all_runs = main_runs + cancel_runs
    agg = aggregate(main_runs)

    csv_path = os.path.join(outdir, "runs.csv")
    cols = ["seed", "policy", "scenario", "verify_ownership", "stop_reason",
            "revoke_fired", "committed", "num_shards", "finish_time",
            "total_queue_wait_s", "mean_shard_queue_wait_s",
            "first_claim_wait_mean", "first_claim_wait_p95",
            "queue_wait_mean", "queue_wait_p95", "revoke_recovery_wait_s",
            "shard_latency_mean", "shard_latency_p95",
            "claims_total", "duplicate_attempts", "duplicate_output_records",
            "shards_reclaimed_by_revoke", "stale_completion_rejected",
            "stale_grant_rejected", "executors_killed", "executors_draining",
            "executors_exited_gracefully",
            "unused_alloc_slots_returned_at_revoke",
            "pending_request_slots_canceled_at_revoke",
            "grant_slots_returned", "wasted_work_seconds",
            "scheduler_released_slots", "pool_allocated_at_end",
            "controller_state"]
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in all_runs:
            w.writerow(r)

    agg_path = os.path.join(outdir, "aggregate.json")
    with open(agg_path, "w", encoding="utf-8") as fh:
        json.dump(agg, fh, ensure_ascii=False, indent=2)

    raw_path = os.path.join(outdir, "raw_runs.json")
    slim = [{k: v for k, v in r.items() if k not in ("series", "audit")}
            for r in all_runs]
    with open(raw_path, "w", encoding="utf-8") as fh:
        json.dump(slim, fh, ensure_ascii=False, indent=2)

    showcase_seed = select_showcase(main_runs)
    showcase = {"seed": showcase_seed, "arms": {}}
    for r in main_runs:
        if r["seed"] == showcase_seed and r["policy"] in (
                "whole_kill", "return_unused_drain"):
            showcase["arms"][r["policy"]] = {
                "summary": {k: v for k, v in r.items()
                            if k not in ("series", "audit")},
                "series": r["series"],
                "audit": r["audit"],
            }
    show_path = os.path.join(outdir, "showcase.json")
    with open(show_path, "w", encoding="utf-8") as fh:
        json.dump(showcase, fh, ensure_ascii=False, indent=2)

    injected_late = 0
    injected_duplicate = 0
    natural_late_grants = 0
    for r in cancel_runs:
        for a in r.get("audit", []):
            rid = str(a.get("receipt", ""))
            if a.get("event") == "grant_decision":
                if a.get("reason") == "late_grant_after_cancel":
                    if rid.startswith("GR-INJ-"):
                        injected_late += 1
                    else:
                        natural_late_grants += 1
            elif a.get("event") == "grant_duplicate" and rid.startswith("GR-INJ-"):
                injected_duplicate += 1

    cancel_summary = {
        "seeds": len(cancel_runs),
        "all_pool_returned": all(r.get("pool_allocated_at_end") == 0 for r in cancel_runs),
        "all_controller_canceled": all(r.get("controller_state") == "canceled" for r in cancel_runs),
        # Total late-after-cancel grant rejections (deterministic injections +
        # scheduler grants whose delivery was delayed past the cancel).
        "injected_late_grants_rejected_total": sum(
            r["grant_decisions"].get("grant_late_grant_after_cancel", 0)
            for r in cancel_runs),
        "injected_late_receipts_total": injected_late,
        "natural_late_grants_rejected_total": natural_late_grants,
        "injected_duplicate_receipts_total": injected_duplicate,
        "duplicate_receipts_rejected_total": sum(
            r["grant_decisions"].get("grant_duplicate_receipt", 0)
            for r in cancel_runs),
        "stale_grant_rejected_total": sum(r["stale_grant_rejected"] for r in cancel_runs),
        "stale_completion_rejected_total": sum(r["stale_completion_rejected"] for r in cancel_runs),
        "runs": [{k: v for k, v in r.items() if k not in ("series", "audit")}
                 for r in cancel_runs],
    }
    cancel_path = os.path.join(outdir, "cancel_verification.json")
    with open(cancel_path, "w", encoding="utf-8") as fh:
        json.dump(cancel_summary, fh, ensure_ascii=False, indent=2)

    probe_path = os.path.join(outdir, "ownership_probe.json")
    with open(probe_path, "w", encoding="utf-8") as fh:
        json.dump(probe, fh, ensure_ascii=False, indent=2)

    return {"csv": csv_path, "aggregate": agg_path, "raw": raw_path,
            "showcase": show_path, "cancel": cancel_path, "probe": probe_path,
            "showcase_seed": showcase_seed}


def run_all(seeds: list[int], outdir: str) -> dict[str, Any]:
    main_runs: list[dict[str, Any]] = []
    for seed in seeds:
        for policy_key in ("whole_kill", "return_unused_drain"):
            main_runs.append(run_one(seed, policy_key, num_shards=96))
    cancel_runs = run_cancel_verification(seeds)
    probe = completion_race_probe()
    paths = write_results(outdir, main_runs, cancel_runs, probe)
    return {"main": main_runs, "cancel": cancel_runs, "probe": probe,
            "aggregate": aggregate(main_runs), "paths": paths}
