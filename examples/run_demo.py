"""Run the bundled 2026 demo (seeds batches, evaluates, writes outbox + xlsx)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from price_alerts.cli import main, run_demo  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main(["demo"]))
