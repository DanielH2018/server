#!/usr/bin/env python3
"""The packages and the repository the host_packages container cases serve.

`scripts/validate/host_package_cases.py` runs the cases. This module builds what they install:
the fixture homelab-daniel-pi0 in three versions, rendered by the real renderer from
`hosts/lib/tests/container/fixture/`, a fourth, `sealed`, that carries `secrets-unit`
(H4.1c), and a fifth, `conffile`, whose line-arm edit lands in another package's conffile; a
homelab-updater whose unit changes; a copy of the real homelab-daniel-pi0 whose drop-in on the updater's timer changes; the real homelab-daniel-pi0
rendered with its SD-health timer's enable link dropped, and copied under the host's other name; and the apt repository, in
suite `homelab`, that serves a chosen set of them. `publish` signs that repository's `InRelease`
with a throwaway ed25519 key, generated once per process, and writes the key's public keyring
into the repository as TEST_KEYRING. The test image's source names that keyring in
`Signed-By:`, so apt checks the signature and the `Valid-Until` an expired-index case moves.
"""

import atexit
import functools
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta
from email.utils import formatdate
from pathlib import Path

from lib import yaml_fast
from lib.json_types import as_object
from lib.repo_paths import REPO, SECRETS
from renderer.renderer_lib import host as host_mode
from renderer.renderer_lib.manifest_yaml import dump
from validate.validate_lib.scratch import SCRATCH_ROOT

FIXTURE = REPO / "hosts" / "lib" / "tests" / "container" / "fixture"
VARIANTS = ("base", "head", "payload", "sealed", "conffile")
HOST = "daniel-pi0"
UPDATER = "homelab-updater"
HOST_PKG = f"homelab-{HOST}"
RENAMED = "daniel-pi"
PAYLOAD = "/usr/lib/homelab/fixture-payload"
PAYLOAD_BYTES = 64 * 1024 * 1024
KEYRING = "/usr/share/keyrings/homelab-archive-keyring.gpg"
UNIT_DIR = "/usr/lib/systemd/system"
UNIT_CHANGE = "Environment=HOMELAB_FIXTURE=unit-changed"
DROPIN = f"{UNIT_DIR}/{UPDATER}.timer.d/50-homelab.conf"
DISARMED_TIMER = "homelab-pi-gz-integrity.timer"
# The real Pi drop-in's daily time, and the one its changed copy fires at instead.
DROPIN_MINUTE = "03:05:00"
DROPIN_CHANGED = "03:10:00"
# The test image's source names it as /srv/repo/<this>, where the container mounts the repository.
TEST_KEYRING = "homelab-test-keyring.gpg"
# How long a published Release stays valid by default: the real signer's ValidTime.
VALID_FOR = timedelta(days=7)


def box_address(render: Path) -> str:
    """The host of the URI in the homelab.sources a render of homelab-updater ships."""
    sources = (
        render / "packages" / UPDATER / "root/etc/apt/sources.list.d/homelab.sources"
    )
    for line in sources.read_text().splitlines():
        if line.startswith("URIs:"):
            netloc = line.split("//", 1)[1].split("/", 1)[0]
            return netloc.rsplit(":", 1)[0]
    raise ValueError(f"{sources} names no URIs")


def render_fixture(
    variant: str,
    out: Path,
    payload_bytes: int = PAYLOAD_BYTES,
    secrets_dir: Path = SECRETS,
) -> Path:
    """Render fixture `variant` as homelab-daniel-pi0 under `out`; return its directory.

    `secrets_dir` holds the ciphertext a variant that carries `secrets-unit` ships.

    The scratch tree links the repo's real `hosts/lib`, `hosts/keys`, components and shared
    packages, and
    holds the fixture's units and files as `hosts/daniel-pi0/`, with the variant's spec as its
    `package.yml`. The payload variant gets `payload_bytes` of random data, which compresses
    to no less.
    """
    with tempfile.TemporaryDirectory(dir=SCRATCH_ROOT) as scratch:
        hosts = Path(scratch) / "hosts"
        hosts.mkdir()
        for name in ("lib", "keys", "components", "packages"):
            (hosts / name).symlink_to(REPO / "hosts" / name)
        package_dir = hosts / HOST
        shutil.copytree(FIXTURE, package_dir, ignore=shutil.ignore_patterns("*.yml"))
        shutil.copy(FIXTURE / f"{variant}.yml", package_dir / "package.yml")
        if variant == "payload":
            (package_dir / "files" / Path(PAYLOAD).name).write_bytes(
                os.urandom(payload_bytes)
            )
        package = host_mode.render_host(HOST, hosts_root=hosts, secrets_dir=secrets_dir)
        host_mode.write_packages([package], out)
    return out / package.directory


def updater_variant(head: Path, out: Path) -> Path:
    """Copy the head render of homelab-updater under `out`, its unit changed; return it.

    The copy keeps the head render's archive keyring, which every version ships since H3.4c.
    """
    directory = out / "packages" / UPDATER
    shutil.copytree(head / "packages" / UPDATER, directory)
    unit = directory / f"root{UNIT_DIR}/{UPDATER}.service"
    unit.write_text(unit.read_text() + UNIT_CHANGE + "\n")
    return directory


def pi_dropin_variant(head: Path, out: Path) -> Path:
    """Copy the head render of the real homelab-daniel-pi0 under `out`, its drop-in changed.

    The drop-in on homelab-updater.timer fires at another minute, so its hash changes. The
    manifest records no file hashes, so the copy needs no re-render.

    Raises:
        ValueError: the head render's drop-in does not fire at DROPIN_MINUTE.
    """
    directory = out / "hosts" / HOST
    shutil.copytree(head / "hosts" / HOST, directory, symlinks=True)
    dropin = directory / f"root{DROPIN}"
    text = dropin.read_text()
    if DROPIN_MINUTE not in text:
        raise ValueError(f"{dropin} does not fire at {DROPIN_MINUTE}")
    dropin.write_text(text.replace(DROPIN_MINUTE, DROPIN_CHANGED))
    return directory


def pi_renamed_variant(head: Path, out: Path) -> Path:
    """Copy the head render of the real homelab-daniel-pi0 under `out`, as RENAMED's package.

    The name changes in the package's own name, its maintainer scripts, its manifest and its
    units, as a rename of `hosts/<host>/` changes them. The copy replaces the package it is made
    from, and ships the same files.
    """
    directory = out / "hosts" / RENAMED
    shutil.copytree(head / "hosts" / HOST, directory, symlinks=True)
    named = [
        *(directory / "scripts").iterdir(),
        directory / "root/usr/lib/homelab/manifest.json",
        *(directory / f"root{UNIT_DIR}").rglob("*"),
    ]
    for path in named:
        if path.is_file() and not path.is_symlink():
            path.write_text(re.sub(rf"\b{HOST}\b", RENAMED, path.read_text()))
    nfpm = directory / "nfpm.yaml"
    spec: dict = as_object(yaml_fast.safe_load(nfpm.read_text()), "nfpm.yaml")
    spec |= {"name": f"homelab-{RENAMED}", "replaces": [HOST_PKG]}
    nfpm.write_text(dump(spec))
    return directory


def pi_disarmed_variant(out: Path, secrets_dir: Path = SECRETS) -> Path:
    """Render the real homelab-daniel-pi0 with DISARMED_TIMER's link dropped under `out`; return it.

    The render reads a copy of the hosts tree whose pi-heartbeats component has no enable line
    for the timer, the edit an operator makes to disarm one. `secrets_dir` holds the ciphertext
    the package carries.

    Raises:
        ValueError: the component enables the timer on no line, or on several.
    """
    with tempfile.TemporaryDirectory(dir=SCRATCH_ROOT) as scratch:
        hosts = Path(scratch) / "hosts"
        shutil.copytree(REPO / "hosts", hosts, ignore=shutil.ignore_patterns("tests"))
        component = hosts / "components" / "pi-heartbeats" / "component.yml"
        link = f"\n  {DISARMED_TIMER}: timers.target\n"
        text = component.read_text()
        if text.count(link) != 1:
            raise ValueError(f"{component} does not enable {DISARMED_TIMER} once")
        component.write_text(text.replace(link, "\n"))
        package = host_mode.render_host(HOST, hosts_root=hosts, secrets_dir=secrets_dir)
        host_mode.write_packages([package], out)
    return out / package.directory


def run_logged(
    command: list[str], check: bool = False, **kwargs
) -> subprocess.CompletedProcess:
    """`subprocess.run` with the child's stderr captured, then written to `sys.stderr`.

    A case group's `sys.stderr` holds its output until the group ends (`case_groups.py`), so a
    child writing to file descriptor 2 itself would land inside another group's block.

    Raises:
        subprocess.CalledProcessError: `check` is set and the command exited non-zero.
    """
    result = subprocess.run(
        command, stderr=subprocess.PIPE, text=True, errors="replace", **kwargs
    )
    if result.stderr:
        sys.stderr.write(result.stderr)
    if check:
        result.check_returncode()
    return result


def build(directory: Path, version: str, out: Path) -> Path:
    """Build the rendered package in `directory` at `version` with nfpm; return the deb."""
    out.mkdir(parents=True)
    run_logged(
        ["nfpm", "package", "--config", "nfpm.yaml", "--packager", "deb"]
        + ["--target", f"{out}/"],
        cwd=directory,
        env={**os.environ, "HOMELAB_VERSION": version},
        check=True,
        stdout=subprocess.DEVNULL,
    )
    (deb,) = out.glob("*.deb")
    return deb


def deb_version(deb: Path) -> str:
    return subprocess.run(
        ["dpkg-deb", "--field", str(deb), "Version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def newer(left: str, right: str) -> bool:
    """Whether Debian version `left` sorts after `right`."""
    result = run_logged(["dpkg", "--compare-versions", left, "gt", right])
    return result.returncode == 0


def packages_stanza(deb: Path, filename: str) -> str:
    """The `Packages` stanza apt reads for `deb`, served at `filename`."""
    control = subprocess.run(
        ["dpkg-deb", "--field", str(deb)], capture_output=True, text=True, check=True
    ).stdout.rstrip("\n")
    data = deb.read_bytes()
    return (
        f"{control}\nFilename: {filename}\nSize: {len(data)}\n"
        f"SHA256: {hashlib.sha256(data).hexdigest()}\n"
    )


@functools.cache
def _signing_home() -> Path:
    """A GnuPG home holding one throwaway ed25519 signing key, removed when the process exits."""
    home = Path(tempfile.mkdtemp(prefix="homelab-test-gnupg-"))
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    atexit.register(
        subprocess.run,
        ["gpgconf", "--homedir", str(home), "--kill", "gpg-agent"],
        check=False,
        capture_output=True,
    )
    _gpg(
        home,
        *(
            "--passphrase",
            "",
            "--quick-generate-key",
            "homelab-test <t@example.invalid>",
        ),
        *("ed25519", "sign", "never"),
    )
    return home


def _gpg(home: Path, *argv: str) -> bytes:
    return subprocess.run(
        [
            "gpg",
            "--homedir",
            str(home),
            "--batch",
            "--pinentry-mode",
            "loopback",
            *argv,
        ],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout


def publish(repo: Path, debs: list[Path], valid_until: datetime | None = None) -> None:
    """Make `repo` a signed apt repository serving exactly `debs` in suite `homelab`.

    `InRelease` is the `Release` clearsigned with the throwaway key, and TEST_KEYRING holds
    that key's public half. The `Release` is valid until `valid_until`, or VALID_FOR after its
    `Date` when that is None; a past `valid_until` publishes an index apt refuses as expired.
    The directory itself is kept, because the container bind-mounts it: only its contents
    are replaced. Every file under `dists/` gets an mtime at least one whole second past the
    newest one it replaces, so apt's next `If-Modified-Since` fetch reads the new index.
    """
    replaced = max(
        (int(path.stat().st_mtime) for path in (repo / "dists").rglob("*")),
        default=0,
    )
    for child in ("pool", "dists"):
        shutil.rmtree(repo / child, ignore_errors=True)
    pool = repo / "pool"
    pool.mkdir(parents=True)
    stanzas = []
    for deb in debs:
        shutil.copy(deb, pool / deb.name)
        stanzas.append(packages_stanza(pool / deb.name, f"pool/{deb.name}"))
    index = "\n".join(stanzas).encode()
    binary = repo / "dists" / "homelab" / "main" / "binary-amd64"
    binary.mkdir(parents=True)
    (binary / "Packages").write_bytes(index)
    now = datetime.now().astimezone()
    until = valid_until or now + VALID_FOR
    release = "\n".join(
        [
            "Origin: homelab",
            "Label: homelab",
            "Suite: homelab",
            "Codename: homelab",
            f"Date: {formatdate(now.timestamp(), usegmt=True)}",
            f"Valid-Until: {formatdate(until.timestamp(), usegmt=True)}",
            "Architectures: amd64",
            "Components: main",
            "SHA256:",
            f" {hashlib.sha256(index).hexdigest()} {len(index)} main/binary-amd64/Packages",
        ]
    )
    suite = repo / "dists" / "homelab"
    (suite / "Release").write_text(release + "\n")
    home = _signing_home()
    _gpg(
        home,
        "--clearsign",
        "--output",
        str(suite / "InRelease"),
        str(suite / "Release"),
    )
    (repo / TEST_KEYRING).write_bytes(_gpg(home, "--export"))
    # http.server answers 304 when the whole-second mtime is no later than If-Modified-Since.
    stamp = max(time.time(), replaced + 1)
    for path in (repo / "dists").rglob("*"):
        os.utime(path, (stamp, stamp))
