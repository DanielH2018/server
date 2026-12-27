"""The row that keeps the Pi's old name out of live files, for `test_census_rows_text.py`."""

import re

from _row_table import Census, Subject, lines_matching, tracked

# `daniel-pi` itself, not `daniel-pi0` or `daniel-pi5`, and not the file name or title of the two
# decision records that keep it.
OLD_NAME = re.compile(
    r"(?<!\d{4}-)\bdaniel-pi(?![0-9])(?! Runs WireGuard Without Docker| on Docker)"
)


def _live_files() -> list[str]:
    # Records keep the name they were written with, and a cron rewrites docs/reference/.
    return tracked(
        "*",
        ":!docs/archive/*",
        ":!docs/adr/*",
        ":!docs/reference/*",
        ":!k8s/roles/airflow/tests/*",
        ":!tests/repo/census_rows/_old_pi_name_row.py",
    )


THE_PI_IS_NAMED_DANIEL_PI0 = Census(
    name="the-pi-is-named-daniel-pi0",
    reason=(
        "The host `daniel-pi` became `daniel-pi0` on 2026-12-27. Nothing resolves the old name, "
        "and no metric or log carries it, so a command, an alert or a query that uses it reaches "
        "nothing. Write `daniel-pi0`."
    ),
    files=_live_files,
    offence=lines_matching(OLD_NAME),
    red=(
        Subject("a.md", "Run `ssh daniel-pi uptime`."),
        Subject("a.yaml", 'expr: up{instance="daniel-pi"}'),
        Subject("a.py", 'PACKAGE = "homelab-daniel-pi"'),
    ),
    green=(
        Subject("a.md", "`ssh daniel-pi0 uptime`, and `daniel-pi5` is a k3s node."),
        Subject(
            "b.md",
            "[daniel-pi Runs WireGuard Without Docker](../adr/0052-daniel-pi-runs-its-own-wireguard-and-no-docker.md)",
        ),
    ),
    min_matches=1000,
    must_find=frozenset({"hosts/daniel-pi0/package.yml"}),
    allow={
        "scripts/tests/test_mkdocs_config.py": "lists the lowercase first word of each decision "
        "record's title, and two records keep the old name in theirs",
    },
)
