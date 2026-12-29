"""The monitor table in `docs/monitoring/alerting/uptime-robot-monitors.md`, parsed for tests.

The Uptime Robot monitors were created by hand in its console, and the doc's *What is configured*
table is the only record of them. The keyword test and monitor-bridge's list test read its rows
here.
"""

import re

from lib.repo_paths import REPO

DOC = REPO / "docs" / "monitoring/alerting/uptime-robot-monitors.md"

# One row of the *What is configured* table: `| name | `id` | `url` | `keyword` must exist |`.
_ROW = re.compile(
    r"^\| (?P<name>[^|]+?) \| `(?P<id>\d+)` \| `(?P<url>https://[^`]+)` \|"
    r" `(?P<keyword>[^`]+)` must (?P<rule>exist|not exist) \|$",
    re.MULTILINE,
)

# The parse is a regex over prose, so a reworded table would yield no rows and a test with nothing
# to compare.
KNOWN_MONITORS = frozenset({"Auth Health", "Jellyfin Health"})


def documented_monitors(text: str | None = None) -> list[dict[str, str]]:
    """The rows of the doc's monitor table, each a dict of name, id, url, keyword and rule.

    Raises:
        AssertionError: a monitor in `KNOWN_MONITORS` is not in the table.
    """
    rows = [
        m.groupdict() for m in _ROW.finditer(DOC.read_text() if text is None else text)
    ]
    missing = KNOWN_MONITORS - {row["name"] for row in rows}
    if missing:
        raise AssertionError(
            f"{DOC.name}: monitor table no longer lists {sorted(missing)}"
        )
    return rows
