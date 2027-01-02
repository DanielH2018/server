"""A stub cluster for the reaper's entry-point suites: fixture JSON in, kubectl argv out.

Not a test module. `_run` calls `longhorn_reap.main` with a `Kubectl` that answers each `get`
from the fixtures and records every argv, so a suite reads what a run printed, how it exited and
what it deleted.
"""

import contextlib
import io
import json
import subprocess

from backup import longhorn_reap
from lib.operator_kubectl import KubectlFailed


def _volume(name, group=None, state="attached"):
    labels = {}
    if group is not None:
        labels["recurring-job-group.longhorn.io/%s" % group] = "enabled"
    return {"metadata": {"name": name, "labels": labels}, "status": {"state": state}}


def _recurringjob(name, *groups):
    return {"metadata": {"name": name}, "spec": {"groups": list(groups)}}


# The cluster's backup jobs: `daily-backup` owns the `default` group, and each weekly job owns
# the group of its own name.
BACKUP_JOBS = [
    _recurringjob("daily-backup", "default"),
    *(
        _recurringjob("weekly-backup-d%d" % day, "weekly-backup-d%d" % day)
        for day in range(7)
    ),
]


def _backup(name, vol, created, job, state="Completed", pvc=None):
    labels = {"RecurringJob": job} if job else {}
    if pvc:
        # Longhorn writes the PVC into this label as compact JSON, not as a struct.
        labels["KubernetesStatus"] = json.dumps(
            {"pvcName": pvc, "namespace": "homelab"}, separators=(",", ":")
        )
    return {
        "metadata": {"name": name},
        "status": {
            "volumeName": vol,
            "snapshotCreatedAt": created,
            "labels": labels,
            "state": state,
        },
    }


def _run(args, fixtures, *, fail_delete_names=(), null_kinds=()):
    """One command line's `CompletedProcess`, and the argv of each kubectl call it made.

    A kind in `null_kinds` answers a bare `null`, as `kubectl` does for some empty CRD lists.
    """
    bodies = {"recurringjobs": BACKUP_JOBS} | fixtures
    calls = []

    def kubectl(*argv, stdin=None):
        calls.append(list(argv))
        if "delete" in argv:
            name = argv[argv.index("delete") + 2]
            if name in fail_delete_names:
                raise KubectlFailed(f"stub: delete forced to fail for {name}")
            return ""
        kind = argv[argv.index("get") + 1].split(".", 1)[0]
        return json.dumps(
            None if kind in null_kinds else {"items": bodies.get(kind, [])}
        )

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = longhorn_reap.main(list(args), kubectl)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return subprocess.CompletedProcess(
        args, code, out.getvalue(), err.getvalue()
    ), calls


def _delete_names(calls) -> list[str]:
    """The CR name out of each `kubectl delete <resource> <name> ...` argv the stub recorded."""
    return [c[c.index("delete") + 2] for c in calls if "delete" in c]
