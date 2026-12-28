"""The Speedtest tile reads speedtest-tracker's v1 API, with a token.

Without `version: 2` homepage reads `/api/speedtest/latest`, which speedtest-tracker is removing.

Run: uv run pytest tests/services/homepage/test_homepage_speedtest_widget.py
"""

from _homepage_config import tiles


def test_the_speedtest_widget_reads_the_versioned_api_with_a_token():
    widget = dict(tiles())["Speedtest"]["widget"]

    # The number 2: homepage compares it strictly.
    assert widget["version"] == 2
    assert widget["key"]
