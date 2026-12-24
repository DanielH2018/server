"""Every collection and parser a CrowdSec container installs is baked into the image it runs.

`/docker_start.sh` installs what `COLLECTIONS` and `PARSERS` name, and exits when it must download
one of them and cannot. So a container whose list names a rule the image lacks starts while the
internet is up and fails in the next outage.

Run: uv run pytest tests/services/crowdsec/test_crowdsec_image_bakes_every_rule.py
"""

import re

from _k8s_render import pod_spec, rendered_build_text, rendered_docs

READERS = frozenset(
    {
        ("crowdsec", "crowdsec"),
        ("crowdsec-node-agent", "crowdsec-agent"),
        ("traefik", "crowdsec-agent"),
        ("authelia", "crowdsec-agent"),
    }
)


def baked(dockerfile: str) -> dict[str, set[str]]:
    """The items the image's build installs, by the env var that names them at start."""
    return {
        env: {
            item
            for names in re.findall(rf"\b{kind} install ([^;]+);", dockerfile)
            for item in names.split()
        }
        for env, kind in (("COLLECTIONS", "collections"), ("PARSERS", "parsers"))
    }


def unbaked(env: dict[str, str], dockerfile: str) -> set[str]:
    """The items `env` names that the image's build does not install."""
    return {
        item
        for name, items in baked(dockerfile).items()
        for item in env.get(name, "").split()
        if item not in items
    }


def _envs() -> dict[tuple[str, str], dict[str, str]]:
    """The literal env of each container that names collections, by workload and container."""
    found = {}
    for _role, _file, doc in rendered_docs():
        if doc.get("kind") not in ("Deployment", "DaemonSet"):
            continue
        for container in pod_spec(doc)["containers"]:
            env = {e["name"]: e.get("value", "") for e in container.get("env") or []}
            if "COLLECTIONS" in env:
                found[doc["metadata"]["name"], container["name"]] = env
    return found


def test_every_rule_a_container_installs_is_baked_in():
    envs = _envs()
    assert envs.keys() == READERS
    dockerfile = rendered_build_text("crowdsec")
    assert {name: unbaked(env, dockerfile) for name, env in envs.items()} == {
        name: set() for name in READERS
    }


def test_a_rule_the_image_lacks_is_flagged():
    dockerfile = (
        "RUN cs collections install a/one a/two; \\\n cs parsers install a/p; \\\n"
    )
    env = {"COLLECTIONS": "a/one a/three", "PARSERS": "a/p a/q"}
    assert unbaked(env, dockerfile) == {"a/three", "a/q"}
