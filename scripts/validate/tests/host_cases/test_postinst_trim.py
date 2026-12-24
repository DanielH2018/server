"""The dpkg excludes that shorten two Ubuntu postinsts in the container cases, against real dpkg.

Run: uv run pytest scripts/validate/tests/host_cases/test_postinst_trim.py
"""

import subprocess
from pathlib import Path

from _helpers import partial_fake
from validate import host_package_cases
from validate.validate_lib import host_container
from validate.validate_lib.host_container import Container

SNIPPET = "usr/share/aide/config/aide/aide.conf.d/31_aide_ssh"
RKHUPD = "usr/share/rkhunter/scripts/rkhupd.sh"
KEPT = {
    "usr/share/aide/config/aide/aide.conf",
    "usr/share/aide/bin/buildcache",
    "usr/bin/rkhunter",
}


def _deb(tmp_path: Path) -> Path:
    tree = tmp_path / "tree"
    for path in {SNIPPET, RKHUPD, *KEPT}:
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text("shipped")
    (tree / "DEBIAN").mkdir()
    (tree / "DEBIAN").chmod(0o755)
    (tree / "DEBIAN/control").write_text(
        "Package: scans\nVersion: 1\nArchitecture: all\nMaintainer: test\nDescription: t\n"
    )
    deb = tmp_path / "scans.deb"
    subprocess.run(
        ["dpkg-deb", "--root-owner-group", "--build", tree, deb],
        check=True,
        capture_output=True,
    )
    return deb


def test_dpkg_leaves_out_the_slow_postinsts_inputs_and_nothing_else(
    tmp_path, monkeypatch
):
    config = tmp_path / "trim.cfg"
    monkeypatch.setattr(host_container, "POSTINST_TRIM_CONFIG", str(config))
    c = Container("img", "c", tmp_path)
    monkeypatch.setattr(
        c, "ok", lambda script: subprocess.run(["sh", "-c", script], check=True)
    )
    c.trim_postinsts()

    root = tmp_path / "root"
    (root / "var/lib/dpkg").mkdir(parents=True)
    (root / "var/lib/dpkg/status").touch()
    options = [f"--{line}" for line in config.read_text().splitlines()]
    subprocess.run(
        ["dpkg", f"--root={root}", "--force-not-root", "--log=/dev/null"]
        + [*options, "--unpack", _deb(tmp_path)],
        check=True,
        capture_output=True,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"},
    )

    unpacked = {
        str(path.relative_to(root))
        for path in (root / "usr").rglob("*")
        if path.is_file()
    }
    assert unpacked == KEPT


def test_a_case_container_is_trimmed_before_any_case_installs(tmp_path, monkeypatch):
    calls = []
    container = partial_fake(
        Container,
        boot=lambda python: calls.append("boot"),
        trim_postinsts=lambda: calls.append("trim"),
        serve=lambda: calls.append("serve"),
    )
    monkeypatch.setattr(host_package_cases, "Container", lambda *a, **kw: container)
    cases = object.__new__(host_package_cases.Cases)
    cases.image, cases.work, cases.python = "img", tmp_path, "3.14"

    assert (cases.boot("cold"), calls) == (container, ["boot", "trim", "serve"])
