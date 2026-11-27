import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

from b_phase1.__main__ import load_result, locate, write_json
from b_phase1.data import load_data, write_csv
from b_phase1.replay import replay
from .calibration import SPLIT, TYPES, calibrate, sample_durations
from .dispatch import POLICIES, gates_for, simulate
from .evaluation import audit, flexible_occupancy, measures
from .motion import Drive, Zone

DRIVE = Drive((.95, 1.55), .48, .55, .32, .40, (
    Zone(43, 49, .65), Zone(94, 102, .65), Zone(118, 123, .65),
))
METRICS = ("late_lifts", "late_casts", "increased_cast_gaps", "max_added_gap_s", "total_wait_s",
           "lift_wait_s", "vehicle_movement_s", "earliest_clearance_m")


def same_cast_pairs(plans, selected):
    casts = defaultdict(list)
    for p in plans:
        if p.heat in selected and p.cast_id and p.cast_start:
            casts[p.caster, p.cast_id].append(p)
    pairs = []
    for group in casts.values():
        ordered = sorted(group, key=lambda p: p.cast_start)
        pairs.extend((a.heat + ":CC", b.heat + ":CC") for a, b in zip(ordered, ordered[1:]))
    return pairs


def stats(results):
    groups = defaultdict(list)
    for row in results:
        groups[row["profile"], row["policy"]].append(row)
    summary = []
    for (profile, policy), group in groups.items():
        values = {"profile": profile, "policy": policy, "runs": len(group),
                  "validated": sum(1 for r in group if r["replay"] == "PASS"),
                  "complete": sum(1 for r in group if r["run_state"] == "complete"),
                  "any_extra_cast_gap": sum(1 for r in group if r["increased_cast_gaps"] > 0),
                  "non_evaluable_gap_count": sum(r["unresolved_cast_gaps"] for r in group)}
        for metric in METRICS:
            series = [r[metric] for r in group if r[metric] is not None]
            if series:
                values[metric + "_mean"] = float(np.mean(series))
                values[metric + "_p95"] = float(np.quantile(series, .95))
        due = sum(r["due_lifts"] for r in group)
        values["on_time_lift_rate"] = (due - sum(r["late_lifts"] for r in group)) / due if due else None
        causes = Counter()
        for row in group:
            causes.update(row["late_cast_causes"])
        values.update({"late_cause_" + key: count for key, count in causes.items()})
        summary.append(values)
    return summary


def paired_differences(results):
    cases = defaultdict(dict)
    for row in results:
        if row["profile"] in {"nominal", "stressed", "fixed_bof"}:
            cases[row["profile"], row["seed"]][row["policy"]] = row
    samples = defaultdict(list)
    for (profile, _), group in cases.items():
        for policy in ("buffered", "adaptive"):
            if not {"fixed", policy} <= group.keys():
                continue
            for metric in ("late_lifts", "late_casts", "increased_cast_gaps", "vehicle_movement_s", "total_wait_s"):
                samples[profile, policy, metric].append(group[policy][metric] - group["fixed"][metric])
    rng = np.random.default_rng(144)
    results = []
    for (profile, policy, metric), deltas in samples.items():
        array = np.asarray(deltas)
        indices = rng.integers(0, len(array), size=(1000, len(array)))
        resampled = array[indices].mean(axis=1)
        lo, hi = np.quantile(resampled, [.025, .975])
        results.append({"profile": profile, "policy": policy, "baseline": "fixed", "metric": metric,
                        "pairs": len(array), "mean_difference": float(array.mean()), "ci95_lo": float(lo),
                        "ci95_hi": float(hi), "improved": int(np.sum(array < -1e-6)),
                        "tied": int(np.sum(np.abs(array) <= 1e-6)), "worse": int(np.sum(array > 1e-6))})
    return results


def save_example(out, original, run, report, sampled, scenario):
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / f"{run.policy}_report.json", report | {"scenario": scenario, "policy": run.policy, "blocked": run.blocked,
                                                         "trajectory_verified": report["status"] == "PASS"})
    write_csv(out / f"{run.policy}_phases.csv", map(asdict, run.phases))
    write_csv(out / f"{run.policy}_tasks.csv", (
        {"activity": a.id, "kind": a.kind, "heat": a.heat, "origin": a.origin, "destination": a.destination,
         "planned_stage_start": a.release, "start": run.schedule[a.id].start if a.id in run.schedule else None,
         "end": run.schedule[a.id].end if a.id in run.schedule else None,
         "crane": run.schedule[a.id].crane if a.id in run.schedule else None, "sampled_duration": sampled.get(a.id)}
        for a in original.activities))
    write_csv(out / f"{run.policy}_decisions.csv", (
        row | {"items": ";".join(f"{key}/{crane}" for key, crane in row["items"])} for row in run.decisions))
    write_csv(out / f"{run.policy}_timeline.csv", (
        {"sequence": n, "time_s": t, "event": event, "activity": key}
        for n, (t, event, key) in enumerate(run.timeline, 1)))


def main(argv=None):
    parser = argparse.ArgumentParser(description="B题第二问：随机工时与分段行车")
    parser.add_argument("--baseline", type=Path, default=Path("b_outputs/stage1/baseline/solution.json"))
    parser.add_argument("--out", type=Path, default=Path("b_outputs/stage2"))
    parser.add_argument("--data")
    parser.add_argument("--samples", type=int, default=80)
    parser.add_argument("--sensitivity-samples", type=int, default=40)
    parser.add_argument("--seed", type=int, default=20271011)
    args = parser.parse_args(argv)
    if args.samples < 1 or args.sensitivity_samples < 1:
        parser.error("sample counts must be positive")
    source = locate(Path.cwd(), args.data)
    original, baseline = load_result(args.baseline)
    if replay(original, baseline)["status"] != "PASS":
        raise ValueError("baseline did not pass independent replay")
    instance = flexible_occupancy(original)
    focus_end = (datetime.fromisoformat(original.assumptions["configuration"]["cutoff"])
                 - datetime.fromisoformat(original.assumptions["origin"])).total_seconds()
    plans, events, _, _ = load_data(source)
    ratios, calibration, pairs, exclusions = calibrate(plans, events)
    gates, limits = gates_for(instance, baseline)
    simulated_pairs = same_cast_pairs(plans, set(instance.assumptions["heats"]))
    write_csv(args.out / "calibration.csv", calibration)
    write_csv(args.out / "paired_durations.csv", pairs)
    write_csv(args.out / "calibration_exclusions.csv", exclusions)
    print("calibration ready", {row["stage"]: (row["train_n"], row["holdout_n"]) for row in calibration}, flush=True)
    held = {(row["heat"], row["stage"]): row for row in pairs if row["split"] == "holdout"}
    historical = {}
    nominal_operations = sample_durations(instance, ratios, args.seed)
    for a in instance.activities:
        key = (a.heat, a.id.rsplit(":", 1)[-1])
        if key in held and a.id in nominal_operations:
            historical[a.id] = held[key]["actual_s"]
    scenarios = [("deterministic", -1, {}), ("historical_holdout", -2, historical)]
    for profile, count in (("nominal", args.samples), ("stressed", args.sensitivity_samples),
                           ("fixed_bof", args.sensitivity_samples)):
        scenarios.extend((profile, args.seed + offset, sample_durations(instance, ratios, args.seed + offset, profile=profile))
                         for offset in range(count))
    rows, issues, draws = [], [], []
    for index, (profile, seed, durations) in enumerate(scenarios):
        draws.extend({"profile": profile, "seed": seed, "activity": key, "sampled_s": value}
                     for key, value in durations.items())
        for policy in POLICIES:
            run = simulate(instance, baseline, gates, DRIVE, durations, policy, focus_end)
            report = audit(instance, run, gates, limits, DRIVE, focus_end)
            metrics = measures(instance, baseline, run, report, focus_end, simulated_pairs, DRIVE)
            rows.append(metrics | {"profile": profile, "seed": seed})
            if report["issues"] or run.blocked:
                issues.append({"policy": policy.name, "profile": profile, "seed": seed,
                               "issues": report["issues"], "blocked": run.blocked})
            if profile == "historical_holdout" or (profile == "nominal" and seed == args.seed):
                save_example(args.out / "examples" / profile, instance, run, report, durations, profile)
        if (index + 1) % 25 == 0:
            print(f"evaluated {index + 1}/{len(scenarios)} shared scenarios", flush=True)
    summary = stats(rows)
    write_csv(args.out / "scenario_draws.csv", draws)
    write_csv(args.out / "scenario_metrics.csv", (
        {key: json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else v for key, v in row.items()}
        for row in rows))
    write_csv(args.out / "policy_summary.csv", summary)
    write_csv(args.out / "paired_differences.csv", paired_differences(rows))
    write_json(args.out / "run_issues.json", issues)
    write_json(args.out / "config.json", {"drive_assumed": asdict(DRIVE), "policies": list(map(asdict, POLICIES)),
                                          "samples": args.samples, "sensitivity_samples": args.sensitivity_samples,
                                          "seed_start": args.seed, "normal_score_correlation": .35,
                                          "focus_s": focus_end, "training_before": SPLIT.isoformat(),
                                          "holdout_actual_durations": len(historical), "stochastic_durations": len(nominal_operations),
                                          "baseline_sha256": hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
                                          "motion": "synchronized continuous acceleration and braking, at most two lifts per batch",
                                          "seat_order": "fixed from the validated four-hour baseline"})
    from .plot import save
    save(rows, args.out)
    print("result", args.out / "policy_summary.csv", "issues", len(issues), flush=True)
    return int(any(row["replay"] != "PASS" or row["run_state"] != "complete" for row in rows)) * 2


if __name__ == "__main__":
    sys.exit(main())
