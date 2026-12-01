# SPDX-License-Identifier: AGPL-3.0-or-later
"""boat.dev trial (2026-12-01): a thin-walled model beside the block, to see whether the iterative
solvers are safe on thin walls, where a stiffness matrix is much worse conditioned than a stocky
block's.

Script only, not part of the worker package or its tests. The model is a steel cylinder (inside
radius 1.0 m, wall 20 mm, length 2.0 m) with one radial nozzle at mid-length (outside diameter
300 mm, wall 12 mm, standing 300 mm out from the shell), held on the z = 0 end and loaded with an
internal pressure of 1 MPa on every inside face (the shell's and the nozzle's bore); both ends
are open. It is written as STEP by Gmsh's OpenCASCADE as ``bench.write_block`` writes the block,
then passes through the worker's own import, mesher and deck generator, so the solver sees what a
real run would send it. Steel is the block's: E 200 GPa, nu 0.3.

    cd worker && uv run python benchmarks/solver/thin.py mesh --out DIR --size-mm 20
    cd worker && uv run python benchmarks/solver/thin.py solve --out DIR --size-mm 20 \
        --solver pastix --results thin.json --host NAME

``mesh`` makes the mesh at a global size (second-order tetrahedra) and records it as a row
with ``"kind": "mesh"``; ``solve`` solves it with one equation solver in the worker's solver
environment (one thread) and records a row with the job's and the solver's seconds, the peak
memory, the solver's iteration count where CalculiX prints one, whether it converged, and the
largest displacement and von Mises stress with their relative difference to PaStiX's on the same
mesh. An iterative solve is stopped at ten times PaStiX's solver seconds on the same mesh and
host (or at ``--fallback-limit-s`` when PaStiX has no answer there), and recorded as
``time_limit``. Run in a container per case (``infra/vps/benchmark.sh --profile thin``), so the
container's peak memory is that case's alone.
"""

import argparse
import fcntl
import json
import math
import re
import resource
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bench  # noqa: E402  (the M2.11 script beside this one: extremes, the machine)

#: The model, in millimetres.
SHELL_INSIDE_RADIUS = 1000.0
SHELL_WALL = 20.0
SHELL_LENGTH = 2000.0
NOZZLE_OUTSIDE_DIAMETER = 300.0
NOZZLE_WALL = 12.0
NOZZLE_LENGTH = 300.0
PRESSURE_MPA = 1.0
#: An iterative solve may take this many times PaStiX's solver seconds on the same mesh.
TIME_LIMIT_FACTOR = 10.0
#: The three solvers the trial compares; PaStiX is the reference.
SOLVERS = ("pastix", "iterative_cholesky", "iterative_scaling", "spooles")
#: How CalculiX 2.21's iterative solvers (preiter.c) end their log: "error condition (0=good,
#: 1=bad) = 0" and "# of iterations = 2603" (checked on this model with ccx 2.21).
ITERATIONS = re.compile(r"# of iterations\s*=\s*(\d+)")
CONDITION = re.compile(r"error condition \(0=good, 1=bad\)\s*=\s*(\d+)")
#: Each iteration's line ("iteration= 2600, error= ..."), for a solve stopped before its end.
ITERATION = re.compile(r"^iteration=\s*(\d+),", re.MULTILINE)


def write_vessel(path: Path) -> Path:
    import gmsh

    gmsh.initialize(readConfigFiles=False, interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        occ = gmsh.model.occ
        outside = SHELL_INSIDE_RADIUS + SHELL_WALL
        middle = SHELL_LENGTH / 2
        reach = outside + NOZZLE_LENGTH
        shell = occ.addCylinder(0, 0, 0, 0, 0, SHELL_LENGTH, outside)
        nozzle = occ.addCylinder(0, 0, middle, reach, 0, 0, NOZZLE_OUTSIDE_DIAMETER / 2)
        body, _ = occ.fuse([(3, shell)], [(3, nozzle)])
        inside = occ.addCylinder(0, 0, 0, 0, 0, SHELL_LENGTH, SHELL_INSIDE_RADIUS)
        bore = occ.addCylinder(
            0, 0, middle, reach + 1.0, 0, 0, NOZZLE_OUTSIDE_DIAMETER / 2 - NOZZLE_WALL
        )
        occ.cut(body, [(3, inside), (3, bore)])
        occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def vessel_faces(faces: list[Any]) -> tuple[int, list[int]]:
    """The held end (the flat face at z = 0) and the inside faces (the shell's inside cylinder
    and the nozzle's bore), from the imported topology's faces (metres). Raises when the import
    does not give exactly those, so a changed import cannot quietly load the wrong faces."""

    def close(a: float, b: float) -> bool:
        return math.isclose(a, b, abs_tol=1e-6)

    ri = SHELL_INSIDE_RADIUS / 1000
    bore = (NOZZLE_OUTSIDE_DIAMETER / 2 - NOZZLE_WALL) / 1000
    held = [
        f.tag for f in faces if f.type == "plane" and close(f.bbox[2], 0) and close(f.bbox[5], 0)
    ]
    shell = [
        f.tag
        for f in faces
        if f.type == "cylinder" and close(f.bbox[3], ri) and close(f.bbox[4], ri)
    ]
    nozzle = [
        f.tag
        for f in faces
        if f.type == "cylinder" and close(f.bbox[4], bore) and close(f.bbox[1], -bore)
    ]
    if len(held) != 1 or len(shell) != 1 or len(nozzle) != 1:
        raise SystemExit(f"unexpected faces: held {held}, shell inside {shell}, bore {nozzle}")
    return held[0], [shell[0], nozzle[0]]


def vessel_spec(held: int, inside: list[int], size_mm: float, solver: str) -> Any:
    from clearfea_worker.spec.simulation_schema import SimulationSpec

    return SimulationSpec.model_validate(
        {
            "version": 1,
            "analysis": "linear_static",
            "geometryId": "thin-bench",
            "bodies": [{"tag": 1, "material": "steel"}],
            "materials": [
                {
                    "id": "steel",
                    "name": "Steel",
                    "model": "isotropic_elastic",
                    "youngsModulus": {"value": 200.0, "unit": "GPa"},
                    "poissonsRatio": 0.3,
                }
            ],
            "supports": [{"id": "fixed-1", "type": "fixed", "name": "Fixed", "faces": [held]}],
            "loads": [
                {
                    "id": "pressure-1",
                    "type": "pressure",
                    "name": "Internal pressure",
                    "faces": inside,
                    "magnitude": {"value": PRESSURE_MPA, "unit": "MPa"},
                }
            ],
            "mesh": {"size": {"value": size_mm, "unit": "mm"}, "order": 2},
            "solver": solver,
        }
    )


def size_label(size_mm: float) -> str:
    return f"{size_mm:g}".replace(".", "p")


def imported(root: Path) -> tuple[Path, Any]:
    from clearfea_worker.geometry.importer import import_geometry
    from clearfea_worker.spec.geometry_schema import Topology

    root.mkdir(parents=True, exist_ok=True)
    step = root / "vessel.step"
    if not step.exists():
        write_vessel(step)
    if not (root / "import" / "topology.json").exists():
        import_geometry(step, root / "import", None)
    return step, Topology.model_validate_json((root / "import" / "topology.json").read_bytes())


def mesh_one(root: Path, size_mm: float) -> dict[str, object]:
    """Meshes the vessel at ``size_mm`` with second-order tetrahedra, once per size."""
    from clearfea_worker.meshing.mesher import mesh_geometry
    from clearfea_worker.meshing.volume import read_volume_mesh

    step, topology = imported(root)
    vessel_faces(topology.faces)
    out = root / f"thin-{size_label(size_mm)}mm"
    seconds = None
    if not (out / "mesh.bin").exists():
        start = time.monotonic()
        mesh_geometry(step, topology, out, scaling=1.0, size=size_mm / 1000, unit="mm", order=2)
        seconds = round(time.monotonic() - start, 2)
    mesh = read_volume_mesh(out / "mesh.bin")
    return {
        "kind": "mesh",
        "sizeMetres": size_mm / 1000,
        "elements": mesh.element_count,
        "nodes": mesh.node_count,
        "meshSeconds": seconds,
        "peakMemoryBytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "containerPeakMemoryBytes": bench.container_peak_memory(),
    }


def iterations(log: str) -> tuple[int | None, bool | None]:
    """The iterative solver's iteration count and whether it reached its residual, from its
    log; (None, None) for a direct solver, which prints neither. A solve stopped at its time
    limit has the last iteration it printed and None for the residual."""
    count = ITERATIONS.findall(log) or ITERATION.findall(log)
    condition = CONDITION.findall(log)
    return (
        int(count[-1]) if count else None,
        condition[-1] == "0" if condition else None,
    )


def reference(rows: list[dict[str, Any]], host: str, size: float) -> dict[str, Any] | None:
    """The PaStiX row that answered on this mesh and host, if any (the latest)."""
    found = [
        r
        for r in rows
        if r.get("kind") == "solve"
        and r.get("host") == host
        and r.get("solver") == "pastix"
        and math.isclose(r.get("sizeMetres", 0), size)
        and r.get("status") == "ok"
    ]
    return found[-1] if found else None


def difference(value: float | None, ref: float | None) -> float | None:
    if value is None or not ref:
        return None
    return abs(value - ref) / ref


def solve_one(root: Path, size_mm: float, solver: str, limit: float | None) -> dict[str, object]:
    """Solves the mesh at ``size_mm`` as the worker's solve job would, with a time limit."""
    from clearfea_worker.deck import generate_deck
    from clearfea_worker.meshing.volume import read_volume_mesh
    from clearfea_worker.solver import killed_by_kernel, run_calculix

    _, topology = imported(root)
    held, inside = vessel_faces(topology.faces)
    mesh_dir = root / f"thin-{size_label(size_mm)}mm"
    if not (mesh_dir / "mesh.bin").exists():
        raise SystemExit(f"no mesh at {size_mm} mm; run the mesh case first")
    spec = vessel_spec(held, inside, size_mm, solver)
    seconds: dict[str, float] = {}

    def timed(name: str, step):  # type: ignore[no-untyped-def]
        start = time.monotonic()
        value = step()
        seconds[name] = round(time.monotonic() - start, 2)
        return value

    mesh = timed("readMesh", lambda: read_volume_mesh(mesh_dir / "mesh.bin"))
    deck_text = timed("deck", lambda: generate_deck(spec, mesh))
    work = mesh_dir / f"solve-{solver}"
    work.mkdir(exist_ok=True)
    deck = work / "job.inp"
    timed("writeDeck", lambda: deck.write_text(deck_text, encoding="utf-8"))
    stop = threading.Event()
    timer = threading.Timer(limit, stop.set) if limit else None
    if timer:
        timer.start()
    try:
        run = timed("solver", lambda: run_calculix(deck, lambda _text: None, stop))
    finally:
        if timer:
            timer.cancel()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    log = run.log_path.read_text(encoding="utf-8", errors="replace")
    if run.out_of_memory or (run.returncode is not None and killed_by_kernel(run.returncode)):
        status = "out_of_memory"
    elif run.cancelled:
        status = "time_limit"
    elif run.returncode != 0 or run.errors():
        status = "failed"
    else:
        status = "ok"
    found = bench.extremes(work / "job.frd") if status == "ok" else None
    u, mises = found if found else (None, None)
    for suffix in (".frd", ".dat", ".12d", ".cvg", ".sta"):
        (work / f"job{suffix}").unlink(missing_ok=True)
    count, reached = iterations(log)
    return {
        "kind": "solve",
        "sizeMetres": size_mm / 1000,
        "solver": solver,
        "elements": mesh.element_count,
        "nodes": mesh.node_count,
        "status": status,
        "exitCode": run.returncode,
        "timeLimitSeconds": limit,
        "stepSeconds": seconds,
        "jobSeconds": round(sum(seconds.values()), 2),
        "solverSeconds": seconds["solver"],
        "cpuSeconds": round(usage.ru_utime + usage.ru_stime, 2),
        "peakMemoryBytes": usage.ru_maxrss * 1024,
        "containerPeakMemoryBytes": bench.container_peak_memory(),
        "iterations": count,
        # CalculiX stops an iterative solver at a relative residual of 1e-4 (ADR-048) and says
        # whether it got there; a direct solver converged when it answered.
        "converged": status == "ok" and reached is not False,
        "largestDisplacementMetres": u,
        "largestVonMisesPascals": mises,
        "errors": run.errors()[:5],
    }


def append_row(path: Path, row: dict[str, object]) -> None:
    """Adds a row to a results file under a lock: rows are kept, never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        data = (
            json.loads(text)
            if text.strip()
            else {"description": __doc__.splitlines()[0], "runs": []}
        )
        data["runs"].append(row)
        f.seek(0)
        f.truncate()
        f.write(json.dumps(data, indent=2) + "\n")


def load_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists() or not path.read_text().strip():
        return []
    return list(json.loads(path.read_text())["runs"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("mesh", "solve"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--size-mm", type=float, required=True)
    parser.add_argument("--solver", choices=SOLVERS, default="pastix")
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--host", required=True, help="the host's name in the report")
    parser.add_argument("--fallback-limit-s", type=float, default=3600.0)
    parser.add_argument(
        "--limit-s", type=float, help="a fixed time limit for an iterative solve (smoke checks)"
    )
    args = parser.parse_args()
    stamp = {
        "host": args.host,
        "machine": bench.machine(),
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    if args.what == "mesh":
        row = mesh_one(args.out, args.size_mm)
        append_row(args.results, {**row, **stamp})
        print(
            f"thin mesh {args.size_mm:g} mm: {row['elements']:,} elements, "
            f"{row['nodes']:,} nodes, {row['meshSeconds']} s",
            flush=True,
        )
        return 0
    ref = reference(load_rows(args.results), args.host, args.size_mm / 1000)
    limit = None
    basis = None
    if args.solver.startswith("iterative"):
        if args.limit_s:
            limit = args.limit_s
            basis = "fixed"
        elif ref:
            limit = round(TIME_LIMIT_FACTOR * float(ref["solverSeconds"]), 1)
            basis = "pastix"
        else:
            limit = args.fallback_limit_s
            basis = "fallback"
    row = solve_one(args.out, args.size_mm, args.solver, limit)
    row["timeLimitBasis"] = basis
    ref_u = ref["largestDisplacementMetres"] if ref else None
    ref_vm = ref["largestVonMisesPascals"] if ref else None
    if args.solver == "pastix":
        ref_u, ref_vm = row["largestDisplacementMetres"], row["largestVonMisesPascals"]
    row["displacementDifferenceToPastix"] = difference(row["largestDisplacementMetres"], ref_u)  # type: ignore[arg-type]
    row["vonMisesDifferenceToPastix"] = difference(row["largestVonMisesPascals"], ref_vm)  # type: ignore[arg-type]
    append_row(args.results, {**row, **stamp})
    print(
        f"thin {args.size_mm:g} mm {args.solver}: {row['status']}, job {row['jobSeconds']} s, "
        f"solver {row['solverSeconds']} s, iterations {row['iterations']}, "
        f"von Mises {row['largestVonMisesPascals']}",
        flush=True,
    )
    return 0 if row["status"] in ("ok", "time_limit") else 1


if __name__ == "__main__":
    sys.exit(main())
