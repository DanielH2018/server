"""`probe.py readonly-rbac` — is the read-only ServiceAccount still read-only?

Split out of probe_lib/health.py, which carried three unrelated subcommands (health, readonly-rbac,
vip-placement) in one file. Ansible is meant to be the only write path to this cluster, and
every agent session's kubectl authenticates as
system:serviceaccount:kube-system:homelab-readonly — this is the check that notices if that
ever widens.

A probe that only checks DENIALS passes when kubectl is broken outright — no kubeconfig, no
cluster, wrong context — because every call fails then too. `READONLY_ALLOWED` is the positive
control: prove the tool works before reading anything into what it refuses, the same
control-first pattern the netpol probe Jobs use.
"""

import argparse

from diagnostics.probe_lib.cli_parser import Subcommand, flag

# Use `core.<name>` for anything tests monkeypatch: a `from core import` binds a snapshot the patch
# never reaches.
from diagnostics.probe_lib import core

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

# Positive control: a probe checking only denials passes when kubectl is broken outright.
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
        "--quiet",
    ]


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
            "INCONCLUSIVE: the control verbs were refused, so the denials below prove "
            "nothing — a broken kubeconfig refuses everything. Fix access first: "
            + ", ".join(lost)
        )
        return "\n".join(lines), PROBE_UNREADABLE
    if creep:
        lines.append(
            "FAIL: the read-only ServiceAccount is now PERMITTED verbs it must never hold. "
            "Ansible is meant to be the only write path to this cluster: "
            + ", ".join(creep)
        )
        return "\n".join(lines), 1
    lines.append("OK: read-only ServiceAccount holds none of the denied verbs.")
    return "\n".join(lines), 0


def run_readonly_rbac(ns: argparse.Namespace) -> int:
    """Assert plain kubectl is still read-only (read-only itself: `auth can-i`, no writes)."""
    namespace = getattr(ns, "namespace", None) or core.k8s_namespace()
    cluster = getattr(ns, "cluster", DEFAULT_CLUSTER)

    def permitted(verb: str, resource: str) -> bool:
        proc = kubectl(cluster, *can_i_args(verb, resource, namespace))
        return proc.returncode == 0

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
    help="assert plain kubectl is still read-only. A refused control verb means nothing can "
    "be concluded, which is the unreadable exit. Uses `auth can-i`, writes nothing.",
    arguments=_arguments,
    run=run_readonly_rbac,
    exits=("still read-only", "privilege creep"),
)
