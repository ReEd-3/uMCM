import argparse
from pathlib import Path

from b_phase1.__main__ import write_json
from b_phase1.data import write_csv

from .evidence import collect
from .sensitivity import compute


FIGURES = (
    ("stage1/four_hour_schedule", "四小时行车调度时空图",
     "Crane trajectories and task events in the four-hour fixed-plan scenario."),
    ("stage2/policy_comparison", "工时波动下的三种策略对比",
     "Performance of three crane dispatch policies on common stochastic processing-time draws."),
    ("stage3/fault_recovery", "三种故障下的调度恢复",
     "Additional casting delays under three constructed disruptions and casting timelines during crane 5 unavailability."),
    ("stage4/parameter_sensitivity", "档速与行车间距敏感性",
     "Joint sensitivity to gear speeds and minimum clearance with common processing-time draws."),
    ("stage2/motion_example", "载包吊运的分段运动",
     "Piecewise acceleration, cruising, and braking in an example loaded crane transfer."),
)


def main():
    parser = argparse.ArgumentParser(description="B 题第四阶段实验汇总与参数敏感性")
    parser.add_argument("--root", type=Path, default=Path("b_outputs"))
    parser.add_argument("--samples", type=int, default=20)
    args = parser.parse_args()

    out = args.root / "stage4"
    summary, checks, manifest = collect(args.root)
    write_json(out / "audit_checks.json", checks)
    if any(not check["passed"] for check in checks):
        raise SystemExit("已有实验的复核发现差异，详见 audit_checks.json")
    write_csv(out / "evidence_manifest.csv", manifest)

    runs, grid, seeds = compute(args.root, args.samples)
    write_csv(out / "sensitivity_runs.csv", runs)
    write_csv(out / "sensitivity_grid.csv", grid)
    center = [row for row in runs if row["reference_match"] is not None]
    checks.append({"check": "sensitivity_center_regression",
                   "passed": len(center) == len(seeds) and all(row["reference_match"] for row in center),
                   "evidence": {"reference_seeds": len(center)}})
    issues = [row for row in runs if row["replay"] != "PASS" or row["run_state"] != "complete"
              or row["completed"] != row["total"]]
    checks.append({"check": "sensitivity_run_validation", "passed": not issues,
                   "evidence": {"runs": len(runs), "issues": issues}})
    write_json(out / "audit_checks.json", checks)
    summary.update(sensitivity=grid, sensitivity_seeds=seeds, sensitivity_runs=len(runs),
                   sensitivity_validated=len(runs) - len(issues),
                   verified_checks=sum(check["passed"] for check in checks))
    write_json(out / "summary.json", summary)
    if issues or not checks[-2]["passed"]:
        raise SystemExit("参数敏感性复核发现差异，详见 audit_checks.json")

    from .plot import plot_sensitivity
    plot_sensitivity(grid, out)
    write_csv(out / "figure_index.csv", (
        {"figure": n, "title_zh": title, "caption_en": caption, "png": path + ".png", "svg": path + ".svg"}
        for n, (path, title, caption) in enumerate(FIGURES, 1)
    ))
    print(f"{len(checks)} 项复核通过，{len(runs)} 次敏感性模拟通过", flush=True)


if __name__ == "__main__":
    main()
