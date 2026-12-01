# SPDX-License-Identifier: AGPL-3.0-or-later
"""boat.dev trial (2026-12-01): turns the committed contabo-1 baseline and the trial's results
folders into a report (docs/BOAT-TRIAL.md).

Script only, not part of the worker package. Pure Python with no dependencies beyond the standard
library, so it runs anywhere:

    cd worker && uv run python benchmarks/solver/compare.py \
        --results benchmarks/solver/boat-trial/boat-default benchmarks/solver/boat-trial/contabo-1 \
        [--coldstart benchmarks/solver/boat-trial/coldstart.json] \
        [--out benchmarks/solver/boat-trial/REPORT.md]

The baseline is ``steps.json``, ``mesh.json``, ``threads.json`` and ``vps-host.txt`` beside this
file, measured on contabo-1 on 2026-10-24 (ADR-132). A results folder is what
``infra/vps/benchmark.sh --profile ...`` writes (its ``results`` folder, or the folder holding
it); its host's label is the ``host:`` line of its ``host-<profile>.txt``. A host whose label
starts with ``boat`` is a boat.dev sandbox; the others are compared as they are (contabo-1 for
the variance and thin profiles). The last section tests thresholds proposed in the assessment of
2026-12-01; they are proposals, not decisions.
"""

import argparse
import json
import math
import statistics
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2]
DEFAULT_OUT = HERE / "boat-trial" / "REPORT.md"
GIB = 2**30

#: The proposed thresholds (assessment of 2026-12-01).
PASTIX_SPEEDUP = 1.5
VARIANCE_P90_OVER_MEDIAN = 1.3
CREATE_MEDIAN_S = 20.0
CREATE_P90_S = 45.0
RESUME_KEPT_OF = (2, 3)
THIN_VON_MISES = 0.01
ROUTE_TO_PASTIX = "route thin-walled parts to PaStiX"


# ---------------------------------------------------------------------------------------------
# Arithmetic


def percentile(values: Sequence[float], share: float) -> float | None:
    """The ``share`` percentile (0 to 1) with linear interpolation between the closest ranks
    (the usual "linear" method); None for no values."""
    if not values:
        return None
    ordered = sorted(values)
    position = share * (len(ordered) - 1)
    low = math.floor(position)
    high = math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def ratio(baseline: float | None, measured: float | None) -> float | None:
    """How many times faster than the baseline: baseline seconds over measured seconds."""
    if not baseline or not measured:
        return None
    return baseline / measured


def relative(value: float | None, reference: float | None) -> float | None:
    if value is None or not reference:
        return None
    return abs(value - reference) / abs(reference)


def hour_band(hour: int) -> str:
    start = (hour // 6) * 6
    return f"{start:02d}-{start + 6:02d} UTC"


# ---------------------------------------------------------------------------------------------
# Reading


@dataclass
class Host:
    label: str
    folder: Path
    info: dict[str, str] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    mesh: list[dict[str, Any]] = field(default_factory=list)
    threads: list[dict[str, Any]] = field(default_factory=list)
    variance: list[dict[str, Any]] = field(default_factory=list)
    pair: list[dict[str, Any]] = field(default_factory=list)
    thin: list[dict[str, Any]] = field(default_factory=list)
    cases: list[dict[str, str]] = field(default_factory=list)

    @property
    def boat(self) -> bool:
        return self.label.startswith("boat")


def runs(path: Path) -> list[dict[str, Any]]:
    if not path.exists() or not path.read_text().strip():
        return []
    return list(json.loads(path.read_text())["runs"])


def host_info(text: str) -> dict[str, str]:
    """The ``name: value`` lines of a host file that matter here."""
    info: dict[str, str] = {}
    for line in text.splitlines():
        for key in ("host", "date", "profile", "image", "cpus"):
            if line.startswith(f"{key}: ") and key not in info:
                info[key] = line[len(key) + 2 :].strip()
        if line.startswith("Model name:") and "cpu" not in info:
            info["cpu"] = line.split(":", 1)[1].strip()
    return info


def read_host(folder: Path) -> Host:
    results = folder / "results" if (folder / "results").is_dir() else folder
    infos = [host_info(p.read_text()) for p in sorted(results.glob("host*.txt"))]
    label = next((i["host"] for i in infos if "host" in i), folder.name)
    info: dict[str, str] = {}
    for i in infos:
        for key, value in i.items():
            info.setdefault(key, value)
    profiles = sorted({i["profile"] for i in infos if "profile" in i})
    if profiles:
        info["profile"] = ", ".join(profiles)
    cases: list[dict[str, str]] = []
    tsv = results / "cases.tsv"
    if tsv.exists():
        lines = tsv.read_text().splitlines()
        header = lines[0].split("\t") if lines else []
        cases = [dict(zip(header, line.split("\t"), strict=False)) for line in lines[1:] if line]
    return Host(
        label=label,
        folder=results,
        info=info,
        steps=runs(results / "steps.json"),
        mesh=runs(results / "mesh.json"),
        threads=runs(results / "threads.json"),
        variance=runs(results / "variance.json"),
        pair=runs(results / "pair.json"),
        thin=runs(results / "thin.json"),
        cases=cases,
    )


def read_baseline(folder: Path) -> Host:
    host = Host(
        label="contabo-1 (baseline)",
        folder=folder,
        info=host_info((folder / "vps-host.txt").read_text()),
        steps=runs(folder / "steps.json"),
        mesh=runs(folder / "mesh.json"),
        threads=runs(folder / "threads.json"),
    )
    host.info.setdefault("date", "2026-10-24")
    return host


# ---------------------------------------------------------------------------------------------
# Speed against contabo-1


def step_key(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row.get("analysis", "linear_static"),
        row.get("modes", 0),
        row["solver"],
        row["targetElements"],
        row["order"],
    )


def step_name(key: tuple[Any, ...]) -> str:
    analysis, modes, solver, target, order = key
    what = f"modal {modes} modes" if analysis == "modal" else f"static {solver}"
    return f"{what} {target}:{order}"


@dataclass
class Speed:
    case: str
    solver: str
    elements: int
    baseline_s: float
    measured_s: float
    ratio: float


def speed_rows(baseline: Host, host: Host) -> list[Speed]:
    """Job seconds of each case measured on both, steps and meshes, as a ratio to contabo-1."""
    reference = {step_key(r): r for r in baseline.steps}
    found: list[Speed] = []
    for row in host.steps:
        key = step_key(row)
        if key in reference:
            r = ratio(reference[key]["jobSeconds"], row["jobSeconds"])
            if r is not None:
                found.append(
                    Speed(
                        step_name(key),
                        row["solver"],
                        row["elements"],
                        reference[key]["jobSeconds"],
                        row["jobSeconds"],
                        r,
                    )
                )
    meshes = {(r["targetElements"], r["order"]): r for r in baseline.mesh}
    for row in host.mesh:
        key = (row["targetElements"], row["order"])
        if key in meshes:
            r = ratio(meshes[key]["meshSeconds"], row["meshSeconds"])
            if r is not None:
                found.append(
                    Speed(
                        f"mesh {key[0]}:{key[1]}",
                        "mesh",
                        row["elements"],
                        meshes[key]["meshSeconds"],
                        row["meshSeconds"],
                        r,
                    )
                )
    return found


def pastix_median(rows: Iterable[Speed]) -> float | None:
    return median([s.ratio for s in rows if s.solver == "pastix" and s.case.startswith("static")])


# ---------------------------------------------------------------------------------------------
# Pairs, variance, thin


def pair_slowdown(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """Seconds together over seconds alone (1.0 = no slowdown), per pairing."""

    def wall(case: str, roles: tuple[str, ...]) -> float | None:
        return median([r["wallSeconds"] for r in rows if r["case"] == case and r["role"] in roles])

    alone = wall("alone", ("solve", "solve-a"))
    mesh_alone = wall("mesh-alone", ("mesh",))
    return {
        "two solves at once": ratio(wall("two", ("solve-a", "solve-b")), alone),
        "solve beside a mesh job": ratio(wall("solve-mesh", ("solve-a",)), alone),
        "mesh job beside a solve": ratio(wall("solve-mesh", ("mesh",)), mesh_alone),
    }


@dataclass
class Spread:
    count: int
    median: float
    p90: float
    largest: float
    steal_median: float | None
    steal_largest: float | None

    @property
    def p90_over_median(self) -> float:
        return self.p90 / self.median


def spread(rows: list[dict[str, Any]]) -> Spread | None:
    walls = [float(r["wallSeconds"]) for r in rows]
    if not walls:
        return None
    steals = [float(r["stealShare"]) for r in rows if r.get("stealShare") is not None]
    return Spread(
        len(walls),
        median(walls),  # type: ignore[arg-type]
        percentile(walls, 0.9),  # type: ignore[arg-type]
        max(walls),
        median(steals),
        max(steals) if steals else None,
    )


@dataclass
class ThinMesh:
    size_mm: float
    pastix: dict[str, Any] | None
    iterative: dict[str, Any] | None


def thin_meshes(rows: list[dict[str, Any]]) -> list[ThinMesh]:
    """Each thin mesh's latest PaStiX and iterative Cholesky solve."""
    sizes = sorted({r["sizeMetres"] for r in rows if r.get("kind") == "solve"}, reverse=True)

    def latest(size: float, solver: str) -> dict[str, Any] | None:
        found = [
            r
            for r in rows
            if r.get("kind") == "solve" and r["solver"] == solver and r["sizeMetres"] == size
        ]
        return found[-1] if found else None

    return [
        ThinMesh(round(s * 1000, 3), latest(s, "pastix"), latest(s, "iterative_cholesky"))
        for s in sizes
    ]


def thin_verdict(mesh: ThinMesh) -> tuple[bool | None, str]:
    """Whether iterative Cholesky converged, agreed with PaStiX within 1 percent on the largest
    von Mises stress and was not slower, on one mesh; None when there is nothing to compare."""
    p, i = mesh.pastix, mesh.iterative
    if not p or p.get("status") != "ok" or not i:
        return None, "no PaStiX answer and iterative Cholesky run to compare"
    if i.get("status") != "ok" or not i.get("converged"):
        return False, f"iterative Cholesky ended {i.get('status')}"
    diff = relative(i.get("largestVonMisesPascals"), p.get("largestVonMisesPascals"))
    if diff is None or diff > THIN_VON_MISES:
        return False, f"von Mises {fmt_pct(diff)} from PaStiX"
    if i["solverSeconds"] > p["solverSeconds"]:
        return False, f"{i['solverSeconds']:.0f} s against PaStiX's {p['solverSeconds']:.0f} s"
    return True, f"von Mises {fmt_pct(diff)} from PaStiX, {i['solverSeconds']:.0f} s"


# ---------------------------------------------------------------------------------------------
# Thresholds


@dataclass
class Threshold:
    name: str
    met: bool | None
    detail: str


def met_text(met: bool | None) -> str:
    return {True: "met", False: "not met", None: "no data"}[met]


def thresholds(
    baseline: Host, hosts: list[Host], coldstart: dict[str, Any] | None
) -> list[Threshold]:
    boats = [h for h in hosts if h.boat]
    found: list[Threshold] = []

    speeds = [s for h in boats for s in speed_rows(baseline, h)]
    m = pastix_median(speeds)
    found.append(
        Threshold(
            f"PaStiX cases run at least {PASTIX_SPEEDUP} times faster than on contabo-1 "
            "(median of ratios)",
            None if m is None else m >= PASTIX_SPEEDUP,
            "no PaStiX case measured on boat.dev" if m is None else f"median {m:.2f} times",
        )
    )

    spreads = [(h.label, spread(h.variance)) for h in boats]
    spreads = [(label, s) for label, s in spreads if s]
    if spreads:
        worst = max(spreads, key=lambda item: item[1].p90_over_median)
        ok = all(s.p90_over_median <= VARIANCE_P90_OVER_MEDIAN for _, s in spreads)
        detail = "; ".join(f"{label} {s.p90_over_median:.2f}" for label, s in spreads)
        found.append(
            Threshold(
                f"On boat.dev the variance profile's 90th percentile is at most "
                f"{VARIANCE_P90_OVER_MEDIAN} times its median",
                ok,
                f"90th percentile over median: {detail} (worst {worst[0]})",
            )
        )
    else:
        found.append(
            Threshold(
                f"On boat.dev the variance profile's 90th percentile is at most "
                f"{VARIANCE_P90_OVER_MEDIAN} times its median",
                None,
                "no variance rows from boat.dev",
            )
        )

    creates = [
        float(c["createToContainerSeconds"])
        for c in (coldstart or {}).get("creates", [])
        if c.get("createToContainerSeconds") is not None
    ]
    if creates:
        med, p90 = median(creates), percentile(creates, 0.9)
        found.append(
            Threshold(
                f"Create to first container process: median at most {CREATE_MEDIAN_S:.0f} s, "
                f"90th percentile at most {CREATE_P90_S:.0f} s",
                med <= CREATE_MEDIAN_S and p90 <= CREATE_P90_S,  # type: ignore[operator]
                f"median {med:.1f} s, 90th percentile {p90:.1f} s over {len(creates)} creates",
            )
        )
    else:
        found.append(
            Threshold(
                f"Create to first container process: median at most {CREATE_MEDIAN_S:.0f} s, "
                f"90th percentile at most {CREATE_P90_S:.0f} s",
                None,
                "no cold-start data",
            )
        )

    quick = [
        r
        for r in (coldstart or {}).get("resumes", [])
        if r.get("delaySeconds") == 60 and r.get("startCounted") is not None
    ]
    need, of = RESUME_KEPT_OF
    kept = sum(1 for r in quick if r["startCounted"] is False)
    found.append(
        Threshold(
            f"A resume one minute after a stop keeps the start count unchanged in at least "
            f"{need} of {of} tries",
            None if len(quick) < of else kept >= need,
            "no resume data" if not quick else f"unchanged in {kept} of {len(quick)} tries",
        )
    )

    meshes = [(h.label, m) for h in hosts for m in thin_meshes(h.thin)]
    verdicts = [(label, m, thin_verdict(m)) for label, m in meshes]
    judged = [v for v in verdicts if v[2][0] is not None]
    sizes = {m.size_mm for _, m, v in verdicts if v[0] is not None}
    if not judged:
        thin_met: bool | None = None
        detail = "no thin mesh with both a PaStiX and an iterative Cholesky solve"
    else:
        thin_met = all(v[0] for _, _, v in judged) and len(sizes) >= 2
        parts = [f"{label} {m.size_mm:g} mm: {v[1]}" for label, m, v in judged]
        if len(sizes) < 2:
            parts.append("only one mesh size judged")
        detail = "; ".join(parts)
        if not thin_met:
            detail += f". So: {ROUTE_TO_PASTIX}"
    found.append(
        Threshold(
            "On both thin meshes iterative Cholesky converges, agrees with PaStiX within "
            "1 percent on the largest von Mises stress, and is not slower than PaStiX",
            thin_met,
            detail,
        )
    )
    return found


# ---------------------------------------------------------------------------------------------
# Writing


def fmt(value: float | None, digits: int = 2) -> str:
    return "" if value is None else f"{value:,.{digits}f}"


def yes_no(value: bool | None) -> str:
    return "" if value is None else ("yes" if value else "no")


def fmt_pct(value: float | None) -> str:
    return "" if value is None else f"{100 * value:.3f} %"


def fmt_gib(value: float | None) -> str:
    return "" if value is None else f"{value / GIB:.2f}"


def shown(folder: Path) -> str:
    """A folder relative to the repository when it is inside it, so reports do not name a
    machine's own paths."""
    try:
        return folder.resolve().relative_to(REPOSITORY).as_posix()
    except ValueError:
        return folder.name


def table(header: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


def report(baseline: Host, hosts: list[Host], coldstart: dict[str, Any] | None) -> str:
    out = [
        "# boat.dev trial report",
        "",
        "Written by `worker/benchmarks/solver/compare.py` from the contabo-1 baseline (2026-10-24,"
        " ADR-132) and the results folders below; how they were measured is in"
        " `docs/BOAT-TRIAL.md`. Times are seconds; a ratio above 1 is faster than contabo-1.",
        "",
        "## Hosts",
        "",
    ]
    out += table(
        ("Host", "boat.dev", "CPU", "Profiles", "Image", "Last run", "Folder"),
        [
            (
                h.label,
                "yes" if h.boat else "no",
                h.info.get("cpu", ""),
                h.info.get("profile", ""),
                h.info.get("image", ""),
                h.info.get("date", ""),
                f"`{shown(h.folder)}`",
            )
            for h in [baseline, *hosts]
        ],
    )

    out += ["", "## Speed against contabo-1", ""]
    any_speed = False
    for h in hosts:
        rows = speed_rows(baseline, h)
        if not rows:
            continue
        any_speed = True
        out += [f"### {h.label}", ""]
        out += table(
            ("Case", "Elements", "contabo-1 s", f"{h.label} s", "Ratio"),
            [
                (s.case, f"{s.elements:,}", fmt(s.baseline_s), fmt(s.measured_s), fmt(s.ratio))
                for s in rows
            ],
        )
        m = pastix_median(rows)
        out += ["", f"Median ratio of the static PaStiX cases: {fmt(m)}.", ""]
    if not any_speed:
        out += ["No case was measured on both hosts.", ""]
    not_ok = [(h.label, c) for h in hosts for c in h.cases if c.get("outcome") != "ok"]
    if not_ok:
        out += ["Cases that did not end ok (cases.tsv):", ""]
        out += table(
            ("Host", "Profile", "Case", "Outcome", "Seconds", "Started"),
            [
                (
                    label,
                    c.get("profile"),
                    c.get("case"),
                    c.get("outcome"),
                    c.get("seconds"),
                    c.get("startedAt"),
                )
                for label, c in not_ok
            ],
        )
        out += [""]

    out += ["## Thread scaling (PaStiX)", ""]
    thread_rows = []
    for h in [baseline, *hosts]:
        by_target: dict[int, dict[int, float]] = {}
        for r in h.threads:
            if r.get("status") == "ok":
                by_target.setdefault(r["targetElements"], {})[r["threads"]] = r["wallSeconds"]
        for target, walls in sorted(by_target.items()):
            one = walls.get(1)
            for n, wall in sorted(walls.items()):
                thread_rows.append((h.label, f"{target:,}", n, fmt(wall), fmt(ratio(one, wall))))
    out += (
        table(("Host", "Target", "Threads", "Wall s", "Speed-up over 1 thread"), thread_rows)
        if thread_rows
        else ["No thread rows."]
    )

    out += ["", "## Running together (pair profile)", ""]
    pair_rows = []
    for h in hosts:
        if not h.pair:
            continue
        for name, value in pair_slowdown(h.pair).items():
            pair_rows.append((h.label, name, fmt(value)))
    out += (
        table(("Host", "Pairing", "Seconds together / alone"), pair_rows)
        if pair_rows
        else ["No pair rows."]
    )

    out += ["", "## Variance (one PaStiX solve repeated)", ""]
    var_rows, band_rows = [], []
    for h in hosts:
        s = spread(h.variance)
        if not s:
            continue
        sessions = len({r.get("session") for r in h.variance})
        targets = sorted({f"{r['targetElements']}:{r['order']}" for r in h.variance})
        var_rows.append(
            (
                h.label,
                ", ".join(targets),
                s.count,
                sessions,
                fmt(s.median),
                fmt(s.p90),
                fmt(s.largest),
                fmt(s.p90_over_median),
                fmt_pct(s.steal_median),
                fmt_pct(s.steal_largest),
            )
        )
        bands: dict[str, list[dict[str, Any]]] = {}
        for r in h.variance:
            bands.setdefault(hour_band(int(r["hourUtc"])), []).append(r)
        for band, rows in sorted(bands.items()):
            b = spread(rows)
            if b:
                band_rows.append(
                    (h.label, band, b.count, fmt(b.median), fmt(b.largest), fmt_pct(b.steal_median))
                )
    if var_rows:
        out += table(
            (
                "Host",
                "Mesh",
                "Rows",
                "Sessions",
                "Median s",
                "90th percentile s",
                "Largest s",
                "90th / median",
                "Steal, median",
                "Steal, largest",
            ),
            var_rows,
        )
        out += ["", "By time of day (UTC):", ""]
        out += table(("Host", "Hours", "Rows", "Median s", "Largest s", "Steal, median"), band_rows)
    else:
        out += ["No variance rows."]

    out += ["", "## Cold start (boat CLI, from a laptop)", ""]
    creates = (coldstart or {}).get("creates", [])
    if creates:
        cs_rows = []
        for size in sorted({c["size"] for c in creates}):
            for key, name in (
                ("createToReadySeconds", "create to ready"),
                ("readyToDockerSeconds", "ready to `docker info`"),
                ("dockerToContainerSeconds", "`docker info` to first container process"),
                ("createToContainerSeconds", "create to first container process"),
            ):
                values = [
                    float(c[key]) for c in creates if c["size"] == size and c.get(key) is not None
                ]
                cs_rows.append(
                    (
                        size,
                        name,
                        len(values),
                        fmt(median(values), 1),
                        fmt(percentile(values, 0.9), 1),
                    )
                )
        out += table(("Size", "Step", "Tries", "Median s", "90th percentile s"), cs_rows)
    else:
        out += ["No cold-start data."]
    resumes = (coldstart or {}).get("resumes", [])
    if resumes:
        out += [""]
        out += table(
            (
                "Size",
                "Resumed after s",
                "Try",
                "To ready s",
                "Same machine",
                "Address changed",
                "Start counted",
            ),
            [
                (
                    r.get("size"),
                    r.get("delaySeconds"),
                    r.get("try"),
                    fmt(r.get("resumeToReadySeconds"), 1),
                    yes_no(r.get("machineKept")),
                    yes_no(r.get("addressChanged")),
                    yes_no(r.get("startCounted")),
                )
                for r in resumes
            ],
        )

    out += ["", "## Thin-walled cylinder", ""]
    thin_rows = []
    for h in hosts:
        for r in h.thin:
            if r.get("kind") != "solve":
                continue
            thin_rows.append(
                (
                    h.label,
                    f"{r['sizeMetres'] * 1000:g}",
                    f"{r['elements']:,}",
                    r["solver"],
                    r["status"],
                    fmt(r.get("jobSeconds")),
                    fmt(r.get("solverSeconds")),
                    fmt(r.get("timeLimitSeconds"), 0),
                    fmt_gib(r.get("containerPeakMemoryBytes") or r.get("peakMemoryBytes")),
                    r.get("iterations") if r.get("iterations") is not None else "",
                    "yes" if r.get("converged") else "no",
                    fmt(
                        r.get("largestDisplacementMetres") and r["largestDisplacementMetres"] * 1e3,
                        4,
                    ),
                    fmt(r.get("largestVonMisesPascals") and r["largestVonMisesPascals"] / 1e6, 2),
                    fmt_pct(r.get("vonMisesDifferenceToPastix")),
                    fmt_pct(r.get("displacementDifferenceToPastix")),
                )
            )
    out += (
        table(
            (
                "Host",
                "Size mm",
                "Elements",
                "Solver",
                "Status",
                "Job s",
                "Solver s",
                "Limit s",
                "Peak GiB",
                "Iterations",
                "Converged",
                "Largest u mm",
                "Largest von Mises MPa",
                "von Mises to PaStiX",
                "u to PaStiX",
            ),
            thin_rows,
        )
        if thin_rows
        else ["No thin rows."]
    )

    out += [
        "",
        "## Proposed thresholds",
        "",
        "Proposals from the assessment of 2026-12-01, tested on the data above. They are not "
        "decisions.",
        "",
    ]
    out += table(
        ("Proposal", "Result", "Detail"),
        [(t.name, met_text(t.met), t.detail) for t in thresholds(baseline, hosts, coldstart)],
    )
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", type=Path, default=HERE)
    parser.add_argument("--results", type=Path, nargs="*", default=[])
    parser.add_argument("--coldstart", type=Path)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    baseline = read_baseline(args.baseline)
    hosts = [read_host(folder) for folder in args.results]
    coldstart = json.loads(args.coldstart.read_text()) if args.coldstart else None
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report(baseline, hosts, coldstart))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
