"""Prepared four-hour case, with an observed planning boundary and explicit assumptions."""
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from .data import FILES, ROUTES, identifier, rows, timestamp

START = datetime(2026, 10, 11, 10)
END = datetime(2026, 10, 11, 14)
LOOKAHEAD = datetime(2026, 10, 11, 19)
EARLIER_RETURNS = {
    89: "after_slag", 90: "caster_out", 91: "in_repair", 92: "awaiting_repair",
    93: "configured_cart_in_transit", 94: "in_repair", 96: "awaiting_repair",
    99: "awaiting_repair", 108: "awaiting_repair",
}
RETURN_TIME_FIELDS = (
    "停浇时间", "空包在连铸位吊起时间", "翻渣开始时间", "空罐放下过渡平车时间",
    "空罐放置热修位时间", "从热修位吊起时间", "天车将包放置在过渡平车时间", "在吊罐位起吊时间",
)
STAGES_AT_START = {
    "26BD6627": {"stage": "RH", "state": "processing", "evidence": "同炉历史在09:37:52到RH接受位，10:34:32吊起；剩余时长按计划"},
    "26BD6628": {"stage": "RH", "state": "processing", "evidence": "计划在RH2加工；历史10:18:30才从LF起吊，期初状态按计划情景"},
    "26AD6905": {"stage": "CC", "state": "received", "evidence": "由计划和准备时间倒推已座包；历史10:15:13才座包"},
    "26CD5385": {"stage": "LF", "state": "processing", "evidence": "历史09:54:44到LF3；加工剩余时长按计划"},
    "26AD6906": {"stage": "LF", "state": "processing", "evidence": "历史09:34:55到LF1；加工剩余时长按计划"},
    "26AD6907": {"stage": "BOF", "state": "processing", "evidence": "计划在A炉加工，未找到同炉实绩"},
}


def seconds(value):
    return (value - START).total_seconds()


def _service(target, duration, resource=None, hold=False, fixed=None):
    step = {"kind": "service", "to": target, "duration": duration, "hold_at_destination": hold}
    if resource:
        step["resource"] = resource
    if fixed is not None:
        step["fixed_start"] = fixed
    return step


def _lift(target, hold=False, release=0, deadline=None):
    step = {"kind": "lift", "to": target, "hold_at_destination": hold, "release": release}
    if deadline is not None:
        step["deadline"] = deadline
    return step


def return_chain(hot, repair_seconds, first_deadline=None, queue="MAINTENANCE_QUEUE"):
    return [
        _lift("SLAG", True, deadline=first_deadline),
        _service("SLAG", 90, "seat:SLAG", True),
        _lift("CART_OUT", True),
        _service(queue, 210, "seat:CART_OUT", True),
        _service(queue + "_OUT", repair_seconds, "seat:" + hot, True),
        _service("CART_IN", 210, "seat:CART_IN", True),
        _lift("@bof_return"),
    ]


def prepare(plans, events, source: Path):
    cohort = sorted((p for p in plans if p.melt_start and p.cast_end and p.melt_start < END and p.cast_end > START),
                    key=lambda p: (p.melt_start, p.row))
    selected = {p.heat for p in cohort}
    station_candidates, weights, event_index = defaultdict(set), defaultdict(list), defaultdict(list)
    empty_weights = defaultdict(list)
    for event in events:
        event_index[event.heat, event.kind].append(event)
        if event.family in {"LF", "RH"} and event.heat in selected:
            station_candidates[event.heat, event.family].add(event.device)
        if not event.weight:
            continue
        try:
            weight = float(event.weight)
        except ValueError:
            continue
        if event.kind == "cast_empty_pick" and 60 < weight < 300:
            empty_weights[event.heat].append((weight, event.file, event.row))
        elif event.heat in selected and 300 < weight < 500:
            weights[event.heat].append((weight, event.file, event.row))
    refining, loads, evidence = {}, {}, []
    for p in cohort:
        refining[p.heat] = {}
        for kind in ROUTES[p.route]:
            observed = sorted(station_candidates[p.heat, kind])
            site = observed[0] if len(observed) == 1 else {"LF": "LF3", "RH": "RH1"}[kind]
            if p.heat == "26CD5385" and kind == "RH":
                site = "RH1"
            refining[p.heat][kind] = site
            evidence.append({"heat": p.heat, "item": kind, "selected": site, "observed": "/".join(observed),
                             "source": "equipment log" if observed == [site] else "scenario",
                             "note": "RH2 planned occupancy overlaps 26BD6628 by 360 s"
                             if p.heat == "26CD5385" and kind == "RH" else ""})
        loads[p.heat] = {}
        for field, samples, fallback in (("heavy", weights[p.heat], 400), ("empty", empty_weights[p.heat], 145)):
            value, file, row = max(samples, default=(fallback, "scenario", 0))
            loads[p.heat][field] = value
            evidence.append({"heat": p.heat, "item": field + "_weight_t", "selected": value,
                             "source": f"{file}:{row}" if row else file})
    earlier, hot_times = [], []
    for sheet, row, record in rows(source / FILES[1]):
        start = timestamp(record.get("空罐放置热修位时间"))
        end = timestamp(record.get("从热修位吊起时间"))
        if start and end and 0 < (end - start).total_seconds() <= 4 * 3600:
            hot_times.append((end - start).total_seconds())
        if row not in EARLIER_RETURNS:
            times = sorted(t for field in RETURN_TIME_FIELDS if (t := timestamp(record.get(field))))
            if (identifier(record.get("熔炼号")) not in selected and times
                    and times[0] < START <= times[-1]):
                evidence.append({"heat": identifier(record.get("熔炼号")), "item": "unresolved_prior_return",
                                 "selected": "未纳入占用",
                                 "observed": f"{times[0]:%m-%d %H:%M} 至 {times[-1]:%m-%d %H:%M}",
                                 "source": f"工序时间信息.xlsx:{sheet}:{row}",
                                 "note": "事件跨越窗口起点，缺少中间交接，无法确认期初资源"})
            continue
        heat = identifier(record["熔炼号"])
        actual_ladle = identifier(record["钢包号"])
        actual_state = EARLIER_RETURNS[row]
        hot = "HOT" + identifier(record["热修位设备号"])
        bof = identifier(record["转炉设备号"])
        caster = "CC" + identifier(record["连铸机设备号"])
        target = bof + "_RETURN"
        begin, finish = seconds(start), seconds(end)
        fixed_repair = _service(f"OFF_QUEUE_{row}_OUT", finish - max(0, begin),
                                "seat:" + hot, True, max(0, begin))
        tail = [fixed_repair, _service("CART_IN", 210, "seat:CART_IN", True), _lift(target)]
        if actual_state == "in_repair":
            location = hot
        elif actual_state == "caster_out":
            location = caster + "_OUT"
            tail = [_lift("SLAG", True, release=seconds(timestamp(record["空包在连铸位吊起时间"]))),
                    _service("SLAG", 90, "seat:SLAG", True), _lift("CART_OUT", True),
                    _service(f"OFF_QUEUE_{row}", 210, "seat:CART_OUT", True)] + tail
        elif actual_state == "after_slag":
            location = "SLAG"
            tail = [_lift("CART_OUT", True), _service(f"OFF_QUEUE_{row}", 210, "seat:CART_OUT", True)] + tail
        elif actual_state == "configured_cart_in_transit":
            location = "CART_TRANSIT"
            tail = [_service(f"OFF_QUEUE_{row}", 120, "seat:CART3_OUT", True, 0)] + tail
        else:
            location = f"OFF_QUEUE_{row}"
        weight, file, weight_row = max(empty_weights[heat], default=(145, "scenario", 0))
        historical_ids = {identifier(r.ladle) for r in event_index[heat, "cast_empty_pick"] if r.family == "CC"}
        if historical_ids != {actual_ladle}:
            matching = {(r.file, r.row) for r in event_index[heat, "cast_empty_pick"]
                        if identifier(r.ladle) == actual_ladle and r.family == "CC"}
            weight, file, weight_row = max(
                (sample for sample in empty_weights[heat] if sample[1:] in matching),
                default=(145, "scenario", 0),
            )
        earlier.append({"id": f"old{row}", "heat": heat, "ladle": "observed:" + actual_ladle,
                        "location": location, "initial_seat": "seat:" + location if location in {"SLAG", caster + "_OUT"} else "",
                        "weight": weight, "source": f"工序时间信息.xlsx:{sheet}:{row}", "steps": tail,
                        "state": actual_state, "weight_source": f"{file}:{weight_row}" if weight_row else file})
    repair_seconds = float(median(hot_times))

    sites = {"LF3": 25, "RH2": 34, "CC1": 45, "RH1": 48, "CC2": 59,
             "C": 72, "B": 81, "A": 89, "LF1": 108, "CC3": 120,
             "SLAG": 111, "CART_OUT": 100, "CART_IN": 96,
             "C_RETURN": 72, "B_RETURN": 81, "A_RETURN": 89}
    handoffs = {}
    for site in ("LF1", "LF3", "RH1", "RH2", "CC1", "CC2", "CC3"):
        handoffs[site] = {"in": site + "_IN", "out": site + "_OUT"}
        sites[site + "_IN"] = sites[site] - 1
        sites[site + "_OUT"] = sites[site] + 1
    cast_next = {}
    for machine in ("CC1", "CC2", "CC3"):
        ordered = sorted((p for p in cohort if p.caster == machine), key=lambda p: p.cast_end)
        cast_next.update((p.heat, seconds(q.cast_end)) for p, q in zip(ordered, ordered[1:]))
    return_by_heat = {}
    for index, p in enumerate(sorted(cohort, key=lambda p: p.cast_end)):
        return_by_heat[p.heat] = return_chain(f"HOT{index % 4 + 1}", repair_seconds, cast_next.get(p.heat),
                                             "MAINTENANCE_QUEUE_" + p.heat)
    config = {
        "origin": START.isoformat(), "cutoff": END.isoformat(), "horizon": seconds(LOOKAHEAD),
        "rail_length": 150, "speed": 1, "gaps": [4, 4, 4, 4],
        "cranes": [{"id": f"{n}#", "x": x, "capacity": 150 if n in (1, 2) else 450}
                   for n, x in ((2, 8), (4, 38), (3, 78), (5, 119), (1, 142))],
        "sites": sites, "heats": [p.heat for p in cohort], "refining": refining, "weights": loads,
        "handoffs": handoffs, "bof_return": {machine: machine + "_RETURN" for machine in "ABC"},
        "initial_stages": STAGES_AT_START, "initial_returns": earlier,
        "return": return_chain("HOT1", repair_seconds), "return_by_heat": return_by_heat,
        "prep_seconds": {"LF": 30, "RH": 30, "CC": 30}, "tap_transfer_seconds": 60, "strict_cast": False,
        "note": "Four-hour fixed-plan scenario, 14:00–19:00 lookahead for selected jobs only. Track geometry, crane positions/clearance, "
                "physical exchange slots, three cart resources, dedicated off-rail staging per ladle, "
                "readiness offsets and initial plan-based states are assumptions. "
                "Positive cast intervals are reported, not treated as verified uninterrupted casting.",
        "repair_estimate": {"median_s": repair_seconds, "records": len(hot_times)},
    }
    return config, evidence
