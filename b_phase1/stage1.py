"""Run the 10:00–14:00 validation and export a traceable report."""
import argparse
from datetime import timedelta
import hashlib
from pathlib import Path
import sys

from .__main__ import export_result, load_result, locate, write_json
from .data import FILES, load_data, write_csv
from .solver import solve_exact, solve_insertion
from .stage_window import END, LOOKAHEAD, START, prepare, seconds
from .tasks import build_window
from .window_report import boundary, choose_comparison, clipped_trajectory, comparison_instance, interval_metrics


def export_boundary(directory, instance, result, at, name, before=False):
    data = boundary(instance, result, seconds(at), before)
    data["at"] = at.isoformat()
    write_json(directory / f"{name}.json", data)
    write_csv(directory / f"{name}_ladles.csv", (
        {"ladle": ladle, "heat": data["heat"][ladle], "at": at, "location": location,
         "active": data["active"].get(ladle),
         "active_end": START + timedelta(seconds=result.schedule[data["active"][ladle]].end)
         if ladle in data["active"] else None,
         "remaining_active_s": result.schedule[data["active"][ladle]].end - seconds(at)
         if ladle in data["active"] else None,
         "pending_count": len(data["pending"].get(ladle, [])),
         "remaining_activity_ids": ";".join(data["pending"].get(ladle, []))}
        for ladle, location in data["stocks"].items()))
    write_csv(directory / f"{name}_resources.csv", data["seats"], ("resource", "claim", "release", "seconds_remaining"))
    write_csv(directory / f"{name}_cranes.csv", (
        {"crane": crane, "at": at, "position_m": x, "load": data["hooks"].get(crane)}
        for crane, x in data["positions_m"].items()))
    return data


def export_focus(directory, instance, result, end):
    def clock(relative):
        return (START + timedelta(seconds=relative)).isoformat()

    activities = {a.id: a for a in instance.activities}
    claims = {claim.id: claim for claim in instance.claims}
    header = ("activity", "heat", "crane", "kind", "origin", "destination", "start", "end", "deadline",
              "seconds_in_window", "state_at_1400", "source")
    focus = []
    for key, step in sorted(result.schedule.items(), key=lambda item: (item[1].start, item[0])):
        if not step.start < end or (step.end <= 0 and step.start < 0):
            continue
        a = activities[key]
        focus.append({
            "activity": key, "heat": a.heat, "crane": step.crane, "kind": a.kind,
            "origin": a.origin, "destination": a.destination, "start": clock(step.start), "end": clock(step.end),
            "deadline": clock(instance.deadline(a)), "seconds_in_window": max(0, min(end, step.end) - max(0, step.start)),
            "state_at_1400": "进行中" if step.end > end else "已完成", "source": a.source,
        })
    write_csv(directory / "four_hour_activities.csv", focus, header)
    write_csv(directory / "four_hour_trajectory.csv", (
        {"crane": p.crane, "start": clock(p.start), "end": clock(p.end), "x0_m": p.x0, "x1_m": p.x1}
        for p in clipped_trajectory(result, 0, end, reset=False)))
    waits = []
    for event in result.detail["replay"]["waiting_intervals"]:
        lo, hi = max(0, event["start"]), min(end, event["end"])
        if lo >= hi:
            continue
        key = event["activity"]
        a = activities.get(key)
        location = a.origin if a else ""
        if not a and key in claims:
            claim = claims[key]
            arrival = activities.get(claim.start.activity)
            service = activities.get(claim.end.activity)
            location = arrival.destination if arrival else service.origin if service else claim.resource
        waits.append({
            "activity": key, "ladle": event["ladle"], "kind": event["kind"], "start": clock(lo), "end": clock(hi),
            "duration_s": hi - lo, "location": location,
            "assigned_crane": result.schedule[key].crane if a else "",
        })
    write_csv(directory / "four_hour_waits.csv", waits)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data")
    parser.add_argument("--out", type=Path, default=Path("b_outputs/stage1"))
    parser.add_argument("--time-limit", type=float, default=35)
    parser.add_argument("--reuse-baseline", action="store_true", help="reuse the validated solution exported in --out")
    args = parser.parse_args(argv)
    out = args.out
    source = locate(Path.cwd(), args.data)
    plans, events, _, _ = load_data(source)
    cfg, evidence = prepare(plans, events, source)
    instance, diagnostics = build_window(plans, cfg)
    _, strict_result = build_window(plans, cfg | {"strict_cast": True})
    write_json(out / "config.json", cfg)
    write_json(out / "input_report.json", diagnostics)
    write_json(out / "strict_plan_report.json", strict_result)
    write_csv(out / "input_evidence.csv", evidence)
    chosen_plans = [p for p in plans if p.heat in cfg["heats"]]
    write_csv(out / "cohort.csv", chosen_plans)
    states = []
    for heat, state in cfg["initial_stages"].items():
        relevant = sorted((e for e in events if e.heat == heat and e.family == "main" and e.time <= START),
                          key=lambda e: (e.time, e.row))
        hit = relevant[-1] if relevant else None
        states.append({"heat": heat, "state": state["state"], "stage": state["stage"],
                       "origin": "fixed-plan scenario", "evidence": state["evidence"],
                       "latest_event": hit.kind if hit else "", "event_time": hit.time if hit else "",
                       "file": hit.file if hit else "", "row": hit.row if hit else ""})
    states.extend({"heat": row["heat"], "ladle": row["ladle"], "state": row["state"], "location": row["location"],
                   "origin": row["source"], "weight_t": row["weight"], "weight_source": row["weight_source"]}
                  for row in cfg["initial_returns"])
    write_csv(out / "initial_evidence.csv", states)
    if instance is None:
        print(diagnostics["status"], flush=True)
        return 2
    by_row = {p.row: p for p in chosen_plans}
    gaps = [row | {"previous_end": by_row[row["row"]].cast_end,
                   "next_start": by_row[row["other_row"]].cast_start,
                   "within_focus": START < by_row[row["other_row"]].cast_start < END,
                   "disposition": "未核实连续供流；固定计划按原时刻计算"}
            for row in diagnostics["audit_issues"] if row["kind"] == "cast_gap"]
    write_csv(out / "cast_intervals.csv", gaps, ("device", "heat", "other_heat", "seconds"))
    print(f"window: {len(chosen_plans)} heats, {len(cfg['initial_returns'])} older returns, "
          f"{len(instance.activities)} activities", flush=True)
    if args.reuse_baseline:
        previous, baseline = load_result(out / "baseline" / "solution.json")
        if previous != instance:
            raise ValueError("baseline belongs to a different input/configuration")
    else:
        baseline = solve_insertion(instance)
        export_result(out / "baseline", instance, baseline, "insertion")
    if baseline.status != "FEASIBLE":
        write_json(out / "summary.json", {"status": baseline.status, "scheduled": len(baseline.schedule),
                                         "detail": baseline.detail})
        print(baseline.status, baseline.detail.get("unscheduled"), flush=True)
        return 2
    print("baseline replay PASS", flush=True)
    initial = export_boundary(out, instance, baseline, START, "at_1000")
    terminal = export_boundary(out, instance, baseline, END, "at_1400")
    export_focus(out, instance, baseline, seconds(END))
    metrics = interval_metrics(instance, baseline, 0, seconds(END))
    window = choose_comparison(instance, baseline, seconds(END))
    child, incumbent = comparison_instance(instance, baseline, *window)
    export_result(out / "comparison" / "baseline", child, incumbent, "clipped_insertion")
    chosen_exact = solve_exact(child, args.time_limit, incumbent) if incumbent.status == "FEASIBLE" else None
    if chosen_exact is not None:
        export_result(out / "comparison" / "exact", child, chosen_exact, "exact")
    comparison = {"from": (START + timedelta(seconds=window[0])).isoformat(),
                  "to": (START + timedelta(seconds=window[1])).isoformat(),
                  "lifts": sum(a.kind == "lift" for a in child.activities),
                  "baseline": incumbent.detail.get("replay", {}),
                  "exact_status": chosen_exact.status if chosen_exact else "NOT_RUN",
                  "exact": chosen_exact.detail.get("replay", {}) if chosen_exact else {}}
    for key in ("baseline", "exact"):
        result = comparison[key]
        comparison[key] = {metric: result[metric] for metric in ("status", "W", "M", "issues") if metric in result}
    evidence_sources = {name: hashlib.sha256((source / name).read_bytes()).hexdigest() for name in FILES}
    summary = {"status": baseline.status, "start": START.isoformat(), "end": END.isoformat(),
               "lookahead_end": LOOKAHEAD.isoformat(), "strict_plan_status": strict_result["status"],
               "cohort": len(chosen_plans), "production_carry_in": len(cfg["initial_stages"]),
               "historic_empty_carry_in": len(cfg["initial_returns"]),
               "unresolved_prior_returns": [row for row in evidence if row["item"] == "unresolved_prior_return"],
               "production_carry_out_from_plan": sum(p.cast_end > END for p in chosen_plans),
               "cast_gaps_within": sum(row["within_focus"] for row in gaps),
               "total_checked_activities": len(baseline.schedule),
               "initial_occupied_seats": len(initial["seats"]),
               "terminal_ladles_pending": len(terminal["pending"]), "terminal_active": len(terminal["active"]),
               "replay": baseline.detail["replay"]["status"], "metrics": metrics, "comparison": comparison,
               "inputs_sha256": evidence_sources, "assumptions": cfg["note"]}
    write_json(out / "summary.json", summary)
    from .stage_plot import plot
    plot(instance, baseline, START, END, metrics, gaps, out)
    print("report", out / "summary.json", "comparison", comparison["exact_status"], flush=True)
    return 0 if chosen_exact and chosen_exact.status in {"FEASIBLE", "OPTIMAL"} else 2


if __name__ == "__main__":
    sys.exit(main())
