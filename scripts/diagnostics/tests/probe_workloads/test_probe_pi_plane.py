"""`probe.py targets` and `probe.py targets --pi`, the first read of what Prometheus scrapes."""

import argparse
import json

import pytest

from diagnostics import probe
from diagnostics.probe_lib import pi_plane
from lib import observability
from lib.json_types import JsonObject


PROMETHEUS_TEMPLATE_TEXT = pi_plane.PROMETHEUS_TEMPLATE_PATH.read_text()


def test_declared_pi_job_names_finds_the_pis_one_job():
    assert pi_plane.declared_pi_job_names(PROMETHEUS_TEMPLATE_TEXT) == {"node-pi"}


def _target(
    pool, health="up", origin="daniel-pi0", last_error="", job=None
) -> JsonObject:
    labels: JsonObject = {"origin": origin, "instance": origin}
    if job:
        labels["job"] = job
    return {
        "scrapePool": pool,
        "health": health,
        "labels": labels,
        "lastError": last_error,
    }


def _targets_body(*active: JsonObject) -> JsonObject:
    """Prometheus' answer to `/api/v1/targets` with `active` as its targets."""
    return {"status": "success", "data": {"activeTargets": list(active)}}


def test_format_pi_targets_all_up_is_clean():
    declared = {"node-pi", "other-pi"}
    active = [_target("node-pi"), _target("other-pi")]
    text, code = pi_plane.format_pi_targets(declared, active)
    assert code == 0
    assert "2/2 daniel-pi0 targets up" in text


def test_format_pi_targets_flags_a_down_job():
    declared = {"node-pi", "other-pi"}
    active = [
        _target("node-pi"),
        _target("other-pi", health="down", last_error="timeout"),
    ]
    text, code = pi_plane.format_pi_targets(declared, active)
    assert code == 1
    assert "other-pi: down — timeout" in text


def test_run_pi_targets_end_to_end_reports_a_missing_job(capsys):
    def fake_fetch(url, resolve=None):
        return json.dumps(_targets_body(_target("node")))

    client = observability.Client(fetch=fake_fetch)

    assert pi_plane.run_pi_targets(argparse.Namespace(dry_run=False), client) == 1
    out = capsys.readouterr().out
    assert "node-pi: MISSING" in out


def test_run_targets_prints_the_count(capsys):
    payload = _targets_body(_target("node"))

    code = pi_plane.run_targets(
        argparse.Namespace(pi=False, dry_run=False, json=False),
        client=observability.Client(
            fetch=lambda url, resolve=None: json.dumps(payload)
        ),
    )
    assert code == 0
    assert capsys.readouterr().out == "1/1 targets up\n"


def test_run_targets_with_no_target_listed_is_unreadable(capsys):
    client = observability.Client(fetch=lambda *_, **__: json.dumps(_targets_body()))
    with pytest.raises(observability.Unreadable):
        pi_plane.run_targets(
            argparse.Namespace(pi=False, dry_run=False, json=False), client=client
        )
    assert "targets up" not in capsys.readouterr().out


def _run_targets_one_down():
    """Run plain `targets` on one up target and one down `terraria-stats` target."""
    target = _target(
        "terraria-stats", health="down", last_error="refused", job="terraria-stats"
    )
    payload = _targets_body(_target("node"), target)

    return pi_plane.run_targets(
        argparse.Namespace(pi=False, dry_run=False, json=False),
        client=observability.Client(
            fetch=lambda url, resolve=None: json.dumps(payload)
        ),
    )


def test_run_targets_fails_a_down_target(capsys):
    assert _run_targets_one_down() == 1
    assert capsys.readouterr().out.splitlines() == [
        "1/2 targets up",
        "  ✗ terraria-stats [daniel-pi0] refused",
    ]


def test_plain_targets_names_a_verdict_and_json_names_none():
    """Plain `targets` judges; `--json` is the raw document the SessionStart hook parses."""
    from diagnostics.probe_lib.subcommands import build_parser

    parse = build_parser().parse_args
    assert probe.verdict_path(parse(["targets"])) == "targets"
    assert probe.verdict_path(parse(["targets", "--json"])) is None
