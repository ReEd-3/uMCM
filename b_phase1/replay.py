from collections import defaultdict
from math import isfinite

from .domain import TOL, ready
from .motion import by_crane, find_position, min_gap


def calendar_overlaps(claims, schedule):
    calendars, invalid = defaultdict(list), []
    for claim in claims:
        start, end = claim.start.value(schedule), claim.end.value(schedule)
        if end < start - TOL:
            invalid.append({"code": "REVERSED_CLAIM", "claim": claim.id, "start": start, "end": end})
        elif end > start + TOL:
            calendars[claim.resource].append((start, end, claim.id))
    for resource, intervals in calendars.items():
        latest = None
        for start, end, claim in sorted(intervals):
            if latest and start < latest[0] - TOL:
                invalid.append({"code": "SEAT_OVERLAP", "resource": resource, "claim": claim,
                                "other_claim": latest[1], "time": start, "overlap": min(end, latest[0]) - start})
            if latest is None or end > latest[0]:
                latest = (end, claim)
    return invalid


def replay(instance, result):
    schedule = result.schedule
    issues, adjacency = [], []
    activities = {a.id: a for a in instance.activities}
    if set(schedule) != set(activities):
        return {"status": "REPLAY_FAILED", "issues": [
            {"code": "ACTIVITY_SET", "missing": sorted(set(activities) - schedule.keys()),
             "extra": sorted(set(schedule) - activities.keys())}]}
    if any(not (isfinite(s.start) and isfinite(s.end)) for s in schedule.values()):
        return {"status": "REPLAY_FAILED", "issues": [{"code": "NONFINITE_ACTION"}]}
    raw = by_crane(result.trajectory)
    ids = set(instance.crane_ids())
    if set(raw) != ids:
        return {"status": "REPLAY_FAILED", "issues": [
            {"code": "CRANE_SET", "missing": sorted(ids - raw.keys()), "extra": sorted(raw.keys() - ids)}]}
    travel = 0.0
    endpoint_times = {}
    hard_track_invalid = False
    for crane in instance.cranes:
        rows = raw[crane.id]
        endpoint_times[crane.id] = [part.end for part in rows]
        t, x = 0.0, crane.x
        for part in rows:
            if not all(isfinite(n) for n in (part.start, part.end, part.x0, part.x1)) or part.end <= part.start:
                issues.append({"code": "INVALID_SEGMENT", "crane": crane.id,
                               "time": part.start if isfinite(part.start) else None})
                hard_track_invalid = True
                break
            length = abs(part.x1 - part.x0)
            duration = part.end - part.start
            if abs(part.start - t) > TOL or abs(part.x0 - x) > TOL:
                issues.append({"code": "DISCONTINUITY", "crane": crane.id, "time": part.start})
                hard_track_invalid = True
            if min(part.x0, part.x1) < crane.low - TOL or max(part.x0, part.x1) > instance.limit(crane) + TOL:
                issues.append({"code": "OUTSIDE_RAIL", "crane": crane.id, "time": part.start})
            if length > TOL:
                if abs(length - duration * instance.speed) > TOL:
                    issues.append({"code": "WRONG_SPEED", "crane": crane.id, "time": part.start})
                travel += duration
            t, x = part.end, part.x1
        if abs(t - instance.horizon) > TOL:
            issues.append({"code": "INCOMPLETE_TRACK", "crane": crane.id, "time": t})
            hard_track_invalid = True
        if crane.id in instance.terminal_positions and abs(x - instance.terminal_positions[crane.id]) > TOL:
            issues.append({"code": "TERMINAL_POSITION", "crane": crane.id, "position": x,
                           "expected": instance.terminal_positions[crane.id]})
    if hard_track_invalid:
        return {"status": "REPLAY_FAILED", "issues": issues}
    for left, right, bound in zip(instance.cranes, instance.cranes[1:], instance.gaps):
        value, time = min_gap(raw[left.id], raw[right.id])
        adjacency.append({"left": left.id, "right": right.id, "gap": value, "limit": bound, "time": time,
                          "margin": value - bound})
        if value < bound - TOL:
            issues.append({"code": "CRANE_CLEARANCE", **adjacency[-1]})
    issues.extend(calendar_overlaps(instance.claims, schedule))
    waits, actions = defaultdict(list), []
    for a in activities.values():
        step = schedule[a.id]
        r = ready(a, schedule)
        duration = instance.duration(a)
        if (step.start < r - TOL or step.end < a.earliest_end - TOL
                or step.end > min(instance.deadline(a), instance.horizon) + TOL
                or abs(step.end - step.start - duration) > TOL):
            issues.append({"code": "TIME_CONSTRAINT", "activity": a.id, "start": step.start, "end": step.end,
                           "ready": r, "duration": duration, "deadline": instance.deadline(a)})
        if a.wait and step.start > r + TOL:
            waits[a.ladle].append((r, step.start, a.id, "pick_queue" if a.kind == "lift" else "service_queue"))
        if a.kind == "service" and step.crane is not None:
            issues.append({"code": "SERVICE_HAS_CRANE", "activity": a.id, "crane": step.crane})
        if a.kind == "lift":
            if step.crane not in instance.options(a):
                issues.append({"code": "CRANE_INELIGIBLE", "activity": a.id, "crane": step.crane})
            if step.crane in raw:
                for t, site in ((step.start, a.origin), (step.end, a.destination)):
                    if abs(find_position(raw[step.crane], endpoint_times[step.crane], t) - instance.sites[site]) > TOL:
                        issues.append({"code": "WRONG_HANDOFF_POSITION", "activity": a.id, "time": t, "site": site})
                if a.carry_in and abs(step.start) > TOL:
                    issues.append({"code": "CARRY_IN_START", "activity": a.id, "time": step.start})
        actions.extend(((step.start, "start", a.id), (step.end, "end", a.id)))
    for claim in instance.claims:
        start, end = claim.start.value(schedule), claim.end.value(schedule)
        if start < -TOL or end > instance.horizon + TOL:
            issues.append({"code": "CLAIM_OUTSIDE_WINDOW", "claim": claim.id, "start": start, "end": end})
        if claim.waiting and end > start + TOL:
            waits[claim.ladle].append((start, end, claim.id, "other_wait"))
    waiting, waiting_intervals = defaultdict(float), []
    for ladle, intervals in waits.items():
        end = -1.0
        for start, finish, key, reason in sorted(intervals):
            if start < end - TOL:
                issues.append({"code": "DOUBLE_COUNTED_WAIT", "ladle": ladle, "activity": key, "time": start})
            waiting[reason] += finish - start
            waiting_intervals.append({"ladle": ladle, "activity": key, "kind": reason,
                                      "start": start, "end": finish, "duration": finish - start})
            end = max(end, finish)
    # Keep common-timestamp decisions causal, even with zero-duration transitions.
    stock = dict(instance.stocks)
    hooks = {location[5:]: ladle for ladle, location in stock.items() if location.startswith("hook:")}
    started, finished, trace = set(), set(), []
    sorted_actions = sorted(actions)
    groups = []
    for action in sorted_actions:
        if not groups or action[0] - groups[-1][0][0] > TOL:
            groups.append([])
        groups[-1].append(action)
    for group in groups:
        remaining = sorted(group, key=lambda action: (action[1] != "end", action[2]))
        while remaining:
            for action in remaining:
                time, event, key = action
                a, step = activities[key], schedule[key]
                occupied = f"hook:{step.crane}" if a.kind == "lift" else f"service:{key}"
                if event == "end":
                    if key not in started or stock[a.ladle] != occupied:
                        continue
                    stock[a.ladle] = a.destination
                    if a.kind == "lift":
                        hooks.pop(step.crane, None)
                    finished.add(key)
                else:
                    if any(pred not in finished for pred, _ in a.predecessors):
                        continue
                    if a.carry_in:
                        if stock[a.ladle] != occupied or hooks.get(step.crane) != a.ladle:
                            continue
                    else:
                        if stock[a.ladle] != a.origin or (a.kind == "lift" and step.crane in hooks):
                            continue
                        stock[a.ladle] = occupied
                        if a.kind == "lift":
                            hooks[step.crane] = a.ladle
                    started.add(key)
                remaining.remove(action)
                trace.append({"activity": key, "event": event, "time": time})
                break
            else:
                issues.append({"code": "CUSTODY_OR_CAUSALITY", "time": group[0][0],
                               "pending": [key for _, _, key in remaining], "hooks": dict(hooks)})
                remaining.clear()
    return {"status": "REPLAY_FAILED" if issues else "PASS", "issues": issues, "adjacency": adjacency,
            "waiting": dict(waiting), "W": sum(waiting.values()), "M": travel,
            "waiting_intervals": waiting_intervals, "trace": trace,
            "velocities": "common_speed_with_dwell", "completed": len(finished)}
