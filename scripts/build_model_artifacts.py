#!/usr/bin/env python3
"""Generate models/v1/weights.json and models/v2/weights.json artifacts."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from publisher.model_factory import write_artifacts  # noqa: E402


def main() -> int:
    written = write_artifacts(REPO_ROOT / "models")
    for path in written:
        print(f"wrote {path} ({path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
