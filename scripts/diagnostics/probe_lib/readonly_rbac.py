"""`probe.py readonly-rbac` — is the read-only ServiceAccount still read-only?

Split out of probe_lib/health.py, which carried three unrelated subcommands (health, readonly-rbac,
vip-placement) in one file. `promote` and Flux are meant to be the write path to this cluster's
workloads, and every agent session's kubectl authenticates as
system:serviceaccount:kube-system:homelab-readonly — this is the check that notices if that
ever widens.

A call that fails in transport exits 1, as a denial does, so `rbac_answer` reads the `yes` or
`no` that `kubectl auth can-i` prints and never the exit code. `READONLY_ALLOWED` is the positive
control: an account that is refused everything answers a real `no` to every denied verb, so prove
the access works before reading anything into what it refuses. The netpol probe Jobs use the same
control-first pattern.
"""

import argparse
import subprocess
from collections.abc import Callable

from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core

from lib import observability
from lib.exit_codes import PROBE_UNREADABLE
from lib.kubectl import DEFAULT_CLUSTER, kubectl, kubectl_argv

# What plain `kubectl` must NEVER be able to do: every session's kubectl is `homelab-readonly`, so a
# widening silently breaks the guarantee.
READONLY_DENIED = (
    ("get", "secrets"),
    ("list", "secrets"),
    ("create", "pods"),
    ("delete", "pods"),
)

# Positive control: a probe checking only denials passes for an account that can do nothing.
READONLY_ALLOWED = (("get", "pods"), ("list", "deployments"))


def can_i_args(verb: str, resource: str, namespace: str) -> list[str]:
    """`kubectl auth can-i`, which answers from RBAC without attempting the operation.

    Asking RBAC rather than trying the write is deliberate: a `create pods` probe that
    actually created a pod would be a write to a cluster whose whole point is that Ansible is
    the only write path.
    """
    return [
        "auth",
        "can-i",
        verb,
        resource,
        "-n",
        namespace,
    ]


def rbac_answer(proc: subprocess.CompletedProcess[str]) -> bool:
    """Whether a finished `kubectl auth can-i` answered `yes`.

    A denial prints `no`, or `no - <reason>`, on stdout. A call that never reached RBAC exits 1
    too, with its error on stderr and no answer.

    Raises:
        observability.Unreadable: stdout does not open with either answer.
    """
    answer = proc.stdout.split(maxsplit=1)[:1]
    if answer not in (["yes"], ["no"]):
        raise observability.Unreadable(
            f"kubectl auth can-i gave no answer (exit {proc.returncode}): "
            f"{proc.stderr.strip()[-300:]}"
        )
    return answer == ["yes"]


def format_readonly_rbac(
    denied_results: dict[tuple[str, str], bool],
    allowed_results: dict[tuple[str, str], bool],
) -> tuple[str, int]:
    """Render the RBAC verdict.

    `denied_results` / `allowed_results` map (verb, resource) -> bool "the SA is permitted".
    Fails (1) when a denied verb became permitted, which is privilege creep. A refused control
    verb is PROBE_UNREADABLE (75) instead: the probe could not look, so it concludes nothing.
    """
    lines = []
    creep = sorted(f"{v} {r}" for (v, r), ok in denied_results.items() if ok)
    lost = sorted(f"{v} {r}" for (v, r), ok in allowed_results.items() if not ok)

    for (verb, resource), ok in sorted(allowed_results.items()):
        lines.append(
            f"  control  {verb:<7} {resource:<12} {'allowed' if ok else 'REFUSED'}"
        )
    for (verb, resource), ok in sorted(denied_results.items()):
        lines.append(
            f"  denied   {verb:<7} {resource:<12} {'PERMITTED' if ok else 'forbidden'}"
        )

    lines.append("")
    if lost:
        lines.append(
            "INCONCLUSIVE: the control verbs were refused, so the denials above prove "
            "nothing — an account with no access is refused everything. Fix access first: "
            + ", ".join(lost)
        )
        return "\n".join(lines), PROBE_UNREADABLE
    if creep:
        lines.append(
            "FAIL: the read-only ServiceAccount is now PERMITTED verbs it must never hold. "
            "`promote` and Flux are meant to be the only write path to its workloads: "
            + ", ".join(creep)
        )
        return "\n".join(lines), 1
    lines.append("OK: read-only ServiceAccount holds none of the denied verbs.")
    return "\n".join(lines), 0


def run_readonly_rbac(
    ns: argparse.Namespace,
    run: Callable[..., subprocess.CompletedProcess[str]] = kubectl,
) -> int:
    """Assert plain kubectl is still read-only (read-only itself: `auth can-i`, no writes).

    `run` replaces `lib.kubectl.kubectl`, for a test.

    Raises:
        observability.Unreadable: a verb got no answer, so nothing can be concluded.
    """
    namespace = getattr(ns, "namespace", None) or core.k8s_namespace()

    def permitted(verb: str, resource: str) -> bool:
        args = can_i_args(verb, resource, namespace)
        return rbac_answer(run(DEFAULT_CLUSTER, *args))

    if getattr(ns, "dry_run", False):
        for verb, resource in READONLY_ALLOWED + READONLY_DENIED:
            print(" ".join(kubectl_argv(*can_i_args(verb, resource, namespace))))
        return 0

    allowed = {pair: permitted(*pair) for pair in READONLY_ALLOWED}
    denied = {pair: permitted(*pair) for pair in READONLY_DENIED}
    text, code = format_readonly_rbac(denied, allowed)
    print(text)
    return code


def _arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--namespace", help="namespace to ask about (default: the workload one)"
    )
    flag(parser, "--dry-run", "print the can-i calls without making them")


READONLY_RBAC = Subcommand(
    name="readonly-rbac",
    summary="assert plain kubectl is still read-only (exit 1 on privilege creep)",
    help="assert plain kubectl is still read-only. A refused control verb, or a verb that "
    "got no answer, is the unreadable exit. Uses `auth can-i`, writes nothing.",
    arguments=_arguments,
    run=run_readonly_rbac,
    exits=("still read-only", "privilege creep"),
)
