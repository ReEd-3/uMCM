from collections import defaultdict, deque
from dataclasses import dataclass, field
from heapq import heapify
from math import inf

from b_phase2.dispatch import END, START
from b_phase2.motion import EPS


@dataclass(frozen=True)
class Fault:
    name: str
    kind: str
    target: str
    notice: float
    confirmation: float
    extensions: dict[str, float] = field(default_factory=dict)
    neighborhood_s: float = 3600

    def service_ids(self, instance):
        if self.kind == "crane":
            return set()
        if self.kind == "late_completion":
            return {self.target}
        return {a.id for a in instance.activities if a.kind == "service"
                and a.origin in {self.target, self.target + "_IN"}}


def _point(crane, phases, t):
    for phase in reversed(phases):
        if phase.crane == crane.id and phase.start - EPS <= t <= phase.end + EPS:
            return phase.x(t), phase.v(t)
    return crane.x, 0.0


class Repair:
    def __init__(self, instance, gates, reference, fault, mode):
        if mode not in {"retain", "local", "wide"}:
            raise ValueError(f"unknown repair mode {mode}")
        self.instance, self.reference = instance, reference
        self.mode, self.fault = mode, fault
        self.service_ids = fault.service_ids(instance)
        self.activities = {a.id: a for a in instance.activities}
        if self.service_ids - self.activities.keys() or (fault.kind != "crane" and not self.service_ids):
            raise ValueError(f"fault has no matching activity: {fault.target}")
        if fault.kind == "crane" and fault.target not in instance.crane_ids():
            raise ValueError(f"unknown crane: {fault.target}")
        self.messages = deque(((fault.notice, "notice"), (fault.confirmation, "confirmed_recovery")))
        self.repair_started = False
        self.outage = False
        self.gear_margin = 300
        self.affected = set()
        self.frozen = set()
        self.paused = set()
        self.park_from, self.park_x = inf, None
        self.snapshots = []
        self.effects = []
        self.children = defaultdict(set)
        for node, predecessors in gates.items():
            for parent, _ in predecessors:
                if parent and parent[0] != node[0]:
                    self.children[parent[0]].add(node[0])

    def next_message(self):
        return self.messages[0][0] if self.messages else inf

    def blocks_event(self, node):
        return (self.outage and node[0] in self.service_ids
                and (self.fault.kind != "late_completion" or node[1] == END))

    def can_reassign(self, key):
        return (self.repair_started and key not in self.frozen and
                (self.mode == "wide" or self.mode == "local" and key in self.affected))

    def prioritize(self, key):
        return self.can_reassign(key)

    def duration(self, activity, planned):
        return self.fault.extensions.get(activity.id, planned) if self.repair_started else planned

    def parked(self, time):
        return {self.fault.target: self.park_x} if (
            self.outage and self.fault.kind == "crane" and time >= self.park_from - EPS
        ) else {}

    def _region(self, history, time):
        if self.fault.kind == "crane":
            seeds = {key for key, event in self.reference.schedule.items() if event.crane == self.fault.target
                     and event.end >= time and event.start <= time + self.fault.neighborhood_s}
        else:
            seeds = self.service_ids
        reached, queue = set(seeds), deque(sorted(seeds))
        while queue:
            key = queue.popleft()
            for child in sorted(self.children[key]):
                if child not in reached and self.reference.schedule[child].start <= time + self.fault.neighborhood_s:
                    reached.add(child)
                    queue.append(child)
        affected_cranes = {self.reference.schedule[key].crane for key in reached} - {None}
        order = self.instance.crane_ids()
        neighbors = {order[j] for crane in affected_cranes for i in (order.index(crane),)
                     for j in range(max(0, i - 1), min(len(order), i + 2))}
        for key, step in self.reference.schedule.items():
            if (step.crane in neighbors and step.end >= time
                    and step.start <= time + min(self.fault.neighborhood_s, 1800)):
                reached.add(key)
        return {key for key in reached - self.frozen if (key, END) not in history}

    def _snapshot(self, time, message, history, phases, decisions, committed):
        stock = dict(self.instance.stocks)
        pending = []
        assignments = {key: crane for decision in decisions for key, crane in decision["items"]}
        for key, endpoint in history:
            a = self.activities[key]
            if endpoint == END:
                stock[a.ladle] = a.destination
            else:
                stock[a.ladle] = "hook:" + assignments[key] if key in assignments else "service:" + key
                if (key, END) not in history:
                    pending.append(key)
        hooks = {location[5:]: ladle for ladle, location in stock.items() if location.startswith("hook:")}
        cranes = []
        for c in self.instance.cranes:
            x, velocity = _point(c, phases, time)
            cranes.append({"crane": c.id, "x_m": x, "velocity_m_s": velocity, "ladle": hooks.get(c.id)})
        occupied = []
        for claim in self.instance.claims:
            if claim.waiting:
                continue
            begin, end = claim.start, claim.end
            lo = history.get((begin.activity, begin.endpoint), 0 if begin.activity is None else inf) + begin.offset
            hi = history.get((end.activity, end.endpoint), 0 if end.activity is None else inf) + end.offset
            if lo <= time < hi:
                occupied.append({"seat": claim.resource, "claim": claim.id, "since": lo})
        return {"time_s": time, "message": message, "target": self.fault.target, "cranes": cranes,
                "ladles": stock, "occupied_seats": occupied, "running": sorted(pending),
                "completed": sum(1 for key, endpoint in history if endpoint == END),
                "committed": sorted(committed),
                "known_events": [{"activity": key, "event": endpoint, "time_s": value}
                                 for (key, endpoint), value in history.items()]}

    def receive(self, tick, history, phases, decisions, pending_finish, finishing):
        while self.messages and self.messages[0][0] <= tick + EPS:
            time, message = self.messages.popleft()
            current = [d for d in decisions if d["seen_at"] <= time < d["drop"] - EPS]
            committed = {key for d in current for key, _ in d["items"]}
            snapshot = self._snapshot(time, message, history, phases, decisions, committed)
            if message == "notice":
                self.repair_started = self.outage = True
                self.frozen = {key for key, _ in history} | committed
                self.affected = self._region(history, time)
                self.paused = {key for end, _, key in pending_finish if key in self.service_ids and end > time + EPS}
                if self.fault.kind == "crane":
                    c = next(c for c in self.instance.cranes if c.id == self.fault.target)
                    self.park_from = max([time, *(d["drop"] for d in current)])
                    self.park_x, _ = _point(c, phases, self.park_from)
                    snapshot["parking_effective_s"] = self.park_from
                    snapshot["park_position_m"] = self.park_x
                snapshot["affected"] = sorted(self.affected)
                snapshot["frozen"] = sorted(self.frozen)
            else:
                self.outage = False
                if self.fault.kind == "service_outage":
                    downtime = time - self.fault.notice
                    for i, (end, rank, key) in enumerate(pending_finish):
                        if key in self.paused:
                            pending_finish[i] = (end + downtime, rank, key)
                            self.effects.append({"activity": key, "nominal_maturity_s": end, "added_processing_delay_s": downtime})
                    rank = max((item[1] for item in pending_finish), default=0) + 1
                    for key in sorted(self.paused & finishing.keys()):
                        maturity = finishing.pop(key)
                        pending_finish.append((maturity + downtime, rank, key))
                        rank += 1
                        self.effects.append({"activity": key, "nominal_maturity_s": maturity, "added_processing_delay_s": downtime})
                    heapify(pending_finish)
            self.snapshots.append(snapshot)
