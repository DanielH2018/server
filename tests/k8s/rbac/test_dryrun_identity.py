"""The pre-merge dry-run identity can apply what the render emits, and only as a dry run.

`k8s/roles/cluster-base/templates/dryrun-rbac.yaml.j2` renders the ServiceAccount, its
ClusterRole and the admission policy that makes every request it sends a dry run.
`scripts/validate/cluster_dry_run.py` applies the stub render as that identity. The policy's CEL
runs here through `tests/_admission_cel.py`.

Run: uv run pytest tests/k8s/rbac/test_dryrun_identity.py
"""

from _admission_cel import verdicts
from _helpers import REPO, load_defaults
from _k8s_render import render_role_template
from lib import yaml_fast
from validate.cluster_dry_run import (
    SKIPPED_GROUPS,
    api_group,
    is_skipped,
    render_selection,
)

CLUSTER_BASE = REPO / "k8s/roles/cluster-base"
# Kinds the census must find, so a render that stops yielding them cannot pass vacuously. The
# Jobs come only from the generated `-precheck`, `-verify` and `-prepull` tags, which a
# per-role render leaves out.
MUST_FIND = frozenset(
    {
        ("apps", "Deployment"),
        ("", "ConfigMap"),
        ("traefik.io", "IngressRoute"),
        ("batch", "Job"),
    }
)


def _plural(kind: str) -> str:
    lower = kind.lower()
    if lower.endswith("y"):
        return lower[:-1] + "ies"
    if lower.endswith("s"):
        return lower + "es"
    return lower + "s"


def _ungranted(
    kinds: set[tuple[str, str]], granted: dict[str, list[str]]
) -> set[tuple[str, str]]:
    """The (group, kind) pairs the dry run applies that `granted` gives no resource for."""
    return {
        (group, kind)
        for group, kind in kinds
        if not is_skipped(group, kind) and _plural(kind) not in granted.get(group, [])
    }


def _applied_kinds() -> set[tuple[str, str]]:
    """The kinds of what `cluster_dry_run.py` sends kubectl for a full render."""
    return {
        (api_group(doc["apiVersion"]), doc["kind"])
        for doc in render_selection(None).applied
    }


def _docs() -> dict[str, dict]:
    return {
        doc["kind"]: doc
        for doc in yaml_fast.safe_load_all(
            render_role_template("cluster-base", "dryrun-rbac.yaml.j2")
        )
        if doc
    }


def test_every_kind_the_dry_run_applies_is_granted() -> None:
    """A kind the ClusterRole omits fails the dry run as Forbidden, not as a manifest error."""
    # fact: k8s/roles/cluster-base/CLAUDE.md#At a glance
    kinds = _applied_kinds()
    assert MUST_FIND <= kinds, MUST_FIND - kinds
    granted = load_defaults(CLUSTER_BASE)["cluster_base_dryrun_resources"]
    assert _ungranted(kinds, granted) == set()


def test_a_resource_dropped_from_the_grant_is_flagged() -> None:
    granted = {"apps": ["daemonsets"]}
    assert _ungranted({("apps", "Deployment"), ("apps", "DaemonSet")}, granted) == {
        ("apps", "Deployment")
    }


def test_the_role_grants_create_and_patch_on_no_secret_rbac_or_subresource() -> None:
    rules = _docs()["ClusterRole"]["rules"]
    assert rules
    for rule in rules:
        assert rule["verbs"] == ["create", "patch"], rule
        for group in rule["apiGroups"]:
            for resource in rule["resources"]:
                assert "/" not in resource and "*" not in resource, rule
                assert group not in SKIPPED_GROUPS, rule
                assert (group, resource) != ("", "secrets"), rule


def _verdicts(
    policy: dict, username: str, dry_run: bool, resource: str = "configmaps"
) -> dict[str, bool]:
    request = {
        "operation": "CREATE",
        "dryRun": dry_run,
        "resource": {"group": "", "resource": resource},
        "userInfo": {"username": username},
    }
    return verdicts(policy, request, {"metadata": {"name": "x"}}, None)


def test_the_policy_denies_every_non_dry_run_and_every_secret_request_of_the_identity() -> (
    None
):
    docs = _docs()
    account = docs["ServiceAccount"]["metadata"]
    policy, binding = (
        docs["ValidatingAdmissionPolicy"],
        docs["ValidatingAdmissionPolicyBinding"],
    )
    spec = policy["spec"]
    assert spec["failurePolicy"] == "Fail"
    assert spec["matchConstraints"]["resourceRules"] == [
        {
            "apiGroups": ["*"],
            "apiVersions": ["*"],
            "resources": ["*/*"],
            "operations": ["*"],
        }
    ]
    username = f"system:serviceaccount:{account['namespace']}:{account['name']}"
    assert [c["expression"] for c in spec["matchConditions"]] == [
        f"request.userInfo.username == '{username}'"
    ]
    refused = {
        case: [message for message, ok in results.items() if not ok]
        for case, results in {
            "dry-run apply": _verdicts(policy, username, dry_run=True),
            "real apply": _verdicts(policy, username, dry_run=False),
            "dry-run Secret": _verdicts(
                policy, username, dry_run=True, resource="secrets"
            ),
            "another identity": _verdicts(
                policy, "system:serviceaccount:flux-system:x", dry_run=False
            ),
        }.items()
    }
    assert refused["dry-run apply"] == []
    assert refused["another identity"] == []
    assert len(refused["real apply"]) == 1, refused
    assert "dry-run requests only" in refused["real apply"][0]
    assert len(refused["dry-run Secret"]) == 1, refused
    assert "never touches a Secret" in refused["dry-run Secret"][0]
    assert binding["spec"]["policyName"] == policy["metadata"]["name"]
    assert binding["spec"]["validationActions"] == ["Deny"]
