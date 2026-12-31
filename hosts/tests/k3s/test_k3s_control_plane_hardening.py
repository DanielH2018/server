#!/usr/bin/env python3
"""Guards the three control-plane hardening controls, each of which fails while reading green.

The tests read the config drop-in and the audit policy daniel-box's package ships, which is what
k3s reads.

  * Secrets logged at a body-bearing level. `--secrets-encryption` exists to keep Secret
    values out of a plaintext copy on disk; an audit policy at `Request` or `RequestResponse`
    on Secrets writes those same values to a plaintext file on the same disk, cancelling it.

  * PSA at `enforce`. Nothing in this repo would reject the label, and PSA evaluates at pod
    create — so an enforcing label lands green and then refuses the next rollout of a
    privileged workload, hours or days later.

Run: uv run pytest hosts/tests/k3s/test_k3s_control_plane_hardening.py
"""

import functools

import _host_packages
import pytest
from _k8s_render import render_role_template, rendered_k8s_text
from _setup_render import role_context
from lib import yaml_fast
from lib.estate import shared_vars
from lib.json_types import as_object
from lib.repo_paths import K3S_SERVER

AUDIT_POLICY = "/var/lib/rancher/k3s/server/audit.yaml"
SERVER_CONFIG = "/etc/rancher/k3s/config.yaml.d/50-homelab.yaml"


@functools.cache
def _package():
    return _host_packages.package("daniel-box")


def _server_config() -> dict:
    """The server's flags as daniel-box's package ships them in config.yaml.d (H6.4b)."""
    return as_object(
        yaml_fast.safe_load(_package().files[SERVER_CONFIG][0].decode()),
        "k3s server config",
    )


@functools.cache
def _audit_policy() -> dict:
    """The audit policy daniel-box's package ships."""
    return as_object(
        yaml_fast.safe_load(_package().files[AUDIT_POLICY][0].decode()),
        "audit policy",
    )


# G1: secrets encryption


def test_secrets_encryption_is_armed():
    assert _server_config().get("secrets-encryption") is True, (
        "k3s_server_config must set secrets-encryption. Without it every Secret is stored "
        "in etcd as plaintext, and k3s's snapshot schedule ships a copy of that to R2."
    )


# G3: audit logging


def test_audit_flags_are_armed():
    """The apiserver keeps no audit log without the first two, and never rotates it without the rest.

    An unrotated audit log fills the disk disk-health.sh watches.
    """
    armed = {arg.split("=", 1)[0] for arg in _server_config()["kube-apiserver-arg"]}
    assert armed >= {
        "audit-policy-file",
        "audit-log-path",
        "audit-log-maxage",
        "audit-log-maxbackup",
        "audit-log-maxsize",
    }


def test_audit_policy_is_a_valid_policy_document():
    policy = _audit_policy()
    assert policy["apiVersion"] == "audit.k8s.io/v1", policy.get("apiVersion")
    assert policy["kind"] == "Policy", policy.get("kind")
    assert policy["rules"], "An audit policy with no rules logs nothing."
    assert policy["rules"][-1] == {"level": "Metadata"}, (
        "The last rule must be an unqualified catch-all. Requests matching no rule are not "
        "logged, so without it the policy silently covers only what earlier rules name."
    )


def test_secret_bodies_are_never_written_to_the_audit_log():
    """An audit log that leaks what --secrets-encryption protects is worse than none."""
    for rule in _audit_policy()["rules"]:
        if rule.get("level") not in ("Request", "RequestResponse"):
            continue
        named = {
            r
            for entry in rule.get("resources", []) or []
            for r in entry.get("resources", []) or []
        }
        assert "secrets" not in named, (
            f"Audit rule {rule} logs Secret bodies at {rule['level']}. That writes every "
            "credential in the cluster to a plaintext file on the same disk as etcd, "
            "cancelling --secrets-encryption."
        )
        assert not rule.get("resources"), (
            f"Audit rule {rule} logs bodies at {rule['level']}. Keep body-bearing levels off "
            "entirely rather than relying on a resource list to exclude Secrets — the next "
            "resource added to that list is the one nobody re-checks."
        )


KUSTOMIZE_CONTROLLER = "system:serviceaccount:flux-system:kustomize-controller"
LONGHORN_MANAGER = "system:serviceaccount:longhorn-system:longhorn-service-account"
METRICS_SERVER = "system:serviceaccount:kube-system:metrics-server"
JOB_CONTROLLER = "system:serviceaccount:kube-system:job-controller"
CRONJOB_CONTROLLER = "system:serviceaccount:kube-system:cronjob-controller"
READONLY = (
    f"system:serviceaccount:{shared_vars()['k3s_readonly_sa_namespace']}"
    f":{shared_vars()['k3s_readonly_sa_name']}"
)
OPERATOR = "system:admin"


def _groups(user: str) -> set[str]:
    """The groups the apiserver puts `user` in."""
    if user == OPERATOR:
        return {"system:authenticated", "system:masters"}
    namespace = user.split(":")[2]
    return {
        "system:authenticated",
        "system:serviceaccounts",
        f"system:serviceaccounts:{namespace}",
    }


def _audit_level(user: str, verb: str, group: str, resource: str) -> str:
    """The level of the first rule matching a ServiceAccount or user's resource request.

    `resource` takes the policy's `name/subresource` form. A rule naming `nonResourceURLs`
    matches only non-resource requests, so it never matches here.
    """
    for rule in _audit_policy()["rules"]:
        if rule.get("nonResourceURLs"):
            continue
        if rule.get("users") and user not in rule["users"]:
            continue
        if rule.get("userGroups") and not _groups(user) & set(rule["userGroups"]):
            continue
        if rule.get("verbs") and verb not in rule["verbs"]:
            continue
        entries = rule.get("resources")
        if entries and not any(
            entry.get("group", "") == group
            and resource in (entry.get("resources") or [])
            for entry in entries
        ):
            continue
        return rule["level"]
    return "None"


@pytest.mark.parametrize(
    ("user", "verb", "group", "resource", "level"),
    [
        (
            KUSTOMIZE_CONTROLLER,
            "patch",
            "kustomize.toolkit.fluxcd.io",
            "kustomizations/status",
            "None",
        ),
        (LONGHORN_MANAGER, "update", "longhorn.io", "engines/status", "None"),
        (LONGHORN_MANAGER, "update", "longhorn.io", "volumes/status", "None"),
        (LONGHORN_MANAGER, "update", "longhorn.io", "instancemanagers/status", "None"),
        (
            METRICS_SERVER,
            "create",
            "authorization.k8s.io",
            "subjectaccessreviews",
            "None",
        ),
        (JOB_CONTROLLER, "update", "batch", "jobs/status", "None"),
        (CRONJOB_CONTROLLER, "update", "batch", "cronjobs/status", "None"),
        (KUSTOMIZE_CONTROLLER, "patch", "", "events", "None"),
        (KUSTOMIZE_CONTROLLER, "create", "events.k8s.io", "events", "None"),
        # The same writes by anyone but the owning controller stay logged.
        (
            OPERATOR,
            "patch",
            "kustomize.toolkit.fluxcd.io",
            "kustomizations/status",
            "Metadata",
        ),
        (KUSTOMIZE_CONTROLLER, "update", "longhorn.io", "volumes/status", "Metadata"),
        (
            OPERATOR,
            "create",
            "authorization.k8s.io",
            "subjectaccessreviews",
            "Metadata",
        ),
        (OPERATOR, "update", "batch", "jobs/status", "Metadata"),
        (OPERATOR, "delete", "", "events", "Metadata"),
        # The controllers' other writes stay logged.
        (
            KUSTOMIZE_CONTROLLER,
            "patch",
            "kustomize.toolkit.fluxcd.io",
            "kustomizations",
            "Metadata",
        ),
        (KUSTOMIZE_CONTROLLER, "patch", "", "configmaps", "Metadata"),
        (LONGHORN_MANAGER, "delete", "longhorn.io", "volumes", "Metadata"),
        (CRONJOB_CONTROLLER, "create", "batch", "jobs", "Metadata"),
        (JOB_CONTROLLER, "create", "", "pods", "Metadata"),
        # Encryption defends the etcd snapshot; this rule alone records an API-level Secret read,
        # so no drop above it may name a person or a ServiceAccount.
        *(
            (user, verb, "", "secrets", "Metadata")
            for user in (
                OPERATOR,
                READONLY,
                KUSTOMIZE_CONTROLLER,
                LONGHORN_MANAGER,
                METRICS_SERVER,
            )
            for verb in ("get", "list", "watch")
        ),
    ],
)
def test_controller_status_churn_is_dropped_and_other_writes_are_kept(
    user: str, verb: str, group: str, resource: str, level: str
):
    """The audit stream's largest producers are controller status writes.

    Each drop names the controller's own identity, so the same write by a person still lands.
    """
    assert _audit_level(user, verb, group, resource) == level, (
        f"{user} {verb} {group or 'core'}/{resource} should be audited at {level}. A status "
        "drop that loses its `users` scope hides an operator's write; one that goes missing "
        "puts about half of loki-homelab's audit ingest back."
    )


@pytest.mark.parametrize(
    ("verb", "resource", "level"),
    [
        ("get", "pods/exec", "Metadata"),
        ("get", "pods/attach", "Metadata"),
        ("get", "pods/portforward", "Metadata"),
        ("create", "pods/exec", "Metadata"),
        ("get", "pods/log", "Metadata"),
        ("get", "pods", "None"),
    ],
)
def test_pod_access_is_logged_whichever_verb_opens_it(
    verb: str, resource: str, level: str
):
    """kubectl opens a session as a websocket GET, or as a POST to an older API server."""
    assert _audit_level(OPERATOR, verb, "", resource) == level


def test_alloy_tails_the_audit_log():
    """A log nobody can read is not a control — and the tail has two halves.

    Both halves read the rendered PATH rather than the variable's name in the template. A
    name appearing anywhere, such as a comment or a different directive, would satisfy a name
    check, and the rendered path is what Alloy and the kubelet actually get.
    """
    # Resolved, not raw: `k3s_audit_log_path` is a template over `k3s_audit_log_dir`, which only the
    # render context expands.
    resolved = role_context(K3S_SERVER)
    path, directory = resolved["k3s_audit_log_path"], resolved["k3s_audit_log_dir"]
    # The Alloy config sits in a nested `templates/config/` directory the whole-tree render does not
    # glob.
    config = render_role_template("loki-homelab", "config/config.alloy.j2")
    assert path in config, (
        f"the Alloy config must declare a file source for {path} (k3s_audit_log_path). "
        "Otherwise the audit log is readable only as root on daniel-box, which means in "
        "practice nobody reads it."
    )
    daemonset = rendered_k8s_text("loki-homelab", "alloy-daemonset.yaml")
    assert directory in daemonset, (
        f"the Alloy DaemonSet must hostPath-mount {directory} (k3s_audit_log_dir). A file "
        "source whose path is not mounted into the container tails nothing and reports no "
        "error — the job just quietly finds no targets."
    )


# G2: Pod Security Admission


def test_psa_does_not_enforce():
    """Enforcing today refuses seven workloads in homelab and four in observability."""
    labels = shared_vars()["k8s_psa_labels"]
    assert "pod-security.kubernetes.io/enforce" not in labels, (
        "k8s_psa_labels must not carry an `enforce` level. PSA evaluates at pod create, so "
        "the label applies green and then refuses the next rollout of nut, smartctl-exporter, "
        "node-exporter, registry or any hostPath workload. Read the warn/audit output first, "
        "and split namespaces before enforcing anything."
    )
