"""The bootstrap cases' kit downloads, the `--tools-seed` directory and the offline container's apt
retries, without a container.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_kit_stock.py
"""

from _helpers import partial_fake
from validate.host_package_cases import Cases
import email.message
import hashlib
import io
import subprocess
import tempfile
import urllib.error
from typing import ClassVar

import pytest
from lib import proc_testing
from validate import bootstrap_kit
from validate.validate_lib import bootstrap_case as case
from lib.exit_codes import USAGE_ERROR
from validate.validate_lib.host_container import CaseFailed, Container


class _Body(io.BytesIO):
    headers: ClassVar[dict[str, str]] = {}


def test_a_kit_download_retries_a_504_and_lands_at_its_name(tmp_path):
    body = b"binary"
    outcomes = [
        urllib.error.HTTPError("u", 504, "Gateway", email.message.Message(), None),
        _Body(body),
    ]

    def opener(request, timeout=None):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    dest = tmp_path / "nfpm.tar.gz"
    bootstrap_kit.download(
        "https://example.invalid/nfpm.tar.gz",
        hashlib.sha256(body).hexdigest(),
        dest,
        tmp_path / "cache",
        opener,
        sleep=lambda _: None,
    )
    assert dest.read_bytes() == body


def test_the_seed_carries_the_kit_s_k3s_and_checksum_list_beside_its_tools_cache(
    tmp_path,
):
    kit = tmp_path / "kit"
    (kit / "tools-cache").mkdir(parents=True)
    (kit / "tools-cache" / ("a" * 64)).write_bytes(b"nfpm")
    (kit / "k3s").write_text("stand-in")
    (kit / "sha256sum-amd64.txt").write_text(f"{'b' * 64}  k3s\n")
    stale = tmp_path / "seed" / "stale"
    stale.parent.mkdir()
    stale.write_text("left from an earlier run")

    seed = case.stock_seed(kit, tmp_path / "seed")

    assert sorted(p.name for p in seed.iterdir()) == [
        "a" * 64,
        "k3s",
        "sha256sum-amd64.txt",
    ]
    assert (seed / "k3s").read_text() == "stand-in"
    assert not (kit / "tools-cache" / "k3s").exists()


def test_a_kit_seeded_from_the_job_s_cache_reads_a_pin_with_no_request(tmp_path):
    body = b"binary"
    digest = hashlib.sha256(body).hexdigest()
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / digest).write_bytes(body)
    kit = tmp_path / "kit"
    kit.mkdir()
    cases = partial_fake(Cases, tools_cache=seed, work=tmp_path / "work")

    def refuse_a_request(request, timeout=None):
        raise AssertionError(f"requested {request.full_url}")

    dest = kit / "nfpm.tar.gz"
    bootstrap_kit.download(
        "https://example.invalid/nfpm.tar.gz",
        digest,
        dest,
        case.seed_kit(cases, kit),
        refuse_a_request,
    )
    assert dest.read_bytes() == body
    assert (kit / "tools-cache" / digest).read_bytes() == body


def test_a_kit_with_no_job_cache_downloads_into_its_own_directory(tmp_path):
    cases = partial_fake(Cases, tools_cache=None, work=tmp_path / "work")

    assert case.seed_kit(cases, tmp_path) == tmp_path / "work/bootstrap-kit-downloads"
    assert not (tmp_path / "tools-cache").exists()


def test_a_kit_download_differing_from_its_pin_is_flagged(tmp_path):
    dest = tmp_path / "nfpm.tar.gz"
    with pytest.raises(CaseFailed, match="the pin names"):
        bootstrap_kit.download(
            "https://example.invalid/nfpm.tar.gz",
            hashlib.sha256(b"binary").hexdigest(),
            dest,
            tmp_path / "cache",
            lambda request, timeout=None: _Body(b"other"),
        )
    assert not dest.exists()


def test_the_kit_s_uv_cache_takes_each_architecture_s_interpreter_and_wheels(tmp_path):
    clone = tmp_path / "clone"
    (clone / "estate").mkdir(parents=True)
    (clone / "estate/vars.yml").write_text('host_python_version: "3.15.2"\n')
    calls = []

    bootstrap_kit.stock_uv_cache(
        clone,
        tmp_path / "kit",
        "uv",
        tmp_path / "work",
        ["amd64", "arm64"],
        run=lambda argv, **_: calls.append(argv),
    )

    installs = [argv[-1] for argv in calls if argv[1:3] == ["python", "install"]]
    assert installs == [
        "cpython-3.15.2-linux-x86_64-gnu",
        "cpython-3.15.2-linux-aarch64-gnu",
    ]
    syncs = [argv for argv in calls if argv[1] == "sync"]
    assert [s[s.index("--python-platform") + 1] for s in syncs] == [
        "x86_64-manylinux_2_40",
        "aarch64-manylinux_2_40",
    ]
    assert all("--no-default-groups" in s for s in syncs)


def test_the_release_k3s_is_checked_against_the_release_s_checksum_list(tmp_path):
    binary = b"k3s arm64"
    listed = f"{'0' * 64}  k3s\n{hashlib.sha256(binary).hexdigest()}  k3s-arm64\n"
    read, fetched = [], []

    def record_read(url):
        read.append(url)
        return listed

    def record_fetch(url, sha256, dest, cache):
        fetched.append((url, sha256, dest.name))

    bootstrap_kit.release_k3s(
        "K3S_VERSION=v1.0.0+k3s1\n",
        tmp_path,
        "arm64",
        tmp_path,
        record_read,
        record_fetch,
    )

    release = "https://github.com/k3s-io/k3s/releases/download/v1.0.0+k3s1"
    assert read == [f"{release}/sha256sum-arm64.txt"]
    assert fetched == [
        (f"{release}/k3s-arm64", hashlib.sha256(binary).hexdigest(), "k3s-arm64")
    ]
    assert (tmp_path / "sha256sum-arm64.txt").read_text() == listed


def test_a_checksum_list_naming_no_binary_for_the_architecture_is_refused(tmp_path):
    with pytest.raises(CaseFailed, match="lists no k3s-arm64"):
        bootstrap_kit.release_k3s(
            "K3S_VERSION=v1.0.0+k3s1\n",
            tmp_path,
            "arm64",
            tmp_path,
            lambda url: f"{'0' * 64}  k3s\n",
            lambda *args: None,
        )
    assert not (tmp_path / "sha256sum-arm64.txt").exists()


def test_stock_refuses_a_directory_that_already_holds_files(tmp_path, capsys):
    kit = tmp_path / "kit"
    kit.mkdir()
    (kit / "homelab.bundle").write_text("kept")

    code = bootstrap_kit.main(["stock", str(kit)])

    assert code == USAGE_ERROR
    assert "not an empty directory" in capsys.readouterr().err
    assert [p.name for p in kit.iterdir()] == ["homelab.bundle"]


def test_only_an_offline_run_turns_off_apt_s_retries(monkeypatch, tmp_path):
    written = {}

    def fake_ok(self, command):
        written.setdefault(self.name, []).append(command)
        return ""

    monkeypatch.setattr(Container, "boot", lambda self, python: None)
    monkeypatch.setattr(Container, "ok", fake_ok)
    monkeypatch.setattr(
        Container,
        "sh",
        lambda self, command, timeout=None: subprocess.CompletedProcess(
            command, 0, "", ""
        ),
    )
    cases = partial_fake(Cases, image="img", work=tmp_path, python="3.12")
    kit = tmp_path / "kits" / "kit"

    case.Bootstrap(cases, "daniel-box", tmp_path, kit, "offline").run()
    case.Bootstrap(cases, "daniel-box", tmp_path, None, "box").run()

    online = written["homelab-host-test-bootstrap-box"]
    assert not [c for c in online if case.NO_RETRIES in c]
    offline = written["homelab-host-test-bootstrap-offline"]
    (write,) = [c for c in offline if case.NO_RETRIES in c]
    conf = tmp_path / "no-retries.conf"
    proc_testing.run(write.replace(case.NO_RETRIES, str(conf)), shell=True, check=True)
    parsed = proc_testing.run(
        ["apt-config", "-c", str(conf), "shell", "R", "Acquire::Retries"], check=True
    )
    assert parsed.stdout.strip() == "R='0'"


def test_stock_works_in_a_directory_on_disk(tmp_path, monkeypatch):
    # /tmp is a tmpfs with a per-user quota that other sessions' files can fill.
    parents = []

    def record_and_stop(suffix=None, prefix=None, dir=None):
        parents.append(dir)
        raise RuntimeError("stop before the stock downloads anything")

    monkeypatch.setattr(tempfile, "mkdtemp", record_and_stop)
    with pytest.raises(RuntimeError, match="stop before"):
        bootstrap_kit.main(["stock", str(tmp_path / "kit")])
    assert parents == ["/var/tmp"]
