#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Runs on a boat.dev sandbox, sent by coldstart.sh over `boat ssh ID -- bash -s < probe.sh`.
# Prints, each on a line of its own with the sandbox's clock (seconds since the epoch):
#   start T      the script started
#   docker T     `docker info` answered (waits up to 120 s)
#   imported T   a tiny image was made from the machine's own `date` (not part of the cold start:
#                in production the image is already on the disk)
#   container T  the container's first process ran (it prints its own clock)
#   boot ID      the kernel's boot id: the same after a resume means the machine was kept
#   ips A,B      the machine's addresses
#   end T        the script ended
# With the argument "identity" it prints only boot, ips and end.
set -u
now() { date +%s.%N; }
if [ "${1:-}" = identity ]; then
  echo "boot $(cat /proc/sys/kernel/random/boot_id)"
  echo "ips $(hostname -I 2>/dev/null | xargs | tr ' ' ',')"
  echo "end $(now)"
  exit 0
fi
echo "start $(now)"
docker=(docker)
answered=
for _ in $(seq 1 480); do
  if docker info >/dev/null 2>&1; then
    answered=1
    break
  fi
  if sudo -n docker info >/dev/null 2>&1; then
    docker=(sudo -n docker)
    answered=1
    break
  fi
  sleep 0.25
done
if [ -z "$answered" ]; then
  echo "docker never"
else
  echo "docker $(now)"
  dir=$(mktemp -d)
  # The dynamic loader and libraries `date` needs, from ldd's absolute paths.
  mapfile -t libraries < <(ldd /usr/bin/date | grep -o '/[^ ]*')
  tar -chf "$dir/probe.tar" /usr/bin/date "${libraries[@]}" 2>/dev/null
  "${docker[@]}" import "$dir/probe.tar" clearfea-coldstart-probe:1 >/dev/null
  echo "imported $(now)"
  echo "container $("${docker[@]}" run --rm --network none clearfea-coldstart-probe:1 \
    /usr/bin/date +%s.%N)"
  "${docker[@]}" image rm clearfea-coldstart-probe:1 >/dev/null 2>&1 || true
  rm -rf "$dir"
fi
echo "boot $(cat /proc/sys/kernel/random/boot_id)"
echo "ips $(hostname -I 2>/dev/null | xargs | tr ' ' ',')"
echo "end $(now)"
