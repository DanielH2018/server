"""The maintainer-script lint: every rendered script holds only the line shapes C5 allows.

`postinst` reloads systemd and starts reconcile without blocking,
`prerm` stops the package's own `homelab-*` units only on `remove`, and `preinst` refuses a
hostname mismatch. Nothing else runs as root at install time. The whitelist admits no
`dpkg-divert` line, because no package ships a divert (ADR-0029).

The whitelist and `lint_script` live in `scripts/validate/host_packages.py`, which CI's
`host_packages` job runs over each build. The tests here run it over every package the tree
renders.

Run: uv run pytest hosts/lib/tests/host_lib/test_maintainer_scripts.py
"""

import _host_packages
import pytest

from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode
from validate.host_packages import lint_script as lint


def test_every_shipped_maintainer_script_is_clean():
    hosts = sorted((REPO / "hosts").glob("*/package.yml"))
    shared = sorted((REPO / "hosts" / "packages").glob("*/package.yml"))
    packages = [_host_packages.package(spec.parent.name) for spec in hosts] + [
        host_mode.render_package(spec.parent.name) for spec in shared
    ]
    scripts = {
        (package.name, script): text.decode()
        for package in packages
        for script, text in package.scripts.items()
    }
    assert len(hosts) >= 2, "the glob no longer finds the hosts"
    assert {("homelab-updater", s) for s in ("postinst", "prerm")} <= scripts.keys()
    problems = {key: lint(key[1], text) for key, text in scripts.items()}
    assert {key: found for key, found in problems.items() if found} == {}


def test_the_updaters_prerm_stops_its_own_units_on_remove_only():
    prerm = host_mode.render_package("homelab-updater").scripts["prerm"].decode()
    assert prerm.splitlines()[-5:] == [
        'if [ "$1" = remove ]; then',
        "    systemctl stop homelab-updater.service || true",
        "    systemctl stop homelab-updater.timer || true",
        "fi",
        "exit 0",
    ]


def test_a_rendered_preinst_is_clean(tmp_path):
    # A fixture host renders the real template, so the test reads preinst alone.
    hosts = tmp_path / "hosts"
    templates = hosts / "lib" / "maintainer-scripts"
    templates.mkdir(parents=True)
    template = REPO / "hosts" / "lib" / "maintainer-scripts" / "preinst.j2"
    (templates / "preinst.j2").write_text(template.read_text())
    (hosts / "daniel-pi0").mkdir()
    (hosts / "daniel-pi0" / "package.yml").write_text("maintainer_scripts: [preinst]\n")

    preinst = host_mode.render_host("daniel-pi0", hosts).scripts["preinst"].decode()

    assert 'if [ "$(hostname)" != "daniel-pi0" ]; then' in preinst
    assert lint("preinst", preinst) == []


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("postinst", "rm -rf /etc/foo"),
        ("postinst", "dpkg-divert --add --rename /etc/nut/upsmon.conf"),
        ("prerm", "    systemctl stop ssh.service || true"),
        ("prerm", "systemctl stop homelab-updater.timer"),
        ("preinst", "hostname daniel-pi0"),
    ],
)
def test_a_line_outside_the_whitelist_is_flagged(name, line):
    text = f"#!/bin/sh\n{line}\nexit 0\n"
    assert lint(name, text) == [f"{name}:2: {line!r}"]


def test_a_script_name_outside_the_whitelist_is_flagged():
    assert lint("postrm", "#!/bin/sh\nexit 0\n") != []
