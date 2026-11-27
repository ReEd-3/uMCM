from b_phase2.plot import INK, MUTED, PAPER, plt, set_theme, write
from matplotlib.patches import Rectangle

from .sensitivity import GAPS, SPEED_FACTORS


def plot_sensitivity(grid, out):
    set_theme()
    by_config = {(row["required_gap_m"], row["gear_factor"]): row for row in grid}
    fig, axes = plt.subplots(1, 2, figsize=(10, 4.85), facecolor=PAPER)
    fig.subplots_adjust(left=.10, right=.95, bottom=.23, top=.72, wspace=.37)
    fig.text(.10, .92, "档速与行车间距敏感性", fontsize=22, weight="bold", color=INK)
    fig.text(.10, .838, f"动态选车   |   每格 {grid[0]['runs']} 组相同工时样本   |   深色边框标记基准",
             fontsize=11, color=MUTED)
    panels = (
        ("vehicle_movement_s_mean", 60, "行车移动时间（车·分钟／场）", "Blues", 1),
        ("late_casts_mean", 1, "晚开浇炉次（炉／场）", "Oranges", 2),
    )
    for panel, (ax, (key, divisor, title, cmap, decimals)) in enumerate(zip(axes, panels)):
        values = [[by_config[gap, speed][key] / divisor for speed in SPEED_FACTORS] for gap in GAPS]
        low = min(min(row) for row in values)
        span = max(max(row) for row in values) - low
        spread = max(span, .10)
        ax.imshow(values, cmap=cmap, vmin=low - .2 * spread, vmax=low + 1.6 * spread, aspect="auto")
        for y, row in enumerate(values):
            for x, value in enumerate(row):
                ax.text(x, y, f"{value:.{decimals}f}", ha="center", va="center", color=INK,
                        fontsize=14, weight="bold" if x == y == 1 else "normal")
        ax.add_patch(Rectangle((.5, .5), 1, 1, edgecolor=INK, facecolor="none", linewidth=2))
        ax.set_title(title, loc="left", color=INK, weight="bold", pad=10)
        ax.set_xlabel("两档速度比例", color=MUTED, labelpad=6)
        if panel == 0:
            ax.set_ylabel("最小车距要求（m）", color=MUTED, labelpad=7)
        ax.set_xticks(range(len(SPEED_FACTORS)), [f"{speed:.0%}" for speed in SPEED_FACTORS])
        ax.set_yticks(range(len(GAPS)), [f"{gap:.1f}" for gap in GAPS])
        ax.tick_params(axis="both", length=0, labelcolor=MUTED, pad=5)
        for spine in ax.spines.values():
            spine.set_visible(False)
    fig.text(.10, .067, "基准档速为 0.95／1.55 m/s，各组限速区和加减速度相同。",
             fontsize=9, color=MUTED)
    write(fig, out, "parameter_sensitivity")
