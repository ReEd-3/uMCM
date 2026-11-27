from dataclasses import dataclass, field
from graphlib import TopologicalSorter
from math import isfinite

TOL = 1e-6


@dataclass(frozen=True)
class Crane:
    id: str
    x: float
    capacity: float
    low: float = 0
    high: float | None = None


@dataclass(frozen=True)
class Activity:
    id: str
    ladle: str
    kind: str
    origin: str
    destination: str
    release: float = 0
    earliest_end: float = 0
    deadline: float | None = None
    duration: float = 0
    weight: float = 0
    cranes: tuple[str, ...] = ()
    predecessors: tuple[tuple[str, float], ...] = ()
    wait: bool = True
    heat: str = ""
    source: str = ""
    carry_in: bool = False


@dataclass(frozen=True)
class Anchor:
    activity: str | None = None
    endpoint: str = "start"
    offset: float = 0

    def value(self, schedule):
        if self.activity is None:
            return self.offset
        slot = schedule[self.activity]
        return (slot.start if self.endpoint == "start" else slot.end) + self.offset


@dataclass(frozen=True)
class Claim:
    id: str
    resource: str
    start: Anchor
    end: Anchor
    ladle: str = ""
    waiting: bool = False

    def activity_ids(self):
        return {self.start.activity, self.end.activity} - {None}


@dataclass(frozen=True)
class Assignment:
    start: float
    end: float
    crane: str | None = None


@dataclass(frozen=True)
class Segment:
    crane: str
    start: float
    end: float
    x0: float
    x1: float


@dataclass
class Instance:
    horizon: float
    length: float
    speed: float
    cranes: tuple[Crane, ...]
    gaps: tuple[float, ...]
    sites: dict[str, float]
    stocks: dict[str, str]
    activities: tuple[Activity, ...]
    claims: tuple[Claim, ...] = ()
    assumptions: dict = field(default_factory=dict)
    terminal_positions: dict[str, float] = field(default_factory=dict)

    def sorted_activities(self):
        return tuple(TopologicalSorter({
            a.id: [pred for pred, _ in a.predecessors] for a in self.activities
        }).static_order())

    def crane_ids(self):
        return tuple(c.id for c in self.cranes)

    def limit(self, crane):
        return self.length if crane.high is None else crane.high

    def options(self, a):
        if a.origin not in self.sites or a.destination not in self.sites:
            return ()
        x, y = self.sites[a.origin], self.sites[a.destination]
        return tuple(
            c.id for c in self.cranes
            if c.id in a.cranes and a.weight <= c.capacity
            and c.low <= min(x, y) <= max(x, y) <= self.limit(c)
            and (not a.carry_in or abs(c.x - x) <= TOL)
        )

    def travel(self, a):
        return abs(self.sites[a.destination] - self.sites[a.origin]) / self.speed

    def duration(self, a):
        return self.travel(a) if a.kind == "lift" else a.duration

    def deadline(self, activity):
        return self.horizon if activity.deadline is None else activity.deadline

    def validate(self):
        if not all(isfinite(n) and n > 0 for n in (self.horizon, self.length, self.speed)):
            raise ValueError("horizon, rail length and speed must be finite and positive")
        if not self.cranes or len(set(self.crane_ids())) != len(self.cranes):
            raise ValueError("crane identifiers must be unique and nonempty")
        if len(self.gaps) != len(self.cranes) - 1 or any(not isfinite(d) or d < 0 for d in self.gaps):
            raise ValueError("provide one nonnegative separation for each adjacent crane pair")
        for c in self.cranes:
            if not (0 <= c.low <= c.x <= self.limit(c) <= self.length and isfinite(c.capacity) and c.capacity > 0):
                raise ValueError(f"invalid initial position, reach or capacity for {c.id}")
            if c.id in self.terminal_positions and not c.low <= self.terminal_positions[c.id] <= self.limit(c):
                raise ValueError(f"terminal position outside permitted range for {c.id}")
        if self.terminal_positions.keys() - set(self.crane_ids()):
            raise ValueError("unknown terminal crane")
        for left, right, gap in zip(self.cranes, self.cranes[1:], self.gaps):
            if right.x - left.x < gap - TOL:
                raise ValueError(f"initial crane clearance violated by {left.id}/{right.id}")
        if any(not 0 <= x <= self.length for x in self.sites.values()):
            raise ValueError("site coordinate outside rail")
        activity_ids = {a.id for a in self.activities}
        if len(activity_ids) != len(self.activities):
            raise ValueError("duplicate activity identifiers")
        for a in self.activities:
            if a.kind not in {"lift", "service"}:
                raise ValueError(f"unknown activity kind for {a.id}")
            if a.ladle not in self.stocks:
                raise ValueError(f"missing initial ladle state for {a.id}")
            if a.kind == "lift" and ({a.origin, a.destination} - self.sites.keys()):
                raise ValueError(f"missing rail coordinate for {a.id}")
            numbers = (a.release, a.earliest_end, self.deadline(a), a.duration, a.weight)
            if any(not isfinite(x) or x < 0 for x in numbers):
                raise ValueError(f"invalid numeric activity data for {a.id}")
            if any(j not in activity_ids or not isfinite(lag) or lag < 0 for j, lag in a.predecessors):
                raise ValueError(f"invalid predecessors for {a.id}")
            if a.carry_in and (a.kind != "lift" or self.stocks[a.ladle] != "hook:" + (a.cranes[0] if len(a.cranes) == 1 else "") or a.predecessors):
                raise ValueError(f"carry-in task {a.id} needs one initial loaded crane")
        carrying = [location for location in self.stocks.values() if location.startswith("hook:")]
        remaining = [self.stocks[a.ladle] for a in self.activities if a.carry_in]
        if sorted(carrying) != sorted(remaining) or len(set(carrying)) != len(carrying):
            raise ValueError("initial hooks must match carry-in tasks one-to-one")
        if len({c.id for c in self.claims}) != len(self.claims):
            raise ValueError("duplicate resource claim identifiers")
        for claim in self.claims:
            if claim.activity_ids() - activity_ids or not claim.resource:
                raise ValueError(f"unknown activity or resource in claim {claim.id}")
            if claim.waiting and claim.ladle not in self.stocks:
                raise ValueError(f"missing ladle for waiting claim {claim.id}")
            for a in (claim.start, claim.end):
                if a.endpoint not in {"start", "end"} or not isfinite(a.offset):
                    raise ValueError(f"invalid anchor in claim {claim.id}")
        self.sorted_activities()


def ready(activity, assignments):
    return max([activity.release, *(assignments[p].end + lag for p, lag in activity.predecessors)])


@dataclass
class Result:
    status: str
    schedule: dict[str, Assignment] = field(default_factory=dict)
    trajectory: list[Segment] = field(default_factory=list)
    detail: dict = field(default_factory=dict)
