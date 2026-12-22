#!/usr/bin/env bash
set -euo pipefail
uv run agentmem-server migrate
key=$(uv run agentmem-server create-project demo | awk '/^api key:/ {print $3}')
setsid uv run agentmem-server serve --host 127.0.0.1 --port 8000 > api.log 2>&1 &
echo $! > e2e.pids
for _ in $(seq 1 60); do curl -sf http://127.0.0.1:8000/health > /dev/null && break; sleep 1; done
uv run python tools/demo_seed.py --api http://127.0.0.1:8000 --key "$key"
cd inspector
AGENTMEM_URL=http://127.0.0.1:8000 AGENTMEM_API_KEY="$key" setsid npx next start -p 3000 > ../inspector.log 2>&1 &
echo $! >> ../e2e.pids
for _ in $(seq 1 60); do curl -sf -o /dev/null http://127.0.0.1:3000/login && break; sleep 1; done
