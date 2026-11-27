from dataclasses import replace
from datetime import datetime
from pathlib import Path

import json
import pytest

from .__main__ import demo, export_result, load_result
from .data import FILES, load_data, link_events
from .domain import Activity, Anchor, Assignment, Claim, Crane, Instance, Result, Segment
from .replay import replay
from .solver import solve_exact, solve_insertion
from .stage_window import prepare
from .tasks import audit_plans, build_window, placement_configurations, provisional_legs
from .window_report import boundary, comparison_instance, interval_metrics


@pytest.fixture(scope="module")
def source_data():
    workspace = Path(__file__).resolve().parent.parent
    directory = next(path for path in workspace.iterdir() if path.is_dir() and (path / FILES[0]).exists())
    return load_data(directory)


def test_raw_plan_and_known_conflict(source_data):
    plans, events, issues, _ = source_data
    assert len(plans) == 1266
    assert sum(i["type"] == "plan_placeholder" for i in issues) == 55
    legs = list(provisional_legs(plans))
    assert sum(i["status"] == "needs_physical_mapping" for i in legs) == 2710
    assert sum(i["status"] == "needs_return_expansion" for i in legs) == 1266
    findings = audit_plans(plans)
    target = next(i for i in findings if i["kind"] == "seat_overlap" and i["device"] == "CC3"
                  and i["row"] == 1303 and i["other_row"] == 1306)
    assert target["device"] == "CC3"
    assert target["seconds"] == 600 and target["conditional"]
    assert any(i["kind"] == "backwards_stage" and i["row"] == 208 and i["seconds"] == 85227 for i in findings)
    assert any(e.heat == "26BD6651" and e.kind == "lf_pick" and e.time == datetime(2026, 10, 12, 6, 49, 23)
               and e.crane == "3#450" for e in events)
    assert any(link["heat"] == "26BD6651" and link["event"] == "lf_pick"
               and link["status"] == "matched" for link in link_events(events))


def test_missing_parameters_reported(source_data):
    result, info = build_window(source_data[0], {})
    assert result is None
    assert info["status"] == "MISSING_INPUT" and "sites" in info["keys"]


@pytest.fixture(scope="module")
def solved_demo():
    instance = demo()
    warm = solve_insertion(instance)
    return instance, warm, solve_exact(instance, warm_start=warm)


def test_reference_objective_and_replay(solved_demo, tmp_path):
    instance, baseline, exact = solved_demo
    assert baseline.status == "FEASIBLE"
    assert exact.status == "OPTIMAL"
    for result in (baseline, exact):
        evidence = replay(instance, result)
        assert evidence["status"] == "PASS"
        assert evidence["W"] == pytest.approx(4)
        assert evidence["M"] == pytest.approx(23)
    export_result(tmp_path, instance, exact, "exact")
    restored, result = load_result(tmp_path / "solution.json")
    assert replay(restored, result)["status"] == "PASS"


def test_replay_rejects_missing_or_blocking_crane(solved_demo):
    instance, _, exact = solved_demo
    others = [s for s in exact.trajectory if s.crane != "4#"]
    missing = replace(exact, trajectory=others)
    assert replay(instance, missing)["issues"][0]["code"] == "CRANE_SET"
    blocking = replace(exact, trajectory=others + [Segment("4#", 0, instance.horizon, 13, 13)])
    report = replay(instance, blocking)
    assert report["status"] == "REPLAY_FAILED"
    assert any(i["code"] == "CRANE_CLEARANCE" for i in report["issues"])


def test_replay_rejects_inconsistent_ladle(solved_demo):
    instance, _, exact = solved_demo
    activities = (replace(instance.activities[0], ladle="B"), *instance.activities[1:])
    report = replay(replace(instance, activities=activities), exact)
    assert any(i["code"] == "CUSTODY_OR_CAUSALITY" for i in report["issues"])


def test_continuous_timing_and_seat_calendar():
    move = Activity("move", "L", "lift", "a", "b", earliest_end=2.75, deadline=2.75,
                    weight=10, cranes=("x",))
    service = Activity("process", "L", "service", "b", "b", release=3, earliest_end=4.25, deadline=4.25,
                       duration=1.25, predecessors=(("move", .25),), wait=False)
    wait = Claim("wait", "receiver", Anchor("move", "end"), Anchor("process", "start"), "L", True)
    blocked = Claim("fixed", "receiver", Anchor(offset=0), Anchor(offset=2.75))
    instant = Claim("zero", "receiver", Anchor(offset=1), Anchor(offset=1))
    instance = Instance(6, 15, 1, (Crane("x", 0, 150),), (), {"a": 0, "b": 2.5}, {"L": "a"},
                        (move, service), (wait, blocked, instant))
    for result in (solve_insertion(instance), solve_exact(instance)):
        assert result.status in {"FEASIBLE", "OPTIMAL"}
        assert result.schedule["move"].start == pytest.approx(.25)
        assert result.detail["replay"]["W"] == pytest.approx(.5)


def test_fixed_seat_overlap_and_overload(solved_demo):
    instance, _, _ = solved_demo
    invalid = replace(instance, claims=(
        Claim("1", "seat", Anchor(offset=0), Anchor(offset=3)),
        Claim("2", "seat", Anchor(offset=2), Anchor(offset=4)),
    ))
    assert solve_exact(invalid).detail["precheck"]["code"] == "SEAT_OVERLAP"
    too_heavy = replace(instance, activities=(replace(instance.activities[0], weight=451), *instance.activities[1:]))
    assert solve_insertion(too_heavy).detail["precheck"]["reason"] == "no_eligible_crane"


def test_carry_in_starts_loaded():
    lift = Activity("residual", "L", "lift", "a", "b", deadline=4, weight=140, cranes=("x",), carry_in=True)
    instance = Instance(6, 10, 1, (Crane("x", 2, 150),), (), {"a": 2, "b": 4}, {"L": "hook:x"}, (lift,))
    baseline = solve_insertion(instance)
    exact = solve_exact(instance)
    for result in (baseline, exact):
        assert result.schedule["residual"] == Assignment(0, 2, "x")
        assert result.detail["replay"]["status"] == "PASS"


def test_historical_cohort_baseline_includes_return_and_carry_in(source_data):
    cfg = json.loads(Path(__file__).with_name("example_window.json").read_text(encoding="utf-8"))
    choices = cfg | {"refining": cfg["refining"] | {"26CD4985": {"LF": ["LF3", "LF1", "LF3"]}}}
    assert [variant["refining"]["26CD4985"]["LF"] for variant in placement_configurations(choices)] == ["LF3", "LF1"]
    instance, diagnosis = build_window(source_data[0], cfg)
    assert diagnosis["status"] == "READY"
    result = solve_insertion(instance)
    assert result.status == "FEASIBLE"
    assert len(result.schedule) == 25
    assert sum(a.kind == "lift" for a in instance.activities) == 11
    assert result.detail["replay"]["W"] == pytest.approx(4882)
    assert result.detail["replay"]["status"] == "PASS"


def test_four_hour_case_records_boundary_and_cast_uncertainty(source_data):
    plans, events, _, _ = source_data
    workspace = Path(__file__).resolve().parent.parent
    source = next(path for path in workspace.iterdir() if path.is_dir() and (path / FILES[0]).exists())
    cfg, evidence = prepare(plans, events, source)
    assert len(cfg["heats"]) == 17 and len(cfg["initial_stages"]) == 6 and len(cfg["initial_returns"]) == 9
    assert {item["source"].rsplit(":", 1)[-1] for item in evidence
            if item["item"] == "unresolved_prior_return"} == {"443", "652"}
    instance, info = build_window(plans, cfg)
    assert info["status"] == "READY"
    assert {"26BD6627:RH", "old91:1", "old93:1"} <= {a.id for a in instance.activities if a.release == 0}
    assert not any(a.id == "26BD6627:heavy2" for a in instance.activities)
    _, strict = build_window(plans, cfg | {"strict_cast": True})
    assert strict["status"] == "INPUT_CONFLICT"


def test_cutting_preserves_terminal_crane_positions(solved_demo):
    from .window_report import point_map

    instance, baseline, _ = solved_demo
    stats = interval_metrics(instance, baseline, 0, 10)
    assert stats["pickups"] == 3 and stats["minimum_gap"]["gap_m"] == pytest.approx(2)
    child, sliced = comparison_instance(instance, baseline, 0, 11)
    assert sliced.status == "FEASIBLE"
    assert child.terminal_positions == point_map(baseline, 11)
    assert boundary(instance, baseline, 7)["hooks"]["5#"] == "C"
