from collections import defaultdict
from dataclasses import asdict, replace
from math import isclose
from statistics import mean
from types import SimpleNamespace

from b_phase1.__main__ import load_result
from b_phase2.__main__ import DRIVE, same_cast_pairs
from b_phase2.dispatch import POLICIES, gates_for, simulate
from b_phase2.evaluation import audit, flexible_occupancy, measures

from .evidence import read_csv, read_json


SPEED_FACTORS = (.90, 1.0, 1.10)
GAPS = (3.6, 4.0, 4.4)
METRICS = ("vehicle_movement_s", "total_wait_s", "late_lifts", "late_casts", "increased_cast_gaps")
ADAPTIVE, = (policy for policy in POLICIES if policy.name == "adaptive")


def compute(root, sample_count):
    stage1, stage2 = root / "stage1", root / "stage2"
    original, baseline = load_result(stage1 / "baseline" / "solution.json")
    config = read_json(stage2 / "config.json")
    focus = config["focus_s"]
    if config["drive_assumed"] != asdict(DRIVE) | {
        "gears": list(DRIVE.gears), "zones": [asdict(zone) for zone in DRIVE.zones],
    } or set(original.gaps) != {4.0}:
        raise ValueError("sensitivity reference parameters differ from the stored baseline")

    draws = defaultdict(dict)
    for row in read_csv(stage2 / "scenario_draws.csv"):
        if row["profile"] == "nominal":
            seed, activity = int(row["seed"]), row["activity"]
            if activity in draws[seed]:
                raise ValueError(f"duplicate duration for seed {seed} and activity {activity}")
            draws[seed][activity] = float(row["sampled_s"])
    if not 1 <= sample_count <= len(draws):
        raise ValueError(f"sample count must be between 1 and {len(draws)}")
    seeds = sorted(draws)[:sample_count]
    reference = {int(row["seed"]): row for row in read_csv(stage2 / "scenario_metrics.csv")
                 if row["profile"] == "nominal" and row["policy"] == "adaptive"}
    cohort = [SimpleNamespace(**row) for row in read_csv(stage1 / "cohort.csv")]
    pairs = same_cast_pairs(cohort, set(original.assumptions["heats"]))
    instance = flexible_occupancy(original)
    gates, limits = gates_for(instance, baseline)

    rows = []
    for gap in GAPS:
        variant = replace(instance, gaps=(gap,) * len(instance.gaps))
        variant.validate()
        for factor in SPEED_FACTORS:
            drive = replace(DRIVE, gears=tuple(round(speed * factor, 6) for speed in DRIVE.gears))
            for seed in seeds:
                run = simulate(variant, baseline, gates, drive, draws[seed], ADAPTIVE, focus)
                replay = audit(variant, run, gates, limits, drive, focus)
                result = measures(variant, baseline, run, replay, focus, pairs, drive)
                center = factor == 1.0 and gap == 4.0
                matches = all(isclose(result[key], float(reference[seed][key]), rel_tol=0, abs_tol=1e-6)
                              for key in METRICS) if center else None
                rows.append({"seed": seed, "gear_factor": factor, "required_gap_m": gap,
                             "low_gear_m_s": drive.gears[0], "high_gear_m_s": drive.gears[-1],
                             "run_state": run.status, "replay": replay["status"], "completed": result["completed"],
                             "total": result["total"], "minimum_gap_m": replay["min_gap_m"],
                             "reference_match": matches, **{key: result[key] for key in METRICS}})
            print(f"完成 {gap:g} m × {factor:.0%}，{sample_count} 个样本", flush=True)

    center_by_seed = {row["seed"]: row for row in rows if row["reference_match"] is not None}
    grid = []
    for gap in GAPS:
        for factor in SPEED_FACTORS:
            group = [row for row in rows if row["required_gap_m"] == gap and row["gear_factor"] == factor]
            grid.append({
                "gear_factor": factor, "required_gap_m": gap,
                "low_gear_m_s": group[0]["low_gear_m_s"], "high_gear_m_s": group[0]["high_gear_m_s"],
                "runs": len(group),
                "complete": sum(row["run_state"] == "complete" and row["completed"] == row["total"] for row in group),
                "replay_pass": sum(row["replay"] == "PASS" for row in group),
                "min_observed_gap_m": min(row["minimum_gap_m"] for row in group if row["minimum_gap_m"] is not None),
                **{key + "_mean": mean(row[key] for row in group) for key in METRICS},
                **{key + "_paired_delta_mean": mean(row[key] - center_by_seed[row["seed"]][key]
                                                   for row in group) for key in METRICS},
            })
    return rows, grid, seeds
