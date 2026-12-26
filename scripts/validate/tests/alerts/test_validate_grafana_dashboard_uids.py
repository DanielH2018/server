#!/usr/bin/env python3
"""Tests for the Grafana dashboard validator.

Grafana does not resolve a duplicate uid by picking a winner — its file provisioner disables
database writes for the whole provider, so ONE duplicated pair freezes every dashboard in the
estate at its last-written version while the pod stays 1/1 Running and its health probe stays
green.

Run: uv run pytest scripts/validate/tests/alerts/test_validate_grafana_dashboard_uids.py
"""

import json

from validate import grafana_dashboard_uids as vgd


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


def test_the_real_dashboards_have_unique_uids_and_provisioned_datasources():
    """A datasource ref that resolves to nothing renders a silent "No data" panel."""
    assert set(vgd.dashboard_uids()) >= REQUIRED_DASHBOARD_UIDS
    assert vgd.validate() == []


def test_validate_catches_a_duplicate_written_to_disk(tmp_path):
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


def test_an_unprovisioned_datasource_is_flagged(tmp_path):
    datasources = tmp_path / "datasources.yaml.j2"
    datasources.write_text("datasources:\n  - name: Prometheus\n    uid: prometheus\n")
    panels = [
        {"title": uid, "datasource": {"uid": uid}} for uid in ("prometheus", "gone")
    ]
    (tmp_path / "board.json").write_text(json.dumps({"uid": "u", "panels": panels}))

    assert vgd.validate(tmp_path, [datasources]) == [
        "board.json: datasource uid 'gone' is not provisioned (panel 'gone')"
    ]
