#!/usr/bin/env bash
# Smoke test the HTTP publisher end-to-end:
#   start on baseline v1 -> deploy mixed pin config via admin API ->
#   exercise v2->legacy projection and native calls -> rollback ->
#   verify post-rollback v1 full vector -> bad-request handling.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${PORT:-18080}"
BASE="http://127.0.0.1:${PORT}"
LOG="${ROOT}/reports/http_smoke.log"
mkdir -p "${ROOT}/reports"
rm -f "${ROOT}/reports/live_events.jsonl"

cd "${ROOT}"
python3 -m publisher serve --host 127.0.0.1 --port "${PORT}" \
  --config config/baseline_v1.json --events-log reports/live_events.jsonl \
  >"${LOG}" 2>&1 &
SERVER_PID=$!
trap 'kill ${SERVER_PID} 2>/dev/null || true' EXIT

# Wait for health.
for i in $(seq 1 50); do
  if curl -fsS "${BASE}/health" >/dev/null 2>&1; then break; fi
  sleep 0.2
done

echo "== /health (started on baseline v1) =="
curl -fsS "${BASE}/health" | jq '{status, config_version, strategy, enabled_versions, versions, events}'

echo "== /versions (labels + merge map) =="
curl -fsS "${BASE}/versions" | jq '.versions[] | {version_id, schema: .schema.schema_id, labels: .schema.label_order, migration_kind: .migration.kind, merges: .migration.merges, retired: .migration.retired_legacy}'

echo "== deploy mixed pin routing via POST /admin/config =="
curl -fsS -X POST "${BASE}/admin/config" -H 'Content-Type: application/json' \
  --data @config/routing_pin.json | jq '{ok, applied: .applied.config_version, strategy: .applied.strategy}'

echo "== predict: legacy caller on v2-pinned healthline (medical text) -> honest projection =="
curl -fsS -X POST "${BASE}/predict" -H 'Content-Type: application/json' -d '{
  "text": "医院医生为患者实施手术，癌症疫苗临床进展顺利。",
  "tenant_id": "healthline", "caller_id": "partner-feed",
  "capabilities": ["schema:labels.v1-order"]
}' | jq '{routing: {model: .routing.model_version, schema: .routing.schema_version, converter: .routing.converter_id, wire: .routing.wire_contract},
         order: .result.label_order, probs: .result.probabilities,
         groups: .result.groups, top_atom: .result.top_atom, warnings: .result.warnings}'

echo "== predict: v2-native caller in v1-pinned acme-bank (pin binds version) =="
curl -fsS -X POST "${BASE}/predict" -H 'Content-Type: application/json' -d '{
  "text": "央行宣布降息，股市涨停，基金营收增长。",
  "tenant_id": "acme-bank", "caller_id": "research-lab",
  "capabilities": ["schema:labels.v2"]
}' | jq '{model: .routing.model_version, wire: .routing.wire_contract, contract: .result.contract, top: .result.top_label, reason: .routing.decision_reason}'

echo "== rollback to baseline via POST /admin/rollback =="
curl -fsS -X POST "${BASE}/admin/rollback" -H 'Content-Type: application/json' -d '{"reason":"smoke rollback"}' \
  | jq '{ok, restored: .restored.config_version, enabled: .restored.enabled_versions, rollback: .history.rollbacks[-1]}'

echo "== predict after rollback (healthline legacy -> v1 full 9-slot vector, no nulls) =="
curl -fsS -X POST "${BASE}/predict" -H 'Content-Type: application/json' -d '{
  "text": "医院医生为患者实施手术，癌症疫苗临床进展顺利。",
  "tenant_id": "healthline", "caller_id": "partner-feed",
  "capabilities": ["schema:labels.v1-order"]
}' | jq '{model: .routing.model_version, converter: .routing.converter_id, order_len: (.result.label_order|length), null_slots: ([.result.probabilities[] | select(. == null)] | length), top: .result.top_label, medical_prob: .result.probabilities[3]}'

echo "== bad request returns 400 =="
curl -s -o /dev/null -w 'empty text HTTP %{http_code}\n' -X POST "${BASE}/predict" -H 'Content-Type: application/json' -d '{"text":""}'
curl -s -o /dev/null -w 'unknown path HTTP %{http_code}\n' "${BASE}/nope"

echo "== event log line count =="
wc -l reports/live_events.jsonl

echo "SMOKE OK; server log at ${LOG}"
