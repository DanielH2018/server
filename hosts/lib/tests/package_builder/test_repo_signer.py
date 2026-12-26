"""The signer's run: its refusal rule, `Valid-Until`, the daily re-sign, the hold and the metric.

Each test drives the real tools: `dpkg-deb` builds the fixture packages, `apt-ftparchive`
writes the indexes and the `Release`, and `gpg` signs with a throwaway ed25519 key generated
once per module. Only the paths and the clock are the test's. The cases cover the signer's
refusal rule and its Valid-Until rule.

Run: uv run pytest hosts/lib/tests/package_builder/test_repo_signer.py
"""

import email.utils
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import homelab_repo_sign as rs
import pytest
from host_package_builder import version

SCRIPT = Path(rs.__file__)
CHOSEN = "a594ad662e68"
OTHER = "0123456789ab"


def run(*argv: str, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=True, capture_output=True, timeout=60, **kwargs)


@pytest.fixture(scope="module")
def keyhome(tmp_path_factory) -> tuple[Path, str]:
    """A GnuPG home holding one signing key, and that key's fingerprint."""
    home = tmp_path_factory.mktemp("gnupg")
    home.chmod(0o700)
    gpg = ["gpg", "--homedir", str(home), "--batch", "--pinentry-mode", "loopback"]
    run(
        *gpg,
        *("--passphrase", "", "--quick-generate-key", "t <t@example.invalid>"),
        *("ed25519", "sign", "never"),
    )
    listing = run(*gpg, "--with-colons", "--list-keys").stdout.decode()
    fingerprint = next(
        line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")
    )
    run("gpgconf", "--homedir", str(home), "--kill", "gpg-agent")
    return home, fingerprint


class Lab:
    """The two state directories, the operator's hold and archive-key.fpr, under tmp_path."""

    def __init__(self, root: Path, keyhome: tuple[Path, str]):
        home, self.fingerprint = keyhome
        self.root = root
        self.staged = root / "builder" / "staged"
        self.staged.mkdir(parents=True)
        self.signer_dir = root / "signer"
        (self.signer_dir / "repo").mkdir(parents=True)
        # Without /run/user/<uid>, gpg-agent puts its sockets in the home, and a socket cannot be
        # copied.
        shutil.copytree(
            home, self.signer_dir / "gnupg", ignore=shutil.ignore_patterns("S.*")
        )
        self.etc = root / "etc"
        self.etc.mkdir()
        self.hold = self.etc / "hold"
        (self.etc / "archive-key.fpr").write_text(self.fingerprint + "\n")
        self.clock = 1_800_000_000.0
        self.builds = 0

    def signer(self) -> rs.Signer:
        return rs.Signer(
            hold_path=self.hold,
            fingerprint_path=self.etc / "archive-key.fpr",
            staged=self.staged,
            signer_dir=self.signer_dir,
            now=lambda: self.clock,
        )

    def deb(
        self,
        package: str,
        version: str,
        name: str | None = None,
        arch: str = "all",
        description: str = "fixture",
    ) -> Path:
        """Build a minimal `.deb` with dpkg-deb and stage it under `name`."""
        self.builds += 1
        tree = self.root / "build" / str(self.builds)
        (tree / "DEBIAN").mkdir(parents=True)
        (tree / "DEBIAN" / "control").write_text(
            f"Package: {package}\nVersion: {version}\nArchitecture: {arch}\n"
            f"Maintainer: t <t@example.invalid>\nDescription: {description}\n"
        )
        target = self.staged / (name or f"{package}_{version}_{arch}.deb")
        # --nocheck: dpkg-deb otherwise refuses a control directory outside 0755..0775, which the
        # session umask decides.
        run(
            "dpkg-deb",
            "--nocheck",
            "--root-owner-group",
            "--build",
            str(tree),
            str(target),
        )
        return target

    def stage(self, *packages: str, sha: str = CHOSEN, count: int = 5) -> None:
        # The builder's own version(), so a change to its format fails here first.
        (self.staged / "chosen").write_text(sha + "\n")
        for package in packages:
            self.deb(package, version(count, sha))

    @property
    def suite(self) -> Path:
        return self.signer_dir / "repo" / "dists" / "homelab"

    @property
    def pool(self) -> Path:
        return self.signer_dir / "repo" / "pool" / "main"

    @property
    def cache(self) -> Path:
        return self.signer_dir / "index-cache.db"

    def indexes(self) -> list[bytes]:
        """The published `Packages` of each architecture."""
        return [
            (self.suite / "main" / f"binary-{arch}" / "Packages").read_bytes()
            for arch in rs.ARCHITECTURES
        ]

    def uncached_indexes(self) -> list[bytes]:
        """What `apt-ftparchive` writes for the pool as it stands, without a cache."""
        return [
            run(
                *("apt-ftparchive", "--arch", arch, "packages", "pool/main"),
                cwd=self.signer_dir / "repo",
            ).stdout
            for arch in rs.ARCHITECTURES
        ]

    def resign(self) -> int:
        """Run the signer with nothing staged and a `Release` over a day old."""
        date = email.utils.parsedate_to_datetime(self.release()["Date"])
        self.clock = date.timestamp() + 25 * 3600
        return self.signer().main()

    def release(self) -> dict[str, str]:
        return rs.release_fields((self.suite / "Release").read_text())

    def prom(self) -> list[str]:
        text = (self.signer_dir / "homelab_repo.prom").read_text()
        return [line for line in text.splitlines() if not line.startswith("#")]


@pytest.fixture
def lab(tmp_path, keyhome) -> Lab:
    return Lab(tmp_path, keyhome)


def test_a_staged_package_at_the_chosen_commit_is_published_and_signed(lab):
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    pool = lab.signer_dir / "repo" / "pool" / "main"
    assert [p.name for p in pool.iterdir()] == [
        f"homelab-daniel-pi_0.5+g{CHOSEN}_all.deb"
    ]
    for arch in ("amd64", "arm64"):
        index = (lab.suite / "main" / f"binary-{arch}" / "Packages").read_text()
        assert f"Filename: pool/main/homelab-daniel-pi_0.5+g{CHOSEN}_all.deb" in index
    assert lab.release()["Suite"] == "homelab"
    assert lab.release()["Architectures"] == "amd64 arm64"
    for signed in ("InRelease", "Release.gpg"):
        argv = ["gpg", "--homedir", str(lab.signer_dir / "gnupg"), "--verify"]
        if signed == "Release.gpg":
            argv += [str(lab.suite / signed), str(lab.suite / "Release")]
        else:
            argv += [str(lab.suite / signed)]
        assert lab.fingerprint in run(*argv).stderr.decode()
    assert os.listdir(lab.staged) == []
    assert lab.prom() == [
        f'homelab_repo_published_info{{package="homelab-daniel-pi",sha="{CHOSEN}",'
        f'version="0.5+g{CHOSEN}"}} 1'
    ]


def test_the_release_is_valid_for_seven_days_from_its_date(lab):
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    fields = lab.release()
    date = email.utils.parsedate_to_datetime(fields["Date"])
    valid_until = email.utils.parsedate_to_datetime(fields["Valid-Until"])
    assert (valid_until - date).total_seconds() == 7 * 24 * 3600


def test_every_published_file_is_world_readable(lab):
    # homelab-apt-repo.service is a DynamicUser: it reads the tree through the other bits.
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    repo = lab.signer_dir / "repo"
    seen = 0
    for directory, _subdirs, files in os.walk(repo, followlinks=True):
        assert stat.S_IMODE(os.stat(directory).st_mode) == 0o755, directory
        for name in files:
            seen += 1
            mode = stat.S_IMODE(os.stat(os.path.join(directory, name)).st_mode)
            assert mode == 0o644, os.path.join(directory, name)
    assert seen >= 7, "the walk found too few files to mean anything"


@pytest.mark.parametrize(
    "stage",
    [
        pytest.param(
            lambda lab: lab.deb("other-tool", f"1.0+g{CHOSEN}"), id="other-package"
        ),
        pytest.param(
            lambda lab: lab.deb("homelab-daniel-pi", f"0.4+g{OTHER}"), id="another-sha"
        ),
        pytest.param(
            lambda lab: lab.deb(
                "homelab-daniel-pi", f"0.5+g{CHOSEN}", name="again.deb"
            ),
            id="same-package-and-architecture-twice",
        ),
        pytest.param(
            lambda lab: (lab.staged / "notes.txt").write_text("x"), id="stray-file"
        ),
        pytest.param(
            lambda lab: (lab.staged / "homelab-x_1_all.deb").symlink_to(
                lab.signer_dir / "gnupg" / "pubring.kbx"
            ),
            id="symlink",
        ),
        pytest.param(
            lambda lab: (lab.staged / "chosen").write_text("main\n"), id="bad-chosen"
        ),
        # A version reaches a pool file name and a metric label.
        pytest.param(
            lambda lab: lab.deb(
                "homelab-updater", f"0.5/../../x+g{CHOSEN}", name="homelab-updater.deb"
            ),
            id="slash-in-version",
        ),
        pytest.param(
            lambda lab: lab.deb(
                "homelab-updater", f'0.5"}}x+g{CHOSEN}', name="homelab-updater.deb"
            ),
            id="quote-in-version",
        ),
    ],
)
def test_a_staged_set_the_rule_refuses_publishes_nothing(lab, stage):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    lab.stage("homelab-daniel-pi")
    stage(lab)
    assert lab.signer().main() == 1
    assert not (lab.signer_dir / "repo" / "dists").exists(), "it published"
    assert not (lab.signer_dir / "repo" / "pool" / "main").exists()
    assert os.listdir(lab.staged) == []
    [refused] = (lab.signer_dir / "refused").iterdir()
    assert "chosen" in os.listdir(refused)


def test_one_package_staged_for_two_architectures_is_published_for_each(lab):
    # homelab-tools: the same package and version, one build per architecture.
    (lab.staged / "chosen").write_text(CHOSEN + "\n")
    for arch in ("amd64", "arm64"):
        lab.deb("homelab-tools", version(5, CHOSEN), arch=arch)
    assert lab.signer().main() == 0
    for arch in ("amd64", "arm64"):
        index = (lab.suite / "main" / f"binary-{arch}" / "Packages").read_text()
        assert f"Filename: pool/main/homelab-tools_0.5+g{CHOSEN}_{arch}.deb" in index
        other = "arm64" if arch == "amd64" else "amd64"
        assert f"_{other}.deb" not in index
    # One series per package, or the textfile collector rejects the whole file.
    assert lab.prom() == [
        f'homelab_repo_published_info{{package="homelab-tools",sha="{CHOSEN}",'
        f'version="0.5+g{CHOSEN}"}} 1'
    ]


def test_a_symlinked_entry_is_recorded_without_its_target(lab):
    lab.stage("homelab-daniel-pi")
    (lab.staged / "homelab-x_1_all.deb").symlink_to(
        lab.signer_dir / "gnupg" / "pubring.kbx"
    )
    assert lab.signer().main() == 1
    [refused] = (lab.signer_dir / "refused").iterdir()
    assert (refused / "homelab-x_1_all.deb.not-a-file").read_bytes() == b""
    assert not (refused / "homelab-x_1_all.deb").exists()


def test_a_hold_leaves_staged_alone_and_publishes_nothing(lab):
    # fact: hosts/components/builder/CLAUDE.md#Autonomous-role contract (the builder and the signer publish host packages with no human in the loop)
    lab.stage("homelab-daniel-pi")
    lab.hold.touch()
    assert lab.signer().main() == 0
    assert sorted(os.listdir(lab.staged)) == [
        "chosen",
        f"homelab-daniel-pi_0.5+g{CHOSEN}_all.deb",
    ]
    assert not (lab.signer_dir / "repo" / "dists").exists()
    # Releasing the hold publishes the set at the next run.
    lab.hold.unlink()
    assert lab.signer().main() == 0
    assert (lab.suite / "InRelease").is_file()


def test_a_release_25_hours_old_is_re_signed_and_one_an_hour_old_is_not(lab):
    # apt-ftparchive dates the Release from the real clock and the signer reads the test's, so each
    # clock is set relative to that Date.
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    first = os.readlink(lab.signer_dir / "repo" / "dists")
    published = email.utils.parsedate_to_datetime(lab.release()["Date"]).timestamp()

    lab.clock = published + 3600
    assert lab.signer().main() == 0
    assert os.readlink(lab.signer_dir / "repo" / "dists") == first

    lab.clock = published + 25 * 3600
    assert lab.signer().main() == 0
    assert os.readlink(lab.signer_dir / "repo" / "dists") != first
    assert len(list((lab.signer_dir / "repo" / ".snapshots").iterdir())) == 1


def test_a_hold_still_re_signs_a_stale_release(lab):
    # The hold stops publishing, never the re-sign: Valid-Until would otherwise lapse on every host.
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    first = os.readlink(lab.signer_dir / "repo" / "dists")
    lab.stage("homelab-daniel-pi", count=6)
    lab.hold.touch()
    published = email.utils.parsedate_to_datetime(lab.release()["Date"]).timestamp()
    lab.clock = published + 25 * 3600
    assert lab.signer().main() == 0
    assert os.readlink(lab.signer_dir / "repo" / "dists") != first
    assert (
        "Version: 0.6"
        not in (lab.suite / "main" / "binary-amd64" / "Packages").read_text()
    )
    assert "chosen" in os.listdir(lab.staged)


def test_a_new_signing_key_re_signs_a_fresh_release(lab):
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    state = lab.signer_dir / "state.json"
    recorded = json.loads(state.read_text())
    assert recorded["signed_by"] == lab.fingerprint
    state.write_text(json.dumps({**recorded, "signed_by": "0" * 40}))
    first = os.readlink(lab.signer_dir / "repo" / "dists")
    lab.clock = email.utils.parsedate_to_datetime(lab.release()["Date"]).timestamp()
    assert lab.signer().main() == 0
    assert os.readlink(lab.signer_dir / "repo" / "dists") != first


def test_the_metric_keeps_every_package_a_later_run_did_not_restage(lab):
    lab.stage("homelab-daniel-pi", "homelab-updater", count=5)
    assert lab.signer().main() == 0
    lab.stage("homelab-daniel-pi", sha=OTHER, count=6)
    assert lab.signer().main() == 0
    assert lab.prom() == [
        f'homelab_repo_published_info{{package="homelab-daniel-pi",sha="{OTHER}",'
        f'version="0.6+g{OTHER}"}} 1',
        f'homelab_repo_published_info{{package="homelab-updater",sha="{CHOSEN}",'
        f'version="0.5+g{CHOSEN}"}} 1',
    ]


def test_a_missing_fingerprint_pages_once_then_stays_quiet(lab):
    (lab.etc / "archive-key.fpr").unlink()
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 1
    assert lab.signer().main() == 0
    assert "chosen" in os.listdir(lab.staged), (
        "a failed run must keep the set for the next"
    )


def test_a_failure_reaches_the_journal_at_err_priority(lab, tmp_path, monkeypatch):
    journal = tmp_path / "journal"
    journal.touch()
    st = journal.stat()
    monkeypatch.setenv("JOURNAL_STREAM", f"{st.st_dev}:{st.st_ino}")
    (lab.etc / "archive-key.fpr").unlink()
    lab.stage("homelab-daniel-pi")
    with open(journal, "w") as err:
        monkeypatch.setattr(sys, "stderr", err)
        assert lab.signer().main() == 1
    lines = journal.read_text().splitlines()
    assert lines and all(line.startswith("<3>key: ") for line in lines), lines


def test_a_tool_that_will_not_run_pages_once_and_leaves_the_pool_as_it_was(lab):
    lab.stage("homelab-daniel-pi")
    signer = lab.signer()
    signer.apt_ftparchive = str(lab.root / "absent-apt-ftparchive")
    assert signer.main() == 1
    assert json.loads((lab.signer_dir / "state.json").read_text())["failure"] == {
        "reason": "io"
    }
    signer = lab.signer()
    signer.apt_ftparchive = str(lab.root / "absent-apt-ftparchive")
    assert signer.main() == 0
    assert list((lab.signer_dir / "repo" / "pool" / "main").iterdir()) == []


def test_a_failed_publish_never_rides_along_on_a_later_held_re_sign(lab):
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    lab.stage("homelab-daniel-pi", count=6)
    # gpg cannot sign with a key the home does not hold, so this publish fails at `sign`.
    (lab.etc / "archive-key.fpr").write_text("F" * 40 + "\n")
    assert lab.signer().main() == 1
    pool = lab.signer_dir / "repo" / "pool" / "main"
    assert [p.name for p in pool.iterdir()] == [
        f"homelab-daniel-pi_0.5+g{CHOSEN}_all.deb"
    ]
    # A held re-sign once the key is back indexes the pool as it then is.
    (lab.etc / "archive-key.fpr").write_text(lab.fingerprint + "\n")
    lab.hold.touch()
    lab.clock = (
        email.utils.parsedate_to_datetime(lab.release()["Date"]).timestamp() + 25 * 3600
    )
    assert lab.signer().main() == 0
    index = (lab.suite / "main" / "binary-amd64" / "Packages").read_text()
    assert f"Version: 0.5+g{CHOSEN}" in index
    assert "Version: 0.6" not in index


@pytest.mark.parametrize("target", ["gnupg", "repo", "."])
def test_a_staged_directory_replaced_by_a_symlink_touches_nothing(lab, target):
    # The builder owns staged/'s parent, so it can swap staged/ for a link into the signer's tree;
    # followed, a refusal would empty what it names.
    lab.stage("homelab-daniel-pi")
    assert lab.signer().main() == 0
    linked = lab.signer_dir / target
    before = sorted(p.relative_to(lab.signer_dir) for p in linked.rglob("*"))
    lab.staged.rmdir()
    lab.staged.symlink_to(linked)
    assert lab.signer().main() == 1
    state = json.loads((lab.signer_dir / "state.json").read_text())
    assert state["failure"] == {"reason": "staged"}
    after = sorted(p.relative_to(lab.signer_dir) for p in linked.rglob("*"))
    # The run rewrites state.json, and nothing else under the signer's tree may change.
    assert [p for p in after if p.name != "state.json"] == [
        p for p in before if p.name != "state.json"
    ]


def test_a_failure_after_the_index_goes_live_keeps_the_pool_it_lists(lab):
    lab.stage("homelab-daniel-pi")
    signer = lab.signer()

    def full_disk(suite):
        raise OSError(28, "No space left on device")

    signer.write_prom = full_disk
    assert signer.main() == 1
    index = (lab.suite / "main" / "binary-amd64" / "Packages").read_text()
    name = f"homelab-daniel-pi_0.5+g{CHOSEN}_all.deb"
    assert f"Filename: pool/main/{name}" in index
    assert (lab.signer_dir / "repo" / "pool" / "main" / name).is_file()


# The index cache.


@pytest.fixture
def primed(lab) -> Lab:
    """A lab with two published packages and the cache that publish wrote."""
    lab.stage("homelab-daniel-pi", "homelab-updater")
    assert lab.signer().main() == 0
    assert lab.cache.is_file()
    return lab


def test_an_unchanged_package_is_indexed_from_the_cache(primed):
    before = primed.indexes()
    # An uncached run would hash these bytes.
    for deb in primed.pool.iterdir():
        published = deb.stat()
        deb.write_bytes(bytes(published.st_size))
        os.utime(deb, ns=(published.st_atime_ns, published.st_mtime_ns))
    assert primed.resign() == 0
    assert primed.indexes() == before


def _alter(cache: Path) -> None:
    data = cache.read_bytes()
    assert b"Description: fixture" in data
    cache.write_bytes(data.replace(b"Description: fixture", b"Description: altered"))


def _make_directory(cache: Path) -> None:
    cache.unlink()
    cache.mkdir()


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(_alter, id="altered"),
        pytest.param(lambda cache: os.truncate(cache, 5000), id="truncated"),
        pytest.param(Path.unlink, id="missing"),
        pytest.param(_make_directory, id="not-a-file"),
    ],
)
def test_a_damaged_cache_never_reaches_the_index(primed, damage):
    damage(primed.cache)
    primed.stage("homelab-daniel-pi", count=6)
    assert primed.signer().main() == 0
    assert primed.indexes() == primed.uncached_indexes()


def test_a_damaged_cache_is_rebuilt(primed):
    _alter(primed.cache)
    assert primed.resign() == 0
    assert b"Description: altered" not in primed.cache.read_bytes()
    assert b"Description: fixture" in primed.cache.read_bytes()


def test_a_cached_run_that_fails_falls_back_to_an_uncached_one(primed):
    def hang_on_the_cache(argv, **kwargs):
        if "--db" in argv:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.run(argv, **kwargs)

    primed.stage("homelab-daniel-pi", count=6)
    signer = primed.signer()
    signer.run = hang_on_the_cache
    assert signer.main() == 0
    assert primed.indexes() == primed.uncached_indexes()
    assert not primed.cache.exists()


def test_a_package_removed_from_the_pool_leaves_no_row(primed):
    [updater] = primed.pool.glob("homelab-updater_*")
    updater.unlink()
    assert primed.resign() == 0
    assert primed.indexes() == primed.uncached_indexes()
    assert all(b"homelab-updater" not in index for index in primed.indexes())


def test_a_pool_file_replaced_by_hand_leaves_no_stale_row(primed):
    [updater] = primed.pool.glob("homelab-updater_*")
    old = updater.stat().st_mtime
    built = primed.deb("homelab-updater", version(5, CHOSEN), description="rebuilt")
    shutil.move(built, updater)
    os.utime(updater, (old + 60, old + 60))
    assert primed.resign() == 0
    assert primed.indexes() == primed.uncached_indexes()
    assert all(b"Description: rebuilt" in index for index in primed.indexes())


def test_a_version_staged_again_in_the_same_second_leaves_no_stale_row(lab):
    """The cache sees no change in a file whose mtime is the same whole second."""

    def in_one_second(argv, **kwargs):
        for deb in lab.pool.glob("*.deb"):
            os.utime(deb, (1_800_000_000, 1_800_000_000))
        return subprocess.run(argv, **kwargs)

    for description in ("first", "again"):
        (lab.staged / "chosen").write_text(CHOSEN + "\n")
        lab.deb("homelab-updater", version(5, CHOSEN), description=description)
        signer = lab.signer()
        signer.run = in_one_second
        assert signer.main() == 0
    assert lab.indexes() == lab.uncached_indexes()
    assert all(b"Description: again" in index for index in lab.indexes())
