"""What the admission policies refuse on Longhorn's own objects, evaluated as CEL.

`longhorn-images` holds the images Longhorn runs to the ones its maker publishes, and
`longhorn-volume-owners` stops a job that may patch a Volume from giving it an owner.
"""

import re

import pytest
from _admission_cel import verdicts
from _k8s_render import rendered_docs, rendered_role_docs, rendered_tags
from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import K8S_ROLES

UPSTREAM = K8S_ROLES / "longhorn" / "files" / "upstream" / "longhorn.yaml"
RBAC_KIND = re.compile(r"^kind: (Cluster)?Role(Binding)?$", re.MULTILINE)
IMAGE_ARGUMENT = re.compile(r'- (--[a-z-]+-image)\n\s+- "([^"]+)"')
OWN = "docker.io/longhornio/longhorn-engine:v1.0.0"
OTHER = "docker.io/library/busybox:1.0.0"
OWNER = [{"apiVersion": "v1", "kind": "ConfigMap", "name": "gone", "uid": "0"}]


def _policy(role: str, name: str) -> dict:
    (policy,) = [
        doc
        for _, _, doc in rendered_role_docs(role)
        if doc["kind"] == "ValidatingAdmissionPolicy"
        and doc["metadata"]["name"] == name
    ]
    return policy


def _named_image(resource: str, image: str, name: str) -> dict:
    if resource == "engineimages":
        return {"metadata": {"name": "ei-0"}, "spec": {"image": image}}
    return {"metadata": {"name": name}, "value": image}


def _image_verdict(
    resource: str,
    image: str,
    old: str | None = None,
    name: str = "support-bundle-manager-image",
) -> list[bool]:
    request = {
        "operation": "UPDATE" if old else "CREATE",
        "resource": {"group": "longhorn.io", "resource": resource},
    }
    before = _named_image(resource, old, name) if old else None
    policy = _policy("longhorn", "longhorn-images")
    return list(
        verdicts(policy, request, _named_image(resource, image, name), before).values()
    )


@pytest.mark.parametrize("resource", ["engineimages", "settings"])
def test_longhorn_takes_every_image_its_manifest_names(resource: str):
    named = IMAGE_ARGUMENT.findall(UPSTREAM.read_text())
    assert "--engine-image" in dict(named), named
    assert {image: _image_verdict(resource, image) for _, image in named} == {
        image: [True] for _, image in named
    }


@pytest.mark.parametrize("resource", ["engineimages", "settings"])
@pytest.mark.parametrize(
    "image",
    [OTHER, "docker.io/longhornio-x/longhorn-engine:v1.0.0", "", "longhornio/x:1"],
)
def test_longhorn_takes_no_other_image(resource: str, image: str):
    assert _image_verdict(resource, image) == [False]
    assert _image_verdict(resource, image, old=OWN) == [False]


@pytest.mark.parametrize("resource", ["engineimages", "settings"])
def test_an_update_that_keeps_the_image_passes(resource: str):
    assert _image_verdict(resource, OTHER, old=OTHER) == [True]


def test_a_setting_that_names_no_image_is_left_alone():
    assert _image_verdict("settings", "3", name="default-replica-count") == []


def _volume_patchers() -> set[str]:
    """The user name of every account a rendered Role lets change a Longhorn Volume.

    Every step of a tag counts, because a verify step carries its own accounts. Longhorn's are
    left out: the vendored manifest binds them to everything.
    """
    docs: list[dict] = [
        as_object(doc, name)
        for role, tag in rendered_tags().items()
        if role != "longhorn"
        for files in tag.directories().values()
        for name, text in files.items()
        if RBAC_KIND.search(text)
        for doc in yaml_fast.safe_load_all(text)
        if doc
    ]

    def changes_volumes(rule: dict) -> bool:
        return (
            any(group == "longhorn.io" for group in rule.get("apiGroups", []))
            and "volumes" in rule["resources"]
            and not {"patch", "update", "*"}.isdisjoint(rule["verbs"])
        )

    roles = {
        (doc["kind"], doc["metadata"].get("namespace"), doc["metadata"]["name"])
        for doc in docs
        if doc["kind"] in ("Role", "ClusterRole")
        and any(changes_volumes(rule) for rule in doc.get("rules") or [])
    }
    return {
        f"system:serviceaccount:{subject['namespace']}:{subject['name']}"
        for doc in docs
        if doc["kind"] in ("RoleBinding", "ClusterRoleBinding")
        for namespace in (doc["metadata"].get("namespace"), None)
        if (doc["roleRef"]["kind"], namespace, doc["roleRef"]["name"]) in roles
        for subject in doc["subjects"]
    }


def _volume_policies() -> dict[str, dict]:
    """Every rendered policy that judges a Volume update, by name."""
    return {
        doc["metadata"]["name"]: doc
        for _, _, doc in rendered_docs()
        if doc["kind"] == "ValidatingAdmissionPolicy"
        and any(
            "volumes" in rule["resources"] and "UPDATE" in rule["operations"]
            for rule in doc["spec"]["matchConstraints"]["resourceRules"]
        )
    }


def _volume_verdicts(account: str, before: dict, after: dict) -> list[bool]:
    """Every rendered policy's results for one Volume update by `account`."""
    request = {
        "operation": "UPDATE",
        "resource": {"group": "longhorn.io", "resource": "volumes"},
        "userInfo": {"username": account},
    }
    return [
        result
        for policy in _volume_policies().values()
        for result in verdicts(policy, request, after, before).values()
    ]


def _volume(owners: list[dict] | None = None, **spec: str) -> dict:
    metadata: dict = {"name": "pvc-1", "labels": {}}
    if owners:
        metadata["ownerReferences"] = owners
    return {"metadata": metadata, "spec": spec}


def test_no_job_that_may_patch_a_volume_can_give_it_an_owner():
    # fact: k8s/roles/longhorn-reconcile/CLAUDE.md#Report-only first; RBAC stays at list and patch; a volume on two lists or in no group is never guessed at
    patchers = _volume_patchers()
    assert "system:serviceaccount:longhorn-system:longhorn-reconcile" in patchers
    assert "longhorn-volume-owners" in _volume_policies()
    assert [
        account
        for account in sorted(patchers)
        if all(_volume_verdicts(account, _volume(), _volume(OWNER)))
    ] == []


@pytest.mark.parametrize("owners", [None, OWNER], ids=["no-owner", "owner-kept"])
def test_the_patching_job_still_changes_a_volume(owners: list | None):
    after = _volume(owners, backupTargetName="r2", snapshotMaxSize="1")
    user = "system:serviceaccount:longhorn-system:longhorn-reconcile"
    assert _volume_verdicts(user, _volume(owners), after) == [True]
