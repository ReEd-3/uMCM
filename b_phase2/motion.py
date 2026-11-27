from dataclasses import dataclass
from math import copysign, isfinite, sqrt

EPS = 1e-6


@dataclass(frozen=True)
class Zone:
    low: float
    high: float
    cap: float


@dataclass(frozen=True)
class Drive:
    gears: tuple[float, ...]
    accel_empty: float
    brake_empty: float
    accel_loaded: float
    brake_loaded: float
    zones: tuple[Zone, ...]


@dataclass(frozen=True)
class Phase:
    crane: str
    start: float
    end: float
    x0: float
    v0: float
    acceleration: float
    load: str = ""
    gear: int = 0

    def x(self, t):
        age = t - self.start
        return self.x0 + self.v0 * age + .5 * self.acceleration * age * age

    def v(self, t):
        return self.v0 + self.acceleration * (t - self.start)


def placement(cranes, gaps, length, current, fixed):
    """Project the idle cranes while keeping the crane order and the required gaps."""
    low = [fixed.get(c.id, c.low) for c in cranes]
    high = [fixed.get(c.id, length if c.high is None else c.high) for c in cranes]
    for i, c in enumerate(cranes):
        allowed_high = length if c.high is None else c.high
        if low[i] < c.low - EPS or high[i] > allowed_high + EPS:
            return None
    for i, gap in enumerate(gaps, 1):
        low[i] = max(low[i], low[i - 1] + gap)
    for i in reversed(range(len(gaps))):
        high[i] = min(high[i], high[i + 1] - gaps[i])
    if any(a > b + EPS for a, b in zip(low, high)):
        return None
    return {c.id: min(max(current[c.id], low[i]), high[i]) for i, c in enumerate(cranes)}


def _progress_profile(start, target, load, gears, drive):
    displacement = {crane: target[crane] - x for crane, x in start.items() if abs(target[crane] - x) > EPS}
    if not displacement:
        return []
    cuts = {0.0, 1.0}
    for crane, dx in displacement.items():
        for zone in drive.zones:
            for x in (zone.low, zone.high):
                progress = (x - start[crane]) / dx
                if EPS < progress < 1 - EPS:
                    cuts.add(progress)
    cuts = sorted(cuts)
    acceleration = min((drive.accel_loaded if load.get(c) else drive.accel_empty) / abs(dx)
                       for c, dx in displacement.items())
    brake = min((drive.brake_loaded if load.get(c) else drive.brake_empty) / abs(dx)
                for c, dx in displacement.items())
    caps = []
    for lo, hi in zip(cuts, cuts[1:]):
        middle = (lo + hi) / 2
        limits = []
        for crane, dx in displacement.items():
            location = start[crane] + middle * dx
            cap = min([drive.gears[gears[crane]],
                       *(zone.cap for zone in drive.zones if zone.low <= location <= zone.high)])
            limits.append(cap / abs(dx))
        caps.append(min(limits))
    velocity = [0.0] + [min(a, b) for a, b in zip(caps, caps[1:])] + [0.0]
    for i, (lo, hi) in enumerate(zip(cuts, cuts[1:])):
        velocity[i + 1] = min(velocity[i + 1], sqrt(velocity[i] ** 2 + 2 * acceleration * (hi - lo)))
    for i in reversed(range(len(caps))):
        velocity[i] = min(velocity[i], sqrt(velocity[i + 1] ** 2 + 2 * brake * (cuts[i + 1] - cuts[i])))

    phases = []
    for i, (lo, hi) in enumerate(zip(cuts, cuts[1:])):
        entry, exit_ = velocity[i:i + 2]
        peak = min(caps[i], sqrt((2 * (hi-lo) + entry**2/acceleration + exit_**2/brake)
                                  / (1/acceleration + 1/brake)))
        accelerating = (peak - entry) / acceleration
        braking = (peak - exit_) / brake
        cruise_distance = max(0, hi - lo - (entry + peak) * accelerating / 2 - (exit_ + peak) * braking / 2)
        cruise = cruise_distance / peak
        q = lo
        for duration, speed, accel in ((accelerating, entry, acceleration), (cruise, peak, 0.0),
                                       (braking, peak, -brake)):
            if duration > 1e-10:
                phases.append((q, speed, accel, duration))
                q += speed * duration + accel * duration * duration / 2
    return phases


def move(time, current, target, load, gear, drive):
    """All bridges share a monotone progress profile; each has its own physical kinematics."""
    gears = {crane: gear for crane in current}
    phases = []
    for q, speed, accel, duration in _progress_profile(current, target, load, gears, drive):
        for crane, x in current.items():
            dx = target[crane] - x
            phases.append(Phase(crane, time, time + duration, x + q * dx,
                                speed * dx, accel * dx, load.get(crane, ""), gear))
        time += duration
    return time, phases


def clearance(parts_a, parts_b, required):
    i = j = 0
    best = (float("inf"), 0.0)
    while i < len(parts_a) and j < len(parts_b):
        a, b = parts_a[i], parts_b[j]
        left, right = max(a.start, b.start), min(a.end, b.end)
        if left <= right:
            checks = [left, right]
            dv, da = b.v(left) - a.v(left), b.acceleration - a.acceleration
            if abs(da) > 1e-12:
                root = left - dv / da
                if left < root < right:
                    checks.append(root)
            for t in checks:
                best = min(best, (b.x(t) - a.x(t), t))
        if a.end <= b.end:
            i += 1
        if b.end <= a.end:
            j += 1
    return best, best[0] >= required - EPS


def validate_phase(phase, drive, low, high):
    t0, t1 = phase.start, phase.end
    if t1 <= t0 or not all(isfinite(value) for value in (t0, t1, phase.x0, phase.v0, phase.acceleration)):
        return "invalid_phase"
    v0, v1 = phase.v(t0), phase.v(t1)
    if v0 * v1 < -EPS:
        return "reversal_inside_phase"
    low_x, high_x = sorted((phase.x(t0), phase.x(t1)))
    if low_x < low - EPS or high_x > high + EPS:
        return "outside_rail"
    top = max(abs(v0), abs(v1))
    if top > drive.gears[phase.gear] + EPS:
        return "gear_limit"
    if top > EPS:
        for zone in drive.zones:
            left, right = max(low_x, zone.low), min(high_x, zone.high)
            if left < right - EPS:
                for x in (left, right):
                    speed = sqrt(max(0, v0 * v0 + 2 * phase.acceleration * (x - phase.x0)))
                    if speed > zone.cap + EPS:
                        return "zone_speed_limit"
        directed = phase.acceleration * copysign(1.0, v0 + v1)
        up = drive.accel_loaded if phase.load else drive.accel_empty
        down = drive.brake_loaded if phase.load else drive.brake_empty
        if directed > up + EPS or directed < -down - EPS:
            return "acceleration_limit"
    return None
