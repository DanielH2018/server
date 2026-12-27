"""A PR's kind and the quota floor (`land_lib/live_limit.py`).

Run: uv run pytest scripts/deploy_tools/tests/land_merge/test_land_live_limit.py
"""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from deploy_tools.land_lib import live_limit
from deploy_tools.land_lib.core.queue_state import Kind

NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)

QUIET = live_limit.Reads(
    core_quota=lambda: (5000, int(NOW.timestamp()) + 3600),
    now=lambda: NOW,
)


def test_a_low_quota_about_to_reset_lowers_nothing():
    reset = int(NOW.timestamp()) + 10 * 60
    assert (
        live_limit.low_quota(replace(QUIET, core_quota=lambda: (1234, reset))) is None
    )


def test_a_failed_read_lowers_nothing():
    def refused():
        raise OSError("gh: API rate limit exceeded")

    assert live_limit.low_quota(replace(QUIET, core_quota=refused)) is None


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("k8s/roles/longhorn/defaults/main.yml", Kind.PIN),
        ("k8s/roles/metallb/defaults/main.yml", Kind.PIN),
        ("secrets/values/a_token.sops.env", Kind.K8S),
        ("k8s/services.yml", Kind.K8S),
        ("k8s/roles/sonarr/defaults/main.yml", Kind.K8S),
        ("docs/deploy/landing/landing.md", Kind.QUIET),
        ("scripts/lib/git.py", Kind.OTHER),
    ],
)
def test_a_prs_paths_decide_its_kind(path, kind):
    assert live_limit.kind([path]) == kind
