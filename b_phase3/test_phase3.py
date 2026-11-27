from dataclasses import replace
from pathlib import Path

import pytest

from b_phase1.__main__ import load_result
from b_phase2.__main__ import DRIVE
from b_phase2.dispatch import POLICIES, gates_for, simulate
from b_phase2.evaluation import audit, flexible_occupancy
from .__main__ import run_case
from .cases import CASES, explicit_preparation
from .faults import Repair


@pytest.fixture(scope="module")
def validation_case():
    path = Path(__file__).resolve().parents[1] / "b_outputs/stage1/baseline/solution.json"
    raw, baseline = load_result(path)
    instance, planned = explicit_preparation(raw, baseline)
    instance = flexible_occupancy(instance)
    gates, limits = gates_for(instance, planned)
    reference = simulate(instance, planned, gates, DRIVE, {}, POLICIES[0], 14400)
    assert reference.status == "complete"
    assert audit(instance, reference, gates, limits, DRIVE, 14400)["status"] == "PASS"
    pairs = [("26AD6907:CC", "26BD6631:CC"), ("26BD6631:CC", "26BD6632:CC")]
    return instance, planned, gates, limits, reference, pairs, 14400


def test_converter_recovery_releases_argon_and_car_in_order(validation_case):
    _, run, _, result, _, certificates, checks = run_case(*validation_case, CASES[0], "retain")
    bof = run.schedule["26BD6630:BOF"]
    argon = run.schedule["26BD6630:argon"]
    car = run.schedule["26BD6630:steel_car"]
    lift = run.schedule["26BD6630:heavy1"]
    assert checks["status"] == "PASS"
    assert bof.end == pytest.approx(5194)
    assert argon.start >= bof.end and car.start >= argon.end and lift.start >= car.end
    assert argon.end - argon.start == pytest.approx(120)
    assert car.end - car.start == pytest.approx(90)
    assert result["late_casts"] == 0 and certificates == []


def test_mid_trip_snapshot_and_confirmed_rh_deadline_shortfall(validation_case):
    instance, _, _, _, reference, _, _ = validation_case
    controller, run, _, recovery, _, certificates, checks = run_case(*validation_case, CASES[1], "local")
    at_notice = controller.snapshots[0]
    key = "26AD6907:heavy2"
    assert checks["status"] == "PASS"
    assert key in at_notice["committed"]
    assert run.schedule[key] == reference.schedule[key]
    assert any(c["ladle"] == "26AD6907" and abs(c["velocity_m_s"]) > 0 for c in at_notice["cranes"])
    service = "26CD5385:RH"
    assert run.schedule[service].end - reference.schedule[service].end == pytest.approx(2400)
    gap = next(row["unavoidable_gap_s"] for row in certificates if row["activity"] == "26CD5385:CC")
    assert gap == pytest.approx(675.1612903)
    assert recovery["total_cast_delay_s"] >= gap


def test_rail_hold_and_local_reassignment(validation_case):
    fixed = run_case(*validation_case, CASES[2], "retain")
    local = run_case(*validation_case, CASES[2], "local")
    wide = run_case(*validation_case, CASES[2], "wide")
    assert fixed[-1]["status"] == local[-1]["status"] == wide[-1]["status"] == "PASS"
    assert fixed[3]["late_casts"] == 3
    assert local[3]["late_casts"] == wide[3]["late_casts"] == 0
    assert local[3]["reassigned_lifts"] < wide[3]["reassigned_lifts"]
    assert local[0].park_x == pytest.approx(127)
    assert not any(step.crane == "5#" and 6000 <= step.start < 9600 for step in local[1].schedule.values())


def test_repair_cannot_read_the_future_recovery_time(validation_case):
    instance, planned, gates, _, reference, _, window = validation_case
    fault = CASES[2]
    longer = replace(fault, confirmation=fault.confirmation + 300)
    controllers = [Repair(instance, gates, reference, case, "local") for case in (fault, longer)]
    runs = [simulate(instance, planned, gates, DRIVE, {}, POLICIES[0], window, controller=c) for c in controllers]
    for key in ("time_s", "committed", "cranes", "occupied_seats", "affected"):
        assert controllers[0].snapshots[0][key] == controllers[1].snapshots[0][key]
    assert [d for d in runs[0].decisions if d["seen_at"] < fault.confirmation] == [
        d for d in runs[1].decisions if d["seen_at"] < fault.confirmation
    ]
