"""The cluster-node package container case's verdict and installs, without a container.

The case itself runs only in CI's `host_packages` job, once per Ubuntu release.

Run: uv run pytest scripts/validate/tests/host_cases/test_node_package_case.py
"""

from _helpers import partial_fake
from validate.host_package_cases import Cases
from renderer.renderer_lib.host_package import Package
from validate.validate_lib.host_container import Container

from validate.validate_lib.node_package_case import (
    _install,
    unit_problems,
)


RUNNING = "Id=nut-monitor.service\nActiveState=active\nSubState=running\nNRestarts=0\n"
TIMER = "Id=homelab-updater.timer\nActiveState=active\nSubState=waiting\n"


def test_running_and_waiting_units_are_clean():
    assert unit_problems(f"{RUNNING}\n{TIMER}") == {}


def test_a_failed_unit_is_flagged():
    failed = "Id=homelab-reconcile.service\nActiveState=failed\nSubState=failed\nNRestarts=0\n"
    assert unit_problems(f"{RUNNING}\n{failed}") == {
        "homelab-reconcile.service": "failed"
    }


def test_a_service_in_a_restart_loop_is_flagged():
    up_again = RUNNING.replace("NRestarts=0", "NRestarts=1")
    waiting = RUNNING.replace("SubState=running", "SubState=auto-restart")
    assert unit_problems(f"{up_again}\n{TIMER}") == {
        "nut-monitor.service": "restarted itself 1 times"
    }
    assert set(unit_problems(f"{waiting}\n{TIMER}")) == {"nut-monitor.service"}


def _apt_installs() -> list[str]:
    """Each `apt-get install` command `_install` runs for daniel-box, in order."""
    commands = []

    def ok(command):
        commands.append(command)
        return ""

    c = partial_fake(Container, name="node-daniel-box", ok=ok, sh=lambda command: None)
    cases = partial_fake(Cases, case_seconds={})
    package = partial_fake(Package, units=lambda: [], enable_links=lambda: [])

    _install(cases, c, "daniel-box", lambda *_: (package, "/srv/debs/a.deb"))

    return [command for command in commands if "apt-get install" in command]


def test_every_apt_install_skips_recommends_as_the_updater_does():
    installs = _apt_installs()
    assert len(installs) == 3, installs
    assert [i for i in installs if "--no-install-recommends" not in i] == []
