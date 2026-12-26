#!/usr/bin/env python3
"""Tests for the Grafana dashboard validator.

Grafana does not resolve a duplicate uid by picking a winner — its file provisioner disables
database writes for the whole provider, so ONE duplicated pair freezes every dashboard in the
estate at its last-written version while the pod stays 1/1 Running and its health probe stays
green.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_grafana_dashboard_uids.py
"""

import json
import os
import re
import shutil
import sys
from pathlib import Path

from lib import proc_testing
from validate import grafana_dashboard_uids as vgd


def test_one_file_per_uid_is_clean():
    """The accepting half. A rule that flagged every uid would pass the test above too."""
    assert (
        vgd.duplicate_dashboard_uids(
            {"a": ["AI/a.json"], "b": ["Apps/b.json"], "c": ["Logs/c.json"]}
        )
        == []
    )


def test_every_duplicated_uid_is_reported_not_just_the_first():
    """Eight pairs existed at once; reporting only the first would mean eight fix-and-rerun
    cycles to clear them."""
    errors = vgd.duplicate_dashboard_uids(
        {"a": ["x.json", "y.json"], "b": ["p.json", "q.json"], "c": ["ok.json"]}
    )
    assert len(errors) == 2


# Named members rather than a count: a renamed dashboards directory makes every real-tree assertion
# pass over zero boards. Do not shrink the set to make a failure go away.
REQUIRED_DASHBOARD_UIDS = frozenset(
    {
        "claude-code-otel",
        "exportarr-arr-stack",
        "homelab-hardware-thermal",
        "landings",
        "longhorn-storage",
        "ups-power-battery",
    }
)


def test_the_real_tree_has_no_duplicate_uids():
    """The regression guard over the real dashboards."""
    assert set(vgd.dashboard_uids()) >= REQUIRED_DASHBOARD_UIDS
    assert [e for e in vgd.validate() if "claimed by" in e] == []


def test_the_real_tree_resolves_every_datasource_uid():
    """The other real-tree assertion, carrying the same non-vacuity check.

    A datasource ref that resolves to nothing renders a silent "No data" panel.
    """
    assert set(vgd.dashboard_uids()) >= REQUIRED_DASHBOARD_UIDS
    assert [e for e in vgd.validate() if "not provisioned" in e] == []


def test_validate_catches_a_duplicate_written_to_disk(tmp_path):
    """Binds duplicate_dashboard_uids() into validate()'s file walk.

    Testing only the pure helper would pass even if validate() never collected the uids — the
    inert-check shape.
    """
    board = {
        "uid": "shared-uid",
        "title": "Board",
        "panels": [],
        "annotations": {"list": []},
    }
    (tmp_path / "one.json").write_text(json.dumps(board))
    (tmp_path / "two.json").write_text(json.dumps(board))

    errors = vgd.validate(dashboards_dir=tmp_path)
    assert any("shared-uid" in e and "claimed by 2 files" in e for e in errors)


def test_validate_passes_two_boards_with_distinct_uids(tmp_path):
    """The accepting mirror of the file-walk test."""
    for name, uid in (("one.json", "uid-a"), ("two.json", "uid-b")):
        (tmp_path / name).write_text(
            json.dumps(
                {"uid": uid, "title": name, "panels": [], "annotations": {"list": []}}
            )
        )
    assert [e for e in vgd.validate(dashboards_dir=tmp_path) if "claimed by" in e] == []


def test_main_prints_each_error_as_a_fail_line_on_stderr(tmp_path):
    """`[FAIL] <path>: <reason>` on stderr, the shape every validator shares.

    The script finds its repo from its own location, so a copy of `scripts/lib` and
    `scripts/validate`, on `PYTHONPATH` as a launcher puts it, runs unpatched against a scratch tree holding one board with an unprovisioned uid.
    """
    scripts = Path(vgd.__file__).resolve().parents[1]
    for package in ("lib", "validate"):
        shutil.copytree(
            scripts / package,
            tmp_path / "scripts" / package,
            ignore=shutil.ignore_patterns("tests", "__pycache__"),
        )
    role = tmp_path / "k8s/roles/observability"
    (role / "templates/config").mkdir(parents=True)
    (role / "templates/config/grafana-datasources.yaml.j2").write_text(
        "datasources:\n  - name: Prometheus\n    uid: prometheus\n"
    )
    (role / "templates/config/grafana-sports-datasource.yaml.j2").write_text(
        "datasources:\n  - name: Sports\n    uid: sports\n"
    )
    (role / "templates/config/grafana-warehouse-datasource.yaml.j2").write_text(
        "datasources:\n  - name: Warehouse\n    uid: warehouse\n"
    )
    (role / "files/dashboards").mkdir(parents=True)
    board = {
        "uid": "u",
        "title": "Board",
        "panels": [{"title": "P", "datasource": {"uid": "not-provisioned"}}],
    }
    (role / "files/dashboards/board.json").write_text(json.dumps(board))

    run = proc_testing.run(
        [sys.executable, str(tmp_path / "scripts/validate/grafana_dashboard_uids.py")],
        env={**os.environ, "PYTHONPATH": str(tmp_path / "scripts")},
    )
    assert run.returncode == 1, run.stdout + run.stderr
    path = "k8s/roles/observability/files/dashboards/board.json"
    assert re.search(
        rf"^\s*\[FAIL\] {re.escape(path)}: datasource uid 'not-provisioned'",
        run.stderr,
        re.M,
    ), run.stdout + run.stderr
