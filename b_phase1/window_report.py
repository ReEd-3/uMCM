from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from itertools import pairwise

from .domain import Anchor, Assignment, Result, Segment, TOL
from .motion import by_crane, find_position, min_gap, position
from .solver import audited_result


def point_map(result, time):
    return {crane: find_position(parts, [part.end for part in parts], time)
            for crane, parts in by_crane(result.trajectory).items()}


def boundary(instance, result, time, before=False):
    activities = {a.id: a for a in instance.activities}
    stock = dict(instance.stocks)
    active = {}
    finished = set()
    for hit in result.detail["replay"]["trace"]:
        if hit["time"] > time or (before and hit["time"] >= time):
            continue
        a = activities[hit["activity"]]
        step = result.schedule[a.id]
        if hit["event"] == "start":
            stock[a.ladle] = "hook:" + step.crane if step.crane else "service:" + a.id
            active[a.ladle] = a.id
        else:
            stock[a.ladle] = a.destination
            active.pop(a.ladle, None)
            finished.add(a.id)
    pending, heat = defaultdict(list), {}
    for a in instance.activities:
        if a.id not in finished:
            pending[a.ladle].append(a.id)
        heat[a.ladle] = a.heat
    hooks = {loc[5:]: ladle for ladle, loc in stock.items() if loc.startswith("hook:")}
    seats = []
    for claim in instance.claims:
        start, end = claim.start.value(result.schedule), claim.end.value(result.schedule)
        if (start < time <= end if before else start <= time < end):
            if not claim.waiting:
                seats.append({"resource": claim.resource, "claim": claim.id, "release": end,
                              "seconds_remaining": end - time})
    return {"time": time, "positions_m": point_map(result, time), "stocks": stock, "hooks": hooks,
            "active": active, "pending": dict(pending), "heat": heat, "seats": seats}


def clipped_trajectory(result, begin, end, reset=True):
    offset = begin if reset else 0
    return [Segment(p.crane, max(p.start, begin) - offset, min(p.end, end) - offset,
                    position(p, max(p.start, begin)), position(p, min(p.end, end)))
            for p in result.trajectory if max(p.start, begin) < min(p.end, end)]


def choose_comparison(instance, result, stop):
    """Take the busiest short interval whose boundaries cut no laden crane motion."""
    lifts = [(v.start, v.end) for v in result.schedule.values() if v.crane and v.start < stop]
    pivots = sorted({0, stop, *(t for a in lifts for t in a if 0 < t < stop)})
    gaps = [(a + b) / 2 for a, b in pairwise(pivots)
            if not any(i < (a + b) / 2 < j for i, j in lifts)]
    starts = [0, *gaps]
    ends = [*gaps, stop]
    candidates = []
    for begin in starts:
        for end in ends:
            duration = end - begin
            if not 120 <= duration <= 900:
                continue
            count = sum(begin <= l and r <= end for l, r in lifts)
            if 2 <= count <= 7:
                candidates.append((count, -duration, -begin, end))
    if not candidates:
        raise ValueError("no short comparison window with a complete pair of lifts")
    _, _, neg_begin, end = max(candidates)
    return -neg_begin, end


def comparison_instance(parent, incumbent, lo, hi):
    """Freeze service times and outer commitments while allowing in-window cranes to change."""
    initial = boundary(parent, incumbent, lo, before=True)
    closing = point_map(incumbent, hi)
    width = hi - lo
    plan = incumbent.schedule
    activities = {a.id: a for a in parent.activities}
    retained = {key for key, t in plan.items() if t.start < hi and t.end >= lo}
    carried = {key for key in retained if plan[key].crane and plan[key].start < lo}
    if carried or any(plan[key].crane and plan[key].end > hi for key in retained):
        raise ValueError("comparison boundaries must fall between crane lifts")
    follow = defaultdict(list)
    for a in activities.values():
        for pred, lag in a.predecessors:
            if a.id not in retained:
                follow[pred].append(plan[a.id].start - lag - lo)
    new_activities, stocks, schedule = [], {}, {}
    for key in parent.sorted_activities():
        if key not in retained:
            continue
        a, step = activities[key], plan[key]
        before = tuple((p, lag) for p, lag in a.predecessors if p in retained)
        external_ready = [plan[p].end + lag - lo for p, lag in a.predecessors if p not in retained]
        release = max([0, a.release - lo, *external_ready])
        stocks.setdefault(a.ladle, initial["stocks"][a.ladle])
        begin, end = max(0, step.start - lo), min(width, step.end - lo)
        if a.kind == "service":
            # A production or external service crossing a boundary retains its occupied interval.
            if step.start < lo:
                stocks[a.ladle] = a.origin
            a = replace(a, release=begin, earliest_end=end, deadline=end, duration=end - begin,
                        destination=a.origin if step.end > hi else a.destination,
                        predecessors=before, wait=False)
        else:
            a = replace(a, release=release, earliest_end=max(0, a.earliest_end - lo),
                        deadline=min(width, parent.deadline(a) - lo, *follow[key]), predecessors=before,
                        carry_in=False)
        new_activities.append(a)
        schedule[key] = Assignment(begin, end, step.crane)
    claims = []
    for claim in parent.claims:
        start, end = claim.start.value(plan), claim.end.value(plan)
        # An in-window decision may turn a zero-length claim into an occupation.
        if end < lo or start > hi or (end == lo and not (claim.activity_ids() & retained)):
            continue

        def shifted(anchor):
            value = anchor.value(plan)
            if anchor.activity in retained and lo <= value <= hi:
                return anchor
            return Anchor(offset=min(width, max(0, value - lo)))

        claims.append(replace(claim, start=shifted(claim.start), end=shifted(claim.end),
                              waiting=claim.waiting and claim.ladle in stocks))
    cranes = tuple(replace(c, x=initial["positions_m"][c.id]) for c in parent.cranes)
    child = replace(parent, horizon=width, cranes=cranes, stocks=stocks, activities=tuple(new_activities),
                    claims=tuple(claims), terminal_positions=closing,
                    assumptions={"kind": "fixed_boundary_comparison", "parent_seconds": [lo, hi],
                                 "service_times": "fixed to baseline"})
    baseline = audited_result(child, Result("FEASIBLE", schedule, clipped_trajectory(incumbent, lo, hi)))
    return child, baseline


def interval_metrics(instance, result, begin, end):
    evidence = result.detail["replay"]
    parts = clipped_trajectory(result, begin, end, reset=False)
    cranes = by_crane(parts)
    pairs = []
    for left, right, gap in zip(instance.cranes, instance.cranes[1:], instance.gaps):
        observed, time = min_gap(cranes[left.id], cranes[right.id])
        pairs.append({"left": left.id, "right": right.id, "gap_m": observed, "time_s": time,
                      "minimum_m": gap, "margin_m": observed - gap})
    movement = sum(p.end - p.start for p in parts if abs(p.x1 - p.x0) > TOL)
    waits = defaultdict(float)
    for w in evidence["waiting_intervals"]:
        waits[w["kind"]] += max(0, min(end, w["end"]) - max(begin, w["start"]))
    active = [a for a in result.schedule.values() if a.start < end and a.end > begin]
    lifts = [a for a in active if a.crane]
    return {"window_s": [begin, end], "activities_within": len(active), "lifts_within": len(lifts),
            "pickups": sum(1 for a in lifts if begin <= a.start < end),
            "dropoffs": sum(1 for a in lifts if begin < a.end <= end),
            "movement_s": movement, "waiting_s": dict(waits), "W": sum(waits.values()),
            "minimum_gap": min(pairs, key=lambda row: (row["gap_m"], row["time_s"])), "pair_clearances": pairs}
