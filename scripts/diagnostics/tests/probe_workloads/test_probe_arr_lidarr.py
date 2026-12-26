"""`probe.py arr lidarr …`: Lidarr's API is readable read-only, like the other *arr apps (#8452).

Lidarr listens on 8686 and speaks /api/v1; its key is SOPS `lidarr_api_key`. The fake curl of
`_fake_service.py` answers only at Lidarr's Service name pinned to its ClusterIP, with that key.
"""

import json

import pytest
from _fake_service import HERE, install

from diagnostics.probe_lib import arr
from diagnostics.probe_lib.subcommands import build_parser

LIDARR_IP = "10.43.0.86"
LIDARR_KEY = "lidarr-key-sentinel"
SERVICE = "lidarr.homelab.svc.cluster.local:8686"
WEBHOOK_SECRET = "LIDARR-WEBHOOK-TOKEN"
SLOW_ROUTE = "release?albumId=1"

NOTIFICATIONS = [
    {
        "id": 1,
        "name": "Discord (health)",
        "implementation": "Discord",
        "fields": [
            {
                "name": "webHookUrl",
                "value": f"https://discord.com/api/webhooks/9/{WEBHOOK_SECRET}",
                "privacy": "normal",
            },
            {"name": "username", "value": "Lidarr", "privacy": "normal"},
        ],
    }
]


@pytest.fixture(autouse=True)
def fake_lidarr(tmp_path, monkeypatch):
    install(
        tmp_path,
        monkeypatch,
        name="lidarr",
        ip=LIDARR_IP,
        key=LIDARR_KEY,
        auth=f"X-Api-Key: {LIDARR_KEY}",
        prefix=f"http://{SERVICE}/api/v1/",
        routes={"notification": NOTIFICATIONS, SLOW_ROUTE: []},
        pin=f"{SERVICE}:{LIDARR_IP}",
        slow_route=SLOW_ROUTE,
    )


def _run(*argv: str) -> int:
    return arr.run_arr(build_parser().parse_args(["arr", "lidarr", *argv]))


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_lidarr_output_is_redacted(capsys, extra):
    assert _run("notification", *extra) == 0
    out = capsys.readouterr().out
    assert WEBHOOK_SECRET not in out
    assert arr.REDACTED in out


@pytest.mark.parametrize("node", [HERE, f"not-{HERE}"], ids=["local", "over-ssh"])
def test_a_release_search_outlasts_the_ten_second_curl_default(
    capsys, monkeypatch, node
):
    monkeypatch.setenv("POD_NODE", node)
    assert _run(SLOW_ROUTE, "--json") == 0
    assert json.loads(capsys.readouterr().out) == []
