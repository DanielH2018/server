"""The container cases' fixtures, repository writer and log checks, without a container.

The cases themselves run only in CI's `host_packages` job, which has Docker and the pinned
nfpm. These tests cover what the cases stand on: the fixture host packages the real renderer
builds, the unsigned repository apt reads, and the two checks every case applies to the server
log and the apt lists. The `.deb` here is built with `dpkg-deb --build`, as in
`test_validate_host_packages.py`.

Run: uv run pytest scripts/validate/tests/host_cases/test_validate_host_package_cases.py
"""

import getpass
import importlib
import inspect
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from lib import proc_testing
from renderer.renderer_lib import host as host_mode
from validate import host_package_cases as cases
from validate.validate_lib import host_fixtures as fx

BOX = "10.0.0.215"
# Each is reached through getattr: the keyword `publish` takes for when the Release stops being
# valid, and the keyring file name that verifies InRelease.
VALID_UNTIL = "valid_until"
TEST_KEYRING = "TEST_KEYRING"


@pytest.fixture(scope="module")
def fixtures(tmp_path_factory) -> dict[str, Path]:
    out = tmp_path_factory.mktemp("fixtures")
    return {
        variant: fx.render_fixture(variant, out / variant, payload_bytes=16)
        for variant in fx.VARIANTS
    }


def test_the_box_address_comes_from_the_shipped_source(tmp_path):
    host_mode.write_packages([host_mode.render_package(fx.UPDATER)], tmp_path)
    assert fx.box_address(tmp_path) == BOX


def test_a_server_log_without_the_release_get_is_flagged():
    log = '127.0.0.1 - - [14/Oct/2026 10:00:00] "GET / HTTP/1.1" 200 -\n'
    assert not cases.release_fetched(log)


def test_lists_from_the_test_repository_alone_are_clean():
    names = ["127.0.0.1:8791_dists_homelab_Release", "lock", "partial"]
    assert cases.list_problems(names, BOX) == []


@pytest.mark.parametrize(
    ("names", "problem"),
    [
        (
            [
                "127.0.0.1:8791_dists_homelab_Release",
                "10.0.0.215:8791_dists_homelab_Release",
            ],
            "named after daniel-box's address",
        ),
        (["lock", "partial"], "no list for 127.0.0.1:8791"),
    ],
)
def test_a_box_list_or_no_test_list_is_flagged(names, problem):
    problems = cases.list_problems(names, BOX)
    assert len(problems) == 1
    assert problem in problems[0]


def _deb(tmp_path: Path) -> Path:
    root = tmp_path / "pkg"
    control = root / "DEBIAN"
    control.mkdir(parents=True)
    control.chmod(0o755)
    (control / "control").write_text(
        "Package: homelab-fixture\nVersion: 0.1+gaaaaaaaaaaaa\nArchitecture: all\n"
        "Maintainer: homelab\nDescription: fixture\n"
    )
    deb = tmp_path / "homelab-fixture_0.1_all.deb"
    proc_testing.run(["dpkg-deb", "--root-owner-group", "--build", str(root), str(deb)])
    return deb


def _publish(tmp_path: Path, **kwargs) -> Path:
    """Publish one deb with `host_fixtures.publish`, reached afresh so new keywords type-check."""
    module = importlib.import_module("validate.validate_lib.host_fixtures")
    taken = inspect.signature(module.publish).parameters
    assert set(kwargs) <= set(taken), (
        f"publish takes no {sorted(set(kwargs) - set(taken))}"
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    module.publish(repo, [_deb(tmp_path)], **kwargs)
    return repo


def _keyring(repo: Path) -> Path:
    module = importlib.import_module("validate.validate_lib.host_fixtures")
    assert hasattr(module, TEST_KEYRING), (
        "host_fixtures names no keyring for the repository"
    )
    return repo / getattr(module, TEST_KEYRING)


def _apt_update(
    repo: Path, tmp_path: Path, uri: str = "", conf: str = ""
) -> subprocess.CompletedProcess[str]:
    """Run updater step 3's fetch, unprivileged, against `repo` trusted through its keyring.

    Args:
        repo: The published repository, whose keyring the source names.
        tmp_path: Where apt's scratch root goes.
        uri: The source's URI in place of `repo`'s `file://` one.
        conf: apt configuration, read after the host's own.
    """
    apt = tmp_path / "apt"
    for directory in ("etc/sources.list.d", "etc/apt.conf.d", "etc/preferences.d"):
        (apt / directory).mkdir(parents=True)
    for directory in ("state/lists/partial", "cache/archives/partial"):
        (apt / directory).mkdir(parents=True)
    (apt / "state/status").write_text("")
    (apt / "test.conf").write_text(conf)
    (apt / "etc/sources.list.d/homelab.sources").write_text(
        f"Types: deb\nURIs: {uri or f'file://{repo}'}\nSuites: homelab\n"
        f"Components: main\nSigned-By: {_keyring(repo)}\n"
    )
    return proc_testing.run(
        ["apt-get", "-c", str(apt / "test.conf"), "update", "--error-on=any"]
        + ["-o", f"Dir::Etc={apt / 'etc'}", "-o", f"Dir::State={apt / 'state'}"]
        + ["-o", f"Dir::State::status={apt / 'state/status'}"]
        + ["-o", f"Dir::Cache={apt / 'cache'}", "-o", "Debug::NoLocking=1"]
        + ["-o", f"APT::Sandbox::User={getpass.getuser()}"]
        + ["-o", "APT::Architecture=amd64"]
    )


def test_apt_accepts_a_fresh_published_repository(tmp_path):
    # The control for the next test: without it, an unsigned or untrusted repository would fail the
    # fetch and the expired case would pass for the wrong reason.
    done = _apt_update(_publish(tmp_path), tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr


def test_apt_refuses_a_repository_past_its_valid_until(tmp_path):
    past = datetime.now(UTC) - timedelta(hours=1)
    repo = _publish(tmp_path, **{VALID_UNTIL: past})
    done = _apt_update(repo, tmp_path)
    assert done.returncode != 0
    assert "is expired" in done.stderr


def test_a_server_log_with_the_inrelease_get_is_clean():
    # apt fetches the signed InRelease and never Release once InRelease answers.
    log = '127.0.0.1 - - [14/Oct/2026 10:00:00] "GET /dists/homelab/InRelease HTTP/1.1" 200 -\n'
    assert cases.release_fetched(log)
