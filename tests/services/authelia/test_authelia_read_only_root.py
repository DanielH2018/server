"""Authelia runs on a read-only root only while its config stops the health-check env write.

At start Authelia writes `/app/.healthcheck.env` for the image's Docker `healthcheck.sh`. On a
read-only root that write fails with EROFS, and Authelia exits logging only "Errors occurred
performing startup checks", at every log level. `server.disable_healthcheck: true` stops the
write; the pod's probes call `/api/health` and never read the file.
"""

import pytest
from _k8s_render import rendered_docs
from lib import yaml_fast
from lib.json_types import as_object

READ_ONLY_CONTAINERS = frozenset({"authelia", "seed-claude-totp"})


def can_start_read_only(security_context: dict, server: dict) -> bool:
    """True when the container's root is writable or the config skips the health-check write."""
    if security_context.get("readOnlyRootFilesystem") is not True:
        return True
    return server.get("disable_healthcheck") is True


def test_a_read_only_root_with_the_write_disabled_is_clean():
    assert can_start_read_only(
        {"readOnlyRootFilesystem": True}, {"disable_healthcheck": True}
    )


def test_a_read_only_root_that_writes_the_env_file_is_flagged():
    assert not can_start_read_only({"readOnlyRootFilesystem": True}, {})
    assert not can_start_read_only(
        {"readOnlyRootFilesystem": True}, {"disable_healthcheck": False}
    )


@pytest.fixture(scope="module")
def authelia_render() -> tuple[dict, dict[str, dict]]:
    """The rendered config's `server` block, and each Authelia container's securityContext."""
    server: dict | None = None
    contexts: dict[str, dict] = {}
    for role, _tpl, doc in rendered_docs():
        if role != "authelia":
            continue
        name = (doc.get("metadata") or {}).get("name")
        if doc.get("kind") == "Secret" and name == "authelia-config":
            raw = (doc.get("stringData") or {}).get("configuration.yml")
            config = as_object(
                yaml_fast.safe_load(raw or "") or {}, "configuration.yml"
            )
            server = as_object(config.get("server"), "configuration.yml server")
        elif doc.get("kind") == "Deployment" and name == "authelia":
            pod = doc["spec"]["template"]["spec"]
            for container in [*pod.get("initContainers", []), *pod["containers"]]:
                contexts[container["name"]] = container.get("securityContext") or {}
    assert server is not None, "no rendered authelia-config Secret with a server block"
    missing = READ_ONLY_CONTAINERS - set(contexts)
    assert not missing, (
        f"the authelia Deployment renders no {sorted(missing)} container"
    )
    return server, contexts


def test_the_authelia_image_containers_run_read_only(authelia_render):
    _server, contexts = authelia_render
    writable = sorted(
        name
        for name in READ_ONLY_CONTAINERS
        if contexts[name].get("readOnlyRootFilesystem") is not True
    )
    assert not writable, f"{writable} render without readOnlyRootFilesystem: true"


def test_the_rendered_config_lets_a_read_only_portal_start(authelia_render):
    server, contexts = authelia_render
    assert can_start_read_only(contexts["authelia"], server), (
        "the portal's root is read-only but configuration.yml does not set "
        "server.disable_healthcheck: true, so Authelia exits writing /app/.healthcheck.env"
    )
