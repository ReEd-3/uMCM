from bisect import bisect_right
from collections import defaultdict
from .domain import Segment


def reconstruct(instance, times, positions):
    """Move at the common speed toward the next event position, then dwell."""
    result = []
    for crane in instance.cranes:
        for t0, t1, x0, x1 in zip(times, times[1:], positions[crane.id], positions[crane.id][1:]):
            if t1 <= t0:
                continue
            if abs(x1 - x0) <= 1e-10:
                result.append(Segment(crane.id, t0, t1, x0, x1))
                continue
            reach = min(t1, t0 + abs(x1 - x0) / instance.speed)
            result.append(Segment(crane.id, t0, reach, x0, x1))
            if reach < t1:
                result.append(Segment(crane.id, reach, t1, x1, x1))
    return result


def position(segment, time):
    return segment.x0 + (segment.x1 - segment.x0) * (time - segment.start) / (segment.end - segment.start)


def find_position(parts, ends, time):
    index = min(bisect_right(ends, time), len(parts) - 1)
    return position(parts[index], time)


def min_gap(left, right):
    i = j = 0
    minimum, when = float("inf"), None
    while i < len(left) and j < len(right):
        first, second = left[i], right[j]
        start, end = max(first.start, second.start), min(first.end, second.end)
        if start <= end:
            for t in (start, end):
                gap = position(second, t) - position(first, t)
                if gap < minimum:
                    minimum, when = gap, t
        if first.end <= second.end:
            i += 1
        if second.end <= first.end:
            j += 1
    return minimum, when


def by_crane(segments):
    result = defaultdict(list)
    for segment in segments:
        result[segment.crane].append(segment)
    return {key: sorted(parts, key=lambda part: (part.start, part.end)) for key, parts in result.items()}
