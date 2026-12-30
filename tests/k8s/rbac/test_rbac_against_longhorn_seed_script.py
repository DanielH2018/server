"""The longhorn-seed CronJob's rendered RBAC grants every call its script makes.

The other REST-client Jobs' cases, and how a case works, are in test_rbac_against_rest_script.py.

Run: uv run pytest tests/k8s/rbac/test_rbac_against_longhorn_seed_script.py
"""

from datetime import UTC, datetime

from _script_rbac import (
    grants,
    missing,
    recorder,
    rest_needs,
    role_docs,
    role_script,
)


def _seed_calls(monkeypatch) -> list[tuple[str, str]]:
    """The longhorn-seed CronJob's calls on a run that seeds one new weekly-shard volume."""
    script = role_script(monkeypatch, "longhorn-seed", "longhorn_seed")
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

    def reply(method: str, path: str) -> tuple[int, dict]:
        resource = path.rsplit("/", 1)[1]
        if method == "GET" and resource in lists:
            return 200, {"items": lists[resource]}
        return 200 if method == "GET" else 201, {"status": {"readyToUse": True}}

    kube, calls = recorder(script.Kube, reply)
    now = datetime(2026, 12, 20, tzinfo=UTC)
    assert script.main([], kube, now, sleep=lambda _: None) == 0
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
        ("longhorn-system", "longhorn.io", "snapshots", "get", "seed-1-20261220"),
        ("longhorn-system", "longhorn.io", "backups", "create", None),
    }
    docs = role_docs("longhorn-seed", "rbac.yaml")
    granted = grants(docs, "longhorn-system", "longhorn-seed")
    assert missing(needs, granted) == []
