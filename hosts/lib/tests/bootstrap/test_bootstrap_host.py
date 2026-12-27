"""`hosts/bootstrap-host.sh` on a fake host: its hostname check, its keyring check, its apt calls.

The script runs under stub `hostname` and `apt-get` commands and the real `gpg`, and writes under
HOMELAB_ROOT. `tests/repo/docs/test_lan_facts_have_one_source.py` holds the script's URL and
fingerprint pin to their sources.

Run: uv run pytest hosts/lib/tests/bootstrap/test_bootstrap_host.py
"""

import shutil
import subprocess
from pathlib import Path

import pytest
from _bootstrap_host import (
    AGE_KEY,
    INSTALLED_KEYRING,
    KEYRING,
    SOURCES,
    FakeHost,
)


@pytest.fixture
def host(tmp_path) -> FakeHost:
    return FakeHost(tmp_path)


@pytest.fixture(scope="module")
def other_keyring(tmp_path_factory) -> Path:
    """A keyring holding a key other than the archive key."""
    home = tmp_path_factory.mktemp("gnupg")
    home.chmod(0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback"]
    subprocess.run(
        [*gpg, "--passphrase", "", "--quick-generate-key", "t <t@example.invalid>"]
        + ["ed25519", "sign", "never"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    keyring = home / "other.gpg"
    subprocess.run(
        [*gpg, "--output", str(keyring), "--export"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        ["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    return keyring


def test_the_named_host_gets_the_keyring_the_source_and_both_packages(host):
    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    installed = host.root / INSTALLED_KEYRING
    assert installed.read_bytes() == KEYRING.read_bytes()
    assert installed.stat().st_mode & 0o777 == 0o644
    sources = (host.root / SOURCES).read_text().splitlines()
    # test_lan_facts_have_one_source.py holds the address itself.
    assert [line for line in sources if line.startswith("URIs: http://")]
    assert f"Signed-By: /{INSTALLED_KEYRING}" in sources
    update, download, tools, install = host.apt_calls()
    assert download == "download homelab-daniel-pi0"
    assert update.startswith("update --error-on=any ")
    assert "-o Dir::Etc::sourcelist=sources.list.d/homelab.sources" in update
    assert "-o Dir::Etc::sourceparts=-" in update
    assert "-o APT::Get::List-Cleanup=0" in update
    assert tools == "install -y homelab-tools"
    assert install == (
        "install -y --no-install-recommends homelab-updater homelab-daniel-pi0"
    )
    # The directories name the users as owners.
    commands = host.commands()
    assert commands.index("sysusers ") < commands.index("tmpfiles --create")


def test_step_5_creates_the_users_the_host_package_declares_before_any_install(host):
    host.declare_users(
        'g node_exporter 904\nu node_exporter 904:904 "Node exporter" /nonexistent /usr/sbin/nologin\n'
    )

    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    commands = host.commands()
    [early] = [c for c in commands if c.endswith("/usr/lib/sysusers.d/homelab.conf")]
    first_install = next(c for c in commands if c.startswith("apt-get install"))
    assert commands.index(early) < commands.index(first_install)


@pytest.mark.parametrize(
    ("ids", "held", "problem"),
    [
        (
            "904:904",
            904,
            "node_exporter has uid:gid 999:904; homelab-daniel-pi0 declares 904:904",
        ),
        (
            "904:986",
            986,
            "group node_exporter has gid 999; homelab-daniel-pi0 declares 986",
        ),
    ],
    ids=["a held uid", "a held gid"],
)
def test_step_5_dies_naming_both_ids_when_a_declared_one_is_already_held(
    host, ids, held, problem
):
    host.declare_users(
        f"g node_exporter {ids.split(':')[1]}\n"
        f'u node_exporter {ids} "Node exporter" /nonexistent /usr/sbin/nologin\n'
    )
    host.add_user("lxd", held)

    result = host.run("daniel-pi0")

    assert result.returncode == 1
    assert problem in result.stderr
    assert not [c for c in host.apt_calls() if c.startswith("install")]


@pytest.mark.parametrize(
    ("hostname", "named", "problem"),
    [
        ("daniel-pi0", "daniel-server", "this host is daniel-pi0, not daniel-server"),
        ("daniel-laptop", "daniel-laptop", "not a host this script knows"),
        ("daniel-pi0", "daniel-pi0", "cannot read"),
    ],
    ids=["another host", "an unknown host", "no keyring"],
)
def test_a_wrong_host_or_a_missing_keyring_is_refused_before_anything_is_written(
    tmp_path, hostname, named, problem
):
    host = FakeHost(tmp_path, hostname=hostname)
    if problem == "cannot read":
        host.keyring.unlink()

    result = host.run(named)

    assert result.returncode == 1
    assert problem in result.stderr
    assert host.written() == []
    assert host.apt_calls() == []


def test_until_stops_after_the_named_step(host):
    result = host.run("daniel-pi0", "--until", "3")

    assert result.returncode == 0, result.stderr
    assert (host.root / AGE_KEY).exists()
    assert host.apt_calls() == []


def test_a_keyring_holding_another_key_is_refused(host, other_keyring):
    shutil.copy(other_keyring, host.keyring)

    result = host.run("daniel-pi0")

    assert result.returncode == 1
    assert "not the archive key" in result.stderr
    assert host.written() == []
    assert host.apt_calls() == []


def _public_line(result: subprocess.CompletedProcess) -> list[str]:
    return [line for line in result.stdout.splitlines() if "age public key for" in line]


def test_a_missing_age_key_is_created_private_and_only_its_public_half_printed(host):
    result = host.run("daniel-pi0")

    assert result.returncode == 0, result.stderr
    key = host.root / AGE_KEY
    assert key.stat().st_mode & 0o777 == 0o600
    [line] = _public_line(result)
    assert line.split(": ")[-1].startswith("age1")
    secret = next(x for x in key.read_text().splitlines() if x.startswith("AGE-SECRET"))
    assert secret not in result.stdout + result.stderr
    assert not (host.root / (AGE_KEY + ".tmp")).exists()


def test_an_existing_age_key_is_kept_and_its_mode_repaired(host):
    first = host.run("daniel-pi0")
    key = host.root / AGE_KEY
    before = key.read_bytes()
    key.chmod(0o640)

    second = host.run("daniel-pi0")

    assert second.returncode == 0, second.stderr
    assert key.read_bytes() == before
    assert key.stat().st_mode & 0o777 == 0o600
    assert _public_line(second) == _public_line(first)
