from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from b_phase1.__main__ import load_result, locate
from b_phase1.data import load_data
from b_phase1.domain import Activity, Assignment, Crane, Instance, Result, Segment
from b_phase1.solver import audited_result
from .calibration import calibrate, sample_durations
from .dispatch import POLICIES, gates_for, simulate
from .evaluation import audit, flexible_occupancy
from .motion import Drive, Phase, Zone, clearance, move, placement, validate_phase

DRIVE = Drive((.95, 1.55), .48, .55, .32, .4, (Zone(33, 35, .65),))
ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "b_outputs" / "stage1" / "baseline" / "solution.json"


def test_speed_profile_including_limit_in_both_directions():
    start, goal = {"1": 10, "2": 23}, {"1": 55, "2": 63}
    for a, b in ((start, goal), (goal, start)):
        end, phases = move(0, a, b, {"1": "L"}, 1, DRIVE)
        assert end > 0 and all(validate_phase(p, DRIVE, 0, 70) is None for p in phases)
        tracks = [[p for p in phases if p.crane == c] for c in ("1", "2")]
        assert tracks[0][-1].x(end) == pytest.approx(b["1"])
        assert tracks[1][-1].v(end) == pytest.approx(0)
        assert max(abs(p.v0) for p in tracks[0]) <= DRIVE.gears[1] + 1e-6
        assert clearance(*tracks, 8)[1]


def test_clearance_detects_interior_minimum():
    a = Phase("1", 0, 2, 0, 0, 0)
    b = Phase("2", 0, 2, 3, -4, 4)
    assert clearance([a], [b], 2) == ((1, 1), False)


def test_placement_rejects_impossible_joint_picks():
    cranes = (Crane("left", 2, 450), Crane("right", 12, 450))
    assert placement(cranes, (4,), 20, {"left": 2, "right": 12}, {"left": 11, "right": 13}) is None
    assert placement(cranes, (4,), 20, {"left": 2, "right": 12}, {"left": 12}) == {"left": 12, "right": 16}


def test_only_observed_release_affects_a_dispatch():
    tasks = (Activity("first", "L1", "lift", "A", "B", weight=100, cranes=("one",)),
             Activity("processing", "L2", "service", "C", "C", duration=30),
             Activity("second", "L2", "lift", "C", "D", weight=100,
                      cranes=("one",), predecessors=(("processing", 0),)))
    instance = Instance(100, 40, 1, (Crane("one", 0, 450),), (),
                        {"A": 0, "B": 5, "C": 10, "D": 15}, {"L1": "A", "L2": "C"}, tasks)
    baseline = audited_result(instance, Result("FEASIBLE", {
        "first": Assignment(0, 5, "one"), "processing": Assignment(0, 30),
        "second": Assignment(30, 35, "one"),
    }, [Segment("one", 0, 5, 0, 5), Segment("one", 5, 10, 5, 10), Segment("one", 10, 30, 10, 10),
        Segment("one", 30, 35, 10, 15), Segment("one", 35, 100, 15, 15)]))
    assert baseline.status == "FEASIBLE"
    gates, limits = gates_for(instance, baseline)
    short = simulate(instance, baseline, gates, DRIVE, {"processing": 30}, POLICIES[2], 80)
    long = simulate(instance, baseline, gates, DRIVE, {"processing": 55}, POLICIES[2], 80)
    assert short.decisions[0] == long.decisions[0]
    assert short.decisions[1]["seen_at"] == pytest.approx(30)
    assert long.decisions[1]["seen_at"] == pytest.approx(55)
    assert audit(instance, short, gates, limits, DRIVE, 80)["status"] == "PASS"
    marked = next(i for i, phase in enumerate(short.phases) if phase.load)
    broken_phases = short.phases.copy()
    broken_phases[marked] = replace(broken_phases[marked], load="")
    broken = replace(short, phases=broken_phases)
    assert "missing_phase_load" in {i["code"] for i in audit(instance, broken, gates, limits, DRIVE, 80)["issues"]}


def test_historical_scenario_and_matched_sensitivity():
    original, baseline = load_result(SOURCE)
    instance = flexible_occupancy(original)
    plans, events, _, _ = load_data(locate(ROOT, None))
    ratios, coverage, _, _ = calibrate(plans, events)
    assert len(coverage) == 4 and all(np.mean(values) == pytest.approx(1) for values in ratios.values())
    nominal = sample_durations(instance, ratios, 55)
    fixed = sample_durations(instance, ratios, 55, profile="fixed_bof")
    assert fixed == {key: s for key, s in nominal.items() if not key.endswith(":BOF")}
    gates, limits = gates_for(instance, baseline)
    result = simulate(instance, baseline, gates, DRIVE, nominal, POLICIES[2], 14400)
    assert result.status == "complete"
    assert audit(instance, result, gates, limits, DRIVE, 14400)["status"] == "PASS"
