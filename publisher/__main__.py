"""Command line entry point: ``python -m publisher <command>``.

Commands
--------
demo           Narrated walkthrough of the compatibility semantics
compare        Run the two-strategy comparison -> reports/strategy_comparison.*
verify         Run rollback drills + caliber reconciliation -> reports/rollback_verification.*
serve          Start the HTTP publisher
build-models   (Re)generate models/v1|v2/weights.json artifacts
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .model_factory import write_artifacts
from .rollback_drill import run_rollback_verification
from .strategy_lab import run_comparison


def _cmd_demo(_args: argparse.Namespace) -> int:
    from .demo import run_demo

    return run_demo()


def _cmd_compare(_args: argparse.Namespace) -> int:
    payload = run_comparison()
    report_dir = Path(__file__).resolve().parent.parent / "reports"
    print(f"[compare] wrote {report_dir / 'strategy_comparison.json'}")
    print(f"[compare] wrote {report_dir / 'strategy_comparison.md'}")
    for rep in payload["strategies"]:
        hz = rep["naive_zero_fill_hazard"]
        print(
            f"[compare] {rep['strategy']:<10} requests={rep['total_requests']} "
            f"v2_share={rep['v2_share']:.0%} reconcile={'PASS' if rep['reconcile_ok'] else 'FAIL'} "
            f"naive_hazard={hz['corrupted_argmax']}/{hz['projected_responses']}"
        )
    return 0 if all(r["reconcile_ok"] for r in payload["strategies"]) else 1


def _cmd_verify(_args: argparse.Namespace) -> int:
    payload = run_rollback_verification()
    report_dir = Path(__file__).resolve().parent.parent / "reports"
    print(f"[verify] wrote {report_dir / 'rollback_verification.json'}")
    print(f"[verify] wrote {report_dir / 'rollback_verification.md'}")
    for r in payload["results"]:
        print(f"\n[verify] strategy={r['strategy']} overall={'PASS' if r['ok'] else 'FAIL'}")
        for c in r["checks"]:
            print(f"  [{'PASS' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}")
    return 0 if payload["all_ok"] else 1


def _cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    serve(host=args.host, port=args.port, config_path=args.config, events_log=args.events_log)
    return 0


def _cmd_build_models(_args: argparse.Namespace) -> int:
    models_dir = Path(__file__).resolve().parent.parent / "models"
    written = write_artifacts(models_dir)
    for path in written:
        print(f"[build-models] wrote {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="publisher", description="Version-bound inference publisher")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="narrated end-to-end demo").set_defaults(func=_cmd_demo)
    sub.add_parser("compare", help="compare tenant-pin vs capability routing").set_defaults(func=_cmd_compare)
    sub.add_parser("verify", help="run rollback result + statistics verification").set_defaults(func=_cmd_verify)
    sub.add_parser("build-models", help="regenerate local model weight artifacts").set_defaults(func=_cmd_build_models)

    p_serve = sub.add_parser("serve", help="start the HTTP publisher")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--config", default=None, help="routing config JSON (default config/routing_pin.json)")
    p_serve.add_argument("--events-log", default="reports/live_events.jsonl", help="JSONL event log path")
    p_serve.set_defaults(func=_cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
