"""The longhorn-seed CronJob's rendered RBAC grants every call its script makes.

The script calls the API server through its own `Kube` client, so a subclass records each
`(method, path)` pair, and `_script_rbac.rest_needs` reads the needs from those. The case pins
the grant set, so a recorder that stopped recording cannot pass on an empty set. The other
REST-client Jobs' cases are in test_rbac_against_rest_script.py.

Run: uv run pytest tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py
"""

import importlib
import sys

from _helpers import K8S_ROLES
from _k8s_render import render_role_template
from _script_rbac import grants, missing, rest_needs
from lib import yaml_fast
from lib.json_types import as_object_list


def _seed_calls(monkeypatch) -> list[tuple[str, str]]:
    """The longhorn-seed CronJob's calls on a run that seeds one new weekly-shard volume."""
    monkeypatch.syspath_prepend(str(K8S_ROLES / "longhorn-seed" / "files"))
    monkeypatch.setitem(
        sys.modules,
        "seed_backup",
        importlib.import_module("lib.longhorn_lib.seed_backup"),
    )
    script = importlib.import_module("longhorn_seed")
    calls = []
    lists = {
        "volumes": [
            {
                "metadata": {
                    "name": "pvc-1",
                    "labels": {
                        "recurring-job-group.longhorn.io/weekly-backup-d3": "enabled"
                    },
                },
            }
        ],
        "backups": [],
        "snapshots": [],
        "backuptargets": [
            {
                "metadata": {"name": "default"},
                "spec": {"backupTargetURL": "s3://b@us/"},
                "status": {"available": True},
            }
        ],
        "recurringjobs": [
            {
                "metadata": {"name": "weekly-backup-d3"},
                "spec": {"groups": ["weekly-backup-d3"]},
            }
        ],
    }

    class Recorder(script.Kube):
        def __init__(self):
            super().__init__("https://api", "token")

        def call(self, method, path, body=None):
            calls.append((method, path))
            resource = path.rsplit("/", 1)[1]
            if method == "GET" and resource in lists:
                return 200, {"items": lists[resource]}
            return 200 if method == "GET" else 201, {"status": {"readyToUse": True}}

    assert script.main([], Recorder(), sleep=lambda _: None) == 0
    assert [m for m, _ in calls].count("POST") == 2
    return calls


def test_the_longhorn_seed_role_grants_every_call_its_script_makes(monkeypatch) -> None:
    # fact: k8s/roles/longhorn-seed/CLAUDE.md#What it writes, and how often (the autonomous-role contract)
    needs = rest_needs(_seed_calls(monkeypatch))
    assert needs == {
        ("longhorn-system", "longhorn.io", "volumes", "list", None),
        ("longhorn-system", "longhorn.io", "backups", "list", None),
        ("longhorn-system", "longhorn.io", "backuptargets", "list", None),
        ("longhorn-system", "longhorn.io", "recurringjobs", "list", None),
        ("longhorn-system", "longhorn.io", "snapshots", "list", None),
        ("longhorn-system", "longhorn.io", "snapshots", "create", None),
        ("longhorn-system", "longhorn.io", "snapshots", "get", "seed-1"),
        ("longhorn-system", "longhorn.io", "backups", "create", None),
    }
    docs = as_object_list(
        list(
            yaml_fast.safe_load_all(render_role_template("longhorn-seed", "rbac.yaml"))
        ),
        "longhorn-seed rbac.yaml",
    )
    granted = grants(docs, "longhorn-system", "longhorn-seed")
    assert missing(needs, granted) == []
