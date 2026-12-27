"""Authelia runs on a read-only root only while its config stops the health-check env write.

At start Authelia writes `/app/.healthcheck.env` for the image's Docker `healthcheck.sh`. On a
read-only root that write fails with EROFS, and Authelia exits logging only "Errors occurred
performing startup checks", at every log level. `server.disable_healthcheck: true` stops the
write; the pod's probes call `/api/health` and never read the file.
"""

from _authelia_render import config, pod_spec


def can_start_read_only(security_context: dict, server: dict) -> bool:
    """True when the container's root is writable or the config skips the health-check write."""
    if security_context.get("readOnlyRootFilesystem") is not True:
        return True
    return server.get("disable_healthcheck") is True


def test_a_read_only_root_that_writes_the_env_file_is_flagged():
    assert not can_start_read_only({"readOnlyRootFilesystem": True}, {})
    assert not can_start_read_only(
        {"readOnlyRootFilesystem": True}, {"disable_healthcheck": False}
    )


def test_the_rendered_config_lets_a_read_only_portal_start():
    (portal,) = [c for c in pod_spec()["containers"] if c["name"] == "authelia"]
    assert can_start_read_only(portal["securityContext"], config()["server"])
