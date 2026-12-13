"""Exit non-zero when health.json has alerts, so CI fails (after publishing) and notifies.

Usage: python -m kl_stadium_calendar.health public/health.json
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    path = Path(args[0] if args else "public/health.json")
    health = json.loads(path.read_text(encoding="utf-8"))
    alerts = health.get("alerts") or []
    for alert in alerts:
        print(f"::error title=Source health::{alert}")
    if not alerts:
        print(f"Source health OK: {health.get('event_count')} events")
    return 1 if alerts else 0


if __name__ == "__main__":
    raise SystemExit(main())
