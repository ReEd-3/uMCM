from dataclasses import replace

from b_phase1.domain import Activity, Anchor, Assignment, Claim, Result
from b_phase1.solver import audited_result
from .faults import Fault


CASES = (
    Fault("converter_delay", "late_completion", "26BD6630:BOF", 4875, 5194,
          {"26BD6630:argon": 120, "26BD6630:steel_car": 90}),
    Fault("rh_outage", "service_outage", "RH1", 3740, 6140),
    Fault("crane_hold", "crane", "5#", 6000, 9600),
)


def explicit_preparation(instance, baseline):
    """Split the original BOF-to-lift delay into sequential argon and car services."""
    activities, claims = [], list(instance.claims)
    schedule = dict(baseline.schedule)
    by_key = {a.id: a for a in instance.activities}
    for a in instance.activities:
        if a.kind == "lift" and a.id.endswith(":heavy1") and len(a.predecessors) == 1:
            first, lag = a.predecessors[0]
            if first.endswith(":BOF") and lag > 0:
                bof = by_key[first]
                half = lag / 2
                before = first
                at = schedule[first].end
                for name in ("argon", "steel_car"):
                    key = a.heat + ":" + name
                    activities.append(Activity(key, a.ladle, "service", bof.destination, bof.destination,
                                               duration=half, predecessors=((before, 0),), heat=a.heat,
                                               source="scenario: split the existing planned preparation allowance"))
                    claims.append(Claim(key + ":resource", name + ":" + bof.destination,
                                        Anchor(key, "start"), Anchor(key, "end")))
                    schedule[key] = Assignment(at, at + half)
                    at += half
                    before = key
                a = replace(a, predecessors=((before, 0),))
        activities.append(a)
    instance = replace(instance, activities=tuple(activities), claims=tuple(claims))
    reference = audited_result(instance, Result("FEASIBLE", schedule, baseline.trajectory))
    if reference.status != "FEASIBLE":
        raise ValueError(f"explicit preparation does not reproduce the first-stage schedule: {reference.detail['replay']['issues']}")
    return instance, reference
