#!/usr/bin/env python3
"""Run the rollback verification drill (both strategies) and exit non-zero on failure."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from publisher.rollback_drill import run_rollback_verification  # noqa: E402


def main() -> int:
    payload = run_rollback_verification(REPO_ROOT / "reports")
    for result in payload["results"]:
        print(f"strategy={result['strategy']} ok={result['ok']}")
        for check in result["checks"]:
            print(f"  [{'PASS' if check['ok'] else 'FAIL'}] {check['name']} — {check['detail']}")
    print(f"report: {REPO_ROOT / 'reports' / 'rollback_verification.md'}")
    return 0 if payload["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
