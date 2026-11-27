from bisect import bisect_right
from collections import defaultdict
from dataclasses import replace

from b_phase1.domain import Anchor
from .dispatch import START, END
from .motion import EPS, clearance, validate_phase


def flexible_occupancy(instance):
    """A future BOF seat is occupied when its BOF starts, including on delayed schedules."""
    activities = {a.id: a for a in instance.activities}
    claims = []
    for claim in instance.claims:
        activity, separator, label = claim.id.rpartition(":")
        if (separator and label == "seat" and activity.endswith(":BOF")
                and claim.start.activity is None and claim.start.offset > 0 and activity in activities):
            claim = replace(claim, start=Anchor(activity, START))
        claims.append(claim)
    return replace(instance, claims=tuple(claims))


def audit(instance, run, gates, limits, drive, focus_end):
    errors = []
    tracks = defaultdict(list)
    for piece in run.phases:
        tracks[piece.crane].append(piece)
    if set(tracks) != set(instance.crane_ids()):
        return {"status": "FAIL", "issues": [{"code": "crane_set"}], "min_gap_m": None}
    keys = {a.id: a for a in instance.activities}
    ends = {}
    for c in instance.cranes:
        phases = tracks[c.id]
        ends[c.id] = [p.end for p in phases]
        time, x, v = 0, c.x, 0
        for p in phases:
            if abs(p.start - time) > EPS or abs(p.x0 - x) > EPS or abs(p.v0 - v) > EPS:
                errors.append({"code": "trajectory_discontinuity", "crane": c.id, "time": p.start})
            violation = validate_phase(p, drive, c.low, instance.limit(c))
            if violation:
                errors.append({"code": violation, "crane": c.id, "time": p.start})
            time, x, v = p.end, p.x(p.end), p.v(p.end)
        if abs(time - max(focus_end, run.time)) > EPS:
            errors.append({"code": "trajectory_not_covered", "crane": c.id, "time": time})
    gaps = []
    for left, right, minimum in zip(instance.cranes, instance.cranes[1:], instance.gaps):
        (actual, at), okay = clearance(tracks[left.id], tracks[right.id], minimum)
        gaps.append(actual)
        if not okay:
            errors.append({"code": "crane_clearance", "left": left.id, "right": right.id,
                           "minimum": minimum, "gap": actual, "time": at})

    def position(crane, time):
        row = tracks[crane][min(bisect_right(ends[crane], time), len(ends[crane]) - 1)]
        return row.x(time)

    observed, stock, hooks = {}, dict(instance.stocks), {}
    for t, event, key in run.timeline:
        a = keys[key]
        for source, lag in gates.get((key, event), ()):
            if (source is not None and source not in observed) or t + EPS < (observed.get(source, 0) + lag):
                errors.append({"code": "event_gate", "activity": key, "at": t, "missing": source})
        if t > limits.get((key, event), float("inf")) + EPS:
            errors.append({"code": "hard_calendar_boundary", "activity": key, "at": t})
        step = run.schedule.get(key)
        if event == START:
            if stock[a.ladle] != a.origin:
                errors.append({"code": "pick_location", "activity": key, "at": t})
            if a.kind == "lift" and step is not None:
                if step.crane not in instance.options(a) or step.crane in hooks:
                    errors.append({"code": "hook_or_load_capacity", "activity": key, "at": t})
                else:
                    hooks[step.crane] = key
                    if abs(position(step.crane, t) - instance.sites[a.origin]) > EPS:
                        errors.append({"code": "rail_pick_position", "activity": key, "at": t})
            stock[a.ladle] = "held:" + key
        else:
            if stock[a.ladle] != "held:" + key:
                errors.append({"code": "custody", "activity": key, "at": t})
            if a.kind == "lift":
                if hooks.pop(step.crane, None) != key or abs(position(step.crane, t) - instance.sites[a.destination]) > EPS:
                    errors.append({"code": "rail_drop_or_hook", "activity": key, "at": t})
            stock[a.ladle] = a.destination
        observed[key, event] = t
    seats = defaultdict(list)
    for claim in instance.claims:
        if claim.waiting:
            continue
        a, b = claim.start, claim.end
        if a.activity is not None and (a.activity, a.endpoint) not in observed:
            continue
        lo = observed.get((a.activity, a.endpoint), 0) + a.offset
        hi = (run.time if b.activity is not None and (b.activity, b.endpoint) not in observed
              else observed.get((b.activity, b.endpoint), 0) + b.offset)
        if hi < lo - EPS:
            errors.append({"code": "reversed_seat_window", "claim": claim.id})
        if hi > lo + EPS:
            seats[claim.resource].append((lo, hi, claim.id))
    for seat, reservations in seats.items():
        latest = None
        for begin, end, key in sorted(reservations):
            if latest and begin < latest[0] - EPS:
                errors.append({"code": "seat_overlap", "seat": seat, "at": begin, "tasks": [latest[1], key]})
            if latest is None or end > latest[0]:
                latest = (end, key)
    executed = defaultdict(list)
    for key, step in run.schedule.items():
        if step.crane is not None and step.end - step.start > EPS:
            executed[step.crane].append((step.start, step.end, key))
    for crane, phases in tracks.items():
        owned = sorted(executed[crane])
        index = 0
        for p in phases:
            while index < len(owned) and owned[index][1] <= p.start + EPS:
                index += 1
            if index < len(owned):
                start, finish, activity = owned[index]
                if max(start, p.start) < min(finish, p.end) - EPS and p.load != activity:
                    errors.append({"code": "missing_phase_load", "crane": crane, "at": p.start, "task": activity})
            if p.load:
                job = run.schedule.get(p.load)
                if not job or job.crane != crane or p.start < job.start - EPS or p.end > job.end + EPS:
                    errors.append({"code": "motion_load", "crane": crane, "at": p.start, "task": p.load})
    return {"status": "FAIL" if errors else "PASS", "issues": errors, "min_gap_m": min(gaps, default=None)}


def measures(instance, baseline, run, checks, focus_end, cast_pairs, drive):
    demand = [a for a in instance.activities if a.kind == "lift" and instance.deadline(a) <= focus_end + EPS]
    target_casts = [a for a in instance.activities if a.id.endswith(":CC") and a.release < focus_end]
    late_lifts = [a for a in demand if a.id not in run.schedule or run.schedule[a.id].end > instance.deadline(a) + EPS]
    late_casts = [a for a in target_casts if a.id not in run.schedule or run.schedule[a.id].start > a.release + EPS]
    late_seconds = [max(0, run.schedule[a.id].start - a.release) for a in target_casts if a.id in run.schedule]
    causes = defaultdict(int)
    activities = {a.id: a for a in instance.activities}
    previous_cast = {right: left for left, right in cast_pairs}
    for a in late_casts:
        step = run.schedule.get(a.id)
        if step is None:
            causes["unfinished"] += 1
            continue
        preceding = previous_cast.get(a.id)
        if preceding in run.schedule and run.schedule[preceding].end >= step.start - EPS:
            causes["prior_cast_held_machine"] += 1
            continue
        feed = next(((activities[p], lag) for p, lag in a.predecessors if activities[p].kind == "lift"), None)
        if feed:
            lift, prep = feed
            ready = max([lift.release, *(run.schedule[p].end + lag for p, lag in lift.predecessors)])
            fastest = abs(instance.sites[lift.destination] - instance.sites[lift.origin]) / drive.gears[-1]
            if ready + fastest + prep > a.release + EPS:
                causes["upstream_readiness_lower_bound"] += 1
                continue
        causes["transfer_or_other"] += 1
    picked, serviced = [], []
    for a in instance.activities:
        if not a.wait or a.id not in run.schedule:
            continue
        step = run.schedule[a.id]
        r = max([a.release, *(run.schedule[p].end + lag for p, lag in a.predecessors)])
        wait = max(0, min(step.start, focus_end) - r)
        (picked if a.kind == "lift" else serviced).append(wait)
    other = 0.0
    for claim in instance.claims:
        if claim.waiting and claim.activity_ids() <= run.schedule.keys():
            start, end = claim.start.value(run.schedule), claim.end.value(run.schedule)
            other += max(0, min(focus_end, end) - start)
    movement = sum(max(0, min(focus_end, p.end) - p.start) for p in run.phases
                   if abs(p.x(p.end) - p.x(p.start)) > EPS)
    gap_count, max_added, unavailable = 0, 0.0, 0
    for left, right in cast_pairs:
        if baseline.schedule[right].start >= focus_end:
            continue
        if left not in run.schedule or right not in run.schedule:
            unavailable += 1
            continue
        plan_gap = baseline.schedule[right].start - baseline.schedule[left].end
        actual_gap = run.schedule[right].start - run.schedule[left].end
        extra = max(0, actual_gap - max(0, plan_gap))
        if extra > EPS:
            gap_count += 1
            max_added = max(max_added, extra)
    return {"policy": run.policy, "completed": len(run.schedule), "total": len(instance.activities),
            "run_state": run.status, "replay": checks["status"], "earliest_clearance_m": checks["min_gap_m"],
            "due_lifts": len(demand), "late_lifts": len(late_lifts), "late_lift_ids": [a.id for a in late_lifts],
            "due_casts": len(target_casts), "late_casts": len(late_casts), "cast_late_seconds": late_seconds,
            "late_cast_ids": [a.id for a in late_casts], "increased_cast_gaps": gap_count, "unresolved_cast_gaps": unavailable,
            "late_cast_causes": dict(causes),
            "max_added_gap_s": max_added, "lift_wait_s": sum(picked), "service_wait_s": sum(serviced),
            "other_wait_s": other, "total_wait_s": sum(picked) + sum(serviced) + other,
            "vehicle_movement_s": movement, "batch_count": len(run.decisions),
            "multi_lift_batches": sum(1 for d in run.decisions if len(d["items"]) > 1)}
