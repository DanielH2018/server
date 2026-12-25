#!/usr/bin/env python3
"""The two event-log boards read lines whose shape this repo or an upstream app writes.

A filter or a `regexp` that no longer fits the line leaves the board empty behind a green deploy.
LogQL's `regexp` takes RE2, and every pattern here means the same in Python's `re`.

Run: uv run pytest tests/services/dashboards/test_event_log_boards.py
"""

import json
import re

import pytest
from _k8s_render import rendered_role_docs


def _expr(board: str, title: str, ref: str = "A") -> str:
    """The query of one panel of `board`, read from the ConfigMap Grafana mounts."""
    (body,) = [
        doc["data"][board]
        for _, _, doc in rendered_role_docs("observability")
        if doc["kind"] == "ConfigMap" and board in doc.get("data", {})
    ]
    panels = json.loads(body)["panels"]
    (panel,) = [p for p in panels if p["title"] == title]
    (target,) = [t for t in panel["targets"] if t["refId"] == ref]
    return target["expr"]


def _regexp(expr: str) -> re.Pattern[str]:
    return re.compile(expr.split("| regexp `", 1)[1].split("`", 1)[0])


@pytest.mark.parametrize(
    ("line", "fields"),
    [
        (
            'level=info msg="(k8s-traefik-agent/crowdsec) crowdsecurity/http-probing by ip '
            '192.0.2.7 (NL/64500) : 4h ban on Ip 192.0.2.7" module=db',
            {
                "reason": "crowdsecurity/http-probing",
                "ip": "192.0.2.7",
                "country": "NL",
                "asn": "64500",
                "length": "4h",
            },
        ),
        (
            'level=info msg="(localhost/crowdsec) crowdsecurity/appsec-vpatch by ip '
            '2001:db8::7 : 4h ban on Ip 2001:db8::7" module=db',
            {
                "reason": "crowdsecurity/appsec-vpatch",
                "ip": "2001:db8::7",
                "country": None,
                "asn": None,
                "length": "4h",
            },
        ),
    ],
)
def test_the_bans_board_reads_the_engines_ban_line(line, fields):
    expr = _expr("crowdsec-bans.json", "Bans, newest first")
    assert '|= " ban on "' in expr and " ban on " in line
    match = _regexp(expr).search(line)
    assert match and match.groupdict() == fields


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("Blocklisted + re-searched [Sonarr] A.Release — not an upgrade", True),
        ("Imported [Lidarr] An Album", True),
        ("DOWN autofix-bridge error: timed out", True),
        ("OK   queue clean (Sonarr, Radarr)", False),
        ("autofix-bridge starting (interval=300s, dry_run=False, once=False)", False),
    ],
)
def test_the_media_board_shows_autofix_actions_and_hides_its_idle_cycles(line, shown):
    expr = _expr("media-downloads.json", "What happened")
    hidden = re.search(r'!~ "([^"]+)"', expr)
    assert hidden
    assert (re.search(hidden[1], line) is None) is shown


def test_the_media_board_names_a_repaired_file_without_its_directory():
    pattern = _regexp(_expr("media-downloads.json", "What happened", "C"))
    line = "daniel-box mkv-attachment-repair[12]: /srv/media/tv/Show (2025)/Season 01/Ep.mkv"
    match = pattern.search(line)
    assert match and match["what"] == "Ep.mkv"


@pytest.mark.parametrize(
    ("line", "what"),
    [
        (
            "[Info] DownloadService: Report sent to qBittorrent. Indexer X. A.Release",
            "Report sent to qBittorrent. Indexer X. A.Release",
        ),
        (
            "[Info] DownloadService: Report for A Film (2020) sent to qBittorrent from indexer X",
            "Report for A Film (2020) sent to qBittorrent from indexer X",
        ),
    ],
    ids=["sonarr and lidarr", "radarr"],
)
def test_the_media_board_shows_each_apps_grab_line(line, what):
    expr = _expr("media-downloads.json", "What happened", "B")
    shown = re.search(r'\|~ "([^"]+)"', expr)
    assert shown and re.search(shown[1].replace("\\\\", "\\"), line)
    match = _regexp(expr).search(line)
    assert match and match["what"] == what
