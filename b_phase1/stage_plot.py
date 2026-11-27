from datetime import timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.ticker import FixedLocator, FuncFormatter

from .window_report import clipped_trajectory, point_map


COLORS = ("#575f94", "#147b80", "#bd5a38", "#2f61a3", "#836345")
HEAVY, EMPTY = "#214f69", "#be6339"


def plot(instance, result, start, end, metrics, gaps, out):
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.exists():
        font_manager.fontManager.addfont(str(font))
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=str(font)).get_name()
    else:
        plt.rcParams["font.sans-serif"] = ["Noto Sans CJK SC", "Microsoft YaHei", "sans-serif"]
    plt.rcParams.update({"axes.unicode_minus": False, "svg.fonttype": "none", "font.size": 10})
    xmax = (end - start).total_seconds()
    fig, (gantt, rail) = plt.subplots(2, 1, sharex=True, figsize=(13.4, 7.8),
                                      gridspec_kw={"height_ratios": [1, 1.75]})
    paper = "#f5f7f8"
    fig.patch.set_facecolor(paper)
    plt.subplots_adjust(top=.79, bottom=.14, left=.123, right=.959, hspace=.37)
    fig.text(.123, .94, "E–F 跨四小时吊运排程", fontsize=24, weight="bold", color="#142838")
    fig.text(.124, .898, f"{start:%Y年%m月%d日 %H:%M}–{end:%H:%M}   |   17 炉计划与期初空包回程   |   五台行车",
             fontsize=11, color="#415968")
    min_gap = metrics["minimum_gap"]
    stamp = start + timedelta(seconds=min_gap["time_s"])
    fig.text(.124, .859, f"窗口起吊 {metrics['pickups']} 趟    移动 {metrics['movement_s'] / 60:.1f} 车·分钟"
             f"    最小车距 {min_gap['gap_m']:.1f} m（{stamp:%H:%M:%S}）",
             fontsize=11, color="#415968")
    for ax in (gantt, rail):
        ax.set_facecolor("#ffffff")
        ax.set_xlim(0, xmax)
        ax.grid(axis="x", color="#dce4e8", lw=.85)
        ax.set_axisbelow(True)
        for edge in ("top", "right"):
            ax.spines[edge].set_visible(False)
        for edge in ("bottom", "left"):
            ax.spines[edge].set_color("#bccbd3")
        ax.tick_params(color="#bccbd3", labelcolor="#304857")
    ticks = list(range(0, int(xmax) + 1, 1800))
    rail.xaxis.set_major_locator(FixedLocator(ticks))
    rail.xaxis.set_major_formatter(FuncFormatter(
        lambda value, _: (start + timedelta(seconds=float(value))).strftime("%H:%M")))
    rail.set_xlabel("时间", labelpad=6)
    crane_ids = [c.id for c in instance.cranes]
    activities = {a.id: a for a in instance.activities}
    gantt.set_yticks(range(len(crane_ids)), crane_ids)
    gantt.set_ylim(len(crane_ids) - .4, -.6)
    gantt.set_ylabel("行车")
    gantt.set_title("吊运任务", loc="left", weight="bold", color="#172f41", pad=10)
    for row, crane in enumerate(crane_ids):
        if row % 2 == 0:
            gantt.axhspan(row - .48, row + .48, color="#f2f6f8", zorder=0)
        for key, action in result.schedule.items():
            if action.crane != crane or action.end <= 0 or action.start >= xmax:
                continue
            begin, finish = max(0, action.start), min(xmax, action.end)
            color = HEAVY if activities[key].weight >= 300 else EMPTY
            gantt.barh(row, finish - begin, left=begin, height=.55, color=color, edgecolor=color, lw=.6, zorder=2)
    gantt.legend(handles=[Patch(color=HEAVY, label="重包"), Patch(color=EMPTY, label="空包")],
                 loc="upper right", bbox_to_anchor=(1.0, 1.25), frameon=False, ncol=2)
    rail.set_title("轨道位置", loc="left", weight="bold", color="#172f41", pad=10)
    rail.set_ylabel("位置（m）")
    rail.set_ylim(0, instance.length)
    rail.grid(axis="y", color="#e7edf0", lw=.65)
    tracks = clipped_trajectory(result, 0, xmax, reset=False)
    for crane, color in zip(crane_ids, COLORS):
        parts = [row for row in tracks if row.crane == crane]
        time, location = [parts[0].start], [parts[0].x0]
        for row in parts:
            time.append(row.end)
            location.append(row.x1)
        rail.plot(time, location, color=color, linewidth=1.6, solid_capstyle="round")
    rail.legend(handles=[Line2D([0], [0], color=c, lw=2, label=car) for c, car in zip(COLORS, crane_ids)],
                loc="upper right", bbox_to_anchor=(1.0, 1.17), frameon=False, ncol=5, columnspacing=1.2)
    min_time = min_gap["time_s"]
    for ax in (gantt, rail):
        ax.axvline(min_time, color="#563c78", lw=1.0, linestyle="--", zorder=1.5)
    points = point_map(result, min_time)
    rail.scatter([min_time] * 2, [points[min_gap["left"]], points[min_gap["right"]]],
                 s=25, zorder=5, color="#563c78", edgecolors="white", linewidths=.6)
    wait_items = [w for w in result.detail["replay"]["waiting_intervals"]
                  if w["kind"] == "pick_queue" and w["end"] > 0 and w["start"] < xmax]
    if wait_items:
        largest = max(wait_items, key=lambda w: min(xmax, w["end"]) - max(0, w["start"]))
        step = result.schedule[largest["activity"]]
        bar_row = crane_ids.index(step.crane)
        wait_start, wait_end = max(0, largest["start"]), min(xmax, largest["end"])
        gantt.plot([wait_start, wait_end], [bar_row + .33] * 2, color="#385364", lw=1.05)
        gantt.scatter([wait_start, wait_end], [bar_row + .33] * 2, marker="|", s=40, color="#385364")
        lift = activities[largest["activity"]]
        label = f"{lift.heat} 在 {lift.origin} 待吊 {(wait_end-wait_start)/60:.1f} min"
        mid = (wait_start + wait_end) / 2
        dx, align = (8, "left") if mid < .23 * xmax else (-8, "right") if mid > .77 * xmax else (0, "center")
        gantt.annotate(label, (mid, bar_row + .33),
                       xytext=(dx, 11 if bar_row >= 2 else -14), textcoords="offset points", ha=align,
                       fontsize=8.2, color="#304857",
                       bbox={"facecolor": "#ffffff", "edgecolor": "none", "pad": 1.4})
    notes = sum(row["within_focus"] for row in gaps)
    fig.text(.124, .048, f"计划中 {notes} 处浇铸间隔保留待核。轨道位置、车距和期初车位采用情景设置。紫色虚线为首次最小车距时刻。",
             fontsize=9.3, color="#4b6170")
    for suffix in ("png", "svg"):
        fig.savefig(out / ("four_hour_schedule." + suffix), dpi=160, facecolor=paper)
    plt.close(fig)
