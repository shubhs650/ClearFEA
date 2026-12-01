# boat.dev trial report

Written by `worker/benchmarks/solver/compare.py` from the contabo-1 baseline (2026-10-24, ADR-132) and the results folders below; how they were measured is in `docs/BOAT-TRIAL.md`. Times are seconds; a ratio above 1 is faster than contabo-1.

## Hosts

| Host | boat.dev | CPU | Profiles | Image | Last run | Folder |
| --- | --- | --- | --- | --- | --- | --- |
| contabo-1 (baseline) | no | AMD EPYC Processor (with IBPB) |  | src-c503e092e2b0df14b331 (sha256:dd8e6beb2d4fef5863bd69bfda104808f062714c48bd4590dd27622aadac2903) | 2026-10-24T06:31:28Z | `worker/benchmarks/solver` |
| claude-sandbox | no | Intel(R) Xeon(R) Processor @ 2.10GHz | smoke | clearfea-worker:latest 064ca94575ef (sha256:064ca94575efdefb870af716551b8214c4d4d79f213a7bb713e688904f542840) | 2026-12-01T11:24:47Z | `worker/benchmarks/solver/boat-trial/example/claude-sandbox/results` |

## Speed against contabo-1

### claude-sandbox

| Case | Elements | contabo-1 s | claude-sandbox s | Ratio |
| --- | --- | --- | --- | --- |
| static iterative_cholesky 3000:2 | 3,356 | 2.26 | 0.98 | 2.31 |
| static pastix 3000:2 | 3,356 | 2.08 | 1.04 | 2.00 |
| modal 10 modes 3000:2 | 3,356 | 4.89 | 2.70 | 1.81 |
| mesh 100000:1 | 97,439 | 6.58 | 3.19 | 2.06 |

Median ratio of the static PaStiX cases: 2.00.

## Thread scaling (PaStiX)

| Host | Target | Threads | Wall s | Speed-up over 1 thread |
| --- | --- | --- | --- | --- |
| contabo-1 (baseline) | 100,000 | 1 | 183.36 | 1.00 |
| contabo-1 (baseline) | 100,000 | 2 | 154.85 | 1.18 |
| contabo-1 (baseline) | 100,000 | 4 | 216.72 | 0.85 |
| contabo-1 (baseline) | 100,000 | 6 | 413.28 | 0.44 |
| contabo-1 (baseline) | 150,000 | 1 | 360.81 | 1.00 |
| contabo-1 (baseline) | 150,000 | 2 | 287.93 | 1.25 |
| contabo-1 (baseline) | 150,000 | 4 | 348.76 | 1.03 |
| contabo-1 (baseline) | 150,000 | 6 | 543.58 | 0.66 |
| claude-sandbox | 12,000 | 1 | 3.83 | 1.00 |
| claude-sandbox | 12,000 | 2 | 3.84 | 1.00 |

## Running together (pair profile)

| Host | Pairing | Seconds together / alone |
| --- | --- | --- |
| claude-sandbox | two solves at once | 0.91 |
| claude-sandbox | solve beside a mesh job | 1.16 |
| claude-sandbox | mesh job beside a solve | 1.18 |

## Variance (one PaStiX solve repeated)

| Host | Mesh | Rows | Sessions | Median s | 90th percentile s | Largest s | 90th / median | Steal, median | Steal, largest |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude-sandbox | 3000:2 | 2 | 1 | 0.87 | 0.95 | 0.97 | 1.09 | 0.000 % | 0.000 % |

By time of day (UTC):

| Host | Hours | Rows | Median s | Largest s | Steal, median |
| --- | --- | --- | --- | --- | --- |
| claude-sandbox | 06-12 UTC | 2 | 0.87 | 0.97 | 0.000 % |

## Cold start (boat CLI, from a laptop)

No cold-start data.

## Thin-walled cylinder

| Host | Size mm | Elements | Solver | Status | Job s | Solver s | Limit s | Peak GiB | Iterations | Converged | Largest u mm | Largest von Mises MPa | von Mises to PaStiX | u to PaStiX |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| claude-sandbox | 40 | 60,491 | pastix | ok | 20.63 | 19.70 |  | 2.44 |  | yes | 0.6837 | 187.27 | 0.000 % | 0.000 % |
| claude-sandbox | 40 | 60,491 | iterative_cholesky | time_limit | 15.86 | 15.15 | 15 | 0.41 |  | no |  |  |  |  |

## Proposed thresholds

Proposals from the assessment of 2026-12-01, tested on the data above. They are not decisions.

| Proposal | Result | Detail |
| --- | --- | --- |
| PaStiX cases run at least 1.5 times faster than on contabo-1 (median of ratios) | no data | no PaStiX case measured on boat.dev |
| On boat.dev the variance profile's 90th percentile is at most 1.3 times its median | no data | no variance rows from boat.dev |
| Create to first container process: median at most 20 s, 90th percentile at most 45 s | no data | no cold-start data |
| A resume one minute after a stop keeps the start count unchanged in at least 2 of 3 tries | no data | no resume data |
| On both thin meshes iterative Cholesky converges, agrees with PaStiX within 1 percent on the largest von Mises stress, and is not slower than PaStiX | not met | claude-sandbox 40 mm: iterative Cholesky ended time_limit; only one mesh size judged. So: route thin-walled parts to PaStiX |
