#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# boat.dev trial (2026-12-01): how long a boat.dev sandbox takes to come up, measured from your own
# computer with the boat CLI (docs/BOAT-TRIAL.md, step 9). Writes coldstart.json for compare.py.
#
#   bash infra/boat/coldstart.sh [--out coldstart.json] [--creates 5] [--resumes 3] [--yes]
#   bash infra/boat/coldstart.sh --plan       print the plan and the starts it needs; start nothing
#
# 1. Creates: for each size (small, default), --creates times: `boat new` and the seconds from
#    create to ready, from ready to `docker info` answering, and from there to a first container
#    process having started (probe.sh, run on the sandbox); then the sandbox is deleted.
# 2. Resumes: one default sandbox, stopped and resumed --resumes times after 1 minute and as many
#    after 12 minutes: seconds to ready, whether the machine was kept (the same kernel boot) and
#    whether its address changed, and whether the day's remaining starts dropped.
#
# It needs bash, jq and the boat CLI, signed in. Before it starts anything it prints the plan,
# with the starts it needs at most, and refuses to run when an extra start could be charged
# (`boat limits --json`: extra starts must be set to fail, see the runbook) or when the starts
# left today are fewer than the plan needs. Every sandbox it creates is deleted at the end, also
# when it fails or is interrupted (Ctrl-C), and each is created with a 15-minute auto-stop, so
# one this script loses track of still stops by itself. Run it while no other sandbox runs: the
# trial allows two at once.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
PROBE=$HERE/probe.sh
OUT=coldstart.json
CREATES=5
RESUMES=3
SIZES=(small default)
# Seconds between a stop and the resume (COLDSTART_DELAYS and COLDSTART_SPACING are there only
# for trying the script against a stand-in for the boat CLI).
read -r -a DELAYS <<<"${COLDSTART_DELAYS:-60 720}"
TTL=900
# Seconds between two starts: the trial allows 5 a minute.
SPACING=${COLDSTART_SPACING:-15}
ASK=1
PLAN_ONLY=

die() {
  echo "coldstart: $*" >&2
  exit 1
}

while [ $# -gt 0 ]; do
  case $1 in
    --out) OUT=$2 && shift ;;
    --creates) CREATES=$2 && shift ;;
    --resumes) RESUMES=$2 && shift ;;
    --yes) ASK= ;;
    --plan) PLAN_ONLY=1 ;;
    *) die "unknown option $1 (see the top of $0)" ;;
  esac
  shift
done

# Seconds since the epoch with a fraction, on bash 5, macOS's bash 3.2 (with perl) or else whole.
now() {
  if [ -n "${EPOCHREALTIME:-}" ]; then
    echo "${EPOCHREALTIME/,/.}"
  elif command -v perl >/dev/null; then
    perl -MTime::HiRes=time -e 'printf "%.3f\n", time'
  else
    date +%s
  fi
}

seconds() { awk -v a="$1" -v b="$2" 'BEGIN { printf "%.2f", b - a }'; }

STARTS=$((${#SIZES[@]} * CREATES + 1 + ${#DELAYS[@]} * RESUMES))
first_delay=${DELAYS[0]} second_delay=${DELAYS[1]}
MINUTES=$((${#SIZES[@]} * CREATES * 2 + RESUMES * ((first_delay + second_delay) / 60 + 4)))
plan() {
  cat <<EOF
Plan:
  creates: ${#SIZES[@]} sizes (${SIZES[*]}) x $CREATES = $((${#SIZES[@]} * CREATES)) starts,
           each sandbox deleted once measured
  resumes: 1 default sandbox (1 start), stopped and resumed $RESUMES times after
           $first_delay s and $RESUMES times after $second_delay s (at most $((${#DELAYS[@]} * RESUMES)) starts)
  at most $STARTS starts in about $MINUTES minutes,
  one start every $SPACING s or slower (trial: 5 a minute, 25 an hour, 75 a day)
  compute: under 1 sandbox hour (a sandbox runs about 2 minutes per create and per resume)
EOF
}

plan
[ -z "$PLAN_ONLY" ] || exit 0

command -v jq >/dev/null || die "jq is needed (macOS: brew install jq; Ubuntu or WSL: sudo apt install jq)"
command -v boat >/dev/null || die "the boat CLI is needed (docs/BOAT-TRIAL.md, step 2)"
[ -f "$PROBE" ] || die "probe.sh is missing beside this script"

LIMITS=
limits() { LIMITS=$(boat limits --json) || die "boat limits --json failed: are you signed in (boat login)?"; }

# The starts left in the day's window, or else the hour's, or else the minute's. The docs name
# starts.minute.remaining and show starts.day.remaining in their SDK examples.
remaining() {
  jq -r '(.starts.day.remaining // .starts.hour.remaining // .starts.minute.remaining) // empty' \
    <<<"$LIMITS"
}
window() {
  jq -r 'if .starts.day.remaining != null then "day" elif .starts.hour.remaining != null
         then "hour" elif .starts.minute.remaining != null then "minute" else "none" end' \
    <<<"$LIMITS"
}

# Refuses to go on when the next start could cost money: extra starts must fail (keepGoing.mode
# "fail", or startLimitsWithWallet null: "not available now, or set to fail"), and the price of
# the next start (nextStartDollars) must be nothing.
check_free() {
  limits
  local mode wallet price can
  mode=$(jq -r '.keepGoing.mode // "unknown"' <<<"$LIMITS")
  wallet=$(jq -r 'if has("startLimitsWithWallet") then (.startLimitsWithWallet | tostring)
                  else "unknown" end' <<<"$LIMITS")
  price=$(jq -r '.nextStartDollars // 0' <<<"$LIMITS")
  can=$(jq -r 'if .canStart == false then "false" else "true" end' <<<"$LIMITS")
  if [ "$mode" != fail ] && [ "$wallet" != null ]; then
    die "an extra start could be charged (extra starts: $mode). Run: boat billing extra-starts fail"
  fi
  if awk -v p="$price" 'BEGIN { exit !(p > 0) }'; then
    die "the next start would cost \$$price; stopping before it"
  fi
  [ "$can" = true ] || die "boat says no start is possible now (canStart false); try later"
}

check_free
LEFT=$(remaining)
echo "Starts left now: ${LEFT:-unknown} (window: $(window)). Extra starts cannot be charged."
if [ -n "$LEFT" ] && [ "$LEFT" -lt "$STARTS" ]; then
  die "the plan needs up to $STARTS starts and only $LEFT are left; run it another day"
fi
if [ -n "$ASK" ]; then
  read -r -p "Start? Type yes: " answer
  [ "$answer" = yes ] || die "not started"
fi

WORK=$(mktemp -d)
CREATED=()
cleanup() {
  local id
  for id in "${CREATED[@]+"${CREATED[@]}"}"; do
    [ -n "$id" ] || continue
    echo "coldstart: deleting $id"
    boat delete "$id" --yes >/dev/null 2>&1 || echo "coldstart: could not delete $id: run boat delete $id --yes"
  done
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# Takes a deleted sandbox off the list the clean-up deletes.
forget() {
  local id remaining_ids=()
  for id in "${CREATED[@]+"${CREATED[@]}"}"; do [ "$id" = "$1" ] || remaining_ids+=("$id"); done
  CREATED=("${remaining_ids[@]+"${remaining_ids[@]}"}")
}

LAST_START=0
pace() {
  local wait
  wait=$(awk -v l="$LAST_START" -v n="$(now)" -v s="$SPACING" 'BEGIN { w = l + s - n; print (w > 0 ? int(w) + 1 : 0) }')
  [ "$wait" = 0 ] || sleep "$wait"
  check_free
  LAST_START=$(now)
}

# A value from the probe's output.
field() { awk -v k="$1" '$1 == k { print $2; exit }' <<<"$2"; }
or_null() { if [ -n "$1" ]; then echo "$1"; else echo null; fi; }

save() {
  jq -n --arg date "$(date -u +%FT%TZ)" --argjson starts "$STARTS" \
    --slurpfile creates <(cat "$WORK/creates.jsonl" 2>/dev/null) \
    --slurpfile resumes <(cat "$WORK/resumes.jsonl" 2>/dev/null) \
    '{description: "boat.dev cold start (infra/boat/coldstart.sh)", date: $date,
      plannedStarts: $starts, creates: $creates, resumes: $resumes}' >"$OUT"
}

# Creates a sandbox of a size; sets ID, READY_AT and CREATE_SECONDS.
create() {
  local size=$1 name=$2 start line event
  pace
  start=$(now)
  ID='' READY_AT=''
  while IFS= read -r line; do
    event=$(jq -r '.event // empty' <<<"$line" 2>/dev/null || true)
    if [ -z "$ID" ]; then
      ID=$(jq -r '.id // .sandbox.id // empty' <<<"$line" 2>/dev/null || true)
      [ -z "$ID" ] || CREATED+=("$ID")
    fi
    case $event in
      ready) READY_AT=$(now) ;;
      error) echo "coldstart: boat new failed: $line" >&2 ;;
    esac
  done < <(boat new --type "$size" --ttl "$TTL" --name "$name" --json 2>&1 || true)
  [ -n "$ID" ] && [ -n "$READY_AT" ] || return 1
  CREATE_SECONDS=$(seconds "$start" "$READY_AT")
}

# Runs probe.sh on a sandbox; the caller notes the time it returned (the probe's "end").
probe() {
  local id=$1
  shift
  boat ssh "$id" -- bash -s "$@" <"$PROBE"
}

echo
echo "== Creates"
for size in "${SIZES[@]}"; do
  for ((i = 1; i <= CREATES; i++)); do
    echo "-- $size $i of $CREATES ($(date -u +%H:%M:%S) UTC)"
    if ! create "$size" "coldstart-$size-$i"; then
      echo "coldstart: no sandbox came up; recorded as failed"
      if [ -n "$ID" ]; then boat delete "$ID" --yes >/dev/null 2>&1 && forget "$ID"; fi
      jq -nc --arg size "$size" --argjson try "$i" '{size: $size, try: $try, ok: false}' \
        >>"$WORK/creates.jsonl"
      save
      continue
    fi
    if output=$(probe "$ID") && PROBE_END=$(now); then
      # The sandbox's clock against this computer's: the probe's end is when ssh returned.
      offset=$(seconds "$(field end "$output")" "$PROBE_END")
      docker_at=$(field docker "$output")
      if [ "$docker_at" = never ] || [ -z "$docker_at" ]; then
        ready_docker='' docker_container='' import=''
      else
        ready_docker=$(awk -v d="$docker_at" -v o="$offset" -v r="$READY_AT" 'BEGIN { printf "%.2f", d + o - r }')
        import=$(seconds "$docker_at" "$(field imported "$output")")
        docker_container=$(seconds "$(field imported "$output")" "$(field container "$output")")
      fi
    else
      echo "coldstart: the probe failed on $ID"
      ready_docker='' docker_container='' import=''
    fi
    total=
    if [ -n "$docker_container" ]; then
      total=$(awk -v a="$CREATE_SECONDS" -v b="$ready_docker" -v c="$docker_container" 'BEGIN { printf "%.2f", a + b + c }')
    fi
    jq -nc --arg size "$size" --argjson try "$i" --arg id "$ID" \
      --argjson create "$CREATE_SECONDS" --argjson docker "$(or_null "$ready_docker")" \
      --argjson container "$(or_null "$docker_container")" --argjson import "$(or_null "$import")" \
      --argjson total "$(or_null "$total")" \
      '{size: $size, try: $try, sandbox: $id, ok: ($total != null),
        createToReadySeconds: $create, readyToDockerSeconds: $docker,
        dockerToContainerSeconds: $container, probeImageSeconds: $import,
        createToContainerSeconds: $total}' >>"$WORK/creates.jsonl"
    save
    echo "   ready $CREATE_SECONDS s, docker +${ready_docker:-?} s, container +${docker_container:-?} s"
    boat delete "$ID" --yes >/dev/null && forget "$ID"
  done
done

state() { boat info "$1" --json | jq -r '.sandbox.state // .state // empty'; }

echo
echo "== Resumes (one default sandbox)"
create default coldstart-resume || die "the resume sandbox did not come up"
SANDBOX=$ID
for ((i = 1; i <= RESUMES; i++)); do
  for delay in "${DELAYS[@]}"; do
    echo "-- resume after $delay s, try $i of $RESUMES ($(date -u +%H:%M:%S) UTC)"
    before=$(probe "$SANDBOX" identity) || die "could not reach $SANDBOX"
    start=$(now)
    boat stop "$SANDBOX" --yes >/dev/null
    until s=$(state "$SANDBOX"); [ "$s" = stopped ] || [ "$s" = archived ]; do
      [ "$(seconds "$start" "$(now)" | cut -d. -f1)" -lt 600 ] || die "$SANDBOX did not stop in 10 minutes"
      sleep 2
    done
    stop_seconds=$(seconds "$start" "$(now)")
    sleep "$delay"
    pace
    left_before=$(remaining)
    start=$(now)
    boat resume "$SANDBOX" >/dev/null || die "boat resume failed on $SANDBOX"
    ready=$(seconds "$start" "$(now)")
    limits
    left_after=$(remaining)
    after=$(probe "$SANDBOX" identity) || die "could not reach $SANDBOX after the resume"
    counted=null
    if [ -n "$left_before" ] && [ -n "$left_after" ]; then
      if [ "$left_after" -lt "$left_before" ]; then counted=true; else counted=false; fi
    fi
    kept=false changed=true
    [ "$(field boot "$before")" != "$(field boot "$after")" ] || kept=true
    [ "$(field ips "$before")" != "$(field ips "$after")" ] || changed=false
    jq -nc --arg size default --argjson delay "$delay" --argjson try "$i" \
      --argjson stop "$stop_seconds" --argjson ready "$ready" --argjson kept "$kept" \
      --argjson changed "$changed" --argjson counted "$counted" --arg window "$(window)" \
      --argjson before "$(or_null "$left_before")" --argjson after "$(or_null "$left_after")" \
      '{size: $size, delaySeconds: $delay, try: $try, stopSeconds: $stop,
        resumeToReadySeconds: $ready, machineKept: $kept, addressChanged: $changed,
        startsLeftBefore: $before, startsLeftAfter: $after, startsWindow: $window,
        startCounted: $counted}' >>"$WORK/resumes.jsonl"
    save
    echo "   ready in $ready s; machine kept: $kept; address changed: $changed; start counted: $counted"
  done
done
echo
echo "Done. Wrote $OUT; the sandboxes are deleted now."
