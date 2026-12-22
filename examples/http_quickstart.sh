#!/usr/bin/env bash
set -euo pipefail

: "${AGENTMEM_API_KEY:?set AGENTMEM_API_KEY to the key that agentmem-server create-project printed}"
url="${AGENTMEM_URL:-http://localhost:8000}"
user="${AGENTMEM_USER:-http-quickstart}"
auth=(-H "Authorization: Bearer ${AGENTMEM_API_KEY}" -H "Content-Type: application/json")

echo "== health"
curl -sf "${url}/health"
echo

echo "== store a fact without a model (POST /v1/facts)"
curl -sf "${url}/v1/facts" "${auth[@]}" -d '{
  "scope": {"user": "'"${user}"'"},
  "fact": {"subject": "Ravi", "predicate": "works_at", "object": {"entity": "Acme"},
           "cardinality": "one", "valid_from": "2025-03-01T00:00:00Z"}
}'
echo

echo "== search (POST /v1/search)"
curl -sf "${url}/v1/search" "${auth[@]}" -d '{
  "scope": {"user": "'"${user}"'"},
  "query": "where does Ravi work",
  "k": 3
}'
echo

echo "== a token-budgeted block for a prompt (POST /v1/context)"
curl -sf "${url}/v1/context" "${auth[@]}" -d '{
  "scope": {"user": "'"${user}"'"},
  "query": "What do we know about Ravi?",
  "token_budget": 200
}'
echo
