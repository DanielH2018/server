#!/usr/bin/env python3
"""Shared transport fixtures for the Longhorn backup-health reader's subprocess tests.

Not a test module. It holds the paths to the reader and to the shared host_lib, the full
required-env builder, the two stub `kubectl` scripts and `run_reader`, which runs the reader
against one of them.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from lib.proc_testing import write_exec
from lib.repo_paths import HOST_LIB_FILES, K3S_FILES, REPO

READER = K3S_FILES / "longhorn_backup_health.py"
# The checkout layout differs from the host's, so the subprocess needs `hosts/lib/` and `scripts/`.
HOST_LIB_DIR = HOST_LIB_FILES
SCRIPTS_ROOT = REPO / "scripts"

# Pinned clock: a fixture stamped `time.time() - age` would measure its age across the suite's
# runtime.
NOW = 1_800_000_000.0

DRILL_NAMESPACE = "homelab"

# The stamp-ConfigMap read as the stubs match it, after `-n <namespace>` is stripped.
DRILL_CM_ARGS = [
    "get",
    "configmap",
    "longhorn-restore-drill-stamps",
    "--ignore-not-found",
    "-o",
    "json",
]


def fresh_drill_cm(**data: str) -> str:
    """`STUB_DRILL_CM`: a stamp ConfigMap whose drill passed an hour before NOW, plus `data`."""
    return json.dumps(
        {
            "kind": "ConfigMap",
            "metadata": {"creationTimestamp": _rfc3339(NOW - 30 * 86400)},
            "data": {"last-success": str(int(NOW - 3600)), **data},
        }
    )


def etcd_snapshots_body(*entries: tuple[str, float, bool]) -> str:
    """`STUB_ETCD_SNAPSHOTS`: one ETCDSnapshotFile per (location, creation epoch, readyToUse)."""
    return json.dumps(
        {
            "items": [
                {
                    "spec": {"location": location},
                    "status": {
                        "creationTime": _rfc3339(created_s),
                        "readyToUse": ready,
                    },
                }
                for location, created_s, ready in entries
            ]
        }
    )


# Runs main(now=NOW) as a subprocess: env parsing, sys.path bootstrap and the up/down contract stay
# real.
# `-P` keeps cwd off sys.path; a non-`__main__` run_name stops the entry line firing a clock-reading
# run.
_MAIN_WITH_NOW = (
    "import pathlib, runpy, sys; "
    "g = runpy.run_path(sys.argv[1], run_name='longhorn_backup_health'); "
    "out = pathlib.Path(sys.argv[2]); "
    "sys.exit(g['main'](out / 'causes', out / 'metrics', now=float(sys.argv[3])))"
)


def reader_argv(out: Path, now: float | None = None) -> list[str]:
    """The subprocess argv that runs the reader — bare, or through main(now=...).

    The reader writes its two files, `causes` and `metrics`, into the directory `out`.
    """
    if now is None:
        return [sys.executable, str(READER), str(out / "causes"), str(out / "metrics")]
    return [
        sys.executable,
        "-P",
        "-c",
        _MAIN_WITH_NOW,
        str(READER),
        str(out),
        repr(now),
    ]


# Cluster object lists the stub kubectls answer, driven by STUB_* env knobs so one test flips the
# cluster.
_CLUSTER_OBJECTS_PY = r"""
import json
import os


def _target(name, default_url):
    url = os.environ.get("STUB_%s_URL" % name.upper(), default_url)
    available = os.environ.get("STUB_%s_AVAILABLE" % name.upper(), "true") == "true"
    status = {"available": available}
    if not available:
        status["conditions"] = [{"message": "STUB_UNAVAILABLE_REASON " + name}]
    annotations = {}
    if name == "default" and os.environ.get("STUB_DEFAULT_ANNOTATION"):
        annotations["kustomize.toolkit.fluxcd.io/reconcile"] = "disabled"
    return {
        "metadata": {"name": name, "annotations": annotations},
        "spec": {"backupTargetURL": url},
        "status": status,
    }


def _targets_body():
    if os.environ.get("STUB_FAIL_TARGET_LIST"):
        sys.stderr.write("STUB_FETCH_FAILED targets\n")
        sys.exit(124)
    items = [
        _target("default", "s3://stub-bucket@stub-region/longhorn"),
        _target("r2", "s3://stub-r2-bucket@auto/longhorn"),
    ]
    drop = os.environ.get("STUB_DROP_TARGET")
    return json.dumps({"items": [i for i in items if i["metadata"]["name"] != drop]})


def _jobs_body():
    daily = os.environ.get("STUB_DAILY_CRON", "30 3 * * *")
    weekly = os.environ.get("STUB_WEEKLY_MINUTE_HOUR", "30 4")
    items = [{"metadata": {"name": "daily-backup"}, "spec": {"cron": daily, "retain": 14}}]
    for day in range(7):
        items.append(
            {
                "metadata": {"name": "weekly-backup-d%d" % day},
                "spec": {"cron": "%s * * %d" % (weekly, day), "retain": 2},
            }
        )
    return json.dumps({"items": items})
"""


def _reader_env(tmp_path, **overrides) -> dict:
    """Every LONGHORN_* env var the reader requires, with permissive defaults a test can override.

    Every one of these is REQUIRED by the reader (`_require_env` et al — no hardcoded fallback),
    so a subprocess test has to set every one or the reader exits nonzero before doing
    anything else. Centralised here so each test only names the ONE
    var it cares about overriding. LONGHORN_BACKUP_KUBECTL is the exception: every subprocess
    test points it at its own stub, so it has no default here.
    """
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{HOST_LIB_DIR}:{SCRIPTS_ROOT}:{env.get('PYTHONPATH', '')}"
    env["STUB_DRILL_CM"] = fresh_drill_cm()
    env["STUB_ETCD_SNAPSHOTS"] = etcd_snapshots_body(
        ("s3://b/offbox", NOW - 3600, True)
    )
    drop_in = tmp_path / "50-homelab.yaml"
    drop_in.write_text('etcd-s3: true\netcd-snapshot-schedule-cron: "0 */12 * * *"\n')
    env.update(
        {
            "LONGHORN_BACKUP_NAMESPACE": "longhorn-system",
            "LONGHORN_BACKUP_KUBECTL_TIMEOUT_S": "30",
            "LONGHORN_BACKUP_MAX_AGE_HOURS": "30",
            "LONGHORN_WEEKLY_BACKUP_MAX_AGE_HOURS": "198",
            "LONGHORN_BACKUP_ERROR_MAX_AGE_HOURS": "24",
            "LONGHORN_RESTORE_DRILL_MAX_AGE_DAYS": "3",
            "LONGHORN_RESTORE_DRILL_COVERAGE_SLACK_DAYS": "5",
            "LONGHORN_RESTORE_DRILL_NAMESPACE": DRILL_NAMESPACE,
            "LONGHORN_ETCD_DROP_IN": str(drop_in),
        }
    )
    env.update(overrides)
    return env


def _rfc3339(epoch: float) -> str:
    import datetime as _dt

    return _dt.datetime.fromtimestamp(epoch, tz=_dt.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _backup_list_body(*backups: tuple[str, str, str]) -> str:
    """`kubectl get backups.longhorn.io -o json`: one Completed backup per (volume, ts, job)."""
    items = [
        {
            "metadata": {"name": f"backup-{volume}"},
            "status": {
                "volumeName": volume,
                "snapshotCreatedAt": snapshot_ts,
                "state": "Completed",
                "size": "1048576",
                "labels": {"RecurringJob": job},
            },
        }
        for volume, snapshot_ts, job in backups
    ]
    return json.dumps({"items": items})


def _volume_item(
    name: str,
    group: str,
    claim: str,
    created_ts: str,
    target: str = "default",
    tier_since: str = "",
) -> dict:
    """One Volume of `kubectl get volumes.longhorn.io -o json`, in `group`."""
    namespace, pvc = claim.split("/")
    annotations = {"homelab/tier-since": tier_since} if tier_since else {}
    return {
        "metadata": {
            "name": name,
            "creationTimestamp": created_ts,
            "labels": {"recurring-job-group.longhorn.io/" + group: "enabled"},
            "annotations": annotations,
        },
        "spec": {"backupTargetName": target},
        "status": {"kubernetesStatus": {"namespace": namespace, "pvcName": pvc}},
    }


def _green_path_stub_kubectl(tmp_path, snapshot_ts: str) -> Path:
    """A stub kubectl answering every query the reader's green path issues, from fixtures.

    Dispatches on argv (after stripping the `-n <namespace>` host_lib.kubectl_runner inserts),
    so it stays exact. Two volumes: `pvc-web-data` in the daily tier and `pvc-weekly-data` in
    weekly shard d4, each with one backup from its own job.

    `STUB_BACKUPS` replaces the backup list and `STUB_VOLUMES` the volume list.

    The restore drill's stamp ConfigMap answers `STUB_DRILL_CM`, and only under
    `DRILL_NAMESPACE`; empty is how `--ignore-not-found` reports an absent ConfigMap.
    `_reader_env` sets it.

    Each dispatch arm carries a branch NAME, and two env knobs turn one named branch red without
    disturbing the others: `STUB_FAIL_BRANCH` makes it exit 124 (host_lib's timeout code)
    and `STUB_NULL_BRANCH` makes it answer the JSON literal `null` with rc 0. That is what lets
    the fetch-failure tests below reuse this one fixture instead of shipping a stub per fetch.
    """
    stub = tmp_path / "stub-kubectl-green"
    script = (
        r"""#!/usr/bin/env python3
import os
import sys
__CLUSTER_OBJECTS__

BACKUP_LIST = __BACKUP_LIST__
VOLUME_LIST = __VOLUME_LIST__

args = sys.argv[1:]
ns = None
if "-n" in args:
    i = args.index("-n")
    ns = args[i + 1]
    args = args[:i] + args[i + 2:]

if args == __DRILL_CM_ARGS__ and ns == "__DRILL_NAMESPACE__":
    branch, body = "drill-stamps", os.environ.get("STUB_DRILL_CM", "")
elif args == ["get", "etcdsnapshotfiles.k3s.cattle.io", "-o", "json"]:
    branch, body = "etcd-snapshots", os.environ.get("STUB_ETCD_SNAPSHOTS", "")
elif args == ["get", "backuptargets.longhorn.io", "-o", "json"]:
    branch, body = "targets", _targets_body()
elif args == ["get", "recurringjobs.longhorn.io", "-o", "json"]:
    branch, body = "jobs", _jobs_body()
elif args == ["get", "backups.longhorn.io", "-o", "json"]:
    branch, body = "backups", os.environ.get("STUB_BACKUPS", BACKUP_LIST)
elif args == ["get", "volumes.longhorn.io", "-o", "json"]:
    branch, body = "volumes", os.environ.get("STUB_VOLUMES", VOLUME_LIST)
else:
    sys.stderr.write("UNEXPECTED ARGS: %r\n" % (args,))
    sys.exit(1)

if branch == os.environ.get("STUB_FAIL_BRANCH"):
    sys.stderr.write("STUB_FETCH_FAILED %s\n" % branch)
    sys.exit(124)
if branch == os.environ.get("STUB_NULL_BRANCH"):
    body = "null"

sys.stdout.write(body)
""".replace("__CLUSTER_OBJECTS__", _CLUSTER_OBJECTS_PY)
        .replace("__DRILL_CM_ARGS__", repr(DRILL_CM_ARGS))
        .replace("__DRILL_NAMESPACE__", DRILL_NAMESPACE)
        .replace(
            "__BACKUP_LIST__",
            repr(
                _backup_list_body(
                    ("pvc-web-data", snapshot_ts, "daily-backup"),
                    ("pvc-weekly-data", snapshot_ts, "weekly-backup-d4"),
                )
            ),
        )
        .replace(
            "__VOLUME_LIST__",
            repr(
                json.dumps(
                    {
                        "items": [
                            _volume_item(
                                "pvc-web-data",
                                "default",
                                "default/web-data",
                                snapshot_ts,
                            ),
                            _volume_item(
                                "pvc-weekly-data",
                                "weekly-backup-d4",
                                "default/weekly-data",
                                snapshot_ts,
                            ),
                        ]
                    }
                )
            ),
        )
    )
    return write_exec(stub, script)


def run_reader(
    tmp_path: Path, stub: Path | None = None, now: float = NOW, **env_overrides: str
) -> str:
    """Run the reader through main(now=...); return its log, then its verdict as the last line.

    `stub` defaults to the green-path kubectl with a one-minute-old backup of each volume, so a
    test names only the knob it turns.
    """
    stub = stub or _green_path_stub_kubectl(tmp_path, _rfc3339(NOW - 60))
    proc = subprocess.run(
        reader_argv(tmp_path, now=now),
        capture_output=True,
        text=True,
        env=_reader_env(tmp_path, LONGHORN_BACKUP_KUBECTL=str(stub), **env_overrides),
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert len(proc.stdout.splitlines()) == 1, proc.stdout
    return proc.stderr + proc.stdout


def verdict(out: str) -> str:
    """The reader's `up|down<TAB>msg` line."""
    return out.splitlines()[-1]


def logged(out: str) -> str:
    """What the reader logged ahead of its verdict."""
    return "\n".join(out.splitlines()[:-1])


def causes(tmp_path: Path) -> list[str]:
    """The problem classes the last `run_reader` in `tmp_path` named."""
    return (tmp_path / "causes").read_text().split()


def _grace_pair_stub_kubectl(
    tmp_path,
    created_ts: str,
    old_backup_ts: str,
    new_target: str = "default",
    tier_since: str = "",
) -> Path:
    """Two daily-tier volumes: `pvc-old` already backed up, `pvc-new` created at `created_ts`.

    `pvc-new` carries `new_target` as its backup target and `tier_since` as its
    `homelab/tier-since` annotation, each blank when empty. `pvc-old` has a matching backup, so
    only `pvc-new`'s fate (graced or uncovered) moves the verdict.
    """
    stub = tmp_path / "stub-kubectl-grace"
    backup_list = _backup_list_body(("pvc-old", old_backup_ts, "daily-backup"))
    volume_list = json.dumps(
        {
            "items": [
                _volume_item("pvc-old", "default", "default/old-data", old_backup_ts),
                _volume_item(
                    "pvc-new",
                    "default",
                    "default/new-data",
                    created_ts,
                    new_target,
                    tier_since,
                ),
            ]
        }
    )
    script = f"""#!/usr/bin/env python3
import os
import sys
__CLUSTER_OBJECTS__

args = sys.argv[1:]
ns = None
if "-n" in args:
    i = args.index("-n")
    ns = args[i + 1]
    args = args[:i] + args[i + 2:]


def emit(text, rc=0):
    sys.stdout.write(text)
    sys.exit(rc)


if args == {DRILL_CM_ARGS!r} and ns == {DRILL_NAMESPACE!r}:
    emit(os.environ.get("STUB_DRILL_CM", ""))
elif args == ["get", "etcdsnapshotfiles.k3s.cattle.io", "-o", "json"]:
    emit(os.environ.get("STUB_ETCD_SNAPSHOTS", ""))
elif args == ["get", "backuptargets.longhorn.io", "-o", "json"]:
    emit(_targets_body())
elif args == ["get", "recurringjobs.longhorn.io", "-o", "json"]:
    emit(_jobs_body())
elif args == ["get", "backups.longhorn.io", "-o", "json"]:
    emit({backup_list!r})
elif args == ["get", "volumes.longhorn.io", "-o", "json"]:
    emit({volume_list!r})
else:
    sys.stderr.write("UNEXPECTED ARGS: %r\\n" % (args,))
    sys.exit(1)
""".replace("__CLUSTER_OBJECTS__", _CLUSTER_OBJECTS_PY)
    return write_exec(stub, script)
