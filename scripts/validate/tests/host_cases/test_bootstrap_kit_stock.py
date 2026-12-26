"""The bootstrap cases' kit downloads, the `--tools-seed` directory and the offline container's apt
retries, without a container.

Run: uv run pytest scripts/validate/tests/host_cases/test_bootstrap_kit_stock.py
"""

import hashlib
import io
from typing import ClassVar

import pytest
from validate import bootstrap_kit
from lib.exit_codes import USAGE_ERROR
from validate.validate_lib.host_container import CaseFailed


class _Body(io.BytesIO):
    headers: ClassVar[dict[str, str]] = {}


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
