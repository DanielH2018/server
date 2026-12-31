"""The host packages, rendered once per run, for tests that read what a host ships.

Typical usage example:

    text = shipped_text("daniel-box", "/etc/systemd/journald.conf.d/50-homelab.conf")
"""

import copy
import functools

from renderer.renderer_lib import host as host_mode

HOSTS = ("daniel-box", "daniel-server", "daniel-pi0", "daniel-pi5")


@functools.cache
def _rendered(host: str) -> host_mode.Package:
    return host_mode.render_host(host)


def package(host: str) -> host_mode.Package:
    """The rendered package of `host`, a copy of its own, so no test changes another's."""
    return copy.deepcopy(_rendered(host))


def text(shipped: host_mode.Package, path: str) -> str:
    """The text of `path` as `shipped` installs it."""
    return shipped.files[path][0].decode()


def shipped_text(host: str, path: str) -> str:
    """The text of `path` as `host`'s package installs it."""
    return text(package(host), path)
