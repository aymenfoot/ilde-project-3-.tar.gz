#!/usr/bin/env bash
# Full-stack verification on the server (Docker Compose).
# Usage: ./scripts/verify_stack.sh [base_url]
#
# Steps:
#   1. docker compose ps  — every service is running (and healthy where defined).
#   2. Wait for the API /readyz (PostgreSQL + NATS + OpenSearch all true).
#   3. scripts/smoke_server.sh — HTTP smoke checks on the API.
#   4. scripts/stack_verify.py inside ilde-api — real PostgreSQL write/read,
#      NATS JetStream publish/consume round-trip, OpenSearch index/search.
set -euo pipefail

BASE="${1:-http://localhost:${ILDE_API_PORT_PUBLISH:-8080}}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT}"

echo "== 1. Compose services"
docker compose ps

echo "== 2. Waiting for API readiness at ${BASE}/readyz"
ready=0
for i in $(seq 1 60); do
  if curl -fsS "${BASE}/readyz" >/tmp/ilde_ready.json 2>/dev/null; then
    cat /tmp/ilde_ready.json; echo
    ready=1
    break
  fi
  sleep 5
done
if [ "${ready}" != "1" ]; then
  echo "FAIL: API not ready after 5 minutes. Showing recent logs:"
  docker compose logs --tail=80 ilde-api postgres nats opensearch || true
  exit 1
fi

echo "== 3. HTTP smoke checks"
./scripts/smoke_server.sh "${BASE}"

echo "== 4. In-stack service verification (PostgreSQL, NATS JetStream, OpenSearch)"
docker compose exec -T ilde-api python /app/scripts/stack_verify.py

echo "All ILDE stack checks passed."
