"""Dependency-free SVG charts for the experiment report.

Design tokens come from the validated dataviz reference palette:
policy pair blue ``#2a78d6`` / orange ``#eb6834`` (adjacent pair passes all
CVD gates), progress aqua ``#1baf7a``, muted ink/grid tokens, and the
status-critical red reserved for the revocation marker / unsafe outcome.
"""

from __future__ import annotations

import html
import os
from typing import Any

# ---- tokens --------------------------------------------------------------- #
SURFACE = "#fcfcfb"
PAGE = "#f9f9f7"
INK = "#0b0b0b"
INK2 = "#52514e"
MUTED = "#898781"
GRID = "#e1e0d9"
BASE = "#c3c2b7"
BLUE = "#2a78d6"      # policy A: whole-kill (categorical slot 1)
ORANGE = "#eb6834"    # policy B: return-unused-drain (categorical slot 2)
AQUA = "#1baf7a"      # committed / progress (slot 3)
GRAY = "#898781"      # pending measure
RED = "#d03b3b"       # revocation marker / bad outcome (status critical)
GREEN = "#006300"     # improvement delta text
GOOD = "#0ca30c"

FONT = "system-ui,-apple-system,'Segoe UI',Roboto,sans-serif"


def esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


class Svg:
    def __init__(self, w: int, h: int, title: str) -> None:
        self.w, self.h = w, h
        self.p: list[str] = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
            f'viewBox="0 0 {w} {h}" role="img" aria-label="{esc(title)}" '
            f'font-family="{FONT}">',
            f'<rect width="{w}" height="{h}" fill="{SURFACE}"/>',
        ]

    def text(self, x: float, y: float, s: str, size: int = 13, fill: str = INK,
             anchor: str = "start", weight: str = "400", italic: bool = False,
             halo: bool = False, ls: float = 0.0) -> None:
        style = f"font-size:{size}px;fill:{fill};font-weight:{weight};letter-spacing:{ls}px;"
        if italic:
            style += "font-style:italic;"
        halo_attr = f' stroke="{SURFACE}" stroke-width="3.5" paint-order="stroke"' if halo else ""
        self.p.append(
            f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" style="{style}"{halo_attr}>'
            f'{esc(s)}</text>')

    def line(self, x1: float, y1: float, x2: float, y2: float, stroke: str = GRID,
             width: float = 1.0, dash: str | None = None, title: str | None = None) -> None:
        d = f' stroke-dasharray="{dash}"' if dash else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.p.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" '
            f'stroke="{stroke}" stroke-width="{width}"{d}>{t}</line>')

    def rect(self, x: float, y: float, w: float, h: float, fill: str,
             rx: float = 0.0, stroke: str | None = None, sw: float = 1.0,
             title: str | None = None) -> None:
        st = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.p.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'rx="{rx}" fill="{fill}"{st}>{t}</rect>')

    def path(self, d: str, fill: str = "none", stroke: str | None = None,
             width: float = 2.0, dash: str | None = None, title: str | None = None) -> None:
        st = f' stroke="{stroke}" stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"' if stroke else ""
        da = f' stroke-dasharray="{dash}"' if dash else ""
        t = f"<title>{esc(title)}</title>" if title else ""
        self.p.append(f'<path d="{d}" fill="{fill}"{st}{da}>{t}</path>')

    def circle(self, x: float, y: float, r: float, fill: str,
               stroke: str | None = None, sw: float = 1.5) -> None:
        st = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
        self.p.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}"{st}/>')

    def save(self, path: str) -> str:
        self.p.append("</svg>")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.p))
        return path


def rounded_top_bar(x: float, y_top: float, w: float, y_base: float, r: float = 4.0) -> str:
    r = min(r, w / 2, (y_base - y_top))
    return (f"M{x:.1f},{y_base:.1f} L{x:.1f},{y_top + r:.1f} "
            f"Q{x:.1f},{y_top:.1f} {x + r:.1f},{y_top:.1f} "
            f"L{x + w - r:.1f},{y_top:.1f} Q{x + w:.1f},{y_top:.1f} "
            f"{x + w:.1f},{y_top + r:.1f} L{x + w:.1f},{y_base:.1f} Z")


def legend_chips(s: Svg, x: float, y: float, items: list[tuple[str, str, str]],
                 gap: float = 26.0) -> float:
    """Draw color chips + labels; return the x after the row."""
    cx = x
    for color, label, kind in items:
        if kind == "line":
            s.line(cx, y - 4, cx + 26, y - 4, stroke=color, width=3.0)
        elif kind == "dash":
            s.line(cx, y - 4, cx + 26, y - 4, stroke=color, width=2.2, dash="6 4")
        elif kind == "marker":
            s.line(cx + 13, y - 12, cx + 13, y + 4, stroke=color, width=1.8, dash="5 4")
        else:
            s.rect(cx, y - 12, 15, 15, color, rx=3)
        s.text(cx + 32, y + 1, label, size=12.5, fill=INK2)
        cx += 32 + len(label) * 13.2 + gap
    return cx


# --------------------------------------------------------------------------- #
# Chart 1: four metric panels, policy A vs B
# --------------------------------------------------------------------------- #
def chart_comparison(agg: dict[str, Any], n_seeds: int, outdir: str) -> str:
    W, H = 1120, 860
    s = Svg(W, H, "两种撤销策略在四项指标上的跨种子对比")
    s.text(40, 38, "并发扩缩 + 数据重排场景：整次撤销 vs 退回未用承诺", size=21, weight="700")
    s.text(40, 62, f"每根柱为 {n_seeds} 个随机种子的均值；须线为各种子指标的 p95（越短越稳定）",
           size=12.5, fill=INK2)
    legend_chips(s, 40, 92, [
        (BLUE, "A 整次撤销 whole-kill", "bar"),
        (ORANGE, "B 退回未用承诺 + 安全排空", "bar"),
    ])

    panels = [
        ("finish_time", "作业完成时间 makespan (s)", "s", "{:.1f}", True),
        ("total_queue_wait_s", "分片排队等待总时长 (s，所有等待片段求和)", "s", "{:.0f}", True),
        ("duplicate_attempts", "分片重复处理尝试 (次/ run)", "次", "{:.1f}", True),
        ("revoke_recovery_wait_s", "撤销造成的恢复等待 (s，仅被回收分片)", "s", "{:.1f}", True),
    ]
    positions = [(40, 118), (580, 118), (40, 486), (580, 486)]
    for (key, title, unit, fmt, lower_better), (px, py) in zip(panels, positions):
        a = agg["whole_kill"]
        b = agg["return_unused_drain"]
        km = a.get(f"{key}__mean", 0.0)
        kp = a.get(f"{key}__p95", km)
        dm = b.get(f"{key}__mean", 0.0)
        dp = b.get(f"{key}__p95", dm)

        pw, ph = 500, 330
        s.rect(px, py, pw, ph, SURFACE, rx=10, stroke=BASE, sw=1.0)
        s.text(px + 18, py + 30, title, size=15, weight="700")

        # delta badge
        if km > 0.01:
            pct = (km - dm) / km * 100.0
            if abs(pct) >= 0.5:
                if lower_better:
                    txt = f"B 低 {pct:+.0f}%".replace("+", "") if pct >= 0 else f"B 高 {-pct:.0f}%"
                    color = GREEN if pct >= 0 else RED
                else:
                    txt = f"B {pct:+.0f}%"
                    color = GREEN if pct <= 0 else RED
                s.text(px + pw - 18, py + 30, txt, size=13, weight="700",
                       fill=color, anchor="end")
            elif abs(dm) < 0.01 and abs(km) < 0.01:
                s.text(px + pw - 18, py + 30, "两者均为 0", size=12.5,
                       fill=INK2, anchor="end")

        gx, gy, gw, gh = px + 58, py + 58, pw - 80, ph - 108
        vmax = max(kp, dp, km, dm, 1e-9) * 1.22
        def Y(v: float) -> float:
            return gy + gh - min(v / vmax, 1.0) * gh

        for i in range(5):
            v = vmax * i / 4.0
            yy = Y(v)
            s.line(gx, yy, gx + gw, yy, stroke=GRID, width=1)
            s.text(gx - 10, yy + 4, fmt.format(v), size=10.5, fill=MUTED, anchor="end")
        s.line(gx, gy + gh, gx + gw, gy + gh, stroke=BASE, width=1.4)

        centers = [gx + gw * 0.30, gx + gw * 0.70]
        bw = min(92.0, gw * 0.24)
        for cx, mean, p95, color, label in [
            (centers[0], km, kp, BLUE, "A 整次撤销"),
            (centers[1], dm, dp, ORANGE, "B 退回未用"),
        ]:
            ytop = Y(mean)
            s.path(rounded_top_bar(cx - bw / 2, ytop, bw, gy + gh),
                   fill=color, title=f"{label}: 均值 {fmt.format(mean)} {unit}，p95 {fmt.format(p95)}")
            if p95 > mean * 1.02:
                s.line(cx, Y(mean), cx, Y(p95), stroke=INK2, width=1.4)
                s.line(cx - 7, Y(p95), cx + 7, Y(p95), stroke=INK2, width=1.4)
            s.text(cx, ytop - 9, fmt.format(mean), size=15, weight="700",
                   fill=INK, anchor="middle", halo=True)
            s.text(cx, gy + gh + 24, label, size=12.5, fill=INK2, anchor="middle")
        s.text(gx + gw, gy + gh + 44, unit, size=10.5, fill=MUTED, anchor="end")

    s.text(40, 842, "数据来源：results/aggregate.json（python3 run_experiment.py 可复现，固定随机种子流）",
           size=11.5, fill=MUTED)
    return s.save(os.path.join(outdir, "chart_comparison.svg"))


# --------------------------------------------------------------------------- #
# Chart 2: showcase timeline, two policy panels
# --------------------------------------------------------------------------- #
def chart_timeline(showcase: dict[str, Any], outdir: str) -> str:
    W, H = 1120, 772
    seed = showcase["seed"]
    arms = showcase["arms"]
    s = Svg(W, H, f"代表性种子 {seed} 的并发扩缩与重排时间线")
    s.text(40, 36, f"代表性运行时间线（seed={seed}）：撤销时刻 t=31s 前后的分片状态",
           size=21, weight="700")
    legend_chips(s, 40, 66, [
        (AQUA, "已提交分片 committed", "line"),
        (GRAY, "待处理分片 pending", "dash"),
        (RED, "撤销 / 回收时刻", "marker"),
    ])

    revoke_t = 31.0
    all_series = [arms["whole_kill"]["series"], arms["return_unused_drain"]["series"]]
    xmax = 80.0
    for ser in all_series:
        if ser:
            xmax = max(xmax, float(ser[-1]["t"]) + 6)
    xmax = float(((int(xmax) + 9) // 10) * 10)
    ymax = float(arms["whole_kill"]["summary"]["num_shards"])

    panels = [
        ("A  整次撤销 whole-kill：认领被全部围栏、分片回队、新世代重启",
         arms["whole_kill"]["series"], 96),
        ("B  退回未用承诺 + 安全排空：在途分片继续提交，无回收重领",
         arms["return_unused_drain"]["series"], 430),
    ]
    plot_w = W - 150
    x0 = 78
    plot_h = 218
    for title, ser, py in panels:
        gy = py + 34
        s.text(40, py + 16, title, size=14.5, weight="700")
        def X(t: float) -> float:
            return x0 + t / xmax * plot_w
        def Y(v: float) -> float:
            return gy + plot_h - v / ymax * plot_h

        for i in range(5):
            v = ymax * i / 4
            yy = Y(v)
            s.line(x0, yy, x0 + plot_w, yy, stroke=GRID, width=1)
            s.text(x0 - 10, yy + 4, f"{v:.0f}", size=10.5, fill=MUTED, anchor="end")
        for t in range(0, int(xmax) + 1, 10):
            xx = X(t)
            s.line(xx, gy + plot_h, xx, gy + plot_h + 5, stroke=BASE, width=1)
            s.text(xx, gy + plot_h + 20, f"{t}", size=10.5, fill=MUTED, anchor="middle")
        s.line(x0, gy + plot_h, x0 + plot_w, gy + plot_h, stroke=BASE, width=1.4)

        # revoke marker
        rx = X(revoke_t)
        s.line(rx, gy - 6, rx, gy + plot_h, stroke=RED, width=1.7, dash="6 4",
               title="撤销事件 t=31s")
        s.text(rx + 6, gy + 12, "撤销 t=31", size=11.5, fill=RED, weight="700", halo=True)

        def poly(key: str, color: str, dash: str | None, width: float, label: str) -> None:
            pts = " ".join(f"{X(row['t']):.1f},{Y(row[key]):.1f}" for row in ser)
            d = "M" + pts.replace(" ", " L")
            s.path(d, stroke=color, width=width, dash=dash, title=label)
            last = ser[-1]
            return X(last["t"]), Y(last[key]), last[key]

        ex, ey, ev = poly("committed", AQUA, None, 2.6, "committed 已提交分片")
        s.circle(ex, ey, 4.5, AQUA, stroke=SURFACE, sw=2)
        s.text(min(ex + 8, x0 + plot_w - 6), ey - 8, f"committed {ev}",
               size=12.5, fill=AQUA, weight="700", anchor="start" if ex < x0 + plot_w - 90 else "end")
        px_, py_, pv = poly("pending", GRAY, "6 4", 2.0, "pending 待处理分片")
        if pv > 0:
            s.text(px_ + 8, py_ + 16, f"pending {pv}", size=12, fill=INK2, weight="600")

    s.text(x0 + plot_w / 2, 724, "仿真时间 t (s)；采样间隔 1s（终点为完成时刻快照）", size=12.5,
           fill=INK2, anchor="middle")
    reclaim_a = int(arms["whole_kill"]["summary"].get("shards_reclaimed_by_revoke", 0) or 0)
    reclaim_b = int(arms["return_unused_drain"]["summary"].get("shards_reclaimed_by_revoke", 0) or 0)
    finish_a = float(arms["whole_kill"]["summary"].get("finish_time", 0.0) or 0.0)
    finish_b = float(arms["return_unused_drain"]["summary"].get("finish_time", 0.0) or 0.0)
    s.text(40, 752,
           f"可见差异（seed={seed}）：A 撤销时围栏回收 {reclaim_a} 个在途分片，pending 出现阶跃、"
           f"committed 走重启平台（{finish_a:.0f}s 完成）；B 回收 {reclaim_b} 个、曲线全程连续"
           f"（{finish_b:.0f}s 完成）。", size=11.5, fill=MUTED)
    return s.save(os.path.join(outdir, "chart_timeline.svg"))


# --------------------------------------------------------------------------- #
# Chart 3: revocation classification (horizontal bars)
# --------------------------------------------------------------------------- #
def chart_revocation(agg: dict[str, Any], n_seeds: int, outdir: str) -> str:
    W, H = 1120, 680
    s = Svg(W, H, "撤销时的额度分类与处置（每种子均值）")
    s.text(40, 38, "撤销处置分类：未用额度立即退回，已领分片的进程安全排空", size=21, weight="700")
    s.text(40, 62, f"柱长为 {n_seeds} 个种子的平均数量；蓝=整次撤销，橙=退回未用承诺",
           size=12.5, fill=INK2)
    legend_chips(s, 40, 92, [
        (BLUE, "A 整次撤销", "bar"),
        (ORANGE, "B 退回未用承诺", "bar"),
    ])

    rows = [
        ("executors_killed", "硬杀执行进程", "个", "whole_kill"),
        ("executors_draining", "安全排空执行进程（完成当前分片后退出）", "个", "return_unused_drain"),
        ("unused_alloc_slots_returned_at_revoke", "立即退回的空闲额度（STARTING/IDLE 槽位）", "槽", "return_unused_drain"),
        ("pending_request_slots_canceled_at_revoke", "撤销时取消的在途调度请求槽位", "槽", "both"),
        ("shards_reclaimed_by_revoke", "被围栏回收、需要重新处理的分片", "片", "whole_kill"),
    ]
    x_label_right = 372
    x0 = 392
    x1 = 1080
    plot_w = x1 - x0
    row_h = 96
    y_start = 120
    vmax = 1.0
    for key, _, _, _ in rows:
        for pol in ("whole_kill", "return_unused_drain"):
            vmax = max(vmax, agg[pol].get(f"{key}__mean", 0.0))
    vmax *= 1.25

    def X(v: float) -> float:
        return x0 + v / vmax * plot_w

    for i, (key, label, unit, who) in enumerate(rows):
        cy = y_start + i * row_h + 34
        s.text(x_label_right, cy - 6, label, size=13.5, fill=INK, anchor="end", weight="600")
        s.text(x_label_right, cy + 14, f"单位：{unit} / 种子均值", size=10.5, fill=MUTED, anchor="end")
        s.line(x0, cy + 30, x1, cy + 30, stroke=GRID, width=1)

        vals = [
            (agg["whole_kill"].get(f"{key}__mean", 0.0), BLUE, -13, "A"),
            (agg["return_unused_drain"].get(f"{key}__mean", 0.0), ORANGE, 13, "B"),
        ]
        for v, color, off, tag in vals:
            if v <= 0.01:
                continue
            bw_y = cy + off - 11
            bw_h = 22
            s.rect(x0, bw_y, max(2.0, X(v) - x0), bw_h, color, rx=4,
                   title=f"{tag} {label}: {v:.2f} {unit}（{n_seeds} 种子均值）")
            s.text(X(v) + 8, bw_y + 15, f"{v:.2f}", size=13, weight="700", fill=INK)
        # zero markers for the absent arm, centered in that arm's bar lane
        k_v = agg["whole_kill"].get(f"{key}__mean", 0.0)
        d_v = agg["return_unused_drain"].get(f"{key}__mean", 0.0)
        if k_v <= 0.01:
            s.text(x0 + 8, cy - 8, "A = 0（无此类处置）", size=11.5, fill=MUTED)
        if d_v <= 0.01:
            s.text(x0 + 8, cy + 18, "B = 0（无此类处置）", size=11.5, fill=MUTED)

    for i in range(5):
        v = vmax * i / 4
        xx = X(v)
        s.line(xx, y_start - 6, xx, y_start + len(rows) * row_h - 10, stroke=GRID, width=1)
        s.text(xx, y_start + len(rows) * row_h + 16, f"{v:.1f}", size=10.5,
               fill=MUTED, anchor="middle")

    s.text(40, H - 22,
           "注：A 策略对全部存活进程执行硬撤销（含已领分片者，其在途工作作废并触发重处理）；"
           "B 策略只即时收回无主额度，已领分片的进程进入 DRAINING 提交后退出。",
           size=11.5, fill=MUTED)
    return s.save(os.path.join(outdir, "chart_revocation.svg"))


# --------------------------------------------------------------------------- #
# Chart 4: ownership validation probe + cancel-arm receipts
# --------------------------------------------------------------------------- #
def chart_ownership(probe: dict[str, Any], cancel: dict[str, Any], outdir: str) -> str:
    W, H = 1120, 470
    s = Svg(W, H, "迟到回执归属校验：确定性竞赛与取消臂统计")
    s.text(40, 38, "取消后迟到回执的归属校验", size=21, weight="700")

    # Left: deterministic race duplicate outputs
    lx, ly, lw, lh = 40, 78, 500, 330
    s.rect(lx, ly, lw, lh, SURFACE, rx=10, stroke=BASE)
    s.text(lx + 18, ly + 30, "确定性竞赛：撤销重启后旧完成回执迟到", size=15, weight="700")
    arms = probe["arms"]
    reason_cn = {
        "stale_generation_completion": "旧回执被拒：世代围栏拦截",
        "claim_fenced_completion": "旧回执被拒：认领已被围栏",
        "stale_ticket_completion": "旧回执被拒：票证不匹配",
        "already_committed": "旧回执被拒：分片已提交",
        "ownership_mismatch": "旧回执被拒：归属校验失败",
        "accepted_unsafe": "旧回执被接受：产生重复输出",
    }
    bars = [
        ("校验开启\n(fencing)", arms["validated"]["duplicate_outputs"], GOOD,
         arms["validated"]["late_receipt_reason"]),
        ("不做校验\n(unsafe)", arms["unvalidated"]["duplicate_outputs"], RED,
         arms["unvalidated"]["late_receipt_reason"]),
    ]
    gx, gy, gw, gh = lx + 70, ly + 62, lw - 110, 150
    vmax = 1.3
    def Yl(v: float) -> float:
        return gy + gh - v / vmax * gh
    for v in (0.0, 1.0):
        yy = Yl(v)
        s.line(gx, yy, gx + gw, yy, stroke=GRID)
        s.text(gx - 10, yy + 4, f"{v:.0f}", size=10.5, fill=MUTED, anchor="end")
    s.line(gx, gy + gh, gx + gw, gy + gh, stroke=BASE, width=1.4)
    for i, (label, val, color, reason) in enumerate(bars):
        cx = gx + gw * (0.28 + 0.44 * i)
        bw = 96
        ytop = Yl(val)
        if val > 0:
            s.path(rounded_top_bar(cx - bw / 2, ytop, bw, gy + gh), fill=color,
                   title=f"{label.replace(chr(10), ' ')}: {val} 条重复输出；迟到回执处置={reason}")
        else:
            s.rect(cx - bw / 2, gy + gh - 3, bw, 3, fill=color, rx=1.5)
        s.text(cx, ytop - 10 if val > 0 else gy + gh - 12, f"{val} 条重复",
               size=16, weight="700", fill=INK, anchor="middle")
        for j, line_txt in enumerate(label.split("\n")):
            s.text(cx, gy + gh + 24 + j * 16, line_txt, size=12.5, fill=INK2, anchor="middle")
        s.text(cx, gy + gh + 58, reason_cn.get(reason, f"处置：{reason}"),
               size=11.5, fill=INK, anchor="middle", weight="700")
        s.text(cx, gy + gh + 76, str(reason), size=10, fill=MUTED, anchor="middle")
    s.text(lx + 18, ly + lh - 14,
           "同一竞赛：新世代提交成功；旧票证 generation/ticket 不匹配即拒绝，输出仅 1 条。",
           size=11, fill=MUTED)

    # Right: cancel arm totals
    rx0, ry0, rw, rh = 580, 78, 500, 330
    s.rect(rx0, ry0, rw, rh, SURFACE, rx=10, stroke=BASE)
    s.text(rx0 + 18, ry0 + 30,
           f"终态取消臂（{cancel['seeds']} 种子，含注入迟到回执）", size=15, weight="700")
    metrics = [
        ("late_grant_rejected", "迟到授权回执被拒",
         cancel["injected_late_grants_rejected_total"]),
        ("dup_receipt", "重复回执幂等拦截",
         cancel["duplicate_receipts_rejected_total"]),
        ("stale_completion", "陈旧完成回执被拒",
         cancel["stale_completion_rejected_total"]),
    ]
    gx2, gy2, gw2, gh2 = rx0 + 60, ry0 + 66, rw - 90, 196
    vmax2 = max((m[2] for m in metrics), default=1) * 1.2
    def Yr(v: float) -> float:
        return gy2 + gh2 - v / vmax2 * gh2
    for i in range(5):
        v = vmax2 * i / 4
        yy = Yr(v)
        s.line(gx2, yy, gx2 + gw2, yy, stroke=GRID)
        s.text(gx2 - 10, yy + 4, f"{v:.0f}", size=10.5, fill=MUTED, anchor="end")
    s.line(gx2, gy2 + gh2, gx2 + gw2, gy2 + gh2, stroke=BASE, width=1.4)
    bw2 = 78
    for i, (_, label, val) in enumerate(metrics):
        cx = gx2 + gw2 * (0.18 + 0.32 * i)
        ytop = Yr(val)
        s.path(rounded_top_bar(cx - bw2 / 2, ytop, bw2, gy2 + gh2), fill=BLUE,
               title=f"{label}: {val} 次")
        s.text(cx, ytop - 9, f"{val}", size=15, weight="700", fill=INK, anchor="middle")
        # wrap label into two lines
        if len(label) > 8:
            mid = len(label) // 2
            # split at a sensible boundary
            cut = label.find("被")
            if cut > 2:
                l1, l2 = label[:cut + 1], label[cut + 1:]
            else:
                l1, l2 = label[:mid], label[mid:]
            s.text(cx, gy2 + gh2 + 22, l1, size=11.5, fill=INK2, anchor="middle")
            s.text(cx, gy2 + gh2 + 38, l2, size=11.5, fill=INK2, anchor="middle")
        else:
            s.text(cx, gy2 + gh2 + 26, label, size=12, fill=INK2, anchor="middle")
    pool_txt = "调度池配额全部归零 ✓" if cancel.get("all_pool_returned") else "警告：配额未全部归还"
    state_txt = "控制器均到达 canceled" if cancel.get("all_controller_canceled") else "控制器状态异常"
    s.text(rx0 + 18, ry0 + rh - 26, pool_txt, size=12.5,
           fill=GREEN if cancel.get("all_pool_returned") else RED, weight="700")
    s.text(rx0 + 18, ry0 + rh - 8, state_txt, size=12.5, fill=INK2)

    s.text(40, H - 12, "校验依据：receipt 关联 request id + receipt 幂等 id + job generation 围栏 + 当前需求预算；"
                       "分片完成回执校验 ClaimTicket 精确匹配。", size=11.5, fill=MUTED)
    return s.save(os.path.join(outdir, "chart_ownership.svg"))


def make_all_charts(outdir: str, agg: dict[str, Any], showcase: dict[str, Any],
                    cancel: dict[str, Any], probe: dict[str, Any],
                    n_seeds: int) -> dict[str, str]:
    paths = {
        "comparison": chart_comparison(agg, n_seeds, outdir),
        "timeline": chart_timeline(showcase, outdir),
        "revocation": chart_revocation(agg, n_seeds, outdir),
        "ownership": chart_ownership(probe, cancel, outdir),
    }
    return paths
