"""`documented_monitors` fails on a doc table it can no longer parse.

Run: uv run pytest scripts/lib/tests/utils/test_uptime_robot_testing.py
"""

import pytest

from lib.uptime_robot_testing import documented_monitors


def test_a_reworded_doc_table_fails_instead_of_yielding_no_rows():
    with pytest.raises(AssertionError, match="no longer lists"):
        documented_monitors("| Auth Health | 803868101 | no backticks |\n")
