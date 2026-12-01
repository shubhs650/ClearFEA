# SPDX-License-Identifier: AGPL-3.0-or-later
"""boat.dev trial (2026-12-01): one solve or one mesh job on the M2.11 block, timed with the CPU
time it used and the share of its CPUs' time the hypervisor stole meanwhile, as a row appended to
a results file. The variance and pair profiles of ``infra/vps/benchmark.sh`` run it.

Script only, not part of the worker package or its tests.

    cd worker && uv run python benchmarks/solver/trial.py prepare --out DIR 25000:2
    cd worker && uv run python benchmarks/solver/trial.py solve --out DIR --results variance.json \
        --host NAME --case variance --role solve [--index 1] [--session S] 25000:2
    cd worker && uv run python benchmarks/solver/trial.py mesh --out DIR --results pair.json \
        --host NAME --case mesh-alone --role mesh 250000:2

``prepare`` meshes the block at a target as ``steps.py`` does, so a later solve does not mesh
inside its timed window. ``solve`` runs the solve job's steps with ``steps.solve_one`` (PaStiX
unless ``--solver`` says otherwise; the worker's solver environment, one thread); ``mesh`` runs
the mesh job's mesher with ``mesh.mesh_one``. Each row has the host's name, the case and role,
the wall seconds, the CPU seconds of the process and its children, the steal share of the CPUs
the process may run on over the timed window (from ``/proc/stat``, which a container shares with
its host), the UTC time it started and the hour of day. Rows are appended under a lock, so two
containers can write the same file at once; nothing is replaced.
"""

import argparse
import fcntl
import json
import math
import os
import resource
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import bench  # noqa: E402  (the M2.11 script beside this one: the block, the machine)

#: /proc/stat's CPU columns: user nice system idle iowait irq softirq steal (guest and guest_nice
#: are counted inside user and nice, so they are left out of the total).
STEAL = 7
COLUMNS = 8


def cpu_times(text: str, cpus: set[int]) -> tuple[int, int]:
    """Total and stolen jiffies of ``cpus`` in a /proc/stat text."""
    total = steal = 0
    for line in text.splitlines():
        name, *values = line.split()
        if not name.startswith("cpu") or name == "cpu":
            continue
        if int(name[3:]) not in cpus:
            continue
        numbers = [int(v) for v in values[:COLUMNS]]
        total += sum(numbers)
        steal += numbers[STEAL]
    return total, steal


def steal_share(before: tuple[int, int], after: tuple[int, int]) -> float | None:
    """The stolen share of the CPUs' time between two readings; None when no time passed."""
    total = after[0] - before[0]
    if total <= 0:
        return None
    return round((after[1] - before[1]) / total, 4)


def read_stat(cpus: set[int]) -> tuple[int, int]:
    return cpu_times(Path("/proc/stat").read_text(), cpus)


def block_mesh_dir(root: Path, target: int, order: int) -> Path:
    """Meshes the block at a target as ``steps.solve_one`` would, in the folder it reads."""
    from clearfea_worker.geometry.importer import import_geometry
    from clearfea_worker.meshing.mesher import ELEMENTS_PER_SIZE_CUBED, mesh_geometry
    from clearfea_worker.spec.geometry_schema import Topology

    root.mkdir(parents=True, exist_ok=True)
    step = root / "block.step"
    if not step.exists():
        bench.write_block(step)
    if not (root / "import" / "topology.json").exists():
        import_geometry(step, root / "import", None)
    topology = Topology.model_validate_json((root / "import" / "topology.json").read_bytes())
    volume = math.prod(bench.BLOCK) * 1e-9
    size = (bench.FILL * ELEMENTS_PER_SIZE_CUBED * volume / target) ** (1 / 3)
    mesh_dir = root / f"mesh-{target}-o{order}"
    if not (mesh_dir / "mesh.bin").exists():
        mesh_geometry(step, topology, mesh_dir, scaling=1.0, size=size, unit="mm", order=order)
    return mesh_dir


def cpu_seconds() -> float:
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime


def append_row(path: Path, row: dict[str, object], description: str) -> None:
    """Adds a row to a results file under a lock: rows are kept, never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        text = f.read()
        data = json.loads(text) if text.strip() else {"description": description, "runs": []}
        data["runs"].append(row)
        f.seek(0)
        f.truncate()
        f.write(json.dumps(data, indent=2) + "\n")


def timed_row(work, cpus: set[int]) -> tuple[dict[str, object], dict[str, object]]:  # type: ignore[no-untyped-def]
    """Runs ``work`` and returns its row with the time, CPU and steal around it."""
    started = datetime.now(UTC)
    stat = read_stat(cpus)
    cpu = cpu_seconds()
    clock = time.monotonic()
    row = work()
    wall = time.monotonic() - clock
    return row, {
        "windowSeconds": round(wall, 2),
        "cpuSeconds": round(cpu_seconds() - cpu, 2),
        "stealShare": steal_share(stat, read_stat(cpus)),
        "startedAt": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "hourUtc": started.hour,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=("prepare", "solve", "mesh"))
    parser.add_argument("case", help="TARGET:ORDER, for example 25000:2")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--results", type=Path)
    parser.add_argument("--host", default=os.uname().nodename)
    parser.add_argument("--profile", default="")
    parser.add_argument("--name", default="", help="the case's name, for example two")
    parser.add_argument("--role", default="solve")
    parser.add_argument("--index", type=int)
    parser.add_argument("--session", default="")
    parser.add_argument(
        "--solver",
        default="pastix",
        choices=("pastix", "spooles", "iterative_cholesky", "iterative_scaling"),
    )
    args = parser.parse_args()
    target, order = (int(part) for part in args.case.split(":"))
    if args.what == "prepare":
        block_mesh_dir(args.out, target, order)
        return 0
    if args.results is None:
        parser.error("--results is needed")
    cpus = set(os.sched_getaffinity(0))
    if args.what == "solve":
        import steps

        block_mesh_dir(args.out, target, order)
        found, window = timed_row(
            lambda: steps.solve_one(args.out, target, order, args.solver, "linear_static", 0),
            cpus,
        )
        wall = found["stepSeconds"]["solver"]  # type: ignore[index]
        job = found["jobSeconds"]
    else:
        import mesh

        found, window = timed_row(lambda: mesh.mesh_one(args.out, target, order), cpus)
        wall = job = found["meshSeconds"]
    row = {
        "host": args.host,
        "profile": args.profile,
        "case": args.name,
        "role": args.role,
        "index": args.index,
        "session": args.session,
        "kind": args.what,
        "solver": args.solver if args.what == "solve" else None,
        "targetElements": target,
        "order": order,
        "elements": found["elements"],
        "nodes": found["nodes"],
        "wallSeconds": wall,
        "jobSeconds": job,
        **window,
        "peakMemoryBytes": found["peakMemoryBytes"],
        "containerPeakMemoryBytes": bench.container_peak_memory(),
        "cpusAllowed": sorted(cpus),
        "machine": bench.machine(),
    }
    append_row(args.results, row, f"{args.profile or 'trial'} rows (trial.py)")
    print(
        f"{args.profile} {args.name} {args.role} {args.case}: {wall} s wall, "
        f"{window['cpuSeconds']} s CPU, steal {window['stealShare']}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
