"""Guards on the artifacts role's rendered manifests.

The server's code and tests live in the dotfiles repo, which publishes the image this role
pins. What this repo owns is how the pod runs it: the service list it reads, and the contract
that keeps the internet-facing copy read-only. The workstation copy enables trash, bare-path
links and a repository facet through env vars; the pod must never set them.

Run: uv run pytest tests/services/apps/test_artifacts_manifests.py
"""

import copy

from _k8s_render import rendered_role_docs


WORKSTATION_ONLY_ENV = frozenset(
    {"ARTIFACTS_TRASH", "ARTIFACTS_LOCAL_HOST", "ARTIFACTS_REPOS_FILE"}
)


def _rendered(template: str) -> dict:
    for _role, tpl, doc in rendered_role_docs("artifacts"):
        if tpl == template:
            return doc
    raise AssertionError(f"the artifacts {template} did not render")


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
    assert contract_breaches(_rendered("deployment.yaml")) == []


def test_a_deployment_that_enables_trash_is_flagged() -> None:
    deployment = copy.deepcopy(_rendered("deployment.yaml"))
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
