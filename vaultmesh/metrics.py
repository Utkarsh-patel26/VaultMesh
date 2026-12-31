"""Aggregate gauges only. Never derive metric names or labels from user data."""

import math

GAUGES = {
    "files": "Live files",
    "folders": "Live folders",
    "trashed": "Files awaiting purge",
    "bytes": "Live file bytes",
    "cache_bytes": "Disk cache bytes",
    "transfers": "Transfers in the queue",
}


def prometheus(values: dict[str, int | float]) -> str:
    lines = []
    for field, description in GAUGES.items():
        value = values.get(field)
        if type(value) not in (float, int) or (isinstance(value, float) and not math.isfinite(value)):
            continue
        name = f"vaultmesh_{field}"
        lines.extend((f"# HELP {name} {description}\n", f"# TYPE {name} gauge\n", f"{name} {value}\n"))
    return "".join(lines)
