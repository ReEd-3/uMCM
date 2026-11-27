from collections import defaultdict
from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from heapq import heappop, heappush
from itertools import count
from math import inf

from b_phase1.domain import Assignment
from .motion import EPS, Phase, move, placement

START, END = "start", "end"


@dataclass(frozen=True)
class Policy:
    name: str
    reassign: bool = False
    buffer: float = 0
    dynamic_gear: bool = False


POLICIES = (
    Policy("fixed"),
    Policy("buffered", buffer=120, dynamic_gear=True),
    Policy("adaptive", reassign=True, buffer=120, dynamic_gear=True),
)


@dataclass
class Run:
    policy: str
    schedule: dict
    observed: dict
    phases: list
    timeline: list
    time: float
    status: str
    blocked: dict = field(default_factory=dict)
    decisions: list = field(default_factory=list)


def gates_for(instance, baseline):
    """Preserve the validated seat-use order across all policies."""
    gates, limits = defaultdict(list), {}
    for a in instance.activities:
        gates[a.id, START].append((None, a.release))
        for pred, lag in a.predecessors:
            gates[a.id, START].append(((pred, END), lag))
        gates[a.id, END].append(((a.id, START), 0))
    rank = {(e["activity"], e["event"]): i for i, e in enumerate(baseline.detail["replay"]["trace"])}

    def event(anchor):
        return None if anchor.activity is None else (anchor.activity, anchor.endpoint)

    claims = defaultdict(list)
    for claim in instance.claims:
        if not claim.waiting:
            claims[claim.resource].append(claim)
    for claims_at_seat in claims.values():
        ordered = sorted(claims_at_seat, key=lambda c: (c.start.value(baseline.schedule),
                         c.end.value(baseline.schedule), rank.get(event(c.start), -1), c.id))
        for first, second in zip(ordered, ordered[1:]):
            source, target = event(first.end), event(second.start)
            lag = first.end.offset - second.start.offset
            if target is None:
                if source is not None:
                    limits[source] = min(limits.get(source, inf), -lag)
                continue
            if source != target or lag > EPS:
                gates[target].append((source, lag))
    graph = {node: [parent for parent, _ in parents if parent is not None] for node, parents in gates.items()}
    tuple(TopologicalSorter(graph).static_order())
    return dict(gates), limits


def _required(gates, history, node, internal=None):
    value = 0.0
    for parent, lag in gates.get(node, ()):
        if parent is None:
            value = max(value, lag)
        elif parent in history:
            value = max(value, history[parent] + lag)
        elif parent != internal:
            return inf
    return value


def _trip(instance, drive, time, positions, items, gear, parked=None):
    parked = parked or {}
    origin = parked | {c: instance.sites[a.origin] for a, c in items}
    finish = parked | {c: instance.sites[a.destination] for a, c in items}
    pickup_x = placement(instance.cranes, instance.gaps, instance.length, positions, origin)
    if pickup_x is None:
        return None
    delivery_x = placement(instance.cranes, instance.gaps, instance.length, pickup_x, finish)
    if delivery_x is None:
        return None
    pick, approach = move(time, positions, pickup_x, {}, gear, drive)
    drop, route = move(pick, pickup_x, delivery_x, {c: a.id for a, c in items}, gear, drive)
    return pick, drop, delivery_x, approach, route


def simulate(instance, baseline, gates, drive, durations, policy, focus_end, cutoff=None, controller=None):
    """Run decisions with observed events only; actual durations drive the environment queue."""
    if cutoff is None:
        cutoff = instance.horizon + 4 * 3600
    activities = {a.id: a for a in instance.activities}
    services = tuple(a for a in instance.activities if a.kind == "service")
    lifts = tuple(a for a in instance.activities if a.kind == "lift")
    if any(a.carry_in for a in lifts):
        raise ValueError("scenario 2 requires empty crane hooks at its initial boundary")
    positions = {c.id: c.x for c in instance.cranes}
    history, timeline, schedule, phases, decisions = {}, [], {}, [], []
    pending_finish, finishing = [], {}
    event_counter = count()
    now = 0.0

    def required(node, internal=None):
        if controller and controller.blocks_event(node):
            return inf
        return _required(gates, history, node, internal)

    def external_time():
        return controller.next_message() if controller else inf

    def record(key, endpoint, when, crane=None):
        history[key, endpoint] = when
        timeline.append((when, endpoint, key))
        if endpoint == END:
            schedule[key] = Assignment(history[key, START], when, crane)

    def drain(through):
        # Open services and mature services can enable further events at the same moment.
        tick = now
        while True:
            if controller and external_time() <= tick + EPS:
                controller.receive(tick, history, phases, decisions, pending_finish, finishing)
            while pending_finish and pending_finish[0][0] <= tick + EPS:
                t, _, key = heappop(pending_finish)
                finishing[key] = t
            change = True
            while change:
                change = False
                for a in services:
                    if a.id in finishing and required((a.id, END)) <= tick + EPS:
                        record(a.id, END, tick)
                        del finishing[a.id]
                        change = True
                for a in services:
                    if (a.id, START) not in history and required((a.id, START)) <= tick + EPS:
                        record(a.id, START, tick)
                        duration = durations.get(a.id, a.duration)
                        end = tick + (controller.duration(a, duration) if controller else duration)
                        if end <= tick + EPS:
                            finishing[a.id] = tick
                        else:
                            heappush(pending_finish, (end, next(event_counter), a.id))
                        change = True
            planned = min((required((a.id, START)) for a in services
                           if (a.id, START) not in history), default=inf)
            completions = min((max(t, required((a, END))) for a, t in finishing.items()), default=inf)
            next_tick = min(through, pending_finish[0][0] if pending_finish else inf, planned, completions, external_time())
            if next_tick <= tick + EPS or tick >= through - EPS:
                return
            tick = next_tick

    def budget(a):
        return instance.deadline(a) - now - instance.travel(a)

    def priority(a):
        if controller and controller.prioritize(a.id):
            return (1, budget(a), a.id) if a.weight < 300 else (0, budget(a), a.id)
        if controller:
            return (1 if controller.repair_started else 0, baseline.schedule[a.id].start - now, a.id)
        if policy.name == "fixed":
            return baseline.schedule[a.id].start, a.id
        if policy.name == "buffered":
            # Reserve more margin for delivering to a caster and for heavy packages.
            buffer = policy.buffer if a.destination.startswith("CC") else policy.buffer / 2 if a.weight >= 300 else 0
            return instance.deadline(a) - buffer, a.id
        # Dynamic urgency uses the elapsed wait and an available approach estimate.
        approach = min((abs(positions[c] - instance.sites[a.origin]) / drive.gears[-1]
                        for c in instance.options(a)), default=inf)
        return budget(a) - approach, a.id

    def allowed_gears(items):
        urgent = (policy.dynamic_gear and min(budget(a) for a, _ in items) < policy.buffer
                  or controller and any(controller.prioritize(a.id) and budget(a) < controller.gear_margin
                                        for a, _ in items))
        if urgent:
            return (len(drive.gears) - 1,)
        return (0,)

    def dispatch():
        available = [a for a in lifts if (a.id, START) not in history
                     and required((a.id, START)) <= now + EPS]
        available.sort(key=priority)
        selected, trip = [], None
        parked = controller.parked(now) if controller else {}
        for a in available:
            if len(selected) >= 2:
                break
            reassign = policy.reassign or controller and controller.can_reassign(a.id)
            options = instance.options(a) if reassign else (baseline.schedule[a.id].crane,)
            probes = []
            for c in options:
                if c in parked or c in {crane for _, crane in selected}:
                    continue
                items = selected + [(a, c)]
                for gear in allowed_gears(items):
                    candidate = _trip(instance, drive, now, positions, items, gear, parked)
                    if not candidate:
                        continue
                    pick, drop, _, _, _ = candidate
                    if drop > cutoff or (trip is not None and drop - trip[1] > 30):
                        continue
                    if any(drop + EPS < max(job.earliest_end,
                           required((job.id, END), (job.id, START))) for job, _ in items):
                        continue
                    probes.append((drop, pick, c, gear, candidate))
            if probes:
                _, _, c, gear, trip = min(probes, key=lambda row: row[:4])
                selected.append((a, c))
        return selected, trip

    while now < cutoff - EPS and len(schedule) < len(activities):
        drain(now)
        if len(schedule) == len(activities):
            break
        selected, trip = dispatch()
        if trip:
            pick, drop, positions, approach, route = trip
            phases.extend(approach + route)
            decisions.append({"seen_at": now, "pick": pick, "drop": drop,
                              "items": [(a.id, c) for a, c in selected]})
            drain(pick)
            now = pick
            for a, c in selected:
                record(a.id, START, pick, c)
            drain(drop)
            now = drop
            for a, c in selected:
                record(a.id, END, drop, c)
            continue
        future = [t for t in (
            external_time(),
            *(t for t, _, _ in pending_finish),
            *(max(t, required((key, END))) for key, t in finishing.items()),
            *(required((a.id, START)) for a in activities.values() if (a.id, START) not in history),
            *(required((a.id, END), (a.id, START)) for a in lifts if (a.id, START) not in history),
        ) if now + EPS < t < inf]
        if not future:
            break
        later = min(cutoff, min(future))
        phases.extend(Phase(c, now, later, x, 0, 0) for c, x in positions.items())
        drain(later)
        now = later
    if now < focus_end:
        phases.extend(Phase(c, now, focus_end, x, 0, 0) for c, x in positions.items())
    blocked = {}
    for key in activities.keys() - schedule.keys():
        pending = [(p, lag) for endpoint in (START, END) for p, lag in gates.get((key, endpoint), ())
                   if p is not None and p not in history and p != (key, START)]
        blocked[key] = {"started": (key, START) in history, "awaiting": pending}
    return Run(policy.name, schedule, history, phases, timeline, now,
               "complete" if len(schedule) == len(activities) else "incomplete", blocked, decisions)
