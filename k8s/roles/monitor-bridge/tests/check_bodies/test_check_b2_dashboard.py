"""The B2 and R2 usage log lines are a dashboard contract, not just messages.

The Longhorn — Storage board parses both lines with LogQL regexps, and the B2 line is the only
record of stored bytes. Rewording a message would leave its panels blank with no other signal.
"""

import json
import re
from pathlib import Path

import pytest

import checks.b2
import checks.r2
from verdicts.storage import B2Usage


_TICK = chr(96)

_BOARD = (
    Path(__file__).resolve().parents[3]
    / "observability"
    / "files"
    / "dashboards"
    / "Infrastructure"
    / "longhorn-storage.json"
)


def _dashboard_regexes(needle: str) -> set[str]:
    """Every regexp the board's panels parse the log line holding `needle` with."""
    exprs = [
        target.get("expr", "")
        for panel in json.loads(_BOARD.read_text())["panels"]
        for target in panel.get("targets", [])
    ]
    return {
        expr.split("| regexp " + _TICK, 1)[1].split(_TICK, 1)[0]
        for expr in exprs
        if needle in expr and "| regexp " in expr
    }


def _b2_line() -> tuple[bool, str]:
    return checks.b2.b2_storage_verdict(
        B2Usage(total_bytes=5_100_000_000, versions=1110, unfinished=2),
        truncated=False,
        cap=10_000_000_000,
        max_pct=90,
        max_pages=50,
    )


def _r2_line() -> tuple[bool, str]:
    return checks.r2.r2_usage_verdict(
        1_200_000_000, 0, 4_100, 88_000, [], 10, 1_000_000, 10_000_000, 25, 80
    )


@pytest.mark.parametrize(
    ("needle", "line", "figures"),
    [
        pytest.param(
            "B2 storage",
            _b2_line,
            {"used_gb": "5.10", "cap_gb": "10", "pct": "51", "versions": "1110"},
            id="b2_storage",
        ),
        pytest.param(
            "R2 month-to-date",
            _r2_line,
            {
                "stored_gb": "1.20",
                "cap_gb": "10",
                "storage_pct": "12",
                "class_a": "4100",
                "class_a_cap": "1000000",
                "class_a_pct": "0",
                "class_b": "88000",
                "class_b_cap": "10000000",
                "class_b_pct": "1",
            },
            id="r2_usage",
        ),
    ],
)
def test_the_usage_line_still_matches_the_dashboard_regexes(needle, line, figures):
    ok, msg = line()
    assert ok
    regexes = _dashboard_regexes(needle)
    assert regexes, f"no {needle} regexp panel found on the Longhorn — Storage board"
    for regex in regexes:
        match = re.search(regex, msg)
        assert match, f"the line no longer matches the dashboard regexp: {msg!r}"
        found = match.groupdict()
        assert {k: found[k] for k in figures} == figures
