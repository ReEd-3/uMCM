import argparse
from collections import Counter
from dataclasses import asdict
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import sys

from .data import FILES, load_data, link_events, write_csv
from .domain import Activity, Anchor, Assignment, Claim, Crane, Instance, Result, Segment, ready
from .replay import replay
from .solver import solve_exact, solve_insertion
from .tasks import audit_plans, build_window, placement_configurations, provisional_legs


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def read_json(path):
    return Path(path).read_text(encoding="utf-8-sig")


def locate(root, value):
    if value:
        return Path(value)
    return next((path for path in root.iterdir() if path.is_dir() and (path / FILES[0]).is_file()),
                root / "附数据文件")


def demo():
    return Instance(12, 32, 1,
                    (Crane("1#", 2, 150), Crane("3#", 7, 450), Crane("4#", 13, 450),
                     Crane("5#", 19, 450), Crane("2#", 26, 150)),
                    (2, 2, 2, 2), {"s7": 7, "s15": 15, "s19": 19, "s23": 23, "s27": 27},
                    {"A": "s7", "B": "s19", "C": "s23"},
                    (Activity("H1", "A", "lift", "s7", "s15", 0, 8, 8,
                              weight=400, cranes=("3#",)),
                     Activity("H2", "B", "lift", "s19", "s23", 0, 4, 4,
                              weight=400, cranes=("5#",)),
                     Activity("E1", "C", "lift", "s23", "s27", 2, 10, 10,
                              weight=140, cranes=("5#", "2#"))),
                    assumptions={"kind": "constructed", "origin": "technical specification 10.1"})


def parse_instance(data):
    contents = dict(data)
    contents["cranes"] = tuple(Crane(**item) for item in data["cranes"])
    contents["gaps"] = tuple(data["gaps"])
    contents["activities"] = tuple(Activity(**(item | {
        "cranes": tuple(item["cranes"]), "predecessors": tuple(map(tuple, item["predecessors"]))
    })) for item in data["activities"])
    contents["claims"] = tuple(Claim(**(item | {"start": Anchor(**item["start"]), "end": Anchor(**item["end"])}))
                               for item in data["claims"])
    return Instance(**contents)


def load_result(file):
    data = json.loads(read_json(file))
    instance = parse_instance(data["instance"])
    result = Result(data["status"], {key: Assignment(**value) for key, value in data["schedule"].items()},
                    [Segment(**value) for value in data["trajectory"]], data["detail"])
    return instance, result


def export_result(out, instance, result, method):
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "solution.json", asdict(result) | {"instance": asdict(instance), "method": method})
    tasks, actions, occupancy, modes = [], [], [], []
    for a in instance.activities:
        assigned = result.schedule.get(a.id)
        released = ready(a, result.schedule) if all(key in result.schedule for key, _ in a.predecessors) else None
        tasks.append({"activity": a.id, "heat": a.heat, "ladle": a.ladle, "kind": a.kind, "from": a.origin,
                      "to": a.destination, "weight": a.weight, "ready": released,
                      "earliest_end": a.earliest_end, "latest_end": instance.deadline(a),
                      "start": assigned.start if assigned else None, "end": assigned.end if assigned else None,
                      "predecessors": ";".join(f"{key}:{lag:g}s" for key, lag in a.predecessors),
                      "crane": assigned.crane if assigned else "", "source": a.source})
        if a.kind == "lift":
            modes.extend({"activity": a.id, "from": a.origin, "to": a.destination, "crane": crane,
                          "duration": instance.travel(a)} for crane in instance.options(a))
        if assigned:
            opening = "CARRY_IN" if a.carry_in else "PICK" if a.kind == "lift" else "SERVICE_START"
            closing = "DROP" if a.kind == "lift" else "SERVICE_END"
            actions.extend({"time": t, "event": kind, "activity": a.id, "crane": assigned.crane, "site": site,
                            "ladle": a.ladle} for t, kind, site in
                           ((assigned.start, opening, a.origin), (assigned.end, closing, a.destination)))
    for claim in instance.claims:
        if claim.activity_ids() <= result.schedule.keys():
            occupancy.append({"claim": claim.id, "resource": claim.resource, "start": claim.start.value(result.schedule),
                              "end": claim.end.value(result.schedule), "ladle": claim.ladle})
    moving = {(key, step.crane): step for key, step in result.schedule.items() if step.crane}
    phases = []
    for part in result.trajectory:
        mid = (part.start + part.end) / 2
        load = next((key for (key, crane), step in moving.items() if crane == part.crane and
                     step.start <= mid < step.end), "")
        phases.append(asdict(part) | {"phase": "loaded" if load else
                                      "empty_move" if abs(part.x1 - part.x0) > 1e-6 else "idle", "load": load})
    write_csv(out / "tasks.csv", tasks, ("activity",))
    write_csv(out / "eligible_modes.csv", modes, ("activity", "from", "to", "crane", "duration"))
    checked = result.detail.get("replay", {})
    action_by_key = {(e["activity"], "end" if e["event"] in {"DROP", "SERVICE_END"} else "start"): e
                     for e in actions}
    timeline = [action_by_key[e["activity"], e["event"]] for e in checked.get("trace", [])]
    if checked.get("status") != "PASS":
        timeline = sorted(actions, key=lambda e: (e["time"], e["activity"], e["event"]))
    write_csv(out / "actions.csv", ({"sequence": i, **e} for i, e in enumerate(timeline, 1)),
              ("sequence", "time", "event", "activity"))
    write_csv(out / "trajectory.csv", phases, ("crane", "start", "end", "x0", "x1", "phase", "load"))
    write_csv(out / "occupancy.csv", occupancy, ("claim", "resource", "start", "end", "ladle"))
    write_json(out / "replay.json", checked or {"status": "NOT_RUN", "reason": result.status, "issues": []})
    write_csv(out / "waiting.csv", checked.get("waiting_intervals", []),
              ("ladle", "activity", "kind", "start", "end", "duration"))


def run(instance, method, time_limit, out):
    baseline = solve_insertion(instance) if method in {"insertion", "both"} else None
    results = {}
    if baseline is not None:
        results["insertion"] = baseline
    if method in {"exact", "both"}:
        warm = baseline if baseline is not None and baseline.status == "FEASIBLE" else None
        results["exact"] = solve_exact(instance, time_limit, warm)
    for name, result in results.items():
        export_result(out / name, instance, result, name)
    summary = {name: {"status": result.status, "scheduled": len(result.schedule),
                      "W": result.detail.get("replay", {}).get("W"), "M": result.detail.get("replay", {}).get("M")}
               for name, result in results.items()}
    write_json(out / "summary.json", summary)
    versions = {"python": sys.version.split()[0]}
    for package in ("openpyxl", "xlrd", "scipy", "pyscipopt"):
        try:
            versions[package] = version(package)
        except PackageNotFoundError:
            versions[package] = None
    write_json(out / "run_config.json", {"versions": versions, "method": method, "scip_time_limit": time_limit,
                                         "units": {"time": "s", "position": "m", "weight": "t"},
                                         "assumptions": instance.assumptions})
    return summary


def schedule_window(plans, config, args):
    configs = list(placement_configurations(config))
    if len(configs) == 1:
        instance, diagnosis = build_window(plans, configs[0])
        write_json(args.out / "input_report.json", diagnosis)
        return run(instance, args.method, args.time_limit, args.out) if instance is not None else diagnosis
    outcomes, rankings = [], []
    for index, variant in enumerate(configs, 1):
        folder = f"placement_{index:02d}"
        instance, diagnosis = build_window(plans, variant)
        out = args.out / folder
        write_json(out / "input_report.json", diagnosis)
        results = run(instance, args.method, args.time_limit, out) if instance is not None else {}
        method = "insertion" if args.method == "insertion" else "exact"
        score = results.get(method, {})
        if score.get("status") in {"OPTIMAL", "FEASIBLE"}:
            rankings.append((score["W"], score["M"], folder))
        outcomes.append({"folder": folder, "refining": variant["refining"],
                         "status": score.get("status", diagnosis["status"]), "results": results})
    best = min(rankings)[2] if rankings else None
    certified = args.method != "insertion" and bool(best) and all(
        outcome["status"] in {"OPTIMAL", "MODEL_INFEASIBLE", "INPUT_CONFLICT"} for outcome in outcomes
    )
    summary = {"status": "OPTIMAL" if certified else "FEASIBLE" if best else "UNKNOWN",
               "best_placement": best, "ranked_methods": args.method,
               "placements": outcomes}
    write_json(args.out / "summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description="B题第一问：读表、计划审计、连续排程与独立回放")
    cmds = parser.add_subparsers(dest="command", required=True)
    audit = cmds.add_parser("audit", help="read and audit the 12 original tables")
    audit.add_argument("--data")
    audit.add_argument("--out", type=Path, default=Path("b_outputs/audit"))
    for command in ("demo", "window"):
        action = cmds.add_parser(command)
        action.add_argument("--out", type=Path, default=Path("b_outputs") / command)
        action.add_argument("--method", choices=("insertion", "exact", "both"), default="both")
        action.add_argument("--time-limit", type=float, default=30)
        if command == "window":
            action.add_argument("--data")
            action.add_argument("--config", type=Path, required=True)
    verify = cmds.add_parser("replay")
    verify.add_argument("solution", type=Path)
    verify.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.command == "replay":
        instance, result = load_result(args.solution)
        instance.validate()
        report = replay(instance, result)
        if args.out:
            write_json(args.out, report)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
        return 0 if report["status"] == "PASS" else 2
    if args.command == "demo":
        summary = run(demo(), args.method, args.time_limit, args.out)
    else:
        source = locate(Path.cwd(), args.data)
        plans, events, issues, equipment = load_data(source)
        if args.command == "audit":
            audit_issues = audit_plans(plans)
            links = link_events(events)
            legs = list(provisional_legs(plans))
            write_csv(args.out / "plan.csv", plans)
            write_csv(args.out / "events.csv", events)
            write_csv(args.out / "equipment_events.csv", equipment)
            write_csv(args.out / "match_issues.csv", issues + [row for row in links if row["status"] != "matched"])
            write_csv(args.out / "links.csv", links)
            write_csv(args.out / "audit.csv", audit_issues)
            write_csv(args.out / "provisional_legs.csv", legs)
            summary = {"plans": len(plans), "events": len(events), "equipment_rows": len(equipment),
                       "heavy_legs": sum(row["status"] == "needs_physical_mapping" for row in legs),
                       "return_placeholders": sum(row["status"] == "needs_return_expansion" for row in legs),
                       "link_counts": dict(Counter(row["status"] for row in links)),
                       "audit_counts": dict(Counter(row["kind"] for row in audit_issues)),
                       "inputs_sha256": {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in FILES}}
            write_json(args.out / "summary.json", summary)
        else:
            summary = schedule_window(plans, json.loads(read_json(args.config)), args)
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    if "status" in summary and summary["status"] not in {"READY", "FEASIBLE", "OPTIMAL"}:
        return 2
    return int(any(isinstance(v, dict) and v.get("status") in
                   {"MODEL_INFEASIBLE", "UNKNOWN", "REPLAY_FAILED"} for v in summary.values())) * 2


if __name__ == "__main__":
    sys.exit(main())
