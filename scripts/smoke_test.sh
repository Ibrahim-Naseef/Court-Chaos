#!/usr/bin/env bash
# Usage: scripts/smoke_test.sh [base_url]     (set TOKEN=... if ACCESS_TOKEN is enabled)
set -euo pipefail
URL=${1:-http://localhost:8000}
H=(-H "content-type: application/json")
[ -n "${TOKEN:-}" ] && H+=(-H "x-access-token: $TOKEN")

for _ in $(seq 1 30); do curl -fs "$URL/health" >/dev/null && break; sleep 1; done
echo "health: $(curl -fs "$URL/health")"

ID=$(curl -fs -X POST "$URL/api/cases" "${H[@]}" \
  -d '{"case":"Should I learn Rust this year?","context":"Backend developer","mode":"Career move"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["id"])')
echo "case: $ID"

for _ in $(seq 1 90); do
  S=$(curl -fs "$URL/api/cases/$ID" "${H[@]}" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')
  [ "$S" = done ] && echo "OK: trial finished" && exit 0
  [ "$S" = error ] && echo "FAILED: trial errored" && exit 1
  sleep 1
done
echo "FAILED: timed out"; exit 1
