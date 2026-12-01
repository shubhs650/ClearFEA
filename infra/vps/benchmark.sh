#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# The VPS benchmark (M12.6): runs the job-step benchmark (worker/benchmarks/solver/steps.py), the
# light lane's mesh benchmark (mesh.py) and PaStiX's thread scaling (bench.py) on the solver VPS,
# each case in a container from the image the manager runs, pinned and limited like the lane it
# measures (the lane settings of /etc/clearfea/manager.env). The results are fitted on a
# development machine (fit.py), not here.
#
# Run as root from a copy of the whole repository on the VPS (docs/DEPLOYMENT.md section 4.3):
#
#   bash infra/vps/benchmark.sh start    start it in the background (the unit clearfea-benchmark);
#                                        logging out does not stop it
#   bash infra/vps/benchmark.sh status   how far it is, and the last lines of its log
#   bash infra/vps/benchmark.sh stop     stop it; start again goes on after the last finished case
#   bash infra/vps/benchmark.sh run      run it in this terminal (what the unit runs)
#
# Everything goes to /var/lib/clearfea-benchmark (CLEARFEA_BENCHMARK_DIR); the results are the
# JSON files in its results folder. Nothing here changes the manager, its settings or its image.
set -euo pipefail

UNIT=clearfea-benchmark
SCRIPT=$(readlink -f "${BASH_SOURCE[0]}")
SRC=$(cd "$(dirname "$SCRIPT")/../.." && pwd)
OUT=${CLEARFEA_BENCHMARK_DIR:-/var/lib/clearfea-benchmark}
ENV_FILE=${CLEARFEA_ENV_FILE:-/etc/clearfea/manager.env}
IMAGE_TAG=clearfea-benchmark:image

# What is measured, in order, one case per line: the light lane's meshes first (an hour or so),
# PaStiX on 1 to 6 threads, then each solver's linear static meshes, then SPOOLES's modal ones,
# which take longest. The meshes are the committed set of steps.json (ADR-063, ADR-072) and a
# mesh above each direct solver's 16 GiB limit, so the solve lane's limits are not extrapolated.
DEFAULT_CASES=$(cat <<'EOF'
mesh 100000:1
mesh 250000:1
mesh 500000:1
mesh 1000000:1
mesh 2000000:1
mesh 100000:2
mesh 250000:2
mesh 500000:2
mesh 1000000:2
mesh 2000000:2
threads 1
threads 2
threads 4
threads 6
static pastix 3000:2 12000:2 25000:2 50000:2 100000:2 150000:2 170000:2
static pastix 25000:1 100000:1 200000:1 400000:1 800000:1 1000000:1 1200000:1
static spooles 3000:2 12000:2 25000:2 50000:2 100000:2 150000:2 170000:2 190000:2
static spooles 25000:1 100000:1 200000:1 400000:1 500000:1
static iterative_cholesky 3000:2 25000:2 100000:2 250000:2 500000:2
static iterative_cholesky 25000:1 100000:1 400000:1 500000:1
static iterative_scaling 3000:2 25000:2 100000:2 250000:2 500000:2
static iterative_scaling 25000:1 100000:1 400000:1 500000:1
modal 1 3000:2 12000:2 25000:2 50000:2 100000:2 150000:2
modal 1 25000:1 100000:1 200000:1 400000:1 500000:1
modal 10 3000:2 12000:2 25000:2
modal 50 25000:2
modal 100 3000:2 12000:2 25000:2 50000:2 100000:2 150000:2
modal 100 25000:1 100000:1 200000:1 400000:1 500000:1
EOF
)
# A shorter list for a trial, in the same format (CLEARFEA_BENCHMARK_CASES='mesh 100000:1').
CASES=${CLEARFEA_BENCHMARK_CASES:-$DEFAULT_CASES}

die() {
  echo "benchmark: $*" >&2
  exit 1
}

setting() {
  # A NAME=value line of the manager's environment file, or the default.
  local value
  value=$(sed -n "s/^$1=//p" "$ENV_FILE" 2>/dev/null | tail -n 1 | tr -d '[:space:]')
  echo "${value:-$2}"
}

# Each case as one "kind arguments target:order" line, so a finished one can be skipped.
expanded_cases() {
  local kind rest case
  while read -r kind rest; do
    case $kind in
      mesh | threads) echo "$kind $rest" ;;
      static | modal)
        read -r -a words <<<"$rest"
        for case in "${words[@]:1}"; do echo "$kind ${words[0]} $case"; done
        ;;
    esac
  done <<<"$CASES"
}

wait_for_jobs() {
  # A job container of the manager would share the CPUs and memory being measured.
  local said=
  while [ -n "$(docker ps -q --filter label=clearfea.manager.host)" ]; do
    [ -n "$said" ] || echo "benchmark: a job is running on this host; waiting for it to end"
    said=1
    sleep 30
  done
}

run_case() {
  local kind=$1 cpus memory
  shift
  local -a command
  case $kind in
    mesh)
      # On the light lane's CPU, but with the solve lane's memory as room, so a mesh that
      # needs more than the light lane has shows how much it needs instead of being killed.
      cpus=$LIGHT_CPUSET memory=$SOLVE_MEMORY
      command=(benchmarks/solver/mesh.py --out /out/work --results /out/results/mesh.json "$1")
      ;;
    threads)
      cpus=$SOLVE_CPUSET memory=$SOLVE_MEMORY
      command=(benchmarks/solver/bench.py --out /out/threads --results /out/results/threads.json
        --build "image-$TAG" --solvers PASTIX --threads "$1" --targets 100000 150000)
      ;;
    static)
      cpus=$SOLVE_CPUSET memory=$SOLVE_MEMORY
      command=(benchmarks/solver/steps.py --out /out/work --results /out/results/steps.json
        --solver "$1" "$2")
      ;;
    modal)
      cpus=$SOLVE_CPUSET memory=$SOLVE_MEMORY
      command=(benchmarks/solver/steps.py --out /out/work --results /out/results/steps.json
        --solver spooles --analysis modal --modes "$1" "$2")
      ;;
    *) die "unknown case kind $kind" ;;
  esac
  docker run --rm --name "$UNIT-case" --network none \
    --cpuset-cpus "$cpus" --memory "$memory" --memory-swap "$memory" \
    --volume "$SRC/worker/benchmarks:/opt/worker/benchmarks:ro" --volume "$OUT:/out" \
    --workdir /opt/worker --entrypoint python \
    "$IMAGE_TAG" "${command[@]}"
}

run() {
  [ "$(id -u)" = 0 ] || die "run this as root"
  [ -f "$SRC/worker/benchmarks/solver/steps.py" ] || die "no repository copy around $SCRIPT"
  docker image inspect clearfea-worker:current >/dev/null 2>&1 ||
    die "clearfea-worker:current is not loaded; run systemctl start clearfea-image-update first"
  SOLVE_CPUSET=$(setting CLEARFEA_SOLVE_CPUSET 0-5)
  SOLVE_MEMORY=$(setting CLEARFEA_SOLVE_MEMORY 17g)
  LIGHT_CPUSET=$(setting CLEARFEA_LIGHT_CPUSET 6)
  mkdir -p "$OUT"
  # The first run fixes the image every case runs, under a tag of its own, so the image updater
  # neither changes it nor removes it in the middle.
  if ! docker image inspect "$IMAGE_TAG" >/dev/null 2>&1; then
    docker tag clearfea-worker:current "$IMAGE_TAG"
  fi
  # The image's source tag (src-...), as the updater loaded it, or else its short id.
  local id
  id=$(docker image inspect -f '{{.Id}}' "$IMAGE_TAG")
  TAG=$(docker image ls --no-trunc clearfea-worker --format '{{.Tag}} {{.ID}}' |
    awk -v id="$id" '$2 == id && $1 ~ /^src-/ { print $1; exit }')
  [ -n "$TAG" ] || TAG=$(echo "$id" | cut -c 8-19)
  # The job containers' user (uid 10001) writes the work and the results.
  install -d -o 10001 -g 10001 "$OUT/work" "$OUT/threads" "$OUT/results"
  touch "$OUT/done"
  {
    echo "date: $(date -u +%FT%TZ)"
    echo "image: $TAG ($id)"
    echo "solve lane: CPUs $SOLVE_CPUSET, $SOLVE_MEMORY; light lane: CPU $LIGHT_CPUSET"
    grep -E '^(PRETTY_NAME)=' /etc/os-release
    uname -r
    nproc
    free -b
    lscpu
  } >"$OUT/results/host.txt"

  local total done=0 failed=0 line
  total=$(expanded_cases | wc -l)
  echo "benchmark: $total cases, image $TAG, solve lane CPUs $SOLVE_CPUSET with $SOLVE_MEMORY"
  while read -r line; do
    if grep -qxF "$line" "$OUT/done"; then
      done=$((done + 1))
      continue
    fi
    wait_for_jobs
    echo "benchmark: [$((done + failed + 1))/$total] $line ($(date -u +%H:%M) UTC)"
    # shellcheck disable=SC2086  # the case's words are its arguments
    if run_case $line; then
      echo "$line" >>"$OUT/done"
      done=$((done + 1))
    else
      echo "benchmark: FAILED $line (exit $?); going on with the next case"
      failed=$((failed + 1))
    fi
  done < <(expanded_cases)
  echo "benchmark: finished, $done of $total cases done, $failed failed ($(date -u +%H:%M) UTC)"
  if [ "$failed" = 0 ]; then
    rm -rf "$OUT/work" "$OUT/threads"
    docker image rm "$IMAGE_TAG" >/dev/null 2>&1 || true
  fi
  echo "benchmark: the results are in $OUT/results"
}

# ---------------------------------------------------------------------------------------------
# Profiles (the boat.dev trial, 2026-12-01; docs/BOAT-TRIAL.md). With --profile the script runs
# on any Ubuntu host with Docker, as root (sudo on a boat.dev sandbox), and needs no manager.env:
#
#   sudo bash infra/vps/benchmark.sh start|run|status|stop --profile NAME[,NAME...] --out DIR
#       [--image IMAGE] [--label HOST] [--cpus CPUSET] [--memory LIMIT] [--second-cpu CPU]
#
# (or the same as environment: CLEARFEA_BENCHMARK_PROFILE, CLEARFEA_BENCHMARK_DIR,
# CLEARFEA_BENCHMARK_IMAGE, CLEARFEA_BENCHMARK_LABEL, CLEARFEA_BENCHMARK_CPUS,
# CLEARFEA_BENCHMARK_MEMORY, CLEARFEA_BENCHMARK_SECOND_CPU). A profile is a case list with a
# CPU set and a memory limit; the options override them. Every case runs in its own container
# from IMAGE (default clearfea-worker:current, frozen under a tag of its own while the run lasts),
# pinned to the CPU set and held to the memory limit, with no swap. Results go to DIR/results:
# steps.json, mesh.json and threads.json as the default run writes them, and variance.json,
# pair.json and thin.json (rows appended, each with the host's label), plus cases.tsv, one line
# per case with how it ended (ok, failed, out_of_memory) and its seconds. A finished case is
# skipped when the run is started again, so a stopped run goes on where it stopped; the variance
# profile starts a new session (six more rows) each time its last session has finished.

PROFILE=${CLEARFEA_BENCHMARK_PROFILE:-}
P_IMAGE=${CLEARFEA_BENCHMARK_IMAGE:-clearfea-worker:current}
P_LABEL=${CLEARFEA_BENCHMARK_LABEL:-}
P_CPUS=${CLEARFEA_BENCHMARK_CPUS:-}
P_MEMORY=${CLEARFEA_BENCHMARK_MEMORY:-}
P_SECOND=${CLEARFEA_BENCHMARK_SECOND_CPU:-}
P_OUT=${CLEARFEA_BENCHMARK_DIR:-/var/lib/clearfea-benchmark-trial}
P_TAG=clearfea-benchmark:trial

# The profiles: "cpus memory second-cpu" on the first line, then one case per line.
#   static SOLVER TARGET:ORDER...   steps.py, as in the default run (one line per target)
#   modal MODES TARGET:ORDER...     steps.py, a SPOOLES modal run
#   mesh TARGET:ORDER               mesh.py, the mesh job's mesher
#   threads N TARGET                bench.py, PaStiX on N threads at one target
#   variance TARGET:ORDER COUNT     trial.py, the same PaStiX solve COUNT times in a row
#   pair SOLVE MESH                 trial.py, the solve alone, two at once on two CPUs, the mesh
#                                   job alone and the solve beside the mesh job
#   thin-mesh SIZE_MM               thin.py, the thin-walled cylinder meshed at a size
#   thin SIZE_MM SOLVER [LIMIT_S]   thin.py, solved with a solver (iterative: at most ten times
#                                   PaStiX's time on the same mesh, or LIMIT_S)
profile_cases() {
  case $1 in
    smoke)
      # The smallest of each kind, about two minutes in all, to check the kit.
      cat <<'CASES'
0 3g 1
static pastix 3000:2
static iterative_cholesky 3000:2
modal 10 3000:2
mesh 100000:1
threads 1 12000
threads 2 12000
variance 3000:2 2
pair 3000:2 100000:1
thin-mesh 40
thin 40 pastix
thin 40 iterative_cholesky 15
CASES
      ;;
    speed)
      # A default VM (4 vCPU, 8 GB): one CPU and 7 GB. The last case needs about 6.9 GiB.
      cat <<'CASES'
0 7g 1
static pastix 12000:2 25000:2 50000:2 100000:1 400000:1
static iterative_cholesky 25000:2 100000:2 250000:2
mesh 100000:2
mesh 500000:2
modal 10 12000:2 25000:2
static pastix 100000:2
CASES
      ;;
    threads)
      cat <<'CASES'
0-3 7g 1
threads 1 50000
threads 2 50000
threads 4 50000
CASES
      ;;
    pair)
      # Two containers of 1.8 GB each fit a small VM (2 vCPU, 4 GB) as well as a default one.
      cat <<'CASES'
0 1800m 1
pair 25000:2 250000:2
CASES
      ;;
    variance)
      cat <<'CASES'
0 3g 1
variance 25000:2 6
CASES
      ;;
    thin-coarse)
      # The 40 mm mesh (about 60,000 elements; PaStiX about 2.4 GiB): fits a default VM.
      cat <<'CASES'
0 7g 1
thin-mesh 40
thin 40 pastix
thin 40 iterative_cholesky
thin 40 spooles
CASES
      ;;
    thin)
      # Both meshes; the 20 mm one (about 229,000 elements) needs about 10 GiB for PaStiX, so
      # run this where a container may have 12 GB or more (contabo-1: --memory 17g).
      cat <<'CASES'
0 7g 1
thin-mesh 40
thin 40 pastix
thin 40 iterative_cholesky
thin 40 spooles
thin-mesh 20
thin 20 pastix
thin 20 iterative_cholesky
CASES
      ;;
    *) return 1 ;;
  esac
}

# The profile's cases, one "kind arguments" line each, so a finished one can be skipped.
profile_expanded() {
  local kind rest case i
  profile_cases "$PROFILE" | tail -n +2 | while read -r kind rest; do
    read -r -a words <<<"$rest"
    case $kind in
      static | modal)
        for case in "${words[@]:1}"; do echo "$kind ${words[0]} $case"; done
        ;;
      variance)
        for ((i = 1; i <= words[1]; i++)); do echo "variance ${words[0]} $i"; done
        ;;
      pair)
        for case in alone two mesh-alone solve-mesh; do echo "pair $case $rest"; done
        ;;
      *) echo "$kind $rest" ;;
    esac
  done
}

# Runs one container of a case and says how it ended on standard output: ok, failed or
# out_of_memory. Everything else it prints goes to standard error (the log).
container() {
  local name=$1 cpus=$2 memory=$3 code oom
  shift 3
  docker rm --force "$name" >/dev/null 2>&1 || true
  docker run --name "$name" --label clearfea.benchmark=trial --network none \
    --cpuset-cpus "$cpus" --memory "$memory" --memory-swap "$memory" \
    --volume "$SRC/worker/benchmarks:/opt/worker/benchmarks:ro" --volume "$P_OUT:/out" \
    --workdir /opt/worker --entrypoint python \
    "$P_TAG" "$@" >&2 && code=0 || code=$?
  oom=$(docker inspect -f '{{.State.OOMKilled}}' "$name" 2>/dev/null || echo false)
  docker rm --force "$name" >/dev/null 2>&1 || true
  if [ "$oom" = true ]; then
    echo out_of_memory
  elif [ "$code" = 0 ]; then
    echo ok
  else
    echo failed
  fi
}

# The worse of two outcomes, for a case of two containers.
worse() {
  if [ "$1" = out_of_memory ] || [ "$2" = out_of_memory ]; then
    echo out_of_memory
  elif [ "$1" = failed ] || [ "$2" = failed ]; then
    echo failed
  else
    echo ok
  fi
}

# Runs a case line; prints its outcome (only that) on standard output.
profile_case() {
  local kind=$1 name=$UNIT-trial
  shift
  local -a trial=(benchmarks/solver/trial.py --host "$P_LABEL" --profile "$PROFILE")
  case $kind in
    static)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/steps.py --out /out/work \
        --results /out/results/steps.json --solver "$1" "$2"
      ;;
    modal)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/steps.py --out /out/work \
        --results /out/results/steps.json --solver spooles --analysis modal --modes "$1" "$2"
      ;;
    mesh)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/mesh.py --out /out/work \
        --results /out/results/mesh.json "$1"
      ;;
    threads)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/bench.py --out /out/threads \
        --results /out/results/threads.json --build "image-$TAG" --solvers PASTIX \
        --threads "$1" --targets "$2"
      ;;
    variance)
      container "$name" "$P_CPUS" "$P_MEMORY" "${trial[@]}" solve "$1" --out /out/variance \
        --results /out/results/variance.json --name variance --index "$2" --session "$SESSION"
      ;;
    pair)
      local sub=$1 solve=$2 mesh=$3 a b
      local first=${P_CPUS%%[-,]*}
      for b in a b; do
        a=$(container "$name-prepare" "$first" "$P_MEMORY" "${trial[@]}" prepare "$solve" \
          --out "/out/pair-$b")
        [ "$a" = ok ] || {
          echo "$a"
          return
        }
      done
      local -a solve_a=("${trial[@]}" solve "$solve" --out /out/pair-a --results
        /out/results/pair.json --name "$sub")
      local -a solve_b=("${trial[@]}" solve "$solve" --out /out/pair-b --results
        /out/results/pair.json --name "$sub")
      local -a mesh_job=("${trial[@]}" mesh "$mesh" --out /out/pair-mesh --results
        /out/results/pair.json --name "$sub" --role mesh)
      case $sub in
        alone) container "$name" "$P_CPUS" "$P_MEMORY" "${solve_a[@]}" --role solve ;;
        mesh-alone) container "$name" "$P_SECOND" "$P_MEMORY" "${mesh_job[@]}" ;;
        two | solve-mesh)
          local log_a log_b
          log_a=$(mktemp) log_b=$(mktemp)
          container "$name-a" "$P_CPUS" "$P_MEMORY" "${solve_a[@]}" --role solve-a >"$log_a" &
          if [ "$sub" = two ]; then
            container "$name-b" "$P_SECOND" "$P_MEMORY" "${solve_b[@]}" --role solve-b >"$log_b" &
          else
            container "$name-b" "$P_SECOND" "$P_MEMORY" "${mesh_job[@]}" >"$log_b" &
          fi
          wait
          cat "$log_a" "$log_b" >&2
          worse "$(tail -n 1 "$log_a")" "$(tail -n 1 "$log_b")"
          rm -f "$log_a" "$log_b"
          ;;
      esac
      ;;
    thin-mesh)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/thin.py mesh --out /out/thin \
        --size-mm "$1" --results /out/results/thin.json --host "$P_LABEL"
      ;;
    thin)
      container "$name" "$P_CPUS" "$P_MEMORY" benchmarks/solver/thin.py solve --out /out/thin \
        --size-mm "$1" --solver "$2" ${3:+--limit-s "$3"} --results /out/results/thin.json \
        --host "$P_LABEL"
      ;;
    *) die "unknown case kind $kind" ;;
  esac
}

profile_run() {
  [ "$(id -u)" = 0 ] || die "run this as root (sudo bash $SCRIPT ...)"
  [ -f "$SRC/worker/benchmarks/solver/steps.py" ] || die "no repository copy around $SCRIPT"
  local defaults
  defaults=$(profile_cases "$PROFILE" | head -n 1)
  read -r d_cpus d_memory d_second <<<"$defaults"
  P_CPUS=${U_CPUS:-$d_cpus} P_MEMORY=${U_MEMORY:-$d_memory} P_SECOND=${U_SECOND:-$d_second}
  P_LABEL=${P_LABEL:-$(hostname -s)}
  docker info >/dev/null 2>&1 || die "Docker does not answer; wait a few seconds and try again"
  docker image inspect "$P_IMAGE" >/dev/null 2>&1 ||
    die "the image $P_IMAGE is not loaded; see docs/BOAT-TRIAL.md (Load the worker image)"
  # Fixed under a tag of its own for the run, so an image updater cannot change it meanwhile.
  docker tag "$P_IMAGE" "$P_TAG"
  local id
  id=$(docker image inspect -f '{{.Id}}' "$P_TAG")
  TAG=$(docker image ls --no-trunc "${P_IMAGE%%:*}" --format '{{.Tag}} {{.ID}}' |
    awk -v id="$id" '$2 == id && $1 ~ /^src-/ { print $1; exit }')
  [ -n "$TAG" ] || TAG=$(echo "$id" | cut -c 8-19)
  mkdir -p "$P_OUT"
  # The job containers' user (uid 10001) writes the work and the results.
  install -d -o 10001 -g 10001 "$P_OUT/results" "$P_OUT/work" "$P_OUT/threads" \
    "$P_OUT/variance" "$P_OUT/pair-a" "$P_OUT/pair-b" "$P_OUT/pair-mesh" "$P_OUT/thin"
  touch "$P_OUT/done"
  [ -f "$P_OUT/results/cases.tsv" ] ||
    printf 'startedAt\thost\tprofile\tcase\toutcome\tseconds\n' >"$P_OUT/results/cases.tsv"
  # A variance session is six rows in a row; a new one starts once the last has finished.
  SESSION=
  if [ "$PROFILE" = variance ]; then
    [ -s "$P_OUT/variance-session" ] || date -u +%FT%H%MZ >"$P_OUT/variance-session"
    SESSION=$(cat "$P_OUT/variance-session")
  fi
  {
    echo "host: $P_LABEL"
    echo "date: $(date -u +%FT%TZ)"
    echo "profile: $PROFILE"
    echo "image: $P_IMAGE $TAG ($id)"
    echo "cpus: $P_CPUS; memory: $P_MEMORY; second cpu: $P_SECOND"
    grep -E '^(PRETTY_NAME)=' /etc/os-release
    uname -r
    nproc
    free -b
    lscpu
  } >"$P_OUT/results/host-$PROFILE.txt"

  local total done=0 failed=0 line key outcome start
  total=$(profile_expanded | wc -l)
  echo "benchmark: profile $PROFILE on $P_LABEL, $total cases, image $TAG," \
    "CPUs $P_CPUS with $P_MEMORY"
  while read -r line; do
    key="$PROFILE: $line${SESSION:+ @$SESSION}"
    if grep -qxF "$key" "$P_OUT/done"; then
      done=$((done + 1))
      continue
    fi
    wait_for_jobs
    echo "benchmark: [$((done + failed + 1))/$total] $line ($(date -u +%H:%M) UTC)"
    start=$(date +%s)
    # shellcheck disable=SC2086  # the case's words are its arguments
    outcome=$(profile_case $line)
    printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u -d "@$start" +%FT%TZ)" "$P_LABEL" "$PROFILE" \
      "$line" "$outcome" "$(($(date +%s) - start))" >>"$P_OUT/results/cases.tsv"
    if [ "$outcome" = ok ]; then
      echo "$key" >>"$P_OUT/done"
      done=$((done + 1))
    else
      # Recorded either way (cases.tsv); a failed case is tried again on the next start.
      echo "benchmark: $outcome: $line; going on with the next case"
      failed=$((failed + 1))
    fi
  done < <(profile_expanded)
  echo "benchmark: profile $PROFILE finished, $done of $total cases done, $failed not" \
    "($(date -u +%H:%M) UTC)"
  if [ "$done" = "$total" ]; then rm -f "$P_OUT/variance-session"; fi
  docker image rm "$P_TAG" >/dev/null 2>&1 || true
  echo "benchmark: the results are in $P_OUT/results"
}

profile_main() {
  # One profile, or several separated by commas, run one after the other.
  local -a profiles
  local name
  IFS=, read -r -a profiles <<<"$PROFILE"
  for name in "${profiles[@]}"; do
    profile_cases "$name" >/dev/null ||
      die "unknown profile $name (smoke, speed, threads, pair, variance, thin-coarse, thin)"
  done
  # What the options asked for; each profile's own defaults fill the rest.
  U_CPUS=$P_CPUS U_MEMORY=$P_MEMORY U_SECOND=$P_SECOND
  local log=$P_OUT/benchmark.log pid=$P_OUT/benchmark.pid
  local -a again=(--profile "$PROFILE" --out "$P_OUT" --image "$P_IMAGE")
  [ -z "$P_LABEL" ] || again+=(--label "$P_LABEL")
  [ -z "$P_CPUS" ] || again+=(--cpus "$P_CPUS")
  [ -z "$P_MEMORY" ] || again+=(--memory "$P_MEMORY")
  [ -z "$P_SECOND" ] || again+=(--second-cpu "$P_SECOND")
  case $1 in
    run)
      for PROFILE in "${profiles[@]}"; do profile_run; done
      ;;
    start)
      [ "$(id -u)" = 0 ] || die "run this as root (sudo bash $SCRIPT ...)"
      if [ -s "$pid" ] && kill -0 "$(cat "$pid")" 2>/dev/null; then
        die "already running; see: sudo bash $SCRIPT status --profile $PROFILE --out $P_OUT"
      fi
      mkdir -p "$P_OUT"
      setsid nohup bash "$SCRIPT" run "${again[@]}" >>"$log" 2>&1 </dev/null &
      echo $! >"$pid"
      echo "Started $PROFILE; you may log out. Log: $log"
      echo "Progress: sudo bash $SCRIPT status ${again[*]}"
      ;;
    status)
      if [ -s "$pid" ] && kill -0 "$(cat "$pid")" 2>/dev/null; then echo "Running."; else
        echo "Not running."
      fi
      if [ -f "$P_OUT/done" ]; then
        for PROFILE in "${profiles[@]}"; do
          echo "$PROFILE: $(grep -c "^$PROFILE: " "$P_OUT/done" || true) cases finished" \
            "($(profile_expanded | wc -l) per run)"
        done
      fi
      [ ! -f "$log" ] || tail -n 15 "$log"
      ;;
    stop)
      if [ -s "$pid" ]; then kill -- "-$(cat "$pid")" 2>/dev/null || true; fi
      rm -f "$pid"
      docker ps -aq --filter label=clearfea.benchmark=trial | xargs -r docker rm --force >/dev/null
      echo "Stopped. start again goes on after the last finished case."
      ;;
  esac
}

COMMAND=${1:-}
[ $# = 0 ] || shift
while [ $# -gt 0 ]; do
  case $1 in
    --profile) PROFILE=$2 ;;
    --out) P_OUT=$2 ;;
    --image) P_IMAGE=$2 ;;
    --label) P_LABEL=$2 ;;
    --cpus) P_CPUS=$2 ;;
    --memory) P_MEMORY=$2 ;;
    --second-cpu) P_SECOND=$2 ;;
    *) die "unknown option $1" ;;
  esac
  [ $# -ge 2 ] || die "$1 needs a value"
  shift 2
done
if [ -n "$PROFILE" ]; then
  case $COMMAND in
    start | status | stop | run) profile_main "$COMMAND" ;;
    *)
      echo "usage: bash $SCRIPT start|status|stop|run --profile NAME --out DIR [options]" >&2
      exit 2
      ;;
  esac
  exit 0
fi

case $COMMAND in
  start)
    [ "$(id -u)" = 0 ] || die "run this as root"
    if systemctl is-active --quiet "$UNIT"; then die "already running; see: bash $SCRIPT status"; fi
    systemctl reset-failed "$UNIT" >/dev/null 2>&1 || true
    mkdir -p "$OUT"
    systemd-run --unit "$UNIT" --description "ClearFEA VPS benchmark (M12.6)" \
      --property StandardOutput="append:$OUT/benchmark.log" \
      --property StandardError="append:$OUT/benchmark.log" \
      /bin/bash "$SCRIPT" run
    echo "Started. You may log out; it runs about 12 to 15 hours. Progress: bash $SCRIPT status"
    ;;
  status)
    if systemctl is-active --quiet "$UNIT"; then echo "Running."; else echo "Not running."; fi
    [ -f "$OUT/done" ] && echo "Cases finished: $(wc -l <"$OUT/done") of $(expanded_cases | wc -l)"
    [ -f "$OUT/benchmark.log" ] && tail -n 15 "$OUT/benchmark.log"
    ;;
  stop)
    systemctl stop "$UNIT" 2>/dev/null || true
    docker rm --force "$UNIT-case" >/dev/null 2>&1 || true
    echo "Stopped. bash $SCRIPT start goes on after the last finished case."
    ;;
  run) run ;;
  *)
    echo "usage: bash $SCRIPT start|status|stop|run" >&2
    exit 2
    ;;
esac
