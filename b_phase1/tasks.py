from collections import Counter, defaultdict
from datetime import datetime
from graphlib import CycleError
import heapq
from itertools import product

from .data import ROUTES
from .domain import Activity, Anchor, Claim, Crane, Instance

RATED_TONS = {"1#": 150, "2#": 150, "3#": 450, "4#": 450, "5#": 450}


def audit_plans(plans, seats=None):
    """Audit labels as conditional capacity evidence until seats and versions are confirmed."""
    seats = seats or {}
    issues, usage = [], defaultdict(list)
    counts = Counter(p.heat for p in plans)
    for p in plans:
        if counts[p.heat] > 1:
            issues.append({"kind": "duplicate_plan", "heat": p.heat, "row": p.row})
        if p.route not in ROUTES:
            issues.append({"kind": "unknown_route", "heat": p.heat, "row": p.row, "route": p.route})
        for kind, start, end in p.stages():
            if start is None or end is None or end < start:
                issues.append({"kind": "invalid_stage_time", "heat": p.heat, "row": p.row, "stage": kind})
                continue
            device = {"BOF": p.bof, "CC": p.caster}.get(kind)
            if device and end > start:
                usage[(kind, device)].append((start, end, p))
        for left, right in zip(p.stages(), p.stages()[1:]):
            if left[2] and right[1] and left[2] > right[1]:
                issues.append({"kind": "backwards_stage", "heat": p.heat, "row": p.row,
                               "stage": f"{left[0]}->{right[0]}",
                               "seconds": (left[2] - right[1]).total_seconds()})
        if any(kind not in ROUTES.get(p.route, ()) and any(times) for kind, times in
               (("LF", (p.lf_start, p.lf_end)), ("RH", (p.rh_start, p.rh_end)))):
            issues.append({"kind": "time_for_excluded_stage", "heat": p.heat, "row": p.row})
    for (kind, device), intervals in sorted(usage.items()):
        capacity = seats.get(device, 1)
        active = []
        for start, end, p in sorted(intervals, key=lambda item: (item[0], item[2].row)):
            while active and active[0][0] <= start:
                heapq.heappop(active)
            if capacity == 1:
                for other_end, _, other in active:
                    issues.append({"kind": "seat_overlap", "stage": kind, "device": device,
                                   "heat": other.heat, "row": other.row, "other_heat": p.heat,
                                   "other_row": p.row, "seconds": (min(end, other_end) - start).total_seconds(),
                                   "same_cast": bool(p.cast_id and p.cast_id == other.cast_id),
                                   "conditional": device not in seats})
            elif len(active) >= capacity:
                issues.append({"kind": "capacity_exceeded", "stage": kind, "device": device, "heat": p.heat,
                               "row": p.row, "active_rows": ";".join(str(row) for _, row, _ in active),
                               "seconds": (min(end, active[0][0]) - start).total_seconds(),
                               "conditional": device not in seats})
            heapq.heappush(active, (end, p.row, p))
    casts = defaultdict(list)
    for p in plans:
        if p.cast_id and p.cast_start and p.cast_end and p.cast_end >= p.cast_start:
            casts[(p.caster, p.cast_id)].append(p)
    for (device, cast_id), group in casts.items():
        ordered = sorted(group, key=lambda p: (p.cast_start, p.row))
        for p, q in zip(ordered, ordered[1:]):
            delta = (q.cast_start - p.cast_end).total_seconds()
            if delta:
                issues.append({"kind": "cast_gap", "device": device, "cast_id": cast_id, "heat": p.heat,
                               "row": p.row, "other_heat": q.heat, "other_row": q.row,
                               "seconds": delta, "conditional": True})
    return issues


def provisional_legs(plans):
    for p in plans:
        if p.route not in ROUTES:
            continue
        stages = [stage for stage, *_ in p.stages()]
        for index, (left, right) in enumerate(zip(stages, stages[1:]), 1):
            yield {"heat": p.heat, "plan_row": p.row, "leg": index, "from_stage": left, "to_stage": right,
                   "status": "needs_physical_mapping"}
        yield {"heat": p.heat, "plan_row": p.row, "leg": len(stages),
               "from_stage": "CC", "to_stage": "return", "status": "needs_return_expansion"}


def missing_inputs(plans, cfg):
    requirements = ("origin", "horizon", "rail_length", "speed", "cranes", "gaps", "sites",
                    "heats", "refining", "weights", "return", "prep_seconds", "tap_transfer_seconds")
    missing = [key for key in requirements if key not in cfg]
    if missing:
        return missing
    if not cfg["heats"]:
        missing.append("heats must specify a nonempty cohort")
    if not cfg["return"]:
        missing.append("return must specify a return chain")
    configured = {item.get("id"): item.get("capacity") for item in cfg["cranes"]}
    if configured != RATED_TONS or len(cfg["cranes"]) != len(RATED_TONS):
        missing.append("cranes must describe the five E–F cranes and their rated loads")
    index = Counter(p.heat for p in plans)
    for heat in cfg["heats"]:
        if index[heat] != 1:
            missing.append(f"unique plan for {heat}")
        plan = next((p for p in plans if p.heat == heat), None)
        if not plan:
            continue
        for stage in ROUTES.get(plan.route, ()):
            if not cfg["refining"].get(heat, {}).get(stage):
                missing.append(f"refining.{heat}.{stage}")
        for kind in ("heavy", "empty"):
            if kind not in cfg["weights"].get(heat, {}):
                missing.append(f"weights.{heat}.{kind}")
    return missing


def placement_configurations(config):
    """Enumerate discrete refining placements and retain a fixed-seat model per case."""
    refiners = config.get("refining", {})
    choices = [(heat, stage, tuple(dict.fromkeys(values))) for heat, stages in refiners.items()
               for stage, values in stages.items() if isinstance(values, list)]
    if not choices:
        yield config
        return
    if any(not values for _, _, values in choices):
        raise ValueError("refining placement list cannot be empty")
    for sites in product(*(values for _, _, values in choices)):
        selected = {heat: dict(stages) for heat, stages in refiners.items()}
        for (heat, stage, _), site in zip(choices, sites):
            selected[heat][stage] = site
        yield config | {"refining": selected}


def build_window(plans, cfg):
    missing = missing_inputs(plans, cfg)
    if missing:
        return None, {"status": "MISSING_INPUT", "keys": missing}
    selected = [p for p in plans if p.heat in set(cfg["heats"])]
    # The explicit scenario treats the selected fixed stages as active.
    issues = audit_plans(selected, {p.caster: 1 for p in selected} | {p.bof: 1 for p in selected})
    hard = [i for i in issues if i["kind"] in {"unknown_route", "invalid_stage_time", "backwards_stage",
                                                "seat_overlap", "capacity_exceeded"}
            or (i["kind"] == "cast_gap" and cfg.get("strict_cast", True))]
    if hard:
        return None, {"status": "INPUT_CONFLICT", "issues": hard}
    origin = datetime.fromisoformat(cfg["origin"])

    def seconds(value):
        return (value - origin).total_seconds()

    activities, claims, stocks = [], [], {}
    crane_ids = tuple(entry["id"] for entry in cfg["cranes"])
    for p in selected:
        ladle = cfg.get("ladles", {}).get(p.heat, p.heat)
        if ladle in stocks:
            return None, {"status": "MISSING_INPUT",
                          "keys": [f"initial location and inter-heat return link for reused ladle {ladle}"]}
        stage_frames = p.stages()
        equipment = {"BOF": p.bof, "CC": p.caster, **cfg["refining"].get(p.heat, {})}
        weights = cfg["weights"][p.heat]
        stations = [equipment[k] for k, *_ in stage_frames]
        handoffs = cfg.get("handoffs", {})
        incoming = [handoffs.get(loc, {}).get("in", loc) for loc in stations]
        outgoing = [handoffs.get(loc, {}).get("out", loc) for loc in stations]
        prev_process = None
        source = f"出钢计划表单.xls:{p.sheet}:{p.row}"
        aliases = {"@caster": p.caster, "@bof": p.bof,
                   "@bof_return": cfg.get("bof_return", {}).get(p.bof, p.bof)}
        first = next((i for i, (_, _, end) in enumerate(stage_frames) if seconds(end) > 0), None)
        if first is None:
            return None, {"status": "MISSING_INPUT", "keys": [f"initial return state for {p.heat}"]}
        state = cfg.get("initial_stages", {}).get(p.heat)
        starts_before = seconds(stage_frames[0][1]) < 0
        if starts_before and (not state or state.get("stage") != stage_frames[first][0]):
            return None, {"status": "MISSING_INPUT", "keys": [f"initial stage and physical state for {p.heat}"]}
        stocks[ladle] = incoming[first]
        if state and state["state"] == "awaiting_pick":
            if first == 0:
                return None, {"status": "MISSING_INPUT", "keys": [f"preceding station for {p.heat}"]}
            stocks[ladle] = outgoing[first - 1]
        elif state and state["state"] == "in_transit":
            stocks[ladle] = "hook:" + state["crane"]
        for index in range(first, len(stage_frames)):
            kind, start, end = stage_frames[index]
            loc = stations[index]
            start_s, end_s = seconds(start), seconds(end)
            if end_s > cfg["horizon"]:
                return None, {"status": "MISSING_INPUT", "keys": [
                    f"extend the lookahead or provide a terminal commitment for {p.heat}:{kind}"]}
            process = f"{p.heat}:{kind}"
            if state and index == first and state["state"] == "processing":
                if not start_s < 0:
                    return None, {"status": "INPUT_CONFLICT", "issues": [f"{p.heat}:{kind} has not begun at window start"]}
                start_s = 0
                arrival, precedence = Anchor(offset=0), ()
            elif state and index == first and state["state"] == "received":
                prep = cfg["prep_seconds"].get(kind, 0)
                if start_s < 0 or state.get("remaining_prep", prep) > start_s:
                    return None, {"status": "INPUT_CONFLICT", "issues": [f"{p.heat}:{kind} cannot start after remaining preparation"]}
                remaining = state.get("remaining_prep", prep)
                arrival, precedence = Anchor(offset=0), ()
                if start_s > remaining:
                    claims.append(Claim(process + ":boundary_wait", "wait:" + process,
                                        Anchor(offset=remaining), Anchor(process, "start"), ladle, True))
            elif index:
                prior_station = outgoing[index - 1]
                delay = cfg["tap_transfer_seconds"] if index == 1 else 0
                transfer = f"{p.heat}:heavy{index}"
                prep = cfg["prep_seconds"].get(kind, 0)
                eligible = cfg.get("allowed_cranes", {}).get(f"{prior_station}->{incoming[index]}", crane_ids)
                carry = bool(state and index == first and state["state"] == "in_transit")
                release = 0 if prev_process else max(0, seconds(stage_frames[index - 1][2]) + delay)
                if carry:
                    prior_station = state["site"]
                    eligible = (state["crane"],)
                    release = 0
                before = ((prev_process, delay),) if prev_process else ()
                if not prev_process and not carry:
                    claims.append(Claim(transfer + ":initial_source", "seat:" + prior_station,
                                        Anchor(offset=0), Anchor(transfer, "start")))
                activities.append(Activity(transfer, ladle, "lift", prior_station, incoming[index],
                                           release=release, deadline=start_s - prep, weight=weights["heavy"],
                                           cranes=tuple(eligible), predecessors=before,
                                           heat=p.heat, source=source, carry_in=carry, wait=not carry))
                claims.append(Claim(transfer + ":waiting", "wait:" + transfer,
                                    Anchor(transfer, "end"), Anchor(process, "start", -prep), ladle, True))
                arrival = Anchor(transfer, "end")
                precedence = ((transfer, prep),)
            else:
                arrival, precedence = Anchor(offset=start_s), ()
            next_pick = f"{p.heat}:heavy{index + 1}" if index + 1 < len(stations) else f"{p.heat}:return1"
            if incoming[index] == outgoing[index] == loc:
                claims.append(Claim(process + ":seat", "seat:" + loc, arrival, Anchor(next_pick, "start")))
            else:
                claims.extend((
                    Claim(process + ":in", "seat:" + incoming[index], arrival, Anchor(process, "start")),
                    Claim(process + ":active", "seat:" + loc, Anchor(process, "start"), Anchor(process, "end")),
                    Claim(process + ":out", "seat:" + outgoing[index], Anchor(process, "end"), Anchor(next_pick, "start")),
                ))
            activities.append(Activity(process, ladle, "service", incoming[index], outgoing[index], start_s, end_s, end_s,
                                       end_s - start_s, predecessors=precedence, wait=False,
                                       heat=p.heat, source=source))
            prev_process = process
        here = outgoing[-1]
        for index, step in enumerate(cfg.get("return_by_heat", {}).get(p.heat, cfg["return"]), 1):
            activity = f"{p.heat}:return{index}"
            target = aliases.get(step["to"], step["to"])
            kind = step["kind"]
            eligible = cfg.get("allowed_cranes", {}).get(f"{here}->{target}", crane_ids)
            activities.append(Activity(activity, ladle, kind, here, target, duration=step.get("duration", 0),
                                       deadline=step.get("deadline"),
                                       weight=weights["empty"] if kind == "lift" else 0,
                                       cranes=tuple(eligible) if kind == "lift" else (),
                                       predecessors=((prev_process, step.get("lag", 0)),), heat=p.heat, source=source))
            if step.get("resource"):
                claims.append(Claim(activity + ":service", step["resource"],
                                    Anchor(activity, "start"), Anchor(activity, "end")))
            if step.get("hold_at_destination") and index < len(cfg.get("return_by_heat", {}).get(p.heat, cfg["return"])):
                claims.append(Claim(activity + ":seat", "seat:" + target,
                                    Anchor(activity, "end"), Anchor(f"{p.heat}:return{index+1}", "start")))
            here, prev_process = target, activity
    for entry in cfg.get("initial_returns", []):
        ladle, heat = entry["ladle"], entry["heat"]
        if ladle in stocks:
            return None, {"status": "MISSING_INPUT", "keys": [f"duplicate initial physical ladle {ladle}"]}
        here = stocks[ladle] = entry["location"]
        predecessor = None
        for index, step in enumerate(entry["steps"], 1):
            key = f"{entry['id']}:{index}"
            target, kind = step["to"], step["kind"]
            duration = step.get("duration", 0)
            fixed = step.get("fixed_start")
            latest = fixed + duration if fixed is not None else step.get("deadline")
            activities.append(Activity(key, ladle, kind, here, target,
                                       release=fixed if fixed is not None else step.get("release", 0),
                                       earliest_end=fixed + duration if fixed is not None else 0, deadline=latest,
                                       duration=duration, weight=entry["weight"] if kind == "lift" else 0,
                                       cranes=tuple(cfg.get("allowed_cranes", {}).get(f"{here}->{target}", crane_ids))
                                       if kind == "lift" else (),
                                       predecessors=((predecessor, 0),) if predecessor else (),
                                       wait=step.get("wait", fixed is None), heat=heat, source=entry["source"]))
            if index == 1 and entry.get("initial_seat"):
                claims.append(Claim(key + ":initial", entry["initial_seat"], Anchor(offset=0), Anchor(key, "start")))
            if step.get("resource"):
                claims.append(Claim(key + ":service", step["resource"], Anchor(key, "start"), Anchor(key, "end")))
            if step.get("hold_at_destination") and index < len(entry["steps"]):
                claims.append(Claim(key + ":seat", "seat:" + target, Anchor(key, "end"),
                                    Anchor(f"{entry['id']}:{index+1}", "start")))
            here, predecessor = target, key
    for resource, begin, end in cfg.get("blocks", []):
        claims.append(Claim(f"block:{resource}:{begin}", resource, Anchor(offset=begin), Anchor(offset=end)))
    for entry in cfg.get("carry_in", []):
        ladle, crane = entry["ladle"], entry["crane"]
        if ladle in stocks:
            return None, {"status": "MISSING_INPUT", "keys": [f"duplicate carry-in ladle {ladle}"]}
        stocks[ladle] = f"hook:{crane}"
        activities.append(Activity(entry["id"], ladle, "lift", entry["origin"], entry["destination"],
                                   deadline=entry.get("deadline"), weight=entry["weight"], cranes=(crane,),
                                   wait=False, source="configured carry-in state", carry_in=True))
    instance = Instance(cfg["horizon"], cfg["rail_length"], cfg["speed"],
                        tuple(Crane(**entry) for entry in cfg["cranes"]), tuple(cfg["gaps"]),
                        cfg["sites"], stocks, tuple(activities), tuple(claims),
                        {"origin": cfg["origin"], "kind": "configured_historical_cohort", "heats": cfg["heats"],
                         "configuration": cfg})
    try:
        instance.validate()
    except (ValueError, CycleError) as exc:
        return None, {"status": "MISSING_INPUT", "keys": [str(exc)]}
    return instance, {"status": "READY", "audit_issues": issues}
