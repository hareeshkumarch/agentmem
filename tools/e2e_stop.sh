#!/usr/bin/env bash
set -uo pipefail
[ -f e2e.pids ] || exit 0
while read -r pid; do
  kill -- "-$pid" 2> /dev/null
  for _ in $(seq 1 30); do kill -0 "$pid" 2> /dev/null || break; sleep 1; done
done < e2e.pids
rm -f e2e.pids
