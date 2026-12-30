"""A throttled check reads a first down verdict again before it caches one.

Each case drives a check body once per bridge cycle, as the run loop does, and compares how long
it stays down with the time its rule holds.

Run: uv run pytest k8s/roles/monitor-bridge/tests/check_bodies/test_check_confirmed_down.py
"""

from dataclasses import replace
from datetime import timedelta

import pytest

import checks.b2
import checks.r2
from _fake_sources import FakeSources
from lib import prom_duration, yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES
from test_check_bucket_locks import (
    NOON,
    TODAY,
    FakeR2,
    _canary,
    _http_error,
)

AUTH = {
    "accountId": "acct",
    "authorizationToken": "tok",
    "apiInfo": {
        "storageApi": {
            "apiUrl": "https://api",
            "allowed": {"buckets": [{"id": "b1", "name": "weekly"}]},
        }
    },
}
CYCLE_S = 300
CYCLES = 24
RULES = K8S_ROLES / "observability" / "files" / "rules" / "bridge-exporter.yaml"
CHECKS = {
    "b2_reachable": checks.b2.check_b2_reachable,
    "r2_etcd_lock": checks.r2.check_r2_etcd_lock,
}


def _hold_s(check: str) -> float:
    """The `for:` of the rule that pages `check`, in seconds."""
    doc: dict = as_object(yaml_fast.safe_load(RULES.read_text()), RULES.name)
    [rule] = [
        rule
        for group in doc["groups"]
        for rule in group["rules"]
        if f'check="{check}"}} == 0' in rule["expr"]
    ]
    hold = prom_duration.seconds(rule["for"])
    assert hold is not None
    return hold


def _down_s(cfg, check: str, refused_probes: int) -> int:
    """How long `check` exports down over two hours when its first probes are refused."""
    left = [refused_probes]

    def refused_first(answer):
        def query(*args, **kwargs):
            if left[0]:
                left[0] -= 1
                raise _http_error("https://x", 403, "refused")
            return answer(*args, **kwargs)

        return query

    def not_found(url, headers=None):
        raise _http_error(url, 404, 'download: {"code": "not_found", "status": 404}')

    yesterday = _canary(TODAY - timedelta(days=1))
    auth = {
        **AUTH,
        "apiInfo": {
            "storageApi": {
                **AUTH["apiInfo"]["storageApi"],
                "downloadUrl": "https://f000.example",
            }
        },
    }
    src = FakeSources(
        get_json=refused_first(lambda url, headers=None: auth),
        get_bytes=not_found,
        send=refused_first(FakeR2([yesterday], {yesterday, _canary(TODAY)}).send),
    )
    verdicts = [
        CHECKS[check](cfg, src, now=NOON + CYCLE_S * cycle)[0]
        for cycle in range(CYCLES)
    ]
    return CYCLE_S * verdicts.count(False)


@pytest.fixture
def armed(cfg):
    return replace(
        cfg,
        B2_PROBE_KEY_ID="kid",
        B2_PROBE_APPLICATION_KEY="key",
        CF_ACCOUNT_ID="acct",
        R2_BUCKET="etcd-r2",
        R2_S3_KEY_ID="kid",
        R2_S3_SECRET_KEY="secret",
    )


@pytest.mark.parametrize("check", CHECKS)
def test_one_refused_probe_clears_before_the_rule_pages(check, armed):
    assert _down_s(armed, check, 1) < _hold_s(check)


@pytest.mark.parametrize("check", CHECKS)
def test_a_lasting_refusal_outlasts_the_rule(check, armed):
    assert _down_s(armed, check, CYCLES) == CYCLES * CYCLE_S
