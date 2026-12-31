"""The host packages, rendered once per run, for tests that read what a host ships.

Typical usage example:

    text = shipped_text("daniel-box", "/etc/systemd/journald.conf.d/50-homelab.conf")
"""

import copy
import functools
import re
from pathlib import Path

from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.host_checks import CHECK_LIST, SERIES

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


@functools.cache
def _check_lists() -> str:
    packages = [_rendered(host) for host in HOSTS]
    return "".join(
        p.files[CHECK_LIST][0].decode() for p in packages if CHECK_LIST in p.files
    )


def installed_check_list(directory: Path) -> str:
    """Every host's check list as one file in `directory`, for a test's `CHECK_LIST`."""
    # No `.prom` name, so a test that reads each textfile of `directory` does not read this one.
    path = directory / "expected-checks.list"
    path.write_text(_check_lists())
    return str(path)


def listed_deadline(check: str) -> str:
    """The deadline the check lists hold for `check`."""
    pattern = rf'^{SERIES}\{{check="{check}",.*\}} (\d+)$'
    [found] = set(re.findall(pattern, _check_lists(), re.M))
    return found
