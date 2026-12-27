"""Unit tests for `py_table` in renderer/template_filters/py_table.py.

monitor-bridge's env-secret reads the bridge's check table through this filter.
A row the filter drops is a check missing from the rendered Secret, so each way it can lose a
row raises instead.

Run: uv run pytest tests/deploy/test_py_table_filter.py
"""

import pytest

from renderer.template_filters.py_table import py_table

SOURCE = """
from checks import service

ROWS: tuple[Row, ...] = (
    Row(name="n8n", fn=service.check_n8n, critical=True, display="n8" "n"),
    Row(name="speedtest", fn=service.check_speedtest, runbook=None),
)
"""


def test_literal_keywords_are_read_and_code_is_left_out():
    assert py_table(SOURCE, "ROWS") == [
        {"name": "n8n", "critical": True, "display": "n8n"},
        {"name": "speedtest", "runbook": None},
    ]


@pytest.mark.parametrize(
    ("source", "table", "message"),
    [
        (SOURCE, "OTHER", "no tuple or list is assigned to OTHER"),
        ('T = (Row("disk"),)\n', "T", r"T\[0\] passes a positional argument"),
        ("T = (Row(a=1), {'a': 2})\n", "T", r"T\[1\] is not a call"),
    ],
    ids=["missing-table", "positional-argument", "not-a-call"],
)
def test_a_table_that_would_lose_a_row_is_flagged(
    source: str, table: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        py_table(source, table)
