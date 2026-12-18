"""The *arr pins that run a LinuxServer develop channel, and the rules that keep them there.

Sonarr runs the v5 beta and Lidarr the v4 pre-release, each tagged `develop-<major>.N-lsNN`.
A migrated database does not go back to the stable line, so each rule offers only its
channel and major, waits for dashboard approval and never automerges. The rows run through
the packageRules harness that `test_renovate_package_rules.py` describes.

Run: uv run pytest scripts/tests/test_renovate_develop_channels.py
"""

import pytest
from _renovate_rule_rows import Dep, Has, Row, k8s_base_image, moved, resolve, without
from test_renovate_package_rules import pinned_tag, versioning_pattern

SONARR = k8s_base_image("lscr.io/linuxserver/sonarr", "sonarr", tag="develop-5.")
LIDARR = k8s_base_image("lscr.io/linuxserver/lidarr", "lidarr", tag="develop-4.")
RULES = {
    SONARR: "Sonarr runs the v5 beta",
    LIDARR: "Lidarr runs the v4 develop channel",
}


def app(dep: Dep) -> str:
    return dep.name.rsplit("/", 1)[1]


ROWS = [
    *(
        Row(f"{app(d)}-{u}-{field}", d, u, field, value)
        for d in RULES
        for u in ("major", "minor", "patch", "digest")
        for field, value in (
            ("automerge", False),
            ("dependencyDashboardApproval", True),
        )
    ),
    *(
        Row(
            f"{app(d)}-rule-dropped-opens-a-patch-without-dashboard-approval",
            d,
            "patch",
            "dependencyDashboardApproval",
            None,
            rules=without(rule),
        )
        for d, rule in RULES.items()
    ),
    *(
        Row(
            f"{app(d)}-rule-hoisted-above-the-linuxserver-rule-loses-its-channel",
            d,
            "patch",
            "versioning",
            Has("[a-z]+"),
            rules=moved(rule, before="LinuxServer.io images tag"),
        )
        for d, rule in RULES.items()
    ),
]


@pytest.mark.parametrize("row", ROWS, ids=lambda r: r.id)
def test_each_row_resolves_as_the_table_says(row: Row) -> None:
    assert resolve(row) == row.expected


@pytest.mark.parametrize("dep", RULES, ids=app)
def test_the_pin_sits_on_its_channel_and_parses_under_its_versioning(dep: Dep) -> None:
    """A tag the versioning rejects leaves Renovate with no current version to bump from."""
    tag = pinned_tag(dep)
    assert tag is not None, f"{dep.file} no longer pins {dep.name}"
    assert tag.startswith(dep.tag or ""), f"{dep.file} pins {dep.name}:{tag}"
    assert versioning_pattern(dep).match(tag), f"{dep.file} pins {dep.name}:{tag}"


@pytest.mark.parametrize(
    ("dep", "tag", "offered"),
    [
        (SONARR, "develop-5.1.0.12-ls1", True),
        (SONARR, "4.0.20.3014-ls6", False),
        (SONARR, "5.0.0.3041-ls1", False),
        (SONARR, "develop-6.0.0.1-ls1", False),
        (SONARR, "develop-version-5.0.0.3041", False),
        (SONARR, "develop", False),
        (LIDARR, "develop-4.1.0.12-ls1", True),
        (LIDARR, "3.1.6.5079-ls53", False),
        (LIDARR, "4.0.0.5292-ls1", False),
        (LIDARR, "nightly-4.0.0.5294-ls235", False),
        (LIDARR, "develop-5.0.0.1-ls1", False),
        (LIDARR, "develop-version-4.0.0.5292", False),
    ],
    ids=str,
)
def test_versioning_offers_only_the_develop_channel_at_the_pinned_major(
    dep: Dep, tag: str, offered: bool
) -> None:
    assert bool(versioning_pattern(dep).match(tag)) is offered
