"""The rendered `reconcile` component: its files, its units, and its journal priority.

Run: uv run pytest hosts/lib/tests/reconcile/test_reconcile_component.py
"""

import pytest
from _reconcile_component import render_reconcile
from lib.repo_paths import REPO
from renderer.renderer_lib import host as host_mode

RECONCILE = REPO / "hosts" / "lib" / "homelab-reconcile"
LIBRARY = REPO / "hosts" / "lib" / "reconcile_lib"
SCRIPT = "/usr/lib/homelab/homelab-reconcile"
MODULES = "/usr/lib/homelab/reconcile_lib"
SERVICE = "/usr/lib/systemd/system/homelab-reconcile.service"
METRICS_SERVICE = "/usr/lib/systemd/system/homelab-reconcile-metrics.service"
WAIT_SERVICE = "/usr/lib/systemd/system/homelab-reconcile-wait.service"
MANIFEST = "/usr/lib/homelab/manifest.json"
NEEDRESTART = "/etc/needrestart/conf.d/homelab-units.conf"


@pytest.fixture(scope="module")
def package(tmp_path_factory) -> host_mode.Package:
    return render_reconcile(tmp_path_factory.mktemp("reconcile"))


def library_files() -> list:
    return sorted(LIBRARY.glob("*.py"))


def test_the_component_renders_the_script_its_library_and_its_unit(package):
    modules = [f"{MODULES}/{path.name}" for path in library_files()]
    assert sorted(package.files) == sorted(
        [
            SCRIPT,
            *modules,
            SERVICE,
            METRICS_SERVICE,
            WAIT_SERVICE,
            MANIFEST,
            NEEDRESTART,
        ]
    )
    assert package.files[SCRIPT] == (RECONCILE.read_bytes(), 0o755)
    for path in library_files():
        assert package.files[f"{MODULES}/{path.name}"] == (path.read_bytes(), 0o644)
    assert package.units() == [
        "homelab-reconcile-metrics.service",
        "homelab-reconcile-wait.service",
        "homelab-reconcile.service",
    ]
    unit = package.files[SERVICE][0].decode()
    assert "Type=oneshot\n" in unit
    assert f"ExecStart={SCRIPT}\n" in unit
    # The boot runs --metrics, so the reboot-pending gauge does not outlive the reboot.
    assert (
        f"ExecStart={SCRIPT} --metrics\n" in package.files[METRICS_SERVICE][0].decode()
    )
    assert package.links == {
        "/usr/lib/systemd/system/multi-user.target.wants/homelab-reconcile-metrics.service": (
            "../homelab-reconcile-metrics.service"
        )
    }


def test_reconcile_starts_behind_its_wait_unit_and_survives_its_failure(package):
    # A queued start job is not activating, so apt's wait spends the wait unit's limit.
    unit = package.files[SERVICE][0].decode()
    assert "Wants=homelab-reconcile-wait.service\n" in unit
    assert "After=homelab-reconcile-wait.service\n" in unit
    assert "Requires=" not in unit
    wait = package.files[WAIT_SERVICE][0].decode()
    assert f"ExecStart={SCRIPT} --wait-for-apt\n" in wait
    assert "Type=oneshot\n" in wait
    assert "\n[Install]\n" not in f"\n{wait}"


def test_a_leveled_reconcile_line_carries_its_priority_only_on_the_journal(
    tmp_path, monkeypatch, capsys
):
    from reconcile_lib import common

    journal = tmp_path / "journal"
    journal.touch()
    st = journal.stat()
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")
    with open(journal, "w") as out:
        common.log(
            "stop x failed:\nboom", common.ERR, tag="homelab-reconcile", stream=out
        )
        common.log("stopped x", tag="homelab-reconcile", stream=out)
    assert journal.read_text() == (
        "<3>homelab-reconcile: stop x failed:\n<3>boom\nhomelab-reconcile: stopped x\n"
    )
    common.log("stop x failed", common.ERR)
    assert capsys.readouterr().err == "homelab-reconcile: stop x failed\n"
