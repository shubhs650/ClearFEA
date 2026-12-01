# SPDX-License-Identifier: AGPL-3.0-or-later
"""The boat.dev trial kit's arithmetic: compare.py's statistics and proposed thresholds, the
steal share of trial.py and thin.py's log reading and face choice (docs/BOAT-TRIAL.md)."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks" / "solver"


def load(name: str):  # type: ignore[no-untyped-def]
    sys.path.insert(0, str(BENCHMARKS))
    try:
        spec = importlib.util.spec_from_file_location(f"trial_{name}", BENCHMARKS / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(BENCHMARKS))


compare = load("compare")
trial = load("trial")
thin = load("thin")


# compare.py: arithmetic


def test_percentile_interpolates_between_ranks() -> None:
    assert compare.percentile([], 0.9) is None
    assert compare.percentile([5.0], 0.9) == 5.0
    assert compare.percentile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    # 0.9 * (10 - 1) = 8.1: between the 9th (9) and the 10th (10) value.
    assert compare.percentile([float(v) for v in range(10, 0, -1)], 0.9) == pytest.approx(9.1)


def test_ratio_is_baseline_over_measured() -> None:
    assert compare.ratio(30.0, 20.0) == pytest.approx(1.5)
    assert compare.ratio(None, 2.0) is None
    assert compare.ratio(3.0, 0.0) is None
    assert compare.relative(101.0, 100.0) == pytest.approx(0.01)


def test_hour_band() -> None:
    assert compare.hour_band(0) == "00-06 UTC"
    assert compare.hour_band(13) == "12-18 UTC"
    assert compare.hour_band(23) == "18-24 UTC"


def step(solver: str, target: int, order: int, seconds: float, **extra: Any) -> dict[str, Any]:
    return {
        "solver": solver,
        "targetElements": target,
        "order": order,
        "elements": target,
        "jobSeconds": seconds,
        **extra,
    }


def baseline(*steps: dict[str, Any]) -> Any:
    return compare.Host(label="contabo-1 (baseline)", folder=Path("."), steps=list(steps))


def test_speed_rows_match_on_solver_target_order_and_analysis() -> None:
    base = baseline(
        step("pastix", 25000, 2, 30.0),
        step("pastix", 50000, 2, 60.0),
        step("spooles", 25000, 2, 58.0, analysis="modal", modes=10),
    )
    host = compare.Host(
        label="boat-default",
        folder=Path("."),
        steps=[
            step("pastix", 25000, 2, 20.0),
            step("pastix", 50000, 2, 30.0),
            step("spooles", 25000, 2, 29.0, analysis="modal", modes=10),
            step("pastix", 12000, 2, 5.0),  # not in the baseline: left out
        ],
        mesh=[{"targetElements": 100000, "order": 2, "elements": 97439, "meshSeconds": 10.0}],
    )
    base.mesh = [{"targetElements": 100000, "order": 2, "meshSeconds": 13.0}]
    rows = compare.speed_rows(base, host)
    assert [(r.case, round(r.ratio, 3)) for r in rows] == [
        ("static pastix 25000:2", 1.5),
        ("static pastix 50000:2", 2.0),
        ("modal 10 modes 25000:2", 2.0),
        ("mesh 100000:2", 1.3),
    ]
    # Only static PaStiX cases count towards the PaStiX median.
    assert compare.pastix_median(rows) == pytest.approx(1.75)


def pair_row(case: str, role: str, wall: float) -> dict[str, Any]:
    return {"case": case, "role": role, "wallSeconds": wall}


def test_pair_slowdown() -> None:
    rows = [
        pair_row("alone", "solve", 20.0),
        pair_row("two", "solve-a", 24.0),
        pair_row("two", "solve-b", 26.0),
        pair_row("mesh-alone", "mesh", 40.0),
        pair_row("solve-mesh", "solve-a", 22.0),
        pair_row("solve-mesh", "mesh", 50.0),
    ]
    found = compare.pair_slowdown(rows)
    assert found["two solves at once"] == pytest.approx(1.25)
    assert found["solve beside a mesh job"] == pytest.approx(1.1)
    assert found["mesh job beside a solve"] == pytest.approx(1.25)
    assert compare.pair_slowdown([])["two solves at once"] is None


def variance_rows(walls: list[float], steal: float = 0.01) -> list[dict[str, Any]]:
    return [
        {
            "wallSeconds": w,
            "stealShare": steal,
            "hourUtc": 9,
            "session": "s1",
            "targetElements": 25000,
            "order": 2,
        }
        for w in walls
    ]


def test_spread() -> None:
    s = compare.spread(variance_rows([20.0, 21.0, 22.0, 23.0, 24.0, 40.0]))
    assert s is not None
    assert s.count == 6
    assert s.median == pytest.approx(22.5)
    assert s.p90 == pytest.approx(32.0)  # 0.9 * 5 = 4.5: halfway between 24 and 40
    assert s.largest == 40.0
    assert s.p90_over_median == pytest.approx(32.0 / 22.5)
    assert compare.spread([]) is None


def thin_row(solver: str, size: float, **values: Any) -> dict[str, Any]:
    row = {
        "kind": "solve",
        "solver": solver,
        "sizeMetres": size,
        "status": "ok",
        "converged": True,
        "solverSeconds": 10.0,
        "largestVonMisesPascals": 100e6,
    }
    row.update(values)
    return row


@pytest.mark.parametrize(
    ("iterative", "met", "words"),
    [
        ({"solverSeconds": 9.0, "largestVonMisesPascals": 100.5e6}, True, "0.500 %"),
        ({"solverSeconds": 11.0}, False, "against PaStiX's"),
        ({"largestVonMisesPascals": 101.5e6, "solverSeconds": 5.0}, False, "1.500 %"),
        ({"status": "time_limit", "converged": False}, False, "time_limit"),
        ({"converged": False}, False, "ended ok"),
    ],
)
def test_thin_verdict(iterative: dict[str, Any], met: bool, words: str) -> None:
    rows = [thin_row("pastix", 0.04), thin_row("iterative_cholesky", 0.04, **iterative)]
    [mesh] = compare.thin_meshes(rows)
    assert mesh.size_mm == 40
    verdict, detail = compare.thin_verdict(mesh)
    assert verdict is met
    assert words in detail


def test_thin_verdict_without_pastix_has_no_answer() -> None:
    rows = [
        thin_row("pastix", 0.02, status="out_of_memory"),
        thin_row("iterative_cholesky", 0.02),
    ]
    [mesh] = compare.thin_meshes(rows)
    assert compare.thin_verdict(mesh)[0] is None


def by_name(found: list[Any]) -> dict[str, Any]:
    return {t.name.split(" ")[0] + t.name.split(" ")[1]: t for t in found}


def test_thresholds_all_met() -> None:
    base = baseline(step("pastix", 25000, 2, 30.0), step("pastix", 50000, 2, 60.0))
    boat = compare.Host(
        label="boat-default",
        folder=Path("."),
        steps=[step("pastix", 25000, 2, 15.0), step("pastix", 50000, 2, 35.0)],
        variance=variance_rows([20.0, 20.5, 21.0, 21.5, 22.0, 23.0]),
        thin=[
            thin_row("pastix", 0.04),
            thin_row("iterative_cholesky", 0.04, solverSeconds=8.0),
            thin_row("pastix", 0.02),
            thin_row("iterative_cholesky", 0.02, solverSeconds=9.0),
        ],
    )
    cold = {
        "creates": [{"size": "default", "createToContainerSeconds": s} for s in (10, 12, 15, 18)],
        "resumes": [
            {"delaySeconds": 60, "startCounted": False},
            {"delaySeconds": 60, "startCounted": True},
            {"delaySeconds": 60, "startCounted": False},
            {"delaySeconds": 720, "startCounted": True},
        ],
    }
    found = compare.thresholds(base, [boat], cold)
    assert [t.met for t in found] == [True, True, True, True, True]
    assert "median 1.86 times" in found[0].detail
    assert "unchanged in 2 of 3" in found[3].detail


def test_thresholds_not_met_and_route_thin_parts_to_pastix() -> None:
    base = baseline(step("pastix", 25000, 2, 30.0))
    boat = compare.Host(
        label="boat-small",
        folder=Path("."),
        steps=[step("pastix", 25000, 2, 25.0)],
        variance=variance_rows([20.0, 20.0, 20.0, 20.0, 20.0, 40.0]),
        thin=[thin_row("pastix", 0.04), thin_row("iterative_cholesky", 0.04, solverSeconds=30.0)],
    )
    # contabo-1's variance is not a boat.dev host's: it does not count towards the threshold.
    contabo = compare.Host(label="contabo-1", folder=Path("."), variance=variance_rows([20.0] * 6))
    cold = {
        "creates": [{"size": "small", "createToContainerSeconds": s} for s in (15, 25, 30, 60)],
        "resumes": [{"delaySeconds": 60, "startCounted": True}] * 3,
    }
    found = compare.thresholds(base, [boat, contabo], cold)
    assert [t.met for t in found] == [False, False, False, False, False]
    assert compare.ROUTE_TO_PASTIX in found[4].detail


def test_thresholds_without_data() -> None:
    found = compare.thresholds(baseline(), [], None)
    assert [t.met for t in found] == [None, None, None, None, None]
    assert [compare.met_text(t.met) for t in found] == ["no data"] * 5


def test_thin_threshold_needs_both_meshes() -> None:
    boat = compare.Host(
        label="boat-default",
        folder=Path("."),
        thin=[thin_row("pastix", 0.04), thin_row("iterative_cholesky", 0.04, solverSeconds=5.0)],
    )
    [*_, thin_found] = compare.thresholds(baseline(), [boat], None)
    assert thin_found.met is False
    assert "only one mesh size" in thin_found.detail


def test_report_from_a_results_folder(tmp_path: Path) -> None:
    results = tmp_path / "boat-default" / "results"
    results.mkdir(parents=True)
    (results / "host-variance.txt").write_text(
        "host: boat-default\ndate: 2026-12-02T09:00:00Z\nprofile: variance\n"
        "Model name: AMD Ryzen 9 9950X\n"
    )
    (results / "variance.json").write_text(json.dumps({"runs": variance_rows([20.0] * 6)}))
    (results / "cases.tsv").write_text(
        "startedAt\thost\tprofile\tcase\toutcome\tseconds\n"
        "2026-12-02T09:00:00Z\tboat-default\tspeed\tstatic pastix 100000:2\tout_of_memory\t80\n"
    )
    out = tmp_path / "REPORT.md"
    assert compare.main(["--results", str(tmp_path / "boat-default"), "--out", str(out)]) == 0
    text = out.read_text()
    assert "| boat-default | yes | AMD Ryzen 9 9950X | variance |" in text
    assert "static pastix 100000:2 | out_of_memory" in text
    assert "Proposals from the assessment of 2026-12-01" in text
    assert "not decisions" in text


def test_committed_example_report_is_current() -> None:
    """The example report beside the smoke results is what compare.py writes from them."""
    example = BENCHMARKS / "boat-trial" / "example"
    found = compare.report(
        compare.read_baseline(BENCHMARKS), [compare.read_host(example / "claude-sandbox")], None
    )
    assert (example / "REPORT.md").read_text() == found, "run compare.py (docs/BOAT-TRIAL.md)"


# trial.py: steal share


STAT = """cpu  100 0 50 1000 0 0 0 30 0 0
cpu0 10 0 5 100 0 0 0 5 0 0
cpu1 20 0 5 100 0 0 0 10 0 0
intr 1 2 3
"""


def test_cpu_times_count_only_the_given_cpus() -> None:
    assert trial.cpu_times(STAT, {0}) == (120, 5)
    assert trial.cpu_times(STAT, {0, 1}) == (255, 15)
    assert trial.steal_share((120, 5), (220, 15)) == pytest.approx(0.1)
    assert trial.steal_share((120, 5), (120, 5)) is None


# thin.py: the solver's log and the faces


def test_iterations_from_the_iterative_solver_log() -> None:
    finished = (
        "iteration= 2602, error= 8.1e-06, limit=7.9e-06\n"
        "error condition (0=good, 1=bad) = 0\n# of iterations = 2603\n"
    )
    assert thin.iterations(finished) == (2603, True)
    assert thin.iterations("error condition (0=good, 1=bad) = 1\n# of iterations = 9\n") == (
        9,
        False,
    )
    stopped = "iteration= 0, error= 0.0\niteration= 1517, error= 3.2e-03, limit=7.9e-06\n"
    assert thin.iterations(stopped) == (1517, None)
    assert thin.iterations("Using up to 1 cpu(s) for the stress calculation.\n") == (None, None)


def face(tag: int, kind: str, bbox: list[float]) -> SimpleNamespace:
    return SimpleNamespace(tag=tag, type=kind, bbox=bbox)


# The faces the worker's import gives the vessel (Gmsh 4.15.2, metres).
VESSEL = [
    face(1, "cylinder", [-1.02, -1.02, 0.0, 1.02, 1.02, 2.0]),
    face(2, "cylinder", [1.0089, -0.15, 0.85, 1.32, 0.15, 1.15]),
    face(3, "plane", [-1.02, -1.02, 0.0, 1.02, 1.02, 0.0]),
    face(4, "plane", [-1.02, -1.02, 2.0, 1.02, 1.02, 2.0]),
    face(5, "plane", [1.32, -0.15, 0.85, 1.32, 0.15, 1.15]),
    face(6, "cylinder", [-1.0, -1.0, 0.0, 1.0, 1.0, 2.0]),
    face(7, "cylinder", [0.9904, -0.138, 0.862, 1.32, 0.138, 1.138]),
]


def test_vessel_faces() -> None:
    assert thin.vessel_faces(VESSEL) == (3, [6, 7])


def test_vessel_faces_refuses_an_unexpected_import() -> None:
    with pytest.raises(SystemExit, match="unexpected faces"):
        thin.vessel_faces([f for f in VESSEL if f.tag != 7])
