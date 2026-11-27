import csv
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from b_phase1.__main__ import load_result
from b_phase1.replay import replay
from b_phase1.window_report import boundary, interval_metrics

MODES = ("retain", "local", "wide")
CASES = ("converter_delay", "rh_outage", "crane_hold")
POLICIES = ("fixed", "buffered", "adaptive")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect(root):
    """Read the exported evidence and verify its relationship before producing claims."""
    one, two, three = [root / f"stage{i}" for i in range(1, 4)]
    baseline = one / "baseline" / "solution.json"
    first = read_json(one / "summary.json")
    fresh, base_run = load_result(baseline)
    check = replay(fresh, base_run)
    base_run.detail["replay"] = check
    files = [baseline, one / "summary.json", one / "cohort.csv", one / "cast_intervals.csv",
             one / "strict_plan_report.json", one / "at_1000.json", one / "at_1400.json",
             one / "four_hour_schedule.svg", one / "four_hour_schedule.png", one / "input_evidence.csv",
             one / "comparison" / "baseline" / "solution.json", one / "comparison" / "exact" / "solution.json"]
    checks = []

    def verify(name, passed, evidence):
        checks.append({"check": name, "passed": bool(passed), "evidence": evidence})

    verify("stage1_replay", check["status"] == "PASS" and check["completed"] == first["total_checked_activities"],
           {"replayed_activities": check.get("completed")})
    metrics = interval_metrics(fresh, base_run, *first["metrics"]["window_s"])
    verify("stage1_window_metrics", all(abs(metrics[k] - first["metrics"][k]) < 1e-6
                                      for k in ("pickups", "dropoffs", "movement_s", "W"))
           and metrics["minimum_gap"] == first["metrics"]["minimum_gap"],
           {"pickups": metrics["pickups"], "dropoffs": metrics["dropoffs"], "movement_s": metrics["movement_s"]})
    start, end = first["metrics"]["window_s"]
    start_snapshot = read_json(one / "at_1000.json")
    end_snapshot = read_json(one / "at_1400.json")
    verify("stage1_window_boundaries",
           start_snapshot == boundary(fresh, base_run, start) | {"at": first["start"]}
           and end_snapshot == boundary(fresh, base_run, end) | {"at": first["end"]}
           and len(end_snapshot["pending"]) == first["terminal_ladles_pending"],
           {"hooks_at_end": end_snapshot["hooks"], "active_at_end": len(end_snapshot["active"])})
    windows = {}
    for method in ("baseline", "exact"):
        child, candidate = load_result(one / "comparison" / method / "solution.json")
        windows[method] = replay(child, candidate)
    verify("stage1_small_comparison", all(windows[m]["status"] == "PASS"
           and abs(windows[m]["W"] - first["comparison"][m]["W"]) < 1e-6
           and abs(windows[m]["M"] - first["comparison"][m]["M"]) < 1e-6 for m in windows),
           first["comparison"])
    raw_gaps = read_csv(one / "cast_intervals.csv")
    verify("plan_cast_intervals", sum(r["within_focus"] == "True" for r in raw_gaps) == first["cast_gaps_within"]
           and read_json(one / "strict_plan_report.json")["status"] == first["strict_plan_status"],
           {"within_focus": first["cast_gaps_within"], "strict_plan_status": first["strict_plan_status"]})

    cfg2, cfg3 = read_json(two / "config.json"), read_json(three / "config.json")
    verify("same_stage1_snapshot", digest(baseline) == cfg2["baseline_sha256"] == cfg3["baseline_sha256"],
           {"baseline_sha256": digest(baseline)})
    verify("same_window_and_motion_parameters",
           cfg2["focus_s"] == cfg3["window_s"] == first["metrics"]["window_s"][1]
           and cfg2["drive_assumed"] == cfg3["drive"],
           {"seconds": cfg2["focus_s"], "gear_speeds_m_s": cfg2["drive_assumed"]["gears"]})

    runs = read_csv(two / "scenario_metrics.csv")
    rows2 = read_csv(two / "policy_summary.csv")
    expected_cases = 2 + cfg2["samples"] + 2 * cfg2["sensitivity_samples"]
    by_scenario = defaultdict(Counter)
    grouped = defaultdict(list)
    for row in runs:
        by_scenario[row["profile"], row["seed"]][row["policy"]] += 1
        grouped[row["profile"], row["policy"]].append(row)
    verify("stage2_shared_samples_and_fleet_replay", len(by_scenario) == expected_cases
           and all(dict(c) == {p: 1 for p in POLICIES} for c in by_scenario.values())
           and all(r["replay"] == "PASS" and r["run_state"] == "complete" for r in runs)
           and not read_json(two / "run_issues.json"),
           {"scenarios": len(by_scenario), "runs": len(runs),
            "minimum_gap_m": min(float(r["earliest_clearance_m"]) for r in runs)})
    mean_fields = ("late_lifts", "late_casts", "increased_cast_gaps", "vehicle_movement_s")
    verify("stage2_aggregate_metrics", len(rows2) == len(grouped)
           and {(row["profile"], row["policy"]) for row in rows2} == set(grouped)
           and all(all(abs(sum(float(run[k]) for run in group) / len(group) - float(row[k + "_mean"])) < 1e-6
                       for k in mean_fields)
                   and int(row["runs"]) == len(group)
                   and abs(1 - sum(int(run["late_lifts"]) for run in group) / sum(int(run["due_lifts"]) for run in group)
                           - float(row["on_time_lift_rate"])) < 1e-6
                   for row in rows2 for group in (grouped[row["profile"], row["policy"]],)),
           {"audited_aggregates": len(rows2)})
    paired = read_csv(two / "paired_differences.csv")
    nominal_adaptive = {r["seed"]: float(r["vehicle_movement_s"]) for r in grouped["nominal", "adaptive"]}
    movement_deltas = [nominal_adaptive[r["seed"]] - float(r["vehicle_movement_s"])
                       for r in grouped["nominal", "fixed"]]
    nominal_pair = next(r for r in paired if r["profile"] == "nominal" and r["policy"] == "adaptive"
                        and r["metric"] == "vehicle_movement_s")
    verify("stage2_nominal_movement_pairs", int(nominal_pair["pairs"]) == len(movement_deltas)
           and int(nominal_pair["improved"]) == sum(delta < -1e-6 for delta in movement_deltas)
           and abs(float(nominal_pair["mean_difference"]) - sum(movement_deltas) / len(movement_deltas)) < 1e-6,
           {"pairs": len(movement_deltas)})
    files.extend(two / name for name in ("config.json", "calibration.csv", "scenario_metrics.csv",
                 "scenario_draws.csv", "run_issues.json", "policy_summary.csv", "paired_differences.csv",
                 "policy_comparison.png", "policy_comparison.svg",
                 "motion_example.png", "motion_example.svg"))

    rows3 = read_json(three / "strategy_summary.json")
    expected = {(case, mode) for case in CASES for mode in MODES}
    reported = {(r["case"], r["strategy"]) for r in rows3}
    verify("stage3_matrix", len(rows3) == len(expected) and reported == expected, {"combinations": len(rows3)})
    for row in rows3:
        directory = three / row["case"] / row["strategy"]
        outcome = read_json(directory / "replay.json")
        snap = read_json(directory / "messages_and_snapshots.json")
        differences = read_csv(directory / "schedule_changes.csv")
        notice = snap["messages"][0]["time_s"]
        relevant = [entry for entry in differences if entry["type"] == "service"
                    and notice <= float(entry["old_start_s"]) < cfg3["window_s"]]
        late = [entry for entry in relevant if not entry["start_delta_s"] or float(entry["start_delta_s"]) > 1e-6]
        delay = sum(float(entry["start_delta_s"] or 0) for entry in late)
        reassigned = sum(entry["type"] == "lift" and entry["changed_crane"] == "True"
                         and float(entry["old_start_s"]) < cfg3["window_s"] for entry in differences)
        verify("stage3 " + row["case"] + "/" + row["strategy"],
               row["replay"] == outcome["status"] == "PASS" and row["run_status"] == "complete"
               and len(snap["messages"]) == 2 and abs(delay - row["total_cast_delay_s"]) < 1e-6
               and row["late_casts"] == len(late) and row["reassigned_lifts"] == reassigned,
               {"notice_s": notice, "reconstructed_delay_s": delay, "reassigned": reassigned})
        files.extend(directory / name for name in ("replay.json", "messages_and_snapshots.json", "schedule_changes.csv"))
    certificates = read_csv(three / "rh_outage" / "local" / "deadline_lower_bounds.csv")
    files.extend([three / "config.json", three / "strategy_summary.json", three / "strategy_summary.csv",
                  three / "fault_recovery.png",
                  three / "fault_recovery.svg", three / "rh_outage" / "local" / "deadline_lower_bounds.csv"])
    report = {
        "q1": first, "q1_terminal_hooks": end_snapshot["hooks"],
        "q2": rows2, "q2_calibration": read_csv(two / "calibration.csv"),
        "q2_paired": paired, "q3": rows3, "q3_certificates": certificates,
        "stage2_runs": len(runs), "stage2_scenarios": len(by_scenario),
        "stage3_runs": len(rows3), "verified_checks": sum(check["passed"] for check in checks),
    }
    manifest = [{"path": path.relative_to(root).as_posix(), "sha256": digest(path), "bytes": path.stat().st_size}
                for path in sorted(set(files))]
    return report, checks, manifest
