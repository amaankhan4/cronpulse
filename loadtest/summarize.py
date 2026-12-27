"""Summarize a loadtest/results/*-metrics.txt sample file.

Usage: python loadtest/summarize.py loadtest/results/<file>-metrics.txt

Prints min/avg/max for container CPU and the API DB pool states, plus the last
seen detection-lag/backlog gauges.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CPU_PATTERN = re.compile(r"cronpulse-(\w+)-1 ([\d.]+)%")


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    path = Path(sys.argv[1])
    if not path.exists():
        print(f"not found: {path}")
        return 1
    pools: dict[str, list[int]] = {}
    cpu: dict[str, list[float]] = {}
    gauges: dict[str, float] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = CPU_PATTERN.search(line)
        if match:
            cpu.setdefault(match.group(1), []).append(float(match.group(2)))
        if line.startswith("cronpulse_db_pool_connections"):
            name = line.split('state="', 1)[1].split('"', 1)[0]
            pools.setdefault(name, []).append(int(line.rsplit(" ", 1)[1]))
        if line.startswith(
            (
                "cronpulse_detection_lag_seconds",
                "cronpulse_monitors_due_backlog",
                "cronpulse_outbox_pending",
                "cronpulse_outbox_oldest_pending_age_seconds",
            )
        ):
            key, value = line.rsplit(" ", 1)
            gauges[key] = float(value)

    print(f"samples: {path.name}")
    for service, values in sorted(cpu.items()):
        print(
            f"  cpu {service:<7} min/avg/max: {min(values):5.1f} / "
            f"{sum(values) / len(values):5.1f} / {max(values):5.1f} %"
        )
    for state in ("checked_out", "overflow", "size", "checked_in"):
        values = pools.get(state)
        if values:
            print(
                f"  pool {state:<12} min/avg/max: {min(values)} / "
                f"{sum(values) / len(values):.1f} / {max(values)}"
            )
    for key, value in gauges.items():
        print(f"  last {key} = {value:g}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
