from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from math import erf, sqrt
from statistics import mean

import numpy as np


SPLIT = datetime(2026, 10, 7)
TYPES = {
    "BOF": ("blow_start", "tap_end"),
    "LF": ("lf_start", "lf_end"),
    "RH": ("rh_position_in", "rh_position_out"),
    "CC": ("cast_start", "cast_end"),
}


@dataclass(frozen=True)
class Pair:
    heat: str
    stage: str
    device: str
    planned_start: datetime
    actual_end: datetime
    planned_s: float
    actual_s: float
    ratio: float
    plan_row: int
    source: str
    source_row: int


def calibrate(plans, events, split=SPLIT):
    buckets = defaultdict(dict)
    for event in events:
        if (event.family in TYPES and event.kind in TYPES[event.family]
                and "数据出错" not in event.state):
            buckets[event.heat, event.family, event.file, event.row, event.device][event.kind] = event.time
    index = defaultdict(list)
    for (heat, stage, file, row, device), hit in buckets.items():
        lo, hi = TYPES[stage]
        if lo in hit and hi in hit and hit[hi] > hit[lo]:
            index[heat, stage].append((device, hit[lo], hit[hi], file, row))
    train, held, exclusions = defaultdict(list), defaultdict(list), Counter()
    for plan in plans:
        for stage, planned_start, planned_end in plan.stages():
            if not planned_start or not planned_end or planned_start >= planned_end:
                exclusions[stage, "invalid_plan_time"] += 1
                continue
            required = {"BOF": plan.bof, "CC": plan.caster}.get(stage)
            same_events = {}
            for device, begin, end, file, row in index[plan.heat, stage]:
                if required is None or device == required:
                    same_events.setdefault((device, begin, end), (file, row))
            if len(same_events) != 1:
                exclusions[stage, "ambiguous" if same_events else "missing_pair"] += 1
                continue
            ((device, begin, end), (file, row)), = same_events.items()
            actual = (end - begin).total_seconds()
            planned = (planned_end - planned_start).total_seconds()
            ratio = actual / planned
            if not .2 <= ratio <= 3 or abs((begin - planned_start).total_seconds()) > 12 * 3600:
                exclusions[stage, "out_of_range"] += 1
                continue
            pair = Pair(plan.heat, stage, device, planned_start, end, planned, actual, ratio,
                        plan.row, file, row)
            if planned_start < split and end < split:
                train[stage].append(pair)
            elif planned_start >= split and begin >= split:
                held[stage].append(pair)
            else:
                exclusions[stage, "split_boundary"] += 1
    ratios, summary = {}, []
    for stage in TYPES:
        group = train[stage]
        if len(group) < 10:
            raise ValueError(f"not enough same-heat observations for {stage}: {len(group)}")
        center = mean(row.ratio for row in group)
        normalized = np.array(sorted(row.ratio / center for row in group))
        ratios[stage] = normalized
        low, high = np.quantile(normalized, [.1, .9])
        errors = [m.actual_s - m.planned_s for m in held[stage]]
        hits = sum(1 for m in held[stage] if low <= m.ratio <= high)
        summary.append({"stage": stage, "train_n": len(group), "holdout_n": len(held[stage]),
                        "raw_ratio_mean": center, "normalized_q10": float(low), "normalized_q90": float(high),
                        "holdout_hits": hits, "holdout_coverage": hits / len(errors) if errors else None,
                        "holdout_mae_s": mean(map(abs, errors)) if errors else None,
                        "actual_event_pair": "/".join(TYPES[stage])})
    rows = [asdict(pair) | {"split": label} for groups, label in ((train, "train"), (held, "holdout"))
            for group in groups.values() for pair in group]
    dropped = [{"stage": stage, "reason": reason, "count": count}
               for (stage, reason), count in sorted(exclusions.items())]
    return ratios, summary, rows, dropped


def sample_durations(instance, ratios, seed, normal_correlation=.35, profile="nominal"):
    rng = np.random.default_rng(seed)
    common, result = {}, {}
    initial = instance.assumptions["configuration"].get("initial_stages", {})
    for a in instance.activities:
        stage = a.id.rsplit(":", 1)[-1]
        if a.kind != "service" or stage not in ratios:
            continue
        if a.heat in initial and initial[a.heat]["stage"] == stage and a.release == 0:
            continue
        if a.heat not in common:
            common[a.heat] = rng.normal()
        z = sqrt(normal_correlation) * common[a.heat] + sqrt(1 - normal_correlation) * rng.normal()
        uniform = .5 * (1 + erf(z / sqrt(2)))
        distribution = ratios[stage]
        index = min(int(uniform * len(distribution)), len(distribution) - 1)
        if profile == "fixed_bof" and stage == "BOF":
            continue
        multiplier = float(distribution[index])
        if profile == "stressed":
            # Preserve a unit mean while stretching the empirical residuals.
            stretched = np.maximum(.10, 1 + 1.25 * (distribution - 1))
            multiplier = float(stretched[index] / stretched.mean())
        result[a.id] = a.duration * multiplier
    return result
