#!/usr/bin/env python3
"""Run the PARC revocation comparison suite and build the report.

Usage:
    python3 run_experiment.py [--seeds 30] [--out results]

Stdlib only. Outputs JSON/CSV/SVG/Markdown/HTML under --out.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "src"))

from parc.experiment import run_all  # noqa: E402
from parc.report import build_report  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="PARC parallel-job controller experiment")
    ap.add_argument("--seeds", type=int, default=30,
                    help="number of paired random seeds (default: 30)")
    ap.add_argument("--out", default=os.path.join(ROOT, "results"),
                    help="output directory (default: results/)")
    args = ap.parse_args()

    seeds = list(range(args.seeds))
    print(f"[parc] running {len(seeds)} paired seeds × 2 policies "
          f"(+ cancel arm + ownership probe) ...", flush=True)
    data = run_all(seeds, args.out)
    report_paths = build_report(args.out, data)
    agg = data["aggregate"]
    k, d = agg["whole_kill"], agg["return_unused_drain"]
    probe = data["probe"]
    with open(data["paths"]["cancel"], encoding="utf-8") as fh:
        cancel = json.load(fh)

    print("\n================ 结果摘要 (跨种子均值) ================")
    print(f"{'指标':34s} {'A 整次撤销':>14s} {'B 退回未用':>14s}")
    for label, key, nd in [
        ("makespan (s)", "finish_time__mean", 1),
        ("排队等待总时长 (s)", "total_queue_wait_s__mean", 0),
        ("撤销恢复等待 (s)", "revoke_recovery_wait_s__mean", 1),
        ("重复处理尝试 (次)", "duplicate_attempts__mean", 2),
        ("撤销回收分片 (片)", "shards_reclaimed_by_revoke__mean", 2),
        ("无效工作量 (s)", "wasted_work_seconds__mean", 1),
        ("硬杀进程 (个)", "executors_killed__mean", 2),
        ("安全排空进程 (个)", "executors_draining__mean", 2),
        ("退回空闲额度 (槽)", "unused_alloc_slots_returned_at_revoke__mean", 2),
    ]:
        print(f"{label:34s} {k.get(key, 0):>14,.{nd}f} {d.get(key, 0):>14,.{nd}f}")
    print("--------------------------------------------------------")
    print(f"归属竞赛: 校验开启重复输出={probe['arms']['validated']['duplicate_outputs']} "
          f"/ 无校验={probe['arms']['unvalidated']['duplicate_outputs']} "
          f"-> 防重复={probe['ownership_check_prevents_duplicate']}")
    print(f"取消臂: {cancel['seeds']} seeds; 注入迟到授权拒绝="
          f"{cancel['injected_late_receipts_total']}（另自然迟到 "
          f"{cancel['natural_late_grants_rejected_total']}）; 重复回执拦截="
          f"{cancel['duplicate_receipts_rejected_total']}; 陈旧完成拒绝="
          f"{cancel['stale_completion_rejected_total']}; "
          f"配额全归还={cancel['all_pool_returned']}")
    print("\n[parc] 产物:")
    for name, p in sorted(report_paths.items()):
        if isinstance(p, dict):
            for kk, vv in p.items():
                print(f"  {kk:12s} {vv}")
        else:
            print(f"  {name:12s} {p}")
    print(f"  report      {report_paths['markdown']}")
    print(f"  html        {report_paths['html']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
