"""The census row that holds a dashboard panel plotting a byte rate to a bytes-per-second unit.

Grafana prints whatever unit the board names, so a wrong one reads as a plausible number:
`bytes` makes a speed look like an amount, and `bps` is bits per second, an eighth of the size.
"""

import json
import re
from collections.abc import Iterator

from _row_table import Census, Subject, tracked

BYTE_RATE_UNITS = frozenset({"Bps", "binBps"})
_BYTE_RATE = re.compile(r"\bi?rate\(\s*[a-zA-Z_:][\w:]*_bytes(?:_total)?\b")


def _byte_rate_panels(subject: Subject) -> Iterator[tuple[str, str | None]]:
    """The title and unit of each panel with a visible query over a byte counter's rate."""
    top = json.loads(subject.text)["panels"]
    for panel in [*top, *(inner for row in top for inner in row.get("panels", []))]:
        if any(
            _BYTE_RATE.search(target.get("expr", ""))
            for target in panel.get("targets", [])
            if not target.get("hide")
        ):
            yield panel["title"], panel["fieldConfig"]["defaults"].get("unit")


def _wrong_unit(subject: Subject) -> list[str]:
    return [
        f"panel {title!r} plots a byte rate in {unit!r}; use one of {sorted(BYTE_RATE_UNITS)}"
        for title, unit in _byte_rate_panels(subject)
        if unit not in BYTE_RATE_UNITS
    ]


def _panel(unit: str, **target: bool) -> dict:
    expr = "sum(rate(node_disk_read_bytes_total[5m]))"
    return {
        "title": "Disk",
        "fieldConfig": {"defaults": {"unit": unit}},
        "targets": [{"expr": expr, **target}],
    }


def _board(*panels: dict) -> Subject:
    return Subject("board.json", json.dumps({"panels": panels}))


_DASHBOARDS = "k8s/roles/observability/files/dashboards"

BYTE_RATE_PANELS_CARRY_A_BYTE_RATE_UNIT = Census(
    name="byte-rate-panels-carry-a-byte-rate-unit",
    reason=(
        "rate() over a byte counter is bytes per second. Grafana prints whatever unit the "
        "board names, so `bytes` or `bps` shows a plausible number that is not true."
    ),
    files=lambda: tracked(f"{_DASHBOARDS}/*.json"),
    offence=_wrong_unit,
    red=(
        _board(_panel("bytes")),
        _board({"title": "row", "panels": [_panel("bps")]}),
    ),
    green=(_board(_panel("Bps")), _board(_panel("bytes", hide=True))),
    must_find=frozenset(
        {f"{_DASHBOARDS}/Infrastructure/docker-and-system-monitoring.json"}
    ),
    count=lambda subject: len(list(_byte_rate_panels(subject))),
)
