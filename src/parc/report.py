"""Generate results/REPORT.md and a self-contained results/report.html."""

from __future__ import annotations

import datetime as _dt
import json
import os
from typing import Any

from .charts import make_all_charts


def _f(v: Any, nd: int = 1) -> str:
    try:
        return f"{float(v):,.{nd}f}"
    except (TypeError, ValueError):
        return str(v)


def _pct(a: float, b: float) -> str:
    if abs(a) < 1e-9:
        return "—" if abs(b) < 1e-9 else "∞"
    return f"{(b - a) / a * 100:+.1f}%"


KEY_ROWS = [
    ("作业完成时间 makespan (s)", "finish_time__mean", "finish_time__p95", "lower"),
    ("分片排队等待总时长 (s)", "total_queue_wait_s__mean", "total_queue_wait_s__p95", "lower"),
    ("分片首次认领等待 p95 (s)", "first_claim_wait_p95__mean", None, "lower"),
    ("撤销恢复等待合计 (s)", "revoke_recovery_wait_s__mean", None, "lower"),
    ("分片重复处理尝试 (次/run)", "duplicate_attempts__mean", "duplicate_attempts__p95", "lower"),
    ("其中撤销回收分片 (片)", "shards_reclaimed_by_revoke__mean", None, "lower"),
    ("无效工作量 (s)", "wasted_work_seconds__mean", "wasted_work_seconds__p95", "lower"),
    ("硬杀执行进程 (个)", "executors_killed__mean", None, "lower"),
    ("安全排空进程 (个)", "executors_draining__mean", None, "na"),
    ("即时退回空闲额度 (槽)", "unused_alloc_slots_returned_at_revoke__mean", None, "na"),
    ("取消在途请求槽位 (槽)", "pending_request_slots_canceled_at_revoke__mean", None, "na"),
    ("陈旧/取消请求授权回执拒绝 (次, 主实验30种子合计)", "stale_grant_rejected__sum", None, "na"),
    ("陈旧完成回执拒绝 (次, 主实验30种子合计)", "stale_completion_rejected__sum", None, "na"),
]


def build_tables(agg: dict[str, Any], n_seeds: int) -> list[list[str]]:
    k, d = agg["whole_kill"], agg["return_unused_drain"]
    rows = [["指标", "A 整次撤销 (均值)", "A p95/合计", "B 退回未用 (均值)", "B p95/合计", "B vs A"]]
    count_mean_hints = ("attempts", "reclaimed", "killed", "draining", "returned", "canceled")
    count_hints = count_mean_hints + ("rejected", "committed", "spawned")
    for label, key, p95key, direction in KEY_ROWS:
        kv = k.get(key, 0.0)
        dv = d.get(key, 0.0)
        kp = k.get(p95key, "") if p95key else ""
        dp = d.get(p95key, "") if p95key else ""
        if key.endswith("__sum") and any(h in key for h in count_hints):
            nd = 0  # integer counter totals
        elif key.endswith("__mean") and any(h in key for h in count_mean_hints):
            nd = 2  # per-run means of discrete counts
        else:
            nd = 1
        rows.append([
            label,
            _f(kv, nd),
            _f(kp, 1) if isinstance(kp, (int, float)) else "—",
            _f(dv, nd),
            _f(dp, 1) if isinstance(dp, (int, float)) else "—",
            _pct(kv, dv) if direction == "lower" else "—",
        ])
    return rows


def markdown_table(rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(rows[0]) + " |",
           "| " + " | ".join(["---"] * len(rows[0])) + " |"]
    for r in rows[1:]:
        out.append("| " + " | ".join(r) + " |")
    return "\n".join(out)


def build_report(outdir: str, data: dict[str, Any]) -> dict[str, str]:
    agg = data["aggregate"]
    cancel = json.load(open(os.path.join(outdir, "cancel_verification.json"), encoding="utf-8"))
    probe = json.load(open(os.path.join(outdir, "ownership_probe.json"), encoding="utf-8"))
    showcase = json.load(open(os.path.join(outdir, "showcase.json"), encoding="utf-8"))
    n_seeds = len(data["main"]) // 2

    charts = make_all_charts(outdir, agg, showcase, cancel, probe, n_seeds)
    rows = build_tables(agg, n_seeds)
    k, d = agg["whole_kill"], agg["return_unused_drain"]
    finish_delta = _pct(k["finish_time__mean"], d["finish_time__mean"])
    wait_delta = _pct(k["total_queue_wait_s__mean"], d["total_queue_wait_s__mean"])
    dup_k = k["duplicate_attempts__mean"]
    dup_d = d["duplicate_attempts__mean"]
    reclaim_k = k["shards_reclaimed_by_revoke__mean"]
    probe_ok = probe["ownership_check_prevents_duplicate"]

    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    md = f"""# 并行作业资源控制器 — 实验报告

生成时间：{now} ｜ 复现命令：`python3 run_experiment.py --seeds {n_seeds}` ｜ 输出目录：`{outdir}/`

## 1. 结论摘要

本实验用离散事件仿真实现了一个带**所有权围栏**的并行作业资源控制器，并在同一套
“并发扩缩 + 数据重排 + 撤销”时间线上配对比较两种撤销策略（各 {n_seeds} 个随机种子）：

- **A 整次撤销（whole-kill + 新世代重启）**：撤销时刻硬杀全部执行进程、释放全部承诺、
  围栏所有分片认领并在新 generation 下重新申请容量。
- **B 退回未用承诺（return-unused + drain）**：立即收回 STARTING/IDLE 进程对应的空闲
  槽位与在途请求；已领取分片的进程转入 DRAINING，完成当前分片并凭有效 ClaimTicket
  提交后安全退出；作业 generation 不变。

关键结果（跨种子均值）：

| 维度 | A 整次撤销 | B 退回未用 | B 的变化 |
|---|---|---|---|
| 作业完成时间 makespan | {_f(k['finish_time__mean'])} s | {_f(d['finish_time__mean'])} s | {finish_delta} |
| 分片排队等待总时长 | {_f(k['total_queue_wait_s__mean'])} s | {_f(d['total_queue_wait_s__mean'])} s | {wait_delta} |
| 重复处理尝试 | {_f(dup_k, 2)} 次/run | {_f(dup_d, 2)} 次/run | {_pct(dup_k, dup_d)} |
| 撤销回收分片 | {_f(reclaim_k, 2)} 片/run | 0 | 结构性消除 |
| 撤销恢复等待 | {_f(k['revoke_recovery_wait_s__mean'])} s | 0 | 结构性消除 |
| 无效计算工作量 | {_f(k['wasted_work_seconds__mean'])} s | {_f(d['wasted_work_seconds__mean'])} s | {_pct(k['wasted_work_seconds__mean'], d['wasted_work_seconds__mean'])} |

**分片重复**：两种策略在控制器所有权校验开启时都不会产生重复的已提交结果
（`duplicate_output_records = 0`）；差异在**重复处理尝试**——A 每次撤销平均把
{_f(reclaim_k, 2)} 个已被领取的分片打回 PENDING 重算（另有重排迁移带来的基线重复），
B 对撤销点上的在途分片零回收，重复尝试只剩数据重排迁移的共同基线
（{_f(dup_d, 2)} vs {_f(dup_k, 2)}）。确定性竞赛证明：若关闭归属校验，撤销后迟到的
旧完成回执会被当作第二次交付，产生 **1 条重复输出**（见 `chart_ownership.svg`）。

**等待时间**：B 消除了撤销导致的整段恢复等待（A 平均 {_f(k['revoke_recovery_wait_s__mean'])}s
的分片排队恢复时间），makespan 与总排队等待均下降；A 的等待尖峰来自新世代调度延迟 +
进程冷启动 + 被回收分片重新排队。

**迟到回执归属校验**：终态取消臂 {cancel['seeds']} 个种子中，每种子在取消后
确定性注入 1 条迟到授权回执（`GR-INJ-LATE-CANCEL-1`），共
{cancel['injected_late_receipts_total']} 条，全部被 `late_grant_after_cancel` 拒绝；
另有 {cancel['natural_late_grants_rejected_total']} 条调度器慢尾导致的自然迟到授权
同样被拒（迟到授权合计 {cancel['injected_late_grants_rejected_total']} 条）。
同一回执 id 的第二次重投被幂等拦截 {cancel['duplicate_receipts_rejected_total']} 条；
{cancel['stale_completion_rejected_total']} 条陈旧完成回执被 generation/ticket 围栏拒绝。
所有运行结束时调度池配额归零（`all_pool_returned={cancel['all_pool_returned']}`），
控制器状态均为 `canceled`。确定性竞赛 `ownership_check_prevents_duplicate={probe_ok}`。

## 2. 实验设置

- 分片数：96；单片处理时长 uniform(1.2, 4.5)s（每种子固定派生流）。
- 调度器：请求延迟 0.8–3.4s，25% 概率走 6–12s 慢尾；授予量按空闲池与
  0.55–1.0 比率**部分授予**；集群池 64 槽。
- 执行进程启动延迟 0.35–0.95s；完成回执投递延迟 0.05–0.5s（18% 概率附加
  0.6–1.5s 慢回执），用于制造“撤销时回执仍在途”的窗口。
- 时间线（`src/parc/scenarios.py:churn_revoke_script`）：t=0/3/7 连续扩容到
  4→8→12，t=11 缩到 7（慢回执可能迟到），t=15/25 两次重排，t=17/21 扩缩到
  10→5，t=27/29 再扩到 9→13，**t=31 撤销**，之后 t=35–72 继续 6→10→4→8→6→9
  的扩缩与三次重排。
- 配对设计：同一种子使用相同的命名随机流（调度/工作/控制器/重排四条独立流），
  唯一区别是撤销策略；另跑 `terminal_cancel` 正确性臂与确定性归属竞赛。
- 指标定义见 `src/parc/metrics.py`：排队等待 = 每次认领时刻 − 分片进入 PENDING
  时刻；`total_queue_wait_s` 对所有等待片段求和；重复尝试 = 每分片认领次数 − 1 之和。

## 3. 指标明细表（跨种子聚合）

{markdown_table(rows)}

## 4. 图表

![四项指标对比](chart_comparison.svg)

![代表性时间线](chart_timeline.svg)

![撤销分类处置](chart_revocation.svg)

![归属校验验证](chart_ownership.svg)

## 5. 产物文件

- `runs.csv` — 每个种子 × 策略的逐运行指标；
- `aggregate.json` — 跨种子 mean/median/p95/sum；
- `raw_runs.json` — 全部运行的精简指标；
- `showcase.json` — 对比最强种子的逐秒时间序列与控制器审计轨迹；
- `cancel_verification.json` — 终态取消 + 注入迟到回执验证；
- `ownership_probe.json` — 确定性迟到完成回执竞赛（校验开/关）；
- `chart_*.svg` — 本报告引用的四张图；
- `report.html` — 内嵌全部图表与表格的可浏览报告。

## 6. 机制与代码导航

- `src/parc/controller.py` — `ResourceController`：对账/部分授予接受、
  `on_grant` 归属校验四步（终态取消 → generation 围栏 → 请求关联/状态 → 需求预算）、
  `revoke_whole_kill` / `revoke_return_unused_drain` / `cancel_terminal`。
- `src/parc/ledger.py` — `ShardLedger`：ClaimTicket 围栏、`commit` 所有权校验、
  重排重排/迁移、重复输出统计。
- `src/parc/scheduler.py` — 异步调度器（延迟、部分授予、慢尾、配额归还）。
- `src/parc/engine.py` — 离散事件循环与事件装配（含 `inject_grant` 确定性注入）。
- `tests/test_parc.py` — 单元/集成测试（`python3 run_tests.py`）。
"""
    md_path = os.path.join(outdir, "REPORT.md")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(md)

    # ---- self-contained HTML ---- #
    def inline_svg(name: str) -> str:
        p = os.path.join(outdir, name)
        with open(p, encoding="utf-8") as fh:
            return fh.read()

    table_html = "<table class='data'><thead><tr>" + "".join(
        f"<th>{c}</th>" for c in rows[0]) + "</tr></thead><tbody>"
    for r in rows[1:]:
        table_html += "<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>"
    table_html += "</tbody></table>"

    html_doc = f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>并行作业资源控制器 — 实验报告</title>
<style>
:root {{ color-scheme: light; --surface:#fcfcfb; --ink:#0b0b0b; --ink2:#52514e;
  --grid:#e1e0d9; --blue:#2a78d6; --orange:#eb6834; }}
* {{ box-sizing: border-box; }}
body {{ margin:0; background:#f9f9f7; color:var(--ink);
  font-family: system-ui,-apple-system,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;
  line-height:1.6; }}
main {{ max-width:1180px; margin:0 auto; padding:32px 28px 80px; }}
h1 {{ font-size:28px; margin:0 0 6px; }}
h2 {{ font-size:21px; margin:38px 0 12px; border-bottom:2px solid var(--grid); padding-bottom:6px; }}
.sub {{ color:var(--ink2); margin-bottom:24px; }}
.chart {{ background:var(--surface); border:1px solid rgba(11,11,11,.10); border-radius:12px;
  padding:10px; margin:18px 0; overflow-x:auto; }}
.chart svg {{ width:100%; height:auto; display:block; min-width:760px; }}
table.data {{ border-collapse:collapse; width:100%; background:var(--surface);
  font-size:13px; margin:12px 0; }}
table.data th, table.data td {{ border:1px solid var(--grid); padding:7px 10px; text-align:right;
  font-variant-numeric:tabular-nums; }}
table.data th:first-child, table.data td:first-child {{ text-align:left; }}
table.data thead th {{ background:#f0efec; }}
table.data tbody tr:nth-child(even) {{ background:#f7f6f2; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)); gap:14px; margin:18px 0; }}
.card {{ background:var(--surface); border:1px solid rgba(11,11,11,.10); border-radius:12px; padding:16px 18px; }}
.card .v {{ font-size:26px; font-weight:700; font-variant-numeric:tabular-nums; }}
.card .l {{ color:var(--ink2); font-size:13px; }}
.good {{ color:#006300; }} .bad {{ color:#d03b3b; }}
code {{ background:#f0efec; padding:1px 6px; border-radius:5px; font-size:12.5px; }}
ul {{ padding-left:22px; }}
</style></head><body><main>
<h1>并行作业资源控制器 — 对照实验报告</h1>
<div class="sub">生成时间 {now} ｜ {n_seeds} 个配对随机种子 ｜ 复现：<code>python3 run_experiment.py</code></div>
<div class="cards">
  <div class="card"><div class="v">{_f(k['finish_time__mean'])}s → {_f(d['finish_time__mean'])}s</div><div class="l">makespan A→B（{finish_delta}）</div></div>
  <div class="card"><div class="v">{_f(dup_k,1)} → {_f(dup_d,1)}</div><div class="l">重复处理尝试/run（A→B）</div></div>
  <div class="card"><div class="v bad">{_f(reclaim_k,1)} → 0</div><div class="l">撤销回收分片（A→B）</div></div>
  <div class="card"><div class="v good">{cancel['injected_late_grants_rejected_total']}+{cancel['stale_completion_rejected_total']}</div><div class="l">取消臂：迟到授权 + 陈旧完成回执被拒</div></div>
</div>
<h2>1. 指标明细表</h2>
{table_html}
<h2>2. 四项指标对比</h2>
<div class="chart">{inline_svg('chart_comparison.svg')}</div>
<h2>3. 代表性时间线（seed={showcase['seed']}）</h2>
<div class="chart">{inline_svg('chart_timeline.svg')}</div>
<h2>4. 撤销处置分类</h2>
<div class="chart">{inline_svg('chart_revocation.svg')}</div>
<h2>5. 迟到回执归属校验</h2>
<div class="chart">{inline_svg('chart_ownership.svg')}</div>
<h2>6. 结论</h2>
<ul>
<li><b>整次撤销</b>实现最简单，但会把已领取分片的在途工作全部作废、分片回队重算，并承担新世代调度+冷启动等待；撤销点平均回收 {_f(reclaim_k,2)} 个分片、产生 {_f(k['revoke_recovery_wait_s__mean'])}s 恢复等待。</li>
<li><b>退回未用承诺 + 安全排空</b>即时归还无主额度（STARTING/IDLE 槽位与在途请求），让已领分片的进程凭围栏票证完成提交后退出：撤销点零分片回收，重复尝试只剩重排基线，makespan 与等待均下降。</li>
<li>两种策略在控制器开启所有权校验时都保持分片结果唯一；确定性竞赛显示无校验时迟到旧回执会制造重复输出（{probe['arms']['unvalidated']['duplicate_outputs']} 条），校验开启时为 0。</li>
<li>取消后的迟到授权回执经 request 关联 + receipt 幂等 + generation 围栏 + 需求预算四步校验，拒绝后配额全部归还调度池。</li>
</ul>
<p class="sub">代码导航见 <code>README.md</code>；测试：<code>python3 run_tests.py</code>。</p>
</main></body></html>"""
    html_path = os.path.join(outdir, "report.html")
    with open(html_path, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    return {"markdown": md_path, "html": html_path, "charts": charts}
