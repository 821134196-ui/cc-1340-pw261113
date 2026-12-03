# PARC — 并行作业资源控制器

一个**纯 Python 标准库**实现的并行作业资源控制器 + 离散事件仿真对照实验。
它回答一个具体的运维问题：

> 调度器的扩容授予（grant）可能在作业已经缩容之后才到账；撤销时，
> 有的执行进程已经领取数据分片、有的还未启动。撤销应当**整次硬杀重来**，
> 还是**退回尚未使用的承诺、让持有分片的进程安全排空**？两种做法对
> **分片重复处理**和**等待时间**的影响差多少？

仓库内置完整的状态机、异步调度器、围栏（fencing）归属校验、并发扩缩与
数据重排场景，以及 30 个配对随机种子的对照实验、测试套件和零依赖 SVG
图表/报告。

## 快速开始

```bash
# 运行全部单元/集成测试（15 个用例，秒级）
python3 run_tests.py

# 运行 30 个配对种子的完整实验并生成报告（约 1 秒）
python3 run_experiment.py --seeds 30
# 产物写入 results/：REPORT.md、report.html、4 张 SVG、CSV/JSON
```

环境要求：Python 3.10+，**无任何第三方依赖**（图表为手写 SVG）。

## 主要结论（`--seeds 30`，96 分片/run，配对种子）

| 指标（跨种子均值） | A 整次撤销 whole-kill | B 退回未用 + 安全排空 | B 的变化 |
|---|---:|---:|---:|
| 作业完成时间 makespan (s) | 70.4 | 66.5 | **−5.5%** |
| 分片排队等待总时长 (s) | 3,147 | 2,942 | **−6.5%** |
| 撤销恢复等待 (s，仅被回收分片) | 137.4 | **0** | 结构性消除 |
| 重复处理尝试 (次/run) | 14.03 | 6.87 | **−51.1%** |
| 撤销回收分片 (片/run) | 6.50 | **0** | 结构性消除 |
| 无效计算工作量 (s) | 33.4 | 21.1 | −36.7% |
| 硬杀进程 (个/run) | 7.20 | 0 | — |
| 安全排空进程 (个/run) | 0 | 6.50 | — |
| 撤销时取消的在途请求槽位 | 5.80 | 5.80 | 相同 |

- 两种策略在所有权校验开启时，**最终提交的重复输出记录均为 0**；差异在于
  重复**处理尝试**：A 每次撤销平均把 6.5 个已领取分片围栏回队重算，B 对
  撤销点上的在途分片零回收；B 残留的 6.87 次重复尝试来自场景中 5 次
  数据重排（reshuffle migration）的共同基线，两种策略都受其影响。
- 确定性归属竞赛（`parc.verification.completion_race_probe`）：同一竞赛中
  旧世代完成回执迟到，**校验开启 → 拒绝（`stale_generation_completion`），
  输出 1 条、重复 0；关闭校验 → 新旧回执都被接受，输出 2 条、重复 1**。
- 终态取消臂（30 种子，含每种子 1 条取消后注入的迟到授权 + 1 条同 id
  重投）：30 条注入迟到授权全部拒绝，另有 3 条调度器慢尾自然迟到同样
  拒绝；30 条重复回执幂等拦截；26 条陈旧完成回执被围栏拒绝；**所有
  运行结束时调度池配额归零，控制器均到达 `canceled`**。

> 数字由固定种子流产生，`python3 run_experiment.py` 可逐位复现
> （指标取整到 3–4 位小数）。

## 模型与语义

### 事件仿真

`parc.engine.Engine` 用最小堆虚拟时钟（`parc.events.Clock`，事件按
`(time, seq)` 排序、支持取消）驱动：脚本事件（扩缩/重排/撤销/注入）、
调度器 grant 投递、进程启动、分片工作完成、延迟完成回执、1s 采样。
每个 run 使用 4 条独立命名随机流：工作时长 `seed+101`、调度器
`seed+202`、控制器启动/回执延迟 `seed+303`、重排迁移 `seed+404`。

### 资源与进程生命周期

- 调度器（`parc.scheduler.SchedulerSim`）：64 槽池；请求延迟
  0.8–3.4s，25% 概率走 6–12s 慢尾；授予量 = 空闲池 × 0.55–1.0 比率的
  **部分授予**；授予决策时即预留配额，控制器拒收/多出的槽位通过
  `release_slots()` 归还。
- 控制器（`parc.controller.ResourceController`）维护 `desired` 目标、
  `ScaleRequest`、`GrantReceipt`、`Allocation`、`Executor`。
  执行进程状态机：
  `STARTING → IDLE → WORKING ⇄ IDLE`，撤销/缩容时
  `WORKING → DRAINING → EXITED`（提交当前分片后退出）或
  `→ KILLED`（硬杀）。每个存活槽位恰有一个 Allocation + Executor，
  进程退出/被杀恰好释放 1 个调度槽。
- 缩容（`set_desired`）本身就区分两类额度：STARTING/IDLE 进程立即释放；
  超出目标的 WORKING 进程标记 `pending_exit`，完成当前分片后退出。

### 两种撤销策略（同一时间线、同一种子配对）

| | A `whole_kill` | B `return_unused_drain` |
|---|---|---|
| job `generation` | +1（新世代） | 不变 |
| STARTING/IDLE 进程 | 硬杀 | 立即释放，退回槽位 |
| WORKING 进程 | 硬杀，在途工作计为 wasted | 转 DRAINING，凭票证提交后安全退出 |
| 已认领分片 | `fence_all_claims` 全部回队 | 不回收（DRAINING 进程受重排保护） |
| 在途调度请求 | 全部 CANCELED | 全部 CANCELED |
| 撤销后 | 新世代重新对账申请容量（调度延迟+冷启动+重领） | 仅补对账缺口，在途容量继续服务 |

### 迟到回执的归属校验（fencing）

**授权回执** `on_grant → _classify_grant` 按序四步：

1. 控制器已 `CANCELED` → `late_grant_after_cancel`（拒收并归还配额）；
2. `receipt.generation != controller.generation` →
   `stale_generation_grant`；
3. request id 未知 / 请求已 CANCELED →
   `unknown_request_grant` / `canceled_request_late_grant`；
4. 否则按当前需求预算 `max(0, desired − active_alloc_count())`
   接受 `min(granted, budget)`，超出部分（典型：grant 在缩容后到账）
   以 `accepted_after_scale_down` 接受预算内、余槽归还。

另有 receipt id 幂等表：同一 `receipt_id` 重投只计
`grant_duplicate_receipt`，不重复物化。

**完成回执**：每次认领签发不可变 `ClaimTicket(shard_id, generation,
claim_seq, executor_id, nonce, claimed_at)`；`ShardLedger.commit`
依次校验回执 id 幂等、分片状态、ticket 精确身份与当前 generation，
失败原因细分为 `duplicate_completion_receipt` /
`already_committed` / `stale_generation_completion` /
`claim_fenced_completion` / `stale_ticket_completion` /
`ownership_mismatch`。硬杀时工作/启动定时器取消，但**在途完成回执
事件刻意保留**——它们到达后会被归属校验拒绝，而不是被静默当作新交付。

### 场景

`parc.scenarios.churn_revoke_script`（20 个脚本事件）：
t=0/3/7 扩容 4→8→12；t=11 缩到 7；t=15/25 数据重排（FIFO 队列重排 +
按概率迁移已认领分片，迁移即围栏旧票、回队重领）；t=17/21 扩缩
10→5；t=27/29 扩到 9→13；**t=31 撤销**；t=35–72 继续 6→10→4→8→6→9
扩缩与 t=40/52/68 三次重排。主实验每 run 96 分片，保证撤销时仍有
大量在途工作。`terminal_cancel_script` 在 t=14 终态取消，并在 t=16/17
注入迟到授权与同 id 重投。

### 指标（`parc.metrics`）

- 每次认领记录 `wait_seconds = claim_time − shard.available_at`；
  `total_queue_wait_s` 为所有等待片段求和（对 A/B 公平，不被重领样本
  稀释均值）；`first_claim_wait_p95` 为每分片首次认领等待的跨种子 p95。
- `revoke_recovery_wait_s`：撤销被回收分片在撤销后的第一段认领等待之和。
- `duplicate_attempts = Σ(claim_count − 1)`；
  `duplicate_output_records` 为 ledger 中超过每分片一条的输出记录
  （仅关闭校验的 unsafe 路径会产生）。
- 跨种子聚合 mean/median/p95/sum（`aggregate.json`），并挑选对比最强且
  双策略均完成、撤销确实触发的种子生成 `showcase.json` 时间线。

## 代码结构

```
run_experiment.py        # CLI：跑实验 + 生成 REPORT.md / report.html
run_tests.py             # unittest 发现入口（无需 pytest）
src/parc/
  events.py              # 虚拟时钟、可取消事件堆
  model.py               # 枚举与不可变/运行时数据模型（请求、回执、票证、执行器、分片）
  ledger.py              # 分片队列、ClaimTicket 围栏、commit 所有权校验、重排/迁移
  scheduler.py           # 异步调度器：延迟、慢尾、部分授予、配额记账
  controller.py          # 核心状态机：对账、grant 四步校验、两种撤销、终态取消
  engine.py              # 事件循环、脚本装配、采样、确定性注入
  scenarios.py           # 扩缩/重排/撤销脚本与策略注册表
  metrics.py             # 摘要提取与跨种子聚合
  verification.py        # 确定性迟到完成回执竞赛（校验开/关对照）
  charts.py              # 手写 stdlib SVG（4 张图，色板经 dataviz 校验）
  report.py              # REPORT.md + 自包含 report.html（SVG 内联）
tests/test_parc.py       # 15 个单元/集成测试
results/                 # 运行后生成（CSV/JSON/SVG/MD/HTML）
```

## 测试覆盖

`python3 run_tests.py` 覆盖：ledger 正常提交/陈旧票证/重复回执幂等/
unsafe 重复输出/重排迁移围栏；grant 缩容后预算封顶与余槽归还、终态
取消后迟到授权拒绝与配额归还、重复 grant 幂等、whole-kill 世代围栏；
两种撤销策略在种子 1/4 上的端到端不变量（96→48 分片配置下全部提交、
A 必有回收与硬杀、B 零回收且排空退出、零重复输出）；同种子确定性；
归属竞赛标志；取消臂配额归零；以及 `run_all([0])` 全管线写出全部
产物、四张 SVG 为合法 XML、HTML 内联 4 张图。

## 边界与假设

- 这是**机制可信的离散事件模型**，不是对真实调度器的性能标定；时间
  参数（延迟分布、工作时长）为构造的竞赛窗口而设，结论是策略机制层面
  的因果对照（同时间线、同种子流、单变量为撤销策略）。
- 控制器假设调度器授予与回执最终可达（事件队列不丢事件），但允许任意
  延迟、慢尾与重投；网络分区/回执永久丢失不在建模范围。
- 图表为静态 SVG（每根柱/每条线带 `<title>` 悬停提示）；报告 HTML
  自包含、无外部资源。
