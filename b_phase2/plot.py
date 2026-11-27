import csv
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator
import numpy as np

from .motion import Phase


LABELS = {"fixed": "沿用原派车", "buffered": "预留时间", "adaptive": "动态选车"}
COLORS = ("#3c6788", "#157a70", "#aa613a")
PAPER = "#f4f7f8"
INK = "#193447"
MUTED = "#456273"


def set_theme():
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.exists():
        font_manager.fontManager.addfont(str(font))
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(font)).get_name()
    else:
        plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "Microsoft YaHei", "sans-serif"]
    plt.rcParams.update({"axes.unicode_minus": False, "svg.fonttype": "none", "font.size": 10})


def clean(ax):
    ax.set_facecolor("#ffffff")
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("bottom", "left"):
        ax.spines[side].set_color("#c2d0d7")
    ax.grid(axis="y", color="#e0e8ec", lw=.8)
    ax.set_axisbelow(True)
    ax.tick_params(color="#b5c6ce", labelcolor=MUTED)


def write(fig, out, name):
    for suffix in ("png", "svg"):
        fig.savefig(out / f"{name}.{suffix}", dpi=165, facecolor=PAPER)
    plt.close(fig)


def save(rows, out):
    set_theme()
    subset = [r for r in rows if r["profile"] == "nominal"]
    fig, axs = plt.subplots(2, 2, figsize=(12.2, 7.3))
    fig.patch.set_facecolor(PAPER)
    fig.subplots_adjust(left=.105, right=.96, top=.771, bottom=.142, wspace=.37, hspace=.62)
    fig.text(.105, .94, "工时波动下的行车调度", fontsize=23, weight="bold", color=INK)
    samples = len(subset) // len(LABELS)
    fig.text(.105, .889, f"10 月 11 日四小时窗口   |   {samples} 组共同工时样本   |   五台行车",
             fontsize=11, color=MUTED)
    measures = (("late_lifts", "晚到的吊运任务", "趟 / 场", 1), ("late_casts", "比计划晚开浇的炉次", "炉 / 场", 1),
                ("increased_cast_gaps", "间隔扩大的同浇次接续", "处 / 场", 1),
                ("vehicle_movement_s", "行车移动时间", "车·分钟 / 场", 60))
    for ax, (key, title, unit, divisor) in zip(axs.flat, measures):
        clean(ax)
        data = [[r[key] / divisor for r in subset if r["policy"] == policy] for policy in LABELS]
        parts = ax.boxplot(data, widths=.45, whis=(5, 95), patch_artist=True, showfliers=False,
                           medianprops={"color": "#ffffff", "linewidth": 1.4})
        for box, color in zip(parts["boxes"], COLORS):
            box.set(facecolor=color, edgecolor=color, alpha=.88)
        for line in parts["whiskers"] + parts["caps"]:
            line.set(color=MUTED, lw=1)
        for position, values in enumerate(data, 1):
            ax.scatter(position, np.mean(values), color="#142d3e", s=28, marker="D", zorder=4)
        ax.set_title(title, loc="left", weight="bold", color=INK, pad=9)
        ax.set_ylabel(unit, color=MUTED)
        ax.set_xticks([1, 2, 3], list(LABELS.values()))
        if divisor == 1:
            ax.set_ylim(bottom=-.35)
            ax.yaxis.set_major_locator(MaxNLocator(nbins=5, integer=True))
    fig.text(.105, .069, "箱内为中间 50% 的结果，须线为第 5–95 百分位，黑色菱形为均值。"
             "间隔扩大按原计划间隔作对照。", fontsize=9, color=MUTED)
    fig.text(.105, .036, "行车档速、限速区和加减速度采用情景参数。这里的概率只对应这批模拟条件。", fontsize=9, color=MUTED)
    write(fig, out, "policy_comparison")
    plot_motion(out)


def plot_motion(out):
    path = out / "examples" / "nominal" / "adaptive_phases.csv"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        phases = [Phase(row["crane"], *(float(row[key]) for key in ("start", "end", "x0", "v0", "acceleration")),
                        row["load"], int(row["gear"])) for row in csv.DictReader(handle)]
    example = {}
    for phase in phases:
        if phase.load:
            example.setdefault((phase.crane, phase.load), []).append(phase)
    limits = [(43, 49), (94, 102), (118, 123)]
    best = max(example.values(), key=lambda group: (
        sum(1 for low, high in limits if any(low < p.x((p.start + p.end) / 2) < high for p in group)),
        abs(group[0].x0 - group[-1].x(group[-1].end)),
    ))
    fig, (ax, lower) = plt.subplots(2, 1, sharex=True, figsize=(10.4, 5.5), gridspec_kw={"height_ratios": [1, 1.25]})
    fig.patch.set_facecolor(PAPER)
    fig.subplots_adjust(left=.12, right=.953, top=.742, bottom=.16, hspace=.46)
    fig.text(.12, .916, "一次载包吊运的分段运动", fontsize=22, weight="bold", color=INK)
    nominal_origin = datetime(2026, 10, 11, 10)
    begins = best[0].start
    stamp = nominal_origin + timedelta(seconds=begins)
    fig.text(.12, .85, f"{best[0].crane} 行车   |   {best[0].load}   |   {stamp:%H:%M:%S} 起吊",
             fontsize=11, color=MUTED)
    for axis in (ax, lower):
        clean(axis)
    for phase in best:
        v = np.linspace(phase.start, phase.end, 18)
        t = v - begins
        ax.plot(t, [phase.x(x) for x in v], color=COLORS[0], lw=2)
        lower.plot(t, [abs(phase.v(x)) for x in v], color=COLORS[1], lw=2)
        if any(low <= phase.x((phase.start + phase.end) / 2) <= high for low, high in limits):
            for item in (ax, lower):
                item.axvspan(phase.start - begins, phase.end - begins, color="#f2c998", alpha=.37, lw=0)
            lower.hlines(.65, phase.start - begins, phase.end - begins, color=COLORS[2], linestyles="dashed", lw=1)
    ax.set_ylabel("位置（m）")
    lower.set_ylabel("速度（m/s）")
    lower.set_xlabel("起吊后经过时间（s）")
    lower.set_ylim(bottom=0)
    ax.legend(handles=[Patch(color="#f3dbbf", label="限速区")], loc="best", frameon=False)
    fig.text(.12, .052, "曲线为随机样本中的模拟轨迹，限速区参数来自情景设置。", color=MUTED, fontsize=9)
    write(fig, out, "motion_example")
