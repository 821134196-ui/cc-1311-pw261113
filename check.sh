#!/usr/bin/env bash
# One-command verification gate for the inference publisher deliverable.
# Runs: compile check -> (re)build local model artifacts -> full unittest
# suite -> strategy comparison report -> rollback verification report.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${ROOT}"

echo "== [1/5] byte-compile =="
python3 -m compileall -q publisher scripts tests

echo "== [2/5] build local dual-version model artifacts =="
python3 scripts/build_model_artifacts.py

echo "== [3/5] unit / integration tests (60 checks) =="
python3 -m unittest discover -s tests -t .

echo "== [4/5] strategy comparison -> reports/strategy_comparison.* =="
python3 -m publisher compare

echo "== [5/5] rollback drill + caliber reconciliation -> reports/rollback_verification.* =="
python3 -m publisher verify

echo
echo "ALL CHECKS PASSED."
echo "Reports: ${ROOT}/reports/strategy_comparison.md"
echo "         ${ROOT}/reports/rollback_verification.md"
echo "HTTP smoke (optional, needs curl/jq): bash scripts/smoke_http.sh"
