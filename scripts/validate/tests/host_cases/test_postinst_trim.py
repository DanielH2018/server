"""The dpkg excludes that shorten two Ubuntu postinsts in the container cases, against real dpkg.

Run: uv run pytest scripts/validate/tests/host_cases/test_postinst_trim.py
"""

from pathlib import Path

from lib.proc_testing import run
from validate.host_package_cases import Cases
from validate.validate_lib.host_container import POSTINST_TRIM_CONFIG, Container

EXCLUDED = {
    "usr/share/aide/config/aide/aide.conf.d/31_aide_ssh",
    "usr/share/rkhunter/scripts/rkhupd.sh",
}
KEPT = {
    "usr/share/aide/config/aide/aide.conf",
    "usr/share/aide/bin/buildcache",
    "usr/bin/rkhunter",
}


class LocalContainer(Container):
    """A container whose scripts run on this machine, with dpkg's drop-in under `work`."""

    def ok(self, script: str) -> str:
        local = script.replace(POSTINST_TRIM_CONFIG, str(self.work / "trim.cfg"))
        return run(["sh", "-c", local], check=True).stdout


def _deb(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    # dpkg-deb refuses a control directory whose mode a umask changed.
    run(["install", "-d", "-m", "755", str(tree / "DEBIAN")], check=True)
    (tree / "DEBIAN/control").write_text(
        "Package: scans\nVersion: 1\nArchitecture: all\nMaintainer: test\nDescription: t\n"
    )
    for path in EXCLUDED | KEPT:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text("shipped")
    deb = tmp_path / "scans.deb"
    run(["dpkg-deb", "--root-owner-group", "--build", str(tree), str(deb)], check=True)
    return deb


def test_dpkg_leaves_out_the_slow_postinsts_inputs_and_nothing_else(tmp_path):
    LocalContainer("img", "c", tmp_path).trim_postinsts()

    root = tmp_path / "root"
    (root / "var/lib/dpkg").mkdir(parents=True)
    (root / "var/lib/dpkg/status").touch()
    options = [f"--{line}" for line in (tmp_path / "trim.cfg").read_text().splitlines()]
    run(
        ["dpkg", f"--root={root}", "--force-not-root", "--log=/dev/null"]
        + [*options, "--unpack", str(_deb(tmp_path))],
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
        check=True,
    )

    assert {path for path in EXCLUDED | KEPT if (root / path).exists()} == KEPT


def test_a_case_container_is_trimmed_before_any_case_installs(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(Container, "boot", lambda self, python: calls.append("boot"))
    monkeypatch.setattr(Container, "trim_postinsts", lambda self: calls.append("trim"))
    monkeypatch.setattr(Container, "serve", lambda self: calls.append("serve"))
    cases = object.__new__(Cases)
    cases.image, cases.work, cases.python = "img", tmp_path, "3.14"

    cases.boot("cold")

    assert calls == ["boot", "trim", "serve"]
