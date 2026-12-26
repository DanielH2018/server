"""`probe.py qbit …`: qBittorrent's WebUI API is readable with an API key, never a login.

The fake curl of `_fake_service.py` answers only at qBittorrent's /api/v2 URL, with the bearer key
on stdin.
"""

import json

import pytest
from _fake_service import install

from diagnostics.probe_lib import qbit
from diagnostics.probe_lib.subcommands import build_parser

QBIT_IP = "10.43.0.80"
QBIT_KEY = "qbt_keysentinel0000000000000000"
PROXY_PASSWORD = "PROXY-PASSWORD-SENTINEL"
PASSKEY = "tracker-sentinel-sentinel"

ROUTES = {
    "app/preferences": {
        "max_active_downloads": 5,
        "dont_count_slow_torrents": False,
        "proxy_password": PROXY_PASSWORD,
        "web_ui_api_key": QBIT_KEY,
    },
    "torrents/info": [
        {
            "tracker": f"https://tracker.example/{PASSKEY}/announce",
            "magnet_uri": "magnet:?xt=urn:btih:c12fe1c06bba254a9dc9f519b335aa7c1367a88a"
            f"&tr=https%3A%2F%2Ftracker.example%2F{PASSKEY}%2Fannounce",
        },
        {"tracker": f"https://tracker.example/announce.php/{PASSKEY}"},
    ],
}


@pytest.fixture(autouse=True)
def fake_qbit(tmp_path, monkeypatch):
    install(
        tmp_path,
        monkeypatch,
        name="qbittorrent",
        ip=QBIT_IP,
        key=QBIT_KEY,
        auth=f"Authorization: Bearer {QBIT_KEY}",
        prefix=f"http://{QBIT_IP}:8080/api/v2/",
        routes=ROUTES,
    )


def _run(argv):
    return qbit.run_qbit(build_parser().parse_args(["qbit", *argv]))


def test_preference_credentials_are_redacted(capsys):
    assert _run(["app/preferences", "--json"]) == 0
    prefs = json.loads(capsys.readouterr().out)
    assert prefs["proxy_password"] == qbit.core.REDACTED
    assert prefs["web_ui_api_key"] == qbit.core.REDACTED
    assert prefs["max_active_downloads"] == 5


def test_a_tracker_passkey_is_redacted_and_the_rest_of_the_url_prints(capsys):
    assert _run(["torrents/info", "--json"]) == 0
    out = capsys.readouterr().out
    assert PASSKEY not in out
    first, second = json.loads(out)
    assert first["tracker"] == "https://tracker.example/<redacted>/announce"
    assert "btih:c12fe1c06bba254a9dc9f519b335aa7c1367a88a&" in first["magnet_uri"]
    assert second["tracker"] == "https://tracker.example/announce.php/<redacted>"
