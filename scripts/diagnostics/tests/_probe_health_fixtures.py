"""Fakes shared by the `probe.py health` suites.

They live here rather than in a conftest because the tests call them with arguments.

Import by bare name: pytest puts a test's own directory on `sys.path`, so
`from _probe_health_fixtures import NOW, pods` resolves from any module in this directory.
"""

import json
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from diagnostics.probe_lib import health_alerts
from lib.kubectl import Tools, nodes_args

NOW = datetime(2026, 8, 16, 12, 0, 0, tzinfo=timezone.utc)

# An alert plane with nothing firing. A tag with an ingress route polls it for PROBE_WAIT_S.
QUIET = health_alerts.PromTools(query=lambda promql: [], sleep=lambda s: None)


def fake_kubectl(answer: Callable[[list[str]], object]) -> Tools:
    """A kubectl that serves the prod cluster and answers every other read with `answer`.

    Args:
        answer: takes the arguments after `--kubeconfig <path>` and returns the document to
            print, None for a NotFound, or a CompletedProcess to return as it is.
    """

    def run(argv, timeout):
        args = argv[3:]
        if args == nodes_args():
            doc = {"items": [{"metadata": {"name": "daniel-box"}}]}
        else:
            doc = answer(args)
        if isinstance(doc, subprocess.CompletedProcess):
            return doc
        if doc is None:
            return subprocess.CompletedProcess(argv, 1, "", "Error (NotFound): x")
        return subprocess.CompletedProcess(argv, 0, json.dumps(doc), "")

    return Tools(
        run=run,
        find_tool=lambda name: "/usr/local/bin/kubectl",
        find_kubeconfig=lambda: Path("/tmp/kubeconfig"),
    )


def pods(*containers):
    """A `kubectl get pods -o json` document for one pod.

    Args:
        *containers: `(name, restart_count, finished_at_or_None)` per container, where
            `finished_at` is the RFC3339 string the last termination carries.
    """
    return {
        "items": [
            {
                "metadata": {"name": "svc-abc"},
                "status": {
                    "containerStatuses": [
                        {
                            "name": name,
                            "restartCount": count,
                            "lastState": (
                                {"terminated": {"finishedAt": finished}}
                                if finished
                                else {}
                            ),
                        }
                        for name, count, finished in containers
                    ]
                },
            }
        ]
    }


def current_checkout(role, roles_dir, on_origin):
    """A `stale_reason` for `run_health` that judges every checkout current.

    For a case that reads the repo's own roles. CI tests a PR's head, which sits behind
    origin/master whenever master moved, so the real refusal would read 75 for any role master
    touched since, and the case would test the branch's age instead of the gate.
    """
    return None
