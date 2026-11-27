from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from math import isfinite

from .domain import Anchor, Assignment, Result, TOL, ready
from .motion import by_crane, find_position, reconstruct
from .replay import calendar_overlaps, replay


def audited_result(instance, result):
    if result.status in {"FEASIBLE", "OPTIMAL"}:
        result.detail["replay"] = report = replay(instance, result)
        if report["status"] != "PASS":
            result.status = "REPLAY_FAILED"
    return result


def precheck(instance):
    instance.validate()
    optimistic_ends = {}
    activities = {a.id: a for a in instance.activities}
    for key in instance.sorted_activities():
        a = activities[key]
        if a.kind == "lift" and not instance.options(a):
            return {"activity": a.id, "reason": "no_eligible_crane"}
        release = max([a.release, *(optimistic_ends[p] + lag for p, lag in a.predecessors)])
        end = max(release + instance.duration(a), a.earliest_end)
        if end > min(instance.horizon, instance.deadline(a)) + TOL or (a.carry_in and release > TOL):
            return {"activity": a.id, "reason": "empty_time_window", "earliest_end": end,
                    "deadline": min(instance.horizon, instance.deadline(a))}
        optimistic_ends[key] = end
    for claim in instance.claims:
        if not claim.activity_ids() and (
            claim.start.offset < 0 or claim.end.offset > instance.horizon
        ):
            return {"claim": claim.id, "reason": "fixed_claim_outside_window"}
    overlap = calendar_overlaps([claim for claim in instance.claims if not claim.activity_ids()], {})
    if overlap:
        return overlap[0]
    return None


def solve_exact(instance, time_limit=30.0, warm_start=None):
    """Continuous event times, explicit optional seats and lexicographic objectives."""
    from pyscipopt import Model, quicksum

    if (failure := precheck(instance)) is not None:
        return Result("MODEL_INFEASIBLE", detail={"precheck": failure})
    acts = instance.activities
    lifts = [a for a in acts if a.kind == "lift"]
    model = Model("steel_ladle_q1")
    model.hideOutput()
    model.setIntParam("parallel/maxnthreads", 1)
    model.setRealParam("limits/time", time_limit)
    H, L, v = instance.horizon, instance.length, instance.speed
    S = {a.id: model.addVar(name="start_" + a.id, lb=a.release, ub=H) for a in acts}
    E = {a.id: model.addVar(name="end_" + a.id, lb=a.earliest_end, ub=min(H, instance.deadline(a))) for a in acts}
    ranked = range(1, 2 * len(lifts) + 1)
    knots = range(2 * len(lifts) + 2)
    T = {k: model.addVar(name=f"t{k}", lb=0, ub=H) for k in knots}
    X = {(c.id, k): model.addVar(name=f"x_{c.id}_{k}", lb=c.low, ub=instance.limit(c))
         for c in instance.cranes for k in knots}
    model.addCons(T[0] == 0)
    model.addCons(T[len(knots) - 1] == H)
    for crane, target in instance.terminal_positions.items():
        model.addCons(X[crane, len(knots) - 1] == target)
    Y, P, D, pick_rank, drop_rank = {}, {}, {}, {}, {}
    W, movement, ready_rows, orders, distance_vars, seats, indicator_slacks = [], [], [], [], [], [], []

    def require_if(binary, lhs):
        constraint = model.addConsIndicator(lhs <= 0, binvar=binary)
        indicator_slacks.append((model.getSlackVarIndicator(constraint), lhs))
    for a in acts:
        key = a.id
        model.addCons(E[key] == S[key] + instance.duration(a))
        if a.carry_in:
            model.addCons(S[key] == 0)
        release = [a.release, *(E[p] + lag for p, lag in a.predecessors)]
        for expr in release[1:]:
            model.addCons(S[key] >= expr)
        if a.wait:
            if len(release) == 1:
                W.append(S[key] - release[0])
            else:
                r = model.addVar(name="ready_" + key, lb=0, ub=H)
                choices = [model.addVar(vtype="B", name=f"ready_select_{key}_{i}") for i in range(len(release))]
                ready_rows.append((a, r, choices))
                model.addCons(quicksum(choices) == 1)
                for selected, expr in zip(choices, release):
                    model.addCons(r >= expr)
                    require_if(selected, r - expr)
                W.append(S[key] - r)
    for a in lifts:
        key = a.id
        options = instance.options(a)
        for c in options:
            Y[key, c] = model.addVar(vtype="B", name=f"assign_{key}_{c}")
        model.addCons(quicksum(Y[key, c] for c in options) == 1)
        for k in ranked:
            P[key, k] = model.addVar(vtype="B", name=f"pick_{key}_{k}")
            D[key, k] = model.addVar(vtype="B", name=f"drop_{key}_{k}")
            for indicator, actual, site in ((P[key, k], S[key], a.origin), (D[key, k], E[key], a.destination)):
                require_if(indicator, actual - T[k])
                require_if(indicator, T[k] - actual)
                x = instance.sites[site]
                for c in options:
                    slack = L * (2 - indicator - Y[key, c])
                    model.addCons(X[c, k] - x <= slack)
                    model.addCons(x - X[c, k] <= slack)
        model.addCons(quicksum(P[key, k] for k in ranked) == 1)
        model.addCons(quicksum(D[key, k] for k in ranked) == 1)
        pick_rank[key] = quicksum(k * P[key, k] for k in ranked)
        drop_rank[key] = quicksum(k * D[key, k] for k in ranked)
        model.addCons(pick_rank[key] + 1 <= drop_rank[key])
    for k in ranked:
        model.addCons(quicksum(P[a.id, k] + D[a.id, k] for a in lifts) == 1)
    for a, b in combinations(lifts, 2):
        common = sorted(set(instance.options(a)) & set(instance.options(b)))
        if not common:
            continue
        first, second = a.id, b.id
        before = model.addVar(vtype="B", name=f"before_{first}_{second}")
        orders.append((first, second, before))
        for c in common:
            inactive = 2 - Y[first, c] - Y[second, c]
            model.addCons(drop_rank[first] + 1 - pick_rank[second] <= len(knots) * (inactive + 1 - before))
            model.addCons(drop_rank[second] + 1 - pick_rank[first] <= len(knots) * (inactive + before))
    for a in lifts:
        for p, _ in a.predecessors:
            if p in drop_rank:
                model.addCons(drop_rank[p] + 1 <= pick_rank[a.id])
    for k in knots:
        for left, right, gap in zip(instance.cranes, instance.cranes[1:], instance.gaps):
            model.addCons(X[right.id, k] - X[left.id, k] >= gap)
        if k == 0:
            for crane in instance.cranes:
                model.addCons(X[crane.id, 0] == crane.x)
            continue
        model.addCons(T[k - 1] <= T[k])
        for crane in instance.cranes:
            step = X[crane.id, k] - X[crane.id, k - 1]
            distance = model.addVar(name=f"distance_{crane.id}_{k}", lb=0, ub=L)
            distance_vars.append((crane.id, k, distance))
            model.addCons(step <= distance)
            model.addCons(-step <= distance)
            model.addCons(distance <= v * (T[k] - T[k - 1]))
            movement.append(distance / v)

    def anchor(value):
        if value.activity is None:
            return quicksum([]) + value.offset
        return (S if value.endpoint == "start" else E)[value.activity] + value.offset

    groups = defaultdict(list)
    for claim in instance.claims:
        begin, end = anchor(claim.start), anchor(claim.end)
        model.addCons(begin >= 0)
        model.addCons(end <= H)
        model.addCons(begin <= end)
        if claim.waiting:
            W.append(end - begin)
        groups[claim.resource].append(claim)
    for intervals in groups.values():
        for left, right in combinations(intervals, 2):
            a, b, c, d = (anchor(left.start), anchor(left.end), anchor(right.start), anchor(right.end))
            comparisons = (b - c, d - a, b - a, d - c)
            selected = [model.addVar(vtype="B") for _ in comparisons]
            seats.append((left, right, selected))
            model.addCons(quicksum(selected) == 1)
            for indicator, expression in zip(selected, comparisons):
                require_if(indicator, expression)
    W = quicksum(W)
    M = quicksum(movement)

    warm_accepted = False
    if warm_start and set(warm_start.schedule) == set(S):
        check = replay(instance, warm_start)
        if check["status"] == "PASS":
            candidate = model.createSol()
            schedule = warm_start.schedule
            ranks = {(e["activity"], e["event"]): rank for rank, e in enumerate(
                (item for item in check["trace"] if schedule[item["activity"]].crane), 1)}
            ticks = [0.0] + [0.0] * len(ranks) + [H]
            for a in acts:
                assigned = schedule[a.id]
                model.setSolVal(candidate, S[a.id], assigned.start)
                model.setSolVal(candidate, E[a.id], assigned.end)
                if assigned.crane:
                    p, d = ranks[a.id, "start"], ranks[a.id, "end"]
                    model.setSolVal(candidate, P[a.id, p], 1)
                    model.setSolVal(candidate, D[a.id, d], 1)
                    model.setSolVal(candidate, Y[a.id, assigned.crane], 1)
                    ticks[p], ticks[d] = assigned.start, assigned.end
            for k, time in enumerate(ticks):
                model.setSolVal(candidate, T[k], time)
            parts = by_crane(warm_start.trajectory)
            points = {c: [find_position(rows, [part.end for part in rows], t) for t in ticks] for c, rows in parts.items()}
            for c, k in X:
                model.setSolVal(candidate, X[c, k], points[c][k])
            for c, k, distance in distance_vars:
                model.setSolVal(candidate, distance, abs(points[c][k] - points[c][k - 1]))
            for a, r, choices in ready_rows:
                values = [a.release, *(schedule[key].end + lag for key, lag in a.predecessors)]
                active = max(range(len(values)), key=values.__getitem__)
                model.setSolVal(candidate, r, values[active])
                model.setSolVal(candidate, choices[active], 1)
            for a, b, order in orders:
                model.setSolVal(candidate, order, int(ranks[a, "end"] < ranks[b, "start"]))
            for l, r, choices in seats:
                a, b = l.start.value(schedule), l.end.value(schedule)
                c, d = r.start.value(schedule), r.end.value(schedule)
                options = (b - c, d - a, b - a, d - c)
                model.setSolVal(candidate, choices[min(range(len(options)), key=options.__getitem__)], 1)
            for slack, lhs in indicator_slacks:
                model.setSolVal(candidate, slack, max(0, model.getSolVal(candidate, lhs)))
            warm_accepted = model.addSol(candidate)

    def snapshot():
        solution = model.getBestSol()
        schedule = {a.id: Assignment(model.getSolVal(solution, S[a.id]), model.getSolVal(solution, E[a.id]),
                                    next((c for c in instance.options(a) if model.getSolVal(solution, Y[a.id, c]) > .5),
                                         None) if a.kind == "lift" else None) for a in acts}
        times = [model.getSolVal(solution, T[k]) for k in knots]
        points = {c.id: [model.getSolVal(solution, X[c.id, k]) for k in knots] for c in instance.cranes}
        return schedule, reconstruct(instance, times, points)

    def stats():
        def finite(value):
            return value if isfinite(value) and abs(value) < 1e19 else None
        return {"status": str(model.getStatus()), "dual_bound": finite(model.getDualbound()),
                "primal_bound": finite(model.getPrimalbound()), "gap": finite(model.getGap()),
                "seconds": model.getSolvingTime()}

    model.setObjective(W, "minimize")
    model.optimize()
    first = stats()
    if model.getNSols() == 0:
        return Result("MODEL_INFEASIBLE" if first["status"] == "infeasible" else "UNKNOWN",
                      detail={"waiting_stage": first, "warm_start_submitted": warm_accepted})
    schedule, trajectory = snapshot()
    waiting_cap = model.getObjVal()
    remaining = time_limit - first["seconds"]
    second = None
    if remaining > .02:
        original_vars = model.getVars()
        previous_solution = model.getBestSol()
        first_values = [model.getSolVal(previous_solution, var) for var in original_vars]
        model.freeTransform()
        model.setRealParam("limits/time", remaining)
        model.addCons(W <= waiting_cap + TOL)
        model.setObjective(M, "minimize")
        candidate = model.createSol()
        for var, value in zip(original_vars, first_values):
            model.setSolVal(candidate, var, value)
        model.addSol(candidate)
        model.optimize()
        second = stats()
        if model.getNSols():
            schedule, trajectory = snapshot()
    best_status = "OPTIMAL" if second and first["status"] == second["status"] == "optimal" else "FEASIBLE"
    return audited_result(instance, Result(best_status, schedule, trajectory,
                          {"waiting_stage": first, "movement_stage": second, "waiting_cap": waiting_cap,
                           "waiting_tolerance": TOL, "warm_start_submitted": warm_accepted}))


def _calendar_ranges(instance, schedule, activity, duration, start, last):
    """Partition candidate starts where two interval endpoints can change order."""
    activities = {a.id: a for a in instance.activities}
    immutable = {}
    for a in instance.activities:
        end = instance.deadline(a)
        length = instance.duration(a)
        if a.kind == "service" and abs(end - a.earliest_end) <= TOL and abs(end - length - a.release) <= TOL:
            immutable[a.id] = Assignment(a.release, end)
    available = schedule.keys() | immutable.keys() | {activity.id}
    optimistic = immutable | schedule
    for key in instance.sorted_activities():
        if key in optimistic:
            continue
        a = activities[key]
        earliest = max(ready(a, optimistic), a.earliest_end - instance.duration(a))
        optimistic[key] = Assignment(earliest, earliest + instance.duration(a))
    active = [
        (claim, claim.end.activity is not None and claim.end.activity not in available)
        for claim in instance.claims
        if claim.start.activity is None or claim.start.activity in available
    ]

    def affine(a):
        if a.activity == activity.id:
            return 1, a.offset + (duration if a.endpoint == "end" else 0)
        return 0, a.value(optimistic)

    groups = defaultdict(list)
    for claim, _ in active:
        groups[claim.resource].extend((affine(claim.start), affine(claim.end)))
    bound = {start, last}
    for group in groups.values():
        endpoints = group + [(0, 0), (0, instance.horizon)]
        for (a, b), (c, d) in combinations(endpoints, 2):
            if a != c:
                root = (d - b) / (a - c)
                if start < root < last:
                    bound.add(root)

    def allowed(t):
        trial = optimistic | {activity.id: Assignment(t, t + duration)}
        intervals = []
        for claim, partial in active:
            begin, end = claim.start.value(trial), claim.end.value(trial)
            if partial:
                end = max(begin, end)
            if begin < -TOL or end > instance.horizon + TOL:
                return False
            intervals.append(replace(claim, start=Anchor(offset=begin), end=Anchor(offset=end)))
        return not calendar_overlaps(intervals, {})

    points = sorted(bound)
    windows = [(left, right) for left, right in zip(points, points[1:]) if allowed((left + right) / 2)]
    windows.extend((point, point) for point in points if allowed(point)
                   and not any(left <= point <= right for left, right in windows))
    return windows


def _probe_lp(instance, schedule, activities, activity, crane, duration, low, high):
    from scipy.optimize import linprog
    from scipy.sparse import coo_matrix

    # Adding 0 and H as boundary events also accounts for empty/idle rail space.
    events = [(0, 0.0, "", "initial"), (0, instance.horizon, "", "final")]
    for key, assignment in schedule.items():
        if assignment.crane is not None:
            events.extend(((0, assignment.start, key, "start"), (0, assignment.end, key, "end")))
    if activity and crane:
        events.extend(((1, 0.0, activity.id, "start"), (1, duration, activity.id, "end")))
    sample = (low + high) / 2
    events.sort(key=lambda p: (p[0] * sample + p[1], {"initial": 0, "final": 2}.get(p[3], 1)))
    loc = {(key, event): k for k, (_, _, key, event) in enumerate(events)}
    bounds = [(low, high)]
    idx = {}
    deltas = []
    for c in instance.cranes:
        for k in range(len(events)):
            idx[c.id, k] = len(bounds)
            if k == 0:
                bounds.append((c.x, c.x))
            elif k == len(events) - 1 and c.id in instance.terminal_positions:
                target = instance.terminal_positions[c.id]
                bounds.append((target, target))
            else:
                bounds.append((c.low, instance.limit(c)))
        for k in range(1, len(events)):
            deltas.append((c.id, k, len(bounds)))
            bounds.append((0, instance.length))
    for key, assignment in schedule.items():
        if assignment.crane is None:
            continue
        a = activities[key]
        for phase, site in (("start", a.origin), ("end", a.destination)):
            x = instance.sites[site]
            bounds[idx[assignment.crane, loc[key, phase]]] = (x, x)
    if activity and crane:
        for phase, site in (("start", activity.origin), ("end", activity.destination)):
            x = instance.sites[site]
            bounds[idx[crane, loc[activity.id, phase]]] = (x, x)

    row, col, values, upper = [], [], [], []

    def add(coefficients, rhs):
        for index, value in coefficients:
            if value:
                row.append(len(upper))
                col.append(index)
                values.append(value)
        upper.append(rhs)

    v = instance.speed
    for k in range(len(events)):
        for left, right, gap in zip(instance.cranes, instance.cranes[1:], instance.gaps):
            add(((idx[left.id, k], 1), (idx[right.id, k], -1)), -gap)
    for c, k, di in deltas:
        i, j = idx[c, k - 1], idx[c, k]
        old, new = events[k - 1], events[k]
        add(((j, 1), (i, -1), (di, -1)), 0)
        add(((j, -1), (i, 1), (di, -1)), 0)
        add(((di, 1), (0, -v * (new[0] - old[0]))), v * (new[1] - old[1]))
    matrix = coo_matrix((values, (row, col)), shape=(len(upper), len(bounds))).tocsc()
    earliest = linprog([1.0] + [0.0] * (len(bounds) - 1), A_ub=matrix, b_ub=upper, bounds=bounds, method="highs")
    if not earliest.success:
        return None
    objective = [0.0] * len(bounds)
    for _, _, di in deltas:
        objective[di] = 1 / v
    bounds[0] = (earliest.x[0], earliest.x[0])
    short = linprog(objective, A_ub=matrix, b_ub=upper, bounds=bounds, method="highs")
    if not short.success:
        return None
    times = [event[0] * short.x[0] + event[1] for event in events]
    points = {c.id: [short.x[idx[c.id, k]] for k in range(len(events))] for c in instance.cranes}
    return short.x[0], short.fun, reconstruct(instance, times, points)


def solve_insertion(instance):
    if (failure := precheck(instance)) is not None:
        return Result("MODEL_INFEASIBLE", detail={"precheck": failure})
    activities = {a.id: a for a in instance.activities}
    pending = dict(activities)
    schedule, trajectory, skipped = {}, [], []
    while pending:
        choices = [a for a in pending.values() if all(p in schedule for p, _ in a.predecessors)]
        if not choices:
            break
        activity = min(choices, key=lambda a: (not a.carry_in, instance.deadline(a), a.id))
        del pending[activity.id]
        duration = instance.duration(activity)
        low = max(ready(activity, schedule), activity.earliest_end - duration)
        high = min(instance.horizon, instance.deadline(activity)) - duration
        if activity.carry_in:
            high = min(high, 0)
        if high < low - TOL:
            skipped.append({"activity": activity.id, "reason": "empty_after_predecessors"})
            continue
        ranges = _calendar_ranges(instance, schedule, activity, duration, low, max(low, high))
        if activity.kind == "service":
            if ranges:
                t = min(bounds[0] for bounds in ranges)
                schedule[activity.id] = Assignment(t, t + duration)
            else:
                skipped.append({"activity": activity.id, "reason": "calendar"})
            continue
        best = None
        old_times = {0, instance.horizon, *(t for a in schedule.values() if a.crane for t in (a.start, a.end))}
        for crane in instance.options(activity):
            same = sorted((step.start, step.end, key) for key, step in schedule.items() if step.crane == crane)
            for i in range(len(same) + 1):
                previous = same[i - 1] if i else None
                following = same[i] if i < len(same) else None
                left, right = low, high
                origin, destination = instance.sites[activity.origin], instance.sites[activity.destination]
                if previous is not None:
                    last_position = instance.sites[activities[previous[2]].destination]
                    left = max(left, previous[1] + abs(last_position - origin) / instance.speed)
                if following is not None:
                    next_position = instance.sites[activities[following[2]].origin]
                    right = min(right, following[0] - duration - abs(next_position - destination) / instance.speed)
                for first, last in ranges:
                    begin, finish = max(left, first), min(right, last)
                    if begin > finish:
                        continue
                    order_changes = {begin, finish}
                    order_changes.update(t for point in old_times for t in (point, point - duration) if begin < t < finish)
                    steps = sorted(order_changes)
                    for a, b in list(zip(steps, steps[1:])) or [(begin, finish)]:
                        if best is not None and a > best[0][0] + TOL:
                            break
                        solved = _probe_lp(instance, schedule, activities, activity, crane, duration, a, b)
                        if solved is None:
                            continue
                        t, cost, positions = solved
                        score = (round(t, 7), round(cost, 7), crane)
                        if best is None or score < best[0]:
                            best = (score, t, crane, positions)
        if best is None:
            skipped.append({"activity": activity.id, "reason": "no_safe_insertion"})
        else:
            _, t, crane, trajectory = best
            schedule[activity.id] = Assignment(t, t + duration, crane)
    skipped.extend({"activity": a.id, "reason": "unscheduled_predecessor"} for a in pending.values())
    if not trajectory:
        stationary = _probe_lp(instance, schedule, activities, None, None, 0, 0, 0)
        trajectory = stationary[2] if stationary else []
    status = "UNKNOWN" if skipped else "FEASIBLE"
    return audited_result(instance, Result(status, schedule, trajectory, {"unscheduled": skipped}))
