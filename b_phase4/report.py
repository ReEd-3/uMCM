import argparse
from datetime import datetime, timedelta
import json
import re
from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas


WIDTH, HEIGHT = A4
LEFT = 43
BODY_WIDTH = WIDTH - 2 * LEFT
INK = HexColor("#193447")
MUTED = HexColor("#456273")
TEAL = HexColor("#116a61")
RULE = HexColor("#cfdee2")
PALE = HexColor("#edf5f5")
PAGE_COUNT = 6
POLICY_NAMES = {"fixed": "沿用原派车", "buffered": "预留时间", "adaptive": "动态选车"}
FAULT_NAMES = {"converter_delay": "转炉超时", "rh_outage": "RH1 停机", "crane_hold": "5# 行车停用"}


def lines(text, font, size, width):
    line = ""
    for token in re.findall(r"[\x20-\x7E]+|[^\x20-\x7E]", text):
        for word in re.findall(r"\S+|\s+", token):
            proposed = line + word
            if line and pdfmetrics.stringWidth(proposed, font, size) > width and word not in "，。；、）】":
                yield line.rstrip()
                line = word.lstrip()
            else:
                line = proposed
    if line.strip():
        yield line.rstrip()


class Report:
    def __init__(self, path, fonts):
        for name, filename in (("Body", "msyh.ttc"), ("Bold", "msyhbd.ttc")):
            pdfmetrics.registerFont(TTFont(name, str(fonts / filename), subfontIndex=0))
        self.canvas = canvas.Canvas(str(path), pagesize=A4)
        self.canvas.setTitle("B 题三问实验汇编")
        self.canvas.setSubject("炼钢厂钢包周转与排产优化")
        self.page = 0
        self.y = 0

    def text(self, x, y, text, size=10.5, font="Body", color=INK):
        self.canvas.setFillColor(color)
        self.canvas.setFont(font, size)
        self.canvas.drawString(x, y, text)

    def page_start(self, section, title, intro):
        self.page += 1
        self.canvas.setStrokeColor(RULE)
        self.canvas.line(LEFT, HEIGHT - 60, WIDTH - LEFT, HEIGHT - 60)
        self.text(LEFT, HEIGHT - 45, "炼钢厂钢包周转与排产优化", 9, "Bold", TEAL)
        self.text(LEFT, HEIGHT - 94, section, 11, "Bold", TEAL)
        self.text(LEFT, HEIGHT - 132, title, 27, "Bold")
        self.y = HEIGHT - 159
        self.paragraph(intro, size=11, color=MUTED, after=19)

    def paragraph(self, text, size=10.5, color=INK, after=10, indent=0):
        for line in lines(text, "Body", size, BODY_WIDTH - indent):
            if self.y < 58:
                raise ValueError(f"page {self.page} content exceeded footer")
            self.text(LEFT + indent, self.y, line, size, color=color)
            self.y -= size * 1.62
        self.y -= after

    def heading(self, text):
        self.text(LEFT, self.y, text, 13, "Bold", TEAL)
        self.y -= 24

    def image(self, path, caption, max_height=310):
        image = ImageReader(str(path))
        w, h = image.getSize()
        scale = min(BODY_WIDTH / w, max_height / h)
        self.y -= h * scale
        self.canvas.drawImage(image, (WIDTH - w * scale) / 2, self.y, w * scale, h * scale)
        self.y -= 16
        self.paragraph(caption, size=9, color=MUTED, after=13)

    def table(self, header, rows, fractions):
        for index, row in enumerate((header, *rows)):
            y = self.y - 24
            self.canvas.setFillColor(PALE if index == 0 or index % 2 == 0 else HexColor("#fafcfc"))
            self.canvas.rect(LEFT, y, BODY_WIDTH, 24, fill=1, stroke=0)
            x = LEFT + 9
            for label, fraction in zip(row, fractions, strict=True):
                self.text(x, y + 8, str(label), 9.2, "Bold" if index == 0 else "Body")
                x += fraction * BODY_WIDTH
            self.y = y
        self.y -= 20

    def page_end(self):
        if self.y < 49:
            raise ValueError(f"page {self.page} content exceeded footer")
        self.canvas.setStrokeColor(RULE)
        self.canvas.line(LEFT, 47, WIDTH - LEFT, 47)
        self.text(LEFT, 29, "B 题 · 第四阶段实验汇编", 8.5, color=MUTED)
        self.text(WIDTH - LEFT - 35, 29, f"{self.page:02d} / {PAGE_COUNT:02d}", 8.5, color=MUTED)
        self.canvas.showPage()


def make_report(root, fonts, output):
    out = root / "stage4"
    with (out / "summary.json").open(encoding="utf-8") as handle:
        summary = json.load(handle)
    with (out / "audit_checks.json").open(encoding="utf-8") as handle:
        checks = json.load(handle)
    if not checks or not all(check["passed"] for check in checks):
        raise ValueError("resolve failed evidence checks before generating the report")

    q1, q2 = summary["q1"], summary["q2"]
    runs = {(row["case"], row["strategy"]): row for row in summary["q3"]}
    nominal = {row["policy"]: row for row in q2 if row["profile"] == "nominal"}
    paired = next(row for row in summary["q2_paired"] if row["profile"] == "nominal"
                  and row["policy"] == "adaptive" and row["metric"] == "vehicle_movement_s")
    sensitivity = {(row["required_gap_m"], row["gear_factor"]): row for row in summary["sensitivity"]}
    fixed_move = float(nominal["fixed"]["vehicle_movement_s_mean"])
    adaptive_move = float(nominal["adaptive"]["vehicle_movement_s_mean"])
    reduction = (1 - adaptive_move / fixed_move) * 100
    nominal_late = [float(row["late_casts_mean"]) for row in nominal.values()]
    local = runs["crane_hold", "local"]
    retained = runs["crane_hold", "retain"]
    book = Report(output, fonts)

    book.page_start("实验总览", "B 题三问实验汇编",
                    f"{q1['start'][:10]} 10:00 至 14:00 · 同一生产计划窗口 · 五台行车")
    book.heading("第一问 · 排程与钢包回程")
    book.paragraph(f"四小时方案覆盖 {q1['cohort']} 炉计划，窗口内起吊 {q1['metrics']['pickups']} 次、落包 "
                   f"{q1['metrics']['dropoffs']} 次。期末还有 {q1['terminal_ladles_pending']} 个钢包待完成，"
                   "以期末状态接续计算。原计划中已有的同浇次正间隔保留在主方案中。")
    book.heading("第二问 · 工时波动与派车")
    book.paragraph(f"在 {nominal['adaptive']['runs']} 组常规工时样本中，动态选车将五台行车合计移动时间从 "
                   f"{fixed_move / 60:.1f} 降至 {adaptive_move / 60:.1f} 车·分钟／场，下降 {reduction:.1f}%。"
                   f"三种策略的晚开浇炉次均值为 {min(nominal_late):.2f} 至 {max(nominal_late):.2f} 炉／场。")
    book.heading("第三问 · 故障后恢复")
    book.paragraph(f"5# 行车停用的设定下，局部重排将累计开浇延误从 {retained['total_cast_delay_s'] / 60:.1f} "
                   f"降至 {local['total_cast_delay_s'] / 60:.1f} 分钟，改派 {local['reassigned_lifts']} 项吊运。"
                   "RH1 停机仍造成一炉延误，受设备恢复时点和后续工序约束。")
    book.heading("复核范围")
    book.table(("范围", "记录数", "复核方式"), (
        ("第一问", q1["total_checked_activities"], "重放原排程并复算窗口指标"),
        ("第二问", summary["stage2_runs"], "核对既有轨迹复核记录，重算汇总"),
        ("第三问", summary["stage3_runs"], "核对快照和既有复核记录，重算延误"),
        ("档速与车距实验", summary["sensitivity_runs"], "重新模拟，并独立复核连续轨迹"),
    ), (.28, .16, .56))
    book.paragraph("轨道坐标、载荷上限、初始停位、限速区和故障时段采用模型设定。结论的适用范围为该计划窗口和报告列出的实验条件。",
                   color=MUTED)
    book.page_end()

    metric, trial = q1["metrics"], q1["comparison"]
    book.page_start("第一问", "四小时排程与交接",
                    f"{q1['cohort']} 炉计划 · {q1['production_carry_in']} 炉生产续入 · "
                    f"{q1['historic_empty_carry_in']} 项历史空包回程续入")
    book.image(root / "stage1" / "four_hour_schedule.png",
               "图 1  上图为五台行车的重包和空包吊运时段，下图为沿轨道的位置。紫色虚线标记首次达到最小车距的时刻。")
    book.heading("窗口内指标")
    min_gap = metric["minimum_gap"]
    nearest_at = datetime.fromisoformat(q1["start"]) + timedelta(seconds=min_gap["time_s"])
    hooks = "、".join(f"{crane} 吊持 {ladle}" for crane, ladle in summary["q1_terminal_hooks"].items())
    handoff = f"窗口末 {hooks}。" if hooks else "窗口末各行车均未吊包。"
    book.paragraph(f"起吊 {metric['pickups']} 次，落包 {metric['dropoffs']} 次。" + handoff
                   + f"最近车距为 {min_gap['gap_m']:.1f} m，发生于 {nearest_at:%H:%M:%S}。"
                   f"五台行车合计移动 {metric['movement_s'] / 60:.1f} 车·分钟，钢包累计等待 {metric['W'] / 60:.1f} 包·分钟。")
    book.table((f"{trial['from'][-8:]} 至 {trial['to'][-8:]}", "等待（包·秒）", "移动（车·秒）"), (
        ("原调度", f"{trial['baseline']['W']:.0f}", f"{trial['baseline']['M']:.0f}"),
        ("局部精确求解", f"{trial['exact']['W']:.0f}", f"{trial['exact']['M']:.0f}"),
    ), (.44, .28, .28))
    book.paragraph(f"局部比较固定两端状态和工序时刻，涉及 {trial['lifts']} 次吊运，求得该小窗口的最优解。"
                   f"原始计划在四小时内有 {q1['cast_gaps_within']} 处同浇次正间隔，严格要求无间隔会发生输入冲突。"
                   f"另有 {len(q1['unresolved_prior_returns'])} 条跨日空包记录缺少交接信息，未纳入期初占用。")
    book.page_end()

    book.page_start("第二问", "工时波动下的派车表现",
                    f"{summary['stage2_scenarios']} 组工时情景 × 3 种派车策略 · 同组使用相同工时")
    book.image(root / "stage2" / "policy_comparison.png",
               "图 2  常规工时情景。黑色菱形为均值，箱体为中间 50% 的结果，须线覆盖第 5 至第 95 百分位。")
    book.table(("策略", "准时吊运率", "晚开浇（炉／场）", "移动（车·分钟／场）"), tuple(
        (POLICY_NAMES[key], f"{float(row['on_time_lift_rate']):.2%}", f"{float(row['late_casts_mean']):.3f}",
         f"{float(row['vehicle_movement_s_mean']) / 60:.1f}") for key, row in nominal.items()
    ), (.26, .21, .25, .28))
    book.paragraph(f"与沿用原派车相比，动态选车在 {paired['pairs']} 个配对样本上均减少移动时间，均值少 "
                   f"{-float(paired['mean_difference']) / 60:.1f} 车·分钟。"
                   f"配对重采样给出的 95% 区间为减少 {-float(paired['ci95_hi']) / 60:.1f} 至 "
                   f"{-float(paired['ci95_lo']) / 60:.1f} 车·分钟。")
    book.paragraph("吊运准时率按窗口内到期的吊运任务计算。晚开浇按计划在窗口内开始的炉次计算。间隔扩大以原计划间隔为参照。",
                   color=MUTED)
    book.page_end()

    book.page_start("第三问", "三类故障的恢复对比",
                    "收到故障消息后保留已执行或已经开始的任务，并从当时的行车和钢包位置继续调度。")
    book.image(root / "stage3" / "fault_recovery.png",
               "图 3  上图为相对无故障派车的累计开浇延误，下图为 5# 停用时受影响炉次的开浇时刻。")
    modes = ("retain", "local", "wide")
    book.table(("故障", "沿用原派车", "局部重排", "较大范围重排"), tuple(
        (FAULT_NAMES[case], *(f"{runs[case, mode]['total_cast_delay_s']:.1f} 秒" for mode in modes))
        for case in FAULT_NAMES
    ), (.28, .24, .24, .24))
    certificate = next(row for row in summary["q3_certificates"] if row["activity"].endswith(":CC"))
    book.paragraph(f"RH1 停机时，{certificate['heat']} 即使按无拥堵和最高档速推算，也至少晚 "
                   f"{float(certificate['unavoidable_gap_s']):.1f} 秒。局部重排和较大范围重排的延误均为 "
                   f"{runs['rh_outage', 'local']['total_cast_delay_s']:.1f} 秒。")
    book.paragraph(f"5# 停用时两种重排均消除开浇延误，局部重排改派 {local['reassigned_lifts']} 项，"
                   f"较大范围重排改派 {runs['crane_hold', 'wide']['reassigned_lifts']} 项。")
    book.page_end()

    center = sensitivity[4.0, 1.0]
    minimum = min(row["vehicle_movement_s_mean"] for row in sensitivity.values()) / 60
    maximum = max(row["vehicle_movement_s_mean"] for row in sensitivity.values()) / 60
    late = [row["late_casts_mean"] for row in sensitivity.values()]
    book.page_start("敏感性实验", "档速和车距变化的影响",
                    f"{len(sensitivity)} 组参数 × {center['runs']} 组共同工时样本 · 全部使用动态选车")
    book.image(out / "parameter_sensitivity.png",
               "图 4  每格为同一批工时样本的均值。深色边框为第二问的档速和车距设置。")
    book.heading("实验设置")
    book.paragraph(f"取第二问常规情景中按种子排序的前 {center['runs']} 组工时。"
                   "两档速度同时取原值的 90%、100% 和 110%，"
                   "最小车距要求取 3.6、4.0 和 4.4 m。限速区、加减速度、生产计划和工位顺序保持一致。"
                   "基准格逐样本复算了第二问的 5 项指标。")
    book.heading("结果")
    late_text = f"晚开浇均值各格均为 {late[0]:.2f} 炉／场。" if min(late) == max(late) else (
        f"晚开浇均值为 {min(late):.2f} 至 {max(late):.2f} 炉／场。")
    book.paragraph(f"行车合计移动时间为 {minimum:.1f} 至 {maximum:.1f} 车·分钟／场，"
                   f"基准格为 {center['vehicle_movement_s_mean'] / 60:.1f} 车·分钟／场。" + late_text)
    book.paragraph(f"{summary['sensitivity_validated']} 次模拟全部完成，通过速度、轨迹、车距、吊运和工位占用复核。"
                   "参数范围用于比较模型输出，现场参数取值须依据实际设备和轨道资料。", color=MUTED)
    book.page_end()

    book.page_start("复核附页", "分段运动与结果出处",
                    "实验图表、逐次结果和复核记录均保存在 b_outputs 下。")
    book.image(root / "stage2" / "motion_example.png",
               "图 5  以一次载包吊运展示位置和速度。阴影区域表示通过限速区的时段。", max_height=205)
    coverage = "、".join(f"{row['stage']} {float(row['holdout_coverage']):.1%}" for row in summary["q2_calibration"])
    book.paragraph(f"工时校验的留出样本覆盖率为 {coverage}。名义覆盖区间为 80%。"
                   "转炉工时用吹炼开始至出钢完成的时长近似，覆盖率偏低。")
    book.table(("文件", "内容"), (
        ("stage1/summary.json", "四小时排程、局部最优比较和原始数据指纹"),
        ("stage2/scenario_metrics.csv", "逐场策略指标"),
        ("stage3/strategy_summary.csv", "故障恢复与改派结果"),
        ("stage4/sensitivity_runs.csv", "逐场车速与车距计算"),
        ("stage4/evidence_manifest.csv", "引用文件路径与 SHA-256 指纹"),
        ("stage4/audit_checks.json", "跨阶段复核及敏感性复核"),
    ), (.49, .51))
    book.paragraph("使用 figure_index.csv 查找 SVG 矢量图和英文图注。使用 python -m b_phase4 可重建实验汇总和敏感性结果。",
                   size=9.6, color=MUTED)
    book.page_end()
    book.canvas.save()


def main():
    parser = argparse.ArgumentParser(description="生成 B 题第四阶段 PDF 实验汇编")
    parser.add_argument("--root", type=Path, default=Path("b_outputs"))
    parser.add_argument("--fonts", type=Path, default=Path("C:/Windows/Fonts"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    output = args.output or args.root / "stage4" / "B题三问实验汇编.pdf"
    make_report(args.root, args.fonts, output)


if __name__ == "__main__":
    main()
