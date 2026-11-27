import argparse
from dataclasses import asdict
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sys

from b_phase1.__main__ import load_result, locate, write_json
from b_phase1.data import load_data, write_csv
from b_phase2.__main__ import DRIVE, same_cast_pairs
from b_phase2.dispatch import POLICIES, gates_for, simulate
from b_phase2.evaluation import audit, flexible_occupancy, measures
from .cases import CASES, explicit_preparation
from .compare import delay_table, lower_bound_certificate, recovery_summary, repair_checks
from .faults import Repair

MODES = ("retain", "local", "wide")


def run_case(instance, planned, gates, limits, reference, pairs, window, fault, mode):
    controller = Repair(instance, gates, reference, fault, mode)
    outcome = simulate(instance, planned, gates, DRIVE, {}, POLICIES[0], window, controller=controller)
    physical = audit(instance, outcome, gates, limits, DRIVE, window)
    repair_validation = repair_checks(reference, outcome, controller, pairs)
    differences = delay_table(instance, reference, outcome, fault.notice)
    recovery = recovery_summary(differences, reference, outcome, pairs, fault.notice, window)
    kpis = measures(instance, planned, outcome, physical, window, pairs, DRIVE)
    certificate = lower_bound_certificate(instance, fault, outcome, controller, DRIVE)
    audit_result = {"status": "PASS" if physical["status"] == "PASS" and not repair_validation else "FAIL",
                    "movement_and_custody": physical, "protected_prefix_and_fault": repair_validation}
    return controller, outcome, differences, recovery, kpis, certificate, audit_result


def write_case(directory, instance, origin, fault, mode, result):
    controller, run, differences, recovery, kpis, certificate, replay = result
    subset = {**recovery, "case": fault.name, "strategy": mode, "run_status": run.status,
              "completed": len(run.schedule), "all_activities": len(instance.activities),
              "replay": replay["status"], "movement_s": kpis["vehicle_movement_s"],
              "minimum_gap_m": kpis["earliest_clearance_m"], "affected_candidates": len(controller.affected),
              "frozen": len(controller.frozen)}
    subset.pop("gaps")
    subset["late_cast_ids"] = ";".join(recovery["late_cast_ids"])
    if recovery["recovery_s"] is not None:
        subset["recovery_clock"] = (origin + timedelta(seconds=recovery["recovery_s"])).isoformat(timespec="seconds")
    snapshots = []
    for snap in controller.snapshots:
        snapshots.append(snap | {"clock": (origin + timedelta(seconds=snap["time_s"])).isoformat(timespec="seconds")})
    first = next((d for d in run.decisions if d["seen_at"] >= fault.notice), None)
    write_json(directory / "messages_and_snapshots.json", {
        "messages": snapshots, "first_new_dispatch": first, "processing_pauses": controller.effects,
        "dispatch_information": "messages observed by the time of each decision",
    })
    write_json(directory / "replay.json", replay)
    write_json(directory / "summary.json", subset | {"gaps": recovery["gaps"], "unresolved": run.blocked})
    write_csv(directory / "schedule_changes.csv", differences)
    write_csv(directory / "deadline_lower_bounds.csv", certificate,
              ("activity", "heat", "deadline_s", "optimistic_earliest_s", "unavoidable_gap_s"))
    write_csv(directory / "gap_changes.csv", recovery["gaps"], ("previous", "next", "extra_gap_s"))
    write_csv(directory / "trajectory.csv", map(asdict, run.phases))
    write_csv(directory / "events.csv", (
        {"sequence": n, "time_s": t, "event": event, "activity": key}
        for n, (t, event, key) in enumerate(run.timeline, 1)))
    write_csv(directory / "dispatch.csv", (
        row | {"items": ";".join(f"{a}/{c}" for a, c in row["items"])} for row in run.decisions))
    return subset


def main(argv=None):
    parser = argparse.ArgumentParser(description="B题第三问：故障后保序重排")
    parser.add_argument("--baseline", type=Path, default=Path("b_outputs/stage1/baseline/solution.json"))
    parser.add_argument("--out", type=Path, default=Path("b_outputs/stage3"))
    parser.add_argument("--data")
    args = parser.parse_args(argv)
    source = locate(Path.cwd(), args.data)
    raw, baseline = load_result(args.baseline)
    instance, planned = explicit_preparation(raw, baseline)
    instance = flexible_occupancy(instance)
    origin = datetime.fromisoformat(instance.assumptions["origin"])
    window = (datetime.fromisoformat(instance.assumptions["configuration"]["cutoff"]) - origin).total_seconds()
    gates, limits = gates_for(instance, planned)
    reference = simulate(instance, planned, gates, DRIVE, {}, POLICIES[0], window)
    physical = audit(instance, reference, gates, limits, DRIVE, window)
    if physical["status"] != "PASS" or reference.status != "complete":
        raise ValueError(f"no validated fault-free reference: {physical['issues']}")
    plans, _, _, _ = load_data(source)
    pairs = same_cast_pairs(plans, set(instance.assumptions["heats"]))
    write_json(args.out / "config.json", {"origin": origin.isoformat(), "window_s": window,
                                          "drive": asdict(DRIVE), "faults": [asdict(f) for f in CASES],
                                          "baseline_sha256": hashlib.sha256(args.baseline.read_bytes()).hexdigest(),
                                          "choices": "event-driven; fixed production and seat order; hypothetical fault times; "
                                                     "no failure-frequency claims; gear/geometry retain phase-2 assumptions"})
    write_json(args.out / "reference_replay.json", physical)
    write_csv(args.out / "reference_schedule.csv", (
        {"activity": key, **asdict(step)} for key, step in reference.schedule.items()))
    write_csv(args.out / "reference_trajectory.csv", map(asdict, reference.phases))
    summary, comparisons = [], {}
    for fault in CASES:
        comparisons[fault.name] = {}
        for mode in MODES:
            result = run_case(instance, planned, gates, limits, reference, pairs, window, fault, mode)
            row = write_case(args.out / fault.name / mode, instance, origin, fault, mode, result)
            comparisons[fault.name][mode] = result[1]
            summary.append(row)
        print(f"{fault.name}: " + ", ".join(f"{e['strategy']} {e['total_cast_delay_s']:.1f}s"
              for e in summary[-len(MODES):]), flush=True)
    write_csv(args.out / "strategy_summary.csv", summary)
    write_json(args.out / "strategy_summary.json", summary)
    from .plot import save
    save(instance, origin, reference, CASES, summary, comparisons, args.out)
    return int(any(row["replay"] != "PASS" or row["run_status"] != "complete" for row in summary)) * 2


if __name__ == "__main__":
    sys.exit(main())
