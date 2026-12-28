"""Guards on the artifacts role's rendered manifests.

The server's code and tests live in the dotfiles repo, which publishes the image this role
pins. What this repo owns is how the pod runs it: the service list it reads, the policy its
pages carry, and the contract that keeps the internet-facing copy read-only. The workstation copy enables trash, bare-path
links and a repository facet through env vars; the pod must never set them.

Run: uv run pytest tests/services/apps/test_artifacts_manifests.py
"""

import copy

import pytest
from _k8s_render import rendered_role_docs


WORKSTATION_ONLY_ENV = frozenset(
    {"ARTIFACTS_TRASH", "ARTIFACTS_LOCAL_HOST", "ARTIFACTS_REPOS_FILE"}
)


# Sources that load or send nothing on another host.
OWN_PAGE_SOURCES = frozenset({"'self'", "'none'", "'unsafe-inline'", "data:", "blob:"})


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


def _container(deployment: dict) -> dict:
    return deployment["spec"]["template"]["spec"]["containers"][0]


def policy_breaches(policy: str) -> list[str]:
    """Ways `policy` lets a page load from or send to a host other than its own."""
    directives = {p.split()[0]: p.split()[1:] for p in policy.split(";") if p.split()}
    breaches = [
        f"no {name}"
        for name in ("base-uri", "default-src", "form-action")
        if name not in directives
    ]
    sources = {source for listed in directives.values() for source in listed}
    return breaches + [f"admits {s}" for s in sorted(sources - OWN_PAGE_SOURCES)]


def unsandboxed_agent_trees(container: dict) -> set[str]:
    """The mounted trees an agent user writes that the server opens in the site's own origin."""
    env = {item["name"]: item.get("value", "") for item in container["env"]}
    agents = {
        mount["mountPath"].removeprefix("/srv/artifacts/")
        for mount in container["volumeMounts"]
        if mount["name"] in ("artifacts-agent", "artifacts-triage")
    }
    return agents - set(env.get("ARTIFACTS_SANDBOXED_HOSTS", "").split(","))


def test_a_page_loads_and_sends_on_its_own_host_alone() -> None:
    # fact: k8s/roles/artifacts/CLAUDE.md#The server sends the Content-Security-Policy, so a report carries what it shows
    env = {
        i["name"]: i["value"] for i in _container(_rendered("deployment.yaml"))["env"]
    }
    assert policy_breaches(env["ARTIFACTS_CONTENT_POLICY"]) == []


@pytest.mark.parametrize(
    ("policy", "breach"),
    [
        ("", "no base-uri"),
        ("default-src 'self'; form-action 'self'", "no base-uri"),
        ("base-uri 'self'; form-action 'self'", "no default-src"),
        ("default-src 'self'; base-uri 'self'", "no form-action"),
        (
            "default-src 'self'; img-src https:; base-uri 'self'; form-action 'self'",
            "admits https:",
        ),
    ],
)
def test_a_policy_that_reaches_another_host_is_flagged(policy, breach) -> None:
    assert breach in policy_breaches(policy)


def test_the_agents_reports_open_in_an_origin_of_their_own() -> None:
    # fact: k8s/roles/artifacts/CLAUDE.md#The server sends the Content-Security-Policy, so a report carries what it shows
    container = copy.deepcopy(_container(_rendered("deployment.yaml")))
    assert unsandboxed_agent_trees(container) == set()
    [sandboxed] = [
        i for i in container["env"] if i["name"] == "ARTIFACTS_SANDBOXED_HOSTS"
    ]
    sandboxed["value"] = "daniel-box-claude"
    assert unsandboxed_agent_trees(container) == {"daniel-box-claude-triage"}
