from datetime import timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FixedLocator, FuncFormatter

from b_phase2.motion import EPS
from b_phase2.plot import COLORS, INK, MUTED, PAPER, clean, set_theme, write

MODES = ("retain", "local", "wide")
LABEL = {"retain": "原派车顺延", "local": "局部改派", "wide": "扩大范围"}
CASE_NAMES = {"converter_delay": "出钢延迟 5 分钟", "rh_outage": "RH1 暂停 40 分钟",
              "crane_hold": "5# 停用 60 分钟"}


def save(instance, origin, reference, cases, summary, comparisons, directory):
    set_theme()
    fig, (top, timeline) = plt.subplots(2, 1, figsize=(12.6, 7.8),
                                       gridspec_kw={"height_ratios": [1, 1.15]})
    fig.patch.set_facecolor(PAPER)
    fig.subplots_adjust(left=.158, right=.955, top=.795, bottom=.119, hspace=.5)
    fig.text(.158, .942, "故障后的行车重排", fontsize=24, weight="bold", color=INK)
    fig.text(.159, .894, "10 月 11 日四小时窗口  |  三种构造故障  |  沿用故障前的行车与工位状态",
             fontsize=11, color=MUTED)
    scores = {(row["case"], row["strategy"]): row for row in summary}
    clean(top)
    top.set_title("故障后新增的开浇延误", loc="left", color=INK, weight="bold", pad=9)
    top.set_ylabel("累计延误（分钟）")
    width = .195
    maximum = 0
    for i, strategy in enumerate(MODES):
        for j, case in enumerate(cases):
            row = scores[case.name, strategy]
            position = j + (i - 1) * (.24)
            minutes = row["total_cast_delay_s"] / 60
            maximum = max(minutes, maximum)
            top.bar(position, minutes, width=width, color=COLORS[i], zorder=2)
            top.text(position, minutes + .35, f"{minutes:.1f}", ha="center", fontsize=8, color=MUTED)
    top.set_ylim(0, max(1, maximum * 1.22))
    top.set_xticks(range(len(cases)), [CASE_NAMES[case.name] for case in cases])
    top.legend(handles=[Patch(color=COLORS[i], label=LABEL[m]) for i, m in enumerate(MODES)],
               loc="upper right", bbox_to_anchor=(1.0, 1.18), ncol=3, frameon=False)
    clean(timeline)
    fault = next(c for c in cases if c.name == "crane_hold")
    affected = {}
    for key, plan in reference.schedule.items():
        if not key.endswith(":CC") or plan.start < fault.notice or plan.start >= 14400:
            continue
        repair = {mode: comparisons[fault.name][mode].schedule.get(key) for mode in MODES}
        if any(item is None or item.start > plan.start + EPS for item in repair.values()):
            affected[key] = (plan, repair)
    timeline.set_title("5# 停用情景下的受影响炉次", loc="left", color=INK, weight="bold", pad=10)
    timeline.axvspan(fault.notice, fault.confirmation, color="#ead5b4", alpha=.55, lw=0)
    rows = sorted(affected, key=lambda key: affected[key][0].start)
    for j, key in enumerate(rows):
        plan, repairs = affected[key]
        timeline.axhline(j, color="#e4ebee", lw=.9)
        for i, mode in enumerate(MODES):
            actual = repairs[mode]
            y = j + (i-1)*.21
            timeline.scatter(plan.start, y, s=38, marker="|", color="#3e505b", zorder=3)
            if actual:
                timeline.plot([plan.start, actual.start], [y, y], color=COLORS[i], alpha=.8, lw=1.5)
                timeline.scatter(actual.start, y, s=28, color=COLORS[i], zorder=4)
    timeline.set_yticks(range(len(rows)), [key.split(":")[0] for key in rows])
    timeline.set_ylim(len(rows)-.47, -.55)
    timeline.set_xlim(5400, 14400)
    timeline.xaxis.set_major_locator(FixedLocator([5400, 7200, 9000, 10800, 12600, 14400]))
    timeline.xaxis.set_major_formatter(FuncFormatter(
        lambda x, _: (origin + timedelta(seconds=float(x))).strftime("%H:%M")))
    timeline.set_xlabel("开浇时刻", color=MUTED)
    timeline.legend(handles=[Line2D([0], [0], color="#3e505b", marker="|", linestyle="none", label="故障前时刻"),
                             Patch(color="#ead5b4", label="5# 停用")],
                    loc="upper right", bbox_to_anchor=(1.0, 1.22), ncol=2, frameon=False)
    fig.text(.158, .044, "圆点表示按各策略得到的开浇时刻。行车速度、故障时刻和恢复时刻沿用情景设定。",
             color=MUTED, fontsize=9)
    write(fig, directory, "fault_recovery")
