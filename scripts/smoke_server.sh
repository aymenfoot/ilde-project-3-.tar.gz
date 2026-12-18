#!/usr/bin/env bash
# Server smoke test. Usage: ./scripts/smoke_server.sh [base_url]
BASE="${1:-http://localhost:8080}"
set -euo pipefail

check() {
  local name="$1" url="$2" expected="${3:-200}"
  local code
  code="$(curl -s -o /tmp/ilde_smoke_body.json -w '%{http_code}' "${url}" || true)"
  if [ "${code}" != "${expected}" ]; then
    echo "FAIL ${name}: HTTP ${code} (expected ${expected}) :: ${url}"
    head -c 300 /tmp/ilde_smoke_body.json || true
    echo
    exit 1
  fi
  echo "OK   ${name}: HTTP ${code}"
}

check "healthz" "${BASE}/healthz"
check "readyz" "${BASE}/readyz"
check "policies" "${BASE}/api/policies"
check "connectors" "${BASE}/api/connectors"
check "stats" "${BASE}/api/stats"
check "opportunities" "${BASE}/api/opportunities?limit=5"
check "sources" "${BASE}/api/sources?limit=5"
check "branches" "${BASE}/api/branches?limit=5"
check "search" "${BASE}/api/search?q=restaurant&limit=5"
check "runs" "${BASE}/api/runs?limit=5"

echo "Smoke checks passed."
