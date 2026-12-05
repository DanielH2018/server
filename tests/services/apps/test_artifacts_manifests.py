"""Guards on the artifacts role's rendered manifests.

The server's code and tests live in the dotfiles repo, which publishes the image this role
pins. What this repo owns is how the pod runs it: the service list it reads, and the contract
that keeps the internet-facing copy read-only. The workstation copy enables trash, bare-path
links and a repository facet through env vars; the pod must never set them.

Run: uv run pytest tests/services/apps/test_artifacts_manifests.py
"""

import copy
import json

from _helpers import K8S_ROLES, load_defaults, load_yaml
from _k8s_render import rendered_docs
from lib.json_types import as_object
from lib.repo_paths import K8S_SERVICES

ROLE = K8S_ROLES / "artifacts"

WORKSTATION_ONLY_ENV = frozenset(
    {"ARTIFACTS_TRASH", "ARTIFACTS_LOCAL_HOST", "ARTIFACTS_REPOS_FILE"}
)


def _rendered(template: str) -> dict:
    for role, tpl, doc in rendered_docs():
        if role == "artifacts" and tpl == template:
            return doc
    raise AssertionError(f"the artifacts {template} did not render")


def _configmap() -> dict:
    return _rendered("configmap.yaml.j2")


def contract_breaches(deployment: dict) -> list[str]:
    """Ways the rendered Deployment lets the internet-facing pod do more than read.

    Args:
        deployment: The rendered artifacts Deployment.

    Returns:
        One line per breach, empty when the pod can write only its star list and every
        probe sends a Host the server's guard accepts.
    """
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    env = {item["name"]: item.get("value", "") for item in container.get("env", [])}
    breaches = [
        f"{name} is set, which turns on a workstation-only write path"
        for name in sorted(WORKSTATION_ONLY_ENV & set(env))
    ]
    breaches += [
        f"{mount['mountPath']} is mounted writable"
        for mount in container["volumeMounts"]
        if mount["mountPath"].startswith("/srv/artifacts/")
        and not mount.get("readOnly")
    ]
    allowed = {
        origin.split("://", 1)[1]
        for origin in env.get("ARTIFACTS_ALLOWED_ORIGINS", "").split(",")
        if "://" in origin
    }
    for probe in ("readinessProbe", "livenessProbe"):
        headers = {
            h["name"]: h["value"]
            for h in container[probe]["httpGet"].get("httpHeaders", [])
        }
        if headers.get("Host") not in allowed:
            breaches.append(
                f"{probe} sends Host {headers.get('Host')!r}, which the host guard refuses"
            )
    return breaches


def test_the_deployment_keeps_the_pod_read_only_is_clean() -> None:
    # fact: k8s/roles/artifacts/CLAUDE.md#The server's code lives in dotfiles, and this role pins its image
    assert contract_breaches(_rendered("deployment.yaml.j2")) == []


def test_a_deployment_that_enables_trash_is_flagged() -> None:
    deployment = copy.deepcopy(_rendered("deployment.yaml.j2"))
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    container["env"].append({"name": "ARTIFACTS_TRASH", "value": "1"})
    container["volumeMounts"][1]["readOnly"] = False
    del container["readinessProbe"]["httpGet"]["httpHeaders"]
    flagged = contract_breaches(deployment)
    assert (
        flagged[0]
        == "ARTIFACTS_TRASH is set, which turns on a workstation-only write path"
    )
    assert flagged[1].endswith("is mounted writable")
    assert flagged[2] == "readinessProbe sends Host None, which the host guard refuses"


def test_the_configmap_carries_only_the_service_list() -> None:
    """An indented comment between keys absorbs the next one into the block above."""
    assert set(_configmap()["data"]) == {"known_services.json"}


def test_the_service_list_is_json_and_holds_the_platform_names() -> None:
    """k3s carries no containers_list entry, so it only reaches the indexer through
    artifacts_platform_services.

    Only the role's own lists are asserted. The validator stubs containers_list, so the
    workload names it contributes are absent from this render and present on a real deploy —
    asserting them here would pin the stub rather than the manifest.
    """
    # fact: k8s/roles/artifacts/CLAUDE.md#Retiring a service adds its name to `artifacts_retired_services`, never drops it from the index
    names = json.loads(_configmap()["data"]["known_services.json"])
    assert "k3s" in names
    assert "kopia" in names, (
        "retired names are missing, so older artifacts cannot be tagged"
    )


def test_no_platform_name_duplicates_a_containers_list_entry() -> None:
    """The index already takes every containers_list name, so a platform name that gained an
    entry is dead weight that hides whether the list still means "no entry"."""
    services: dict = as_object(load_yaml(K8S_SERVICES), "services.yml")
    entries = {entry["name"] for entry in services["containers_list"]}
    platform = set(load_defaults(ROLE)["artifacts_platform_services"])
    assert sorted(platform & entries) == []


def test_service_names_are_unique_and_sorted() -> None:
    names = json.loads(_configmap()["data"]["known_services.json"])
    assert names == sorted(set(names))
