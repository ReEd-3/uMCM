from b_phase2.dispatch import END, START
from b_phase2.motion import EPS


def repair_checks(reference, run, controller, cast_pairs):
    fault = controller.fault
    issues = []
    t = fault.notice
    known = [(when, endpoint, key) for when, endpoint, key in reference.timeline if when < t - EPS]
    observed = [(when, endpoint, key) for when, endpoint, key in run.timeline if when < t - EPS]
    if known != observed:
        issues.append({"code": "pre_notice_changed"})
    prefix = [d for d in reference.decisions if d["seen_at"] < t - EPS]
    if prefix != [d for d in run.decisions if d["seen_at"] < t - EPS]:
        issues.append({"code": "committed_decision_changed"})
    for decision in prefix:
        for key, crane in decision["items"]:
            realized = run.schedule.get(key)
            if realized is None or realized.crane != crane or (
                abs(realized.start - decision["pick"]) > EPS or abs(realized.end - decision["drop"]) > EPS
            ):
                issues.append({"code": "committed_lift_not_preserved", "activity": key})
    if len(controller.snapshots) != 2:
        issues.append({"code": "message_missing"})
    for left, right in cast_pairs:
        if left in run.schedule and right in run.schedule and run.schedule[left].end > run.schedule[right].start + EPS:
            issues.append({"code": "cast_order", "previous": left, "next": right})
    if fault.kind == "crane":
        for p in run.phases:
            if p.crane != fault.target:
                continue
            lo, hi = max(p.start, controller.park_from), min(p.end, fault.confirmation)
            if lo < hi - EPS and (abs(p.x(lo) - controller.park_x) > EPS
                                  or abs(p.x(hi) - controller.park_x) > EPS or p.load):
                issues.append({"code": "crane_moved_during_hold", "time_s": lo})
    else:
        for key in controller.service_ids:
            start = run.observed.get((key, START))
            end = run.observed.get((key, END))
            if fault.kind == "service_outage" and start is not None and t <= start < fault.confirmation - EPS:
                issues.append({"code": "started_in_outage", "activity": key, "time_s": start})
            if end is not None and t <= end < fault.confirmation - EPS:
                issues.append({"code": "released_in_outage", "activity": key, "time_s": end})
        for effect in controller.effects:
            key = effect["activity"]
            observed_finish = run.observed.get((key, END))
            if observed_finish is not None and observed_finish < effect["nominal_maturity_s"] + effect["added_processing_delay_s"] - EPS:
                issues.append({"code": "paused_duration_not_resumed", "activity": key})
    return issues


def delay_table(instance, reference, repaired, notice):
    rows = []
    for a in instance.activities:
        before = reference.schedule.get(a.id)
        after = repaired.schedule.get(a.id)
        if not before or before.end < notice - EPS:
            continue
        if a.kind != "lift" and not a.id.endswith(":CC"):
            continue
        if after:
            changed = before.crane != after.crane
            start_delta = after.start - before.start
            finish_delta = after.end - before.end
        else:
            changed, start_delta, finish_delta = False, None, None
        rows.append({"activity": a.id, "heat": a.heat, "type": a.kind, "from": a.origin, "to": a.destination,
                     "old_crane": before.crane, "new_crane": after.crane if after else None,
                     "old_start_s": before.start, "new_start_s": after.start if after else None,
                     "old_end_s": before.end, "new_end_s": after.end if after else None,
                     "start_delta_s": start_delta, "finish_delta_s": finish_delta,
                     "deadline_s": a.release if a.id.endswith(":CC") else instance.deadline(a),
                     "changed_crane": changed})
    return rows


def recovery_summary(rows, reference, run, cast_pairs, notice, focus_end):
    scope = [row for row in rows if row["type"] == "service" and notice <= row["old_start_s"] < focus_end]
    late = [row for row in scope if row["start_delta_s"] is None or row["start_delta_s"] > EPS]
    active = [row for row in rows if row["type"] == "lift" and row["old_start_s"] < focus_end]
    late_delivery = [row for row in active if row["deadline_s"] <= focus_end and
                     (row["new_end_s"] is None or row["new_end_s"] > row["deadline_s"] + EPS)]
    affected_times = [r["old_start_s"] for r in late]
    recovery = None
    if not any(r["new_start_s"] is None for r in late):
        latest = max(affected_times, default=notice - 1)
        recovery = min((r["new_start_s"] for r in scope if r["old_start_s"] > latest and r["new_start_s"] is not None
                        and r["start_delta_s"] <= EPS and r["new_start_s"] < focus_end), default=None)
    gaps = []
    for left, right in cast_pairs:
        orig = reference.schedule[right]
        if not notice <= orig.start < focus_end or left not in run.schedule or right not in run.schedule:
            continue
        before = orig.start - reference.schedule[left].end
        after = run.schedule[right].start - run.schedule[left].end
        if after > before + EPS:
            gaps.append({"previous": left, "next": right, "reference_gap_s": before, "repaired_gap_s": after,
                         "extra_gap_s": after - before})
    return {"late_casts": len(late), "late_cast_ids": [r["heat"] for r in late],
            "total_cast_delay_s": sum(max(0, r["start_delta_s"] or 0) for r in late),
            "max_cast_delay_s": max((max(0, r["start_delta_s"] or 0) for r in late), default=0),
            "late_deliveries": len(late_delivery), "cast_gaps_increased": len(gaps), "gaps": gaps,
            "recovery_s": recovery, "seconds_to_recovery": recovery - notice if recovery is not None else None,
            "recovery_state": "no_cast_delay" if not late else "confirmed" if recovery is not None else "not_observed",
            "recovery_censored": recovery is None,
            "reassigned_lifts": sum(1 for r in active if r["changed_crane"])}


def lower_bound_certificate(instance, fault, run, controller, drive):
    """Conservative end-to-end deadlines from confirmed readiness, ignoring contention."""
    activities = {a.id: a for a in instance.activities}
    known = {}
    if fault.kind == "late_completion":
        known[fault.target] = fault.confirmation
    if fault.kind == "service_outage":
        # A paused activity must still finish the workload it had not processed at notice.
        for effect in controller.effects:
            name = effect["activity"]
            confirmed = run.observed.get((name, START))
            if confirmed is not None:
                planned_end = confirmed + activities[name].duration
                known[name] = planned_end + effect["added_processing_delay_s"]
    result = []
    for key in instance.sorted_activities():
        a = activities[key]
        bound = [known[p] + lag for p, lag in a.predecessors if p in known]
        if not bound:
            continue
        start = max(a.release, *bound)
        duration = (abs(instance.sites[a.destination] - instance.sites[a.origin]) / drive.gears[-1]
                    if a.kind == "lift" else fault.extensions.get(key, a.duration))
        known[key] = max(known.get(key, 0), start + duration)
        deadline = instance.deadline(a) if a.kind == "lift" else a.release
        if key.endswith(":CC") or (a.kind == "lift" and a.destination.startswith("CC")):
            earliest = known[key] if a.kind == "lift" else start
            if earliest > deadline + EPS:
                result.append({"activity": key, "heat": a.heat, "deadline_s": deadline,
                               "optimistic_earliest_s": earliest, "unavoidable_gap_s": earliest - deadline,
                               "assumptions": "confirmed fault time; common route; no congestion; maximum gear"})
    return result
