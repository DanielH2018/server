"""`scripts/validate/alert_tools.sh` unpacks only a verified archive, and trusts only a stamp.

`curl` is faked on PATH, ahead of leakguard's recording shim, so no test reaches GitHub. The
fake serves fixture archives and sums files from a temporary directory, keyed by the project
and file name in the URL, and logs every fetch. That log is what tells "reused the cache"
apart from "fetched it again".

Each case runs the real script from a throwaway git repository whose observability defaults
pin both Prometheus images and the collector image, and whose loki-homelab defaults pin the Loki
image. The script puts its cache under the git common dir, so every run gets
`scrubbed_env()`: an inherited `GIT_DIR` from a commit hook would otherwise point it at the
real clone's `.git/alert-tools/`.

Run: uv run pytest scripts/validate/tests/alerts/test_alert_tools_guard.py
"""

import hashlib
import io
import os
import platform
import re
import shutil
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from lib.git_testing import commit, git, init_repo, scrubbed_env
from lib.proc_testing import fake_bin, run
from lib.repo_paths import REPO

SCRIPT = REPO / "scripts" / "validate" / "alert_tools.sh"
ARCH = {"x86_64": "amd64", "aarch64": "arm64", "arm64": "arm64"}[platform.machine()]
VERSIONS = {"prometheus": ("3.15.0", "promtool"), "alertmanager": ("0.34.1", "amtool")}
# Loki's image tag carries no leading `v`, unlike Prometheus's.
LOKI_VERSION = "3.7.8"
COLLECTOR_VERSION = "0.166.0"
COLLECTOR_BASE = f"otelcol-contrib_{COLLECTOR_VERSION}_linux_{ARCH}"
# pint's version is the literal in the script, which Renovate bumps.
_PINT_PIN = re.search(r'^pint_version="([^"]+)"$', SCRIPT.read_text(), re.M)
assert _PINT_PIN, f"{SCRIPT} pins no pint_version"
PINT_VERSION = _PINT_PIN.group(1)

DEFAULTS = """\
observability_k8s_prometheus_image: prom/prometheus:v3.15.0@sha256:{0}
observability_k8s_alertmanager_image: prom/alertmanager:v0.34.1@sha256:{0}
observability_k8s_collector_image: otel/opentelemetry-collector-contrib:{1}@sha256:{0}
""".format("0" * 64, COLLECTOR_VERSION)
LOKI_DEFAULTS = (
    f"loki_homelab_k8s_image: grafana/loki:{LOKI_VERSION}@sha256:{'0' * 64}\n"
)

FAKE_CURL = """#!/usr/bin/env bash
set -euo pipefail
printf '%s\\n' "$*" >>"$CURL_LOG.args"
out="" url=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
rel="${url#https://github.com/*/}"
project="${rel%%/*}"
printf '%s\\n' "$url" >>"$CURL_LOG"
cp "$RELEASES/$project/${url##*/}" "$out"
"""


def _script(binary: str) -> bytes:
    """An executable's body that echoes `binary` and its args."""
    return f"#!/bin/sh\necho {binary} $*\n".encode()


def _tarball(member: str, binary: str) -> bytes:
    """A release tarball holding one executable at `member` that echoes `binary` and its args."""
    body = _script(binary)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(member)
        info.size = len(body)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


@pytest.fixture
def checkout(tmp_path):
    """A throwaway git repo holding the real script and pinned defaults, with releases served.

    The repository is `tmp_path / "main"`. The served releases, the fake `curl` and its log sit
    beside it in `tmp_path`, outside every worktree.
    """
    repo = init_repo(tmp_path / "main")
    (repo / "scripts" / "validate").mkdir(parents=True)
    shutil.copy2(SCRIPT, repo / "scripts" / "validate" / "alert_tools.sh")
    commit(
        repo,
        "pin the images",
        **{
            "k8s/roles/observability/defaults/main.yml": DEFAULTS,
            "k8s/roles/loki-homelab/defaults/main.yml": LOKI_DEFAULTS,
        },
    )
    releases = [
        (
            project,
            f"{project}-{version}.linux-{ARCH}",
            f"{project}-{version}.linux-{ARCH}/{binary}",
            binary,
            "sha256sums.txt",
        )
        for project, (version, binary) in VERSIONS.items()
    ]
    releases.append(
        (
            "pint",
            f"pint-{PINT_VERSION}-linux-{ARCH}",
            f"pint-linux-{ARCH}",
            "pint",
            "checksums.txt",
        )
    )
    for project, base, member, binary, sums in releases:
        served = tmp_path / "releases" / project
        served.mkdir(parents=True)
        data = _tarball(member, binary)
        (served / f"{base}.tar.gz").write_bytes(data)
        (served / sums).write_text(
            f"{hashlib.sha256(data).hexdigest()}  {base}.tar.gz\n"
        )
    # The zip records no mode, so the script's install sets the executable bit.
    served = tmp_path / "releases" / "loki"
    served.mkdir(parents=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(f"lokitool-linux-{ARCH}", _script("lokitool"))
    (served / f"lokitool-linux-{ARCH}.zip").write_bytes(buf.getvalue())
    (served / "SHA256SUMS").write_text(
        f"{hashlib.sha256(buf.getvalue()).hexdigest()}  lokitool-linux-{ARCH}.zip\n"
    )
    # The collector's sums file is the archive's own `.sha256`: a bare digest, no file name.
    served = tmp_path / "releases" / "opentelemetry-collector-releases"
    served.mkdir(parents=True)
    data = _tarball("otelcol-contrib", "otelcol-contrib")
    (served / f"{COLLECTOR_BASE}.tar.gz").write_bytes(data)
    (served / f"{COLLECTOR_BASE}.tar.gz.sha256").write_text(
        hashlib.sha256(data).hexdigest()
    )
    fake_bin(tmp_path / "bin", curl=FAKE_CURL)
    return repo


def _run(repo: Path, *args: str, **env_vars: str):
    env = scrubbed_env(
        CURL_LOG=str(repo.parent / "curl.log"),
        RELEASES=str(repo.parent / "releases"),
        **env_vars,
    )
    return run(
        [str(repo / "scripts" / "validate" / "alert_tools.sh"), *args],
        cwd=repo,
        env=env,
        stub_bin=repo.parent / "bin",
    )


def _fetches(repo: Path) -> list[str]:
    log = repo.parent / "curl.log"
    return log.read_text().splitlines() if log.exists() else []


def _tool_dir(repo: Path, project: str) -> Path:
    return repo / ".git" / "alert-tools" / f"{project}-{VERSIONS[project][0]}"


def test_a_tarball_whose_digest_is_not_in_the_sums_file_is_flagged(checkout):
    sums = checkout.parent / "releases" / "prometheus" / "sha256sums.txt"
    sums.write_text(f"{'f' * 64}  prometheus-3.15.0.linux-{ARCH}.tar.gz\n")

    result = _run(checkout)

    assert result.returncode != 0
    assert "sha256sums.txt lists" in result.stderr, result.stderr
    assert not (_tool_dir(checkout, "prometheus") / ".provisioned").exists()
    assert not (_tool_dir(checkout, "prometheus") / "promtool").exists()


def test_a_version_directory_with_files_but_no_stamp_is_flagged_and_fetched_again(
    checkout,
):
    partial = _tool_dir(checkout, "prometheus")
    partial.mkdir(parents=True)
    (partial / "leftover").write_text("half an unpack\n")

    result = _run(checkout, "promtool", "--version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "promtool --version"
    assert any("/prometheus/releases/" in url for url in _fetches(checkout)), _fetches(
        checkout
    )
    assert not (partial / "leftover").exists()
    assert (partial / ".provisioned").exists()


def test_a_complete_stamped_cache_is_reused_with_no_fetch_is_clean(checkout):
    assert _run(checkout).returncode == 0
    (checkout.parent / "curl.log").unlink()

    result = _run(checkout, "amtool", "check-config", "x.yml")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "amtool check-config x.yml"
    assert _fetches(checkout) == []


def test_a_second_worktree_of_the_clone_reuses_the_first_ones_cache_is_clean(checkout):
    assert _run(checkout).returncode == 0
    (checkout.parent / "curl.log").unlink()
    second = checkout.parent / "second"
    git(checkout, "worktree", "add", "-q", str(second))

    result = _run(second, "promtool", "--version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "promtool --version"
    assert _fetches(second) == []
    assert not (second / ".cache").exists()


def test_pint_unpacks_from_a_tarball_with_no_top_directory_is_clean(checkout):
    result = _run(checkout, "pint", "version")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "pint version"
    tool_dir = checkout / ".git" / "alert-tools" / f"pint-{PINT_VERSION}"
    assert (tool_dir / ".provisioned").read_text().strip() == (
        f"pint-{PINT_VERSION}-linux-{ARCH}"
    )


def test_lokitool_unpacks_from_a_zip_at_the_loki_image_tag_is_clean(checkout):
    result = _run(checkout, "lokitool", "rules", "lint", "--dry-run", "x.yaml")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "lokitool rules lint --dry-run x.yaml"
    assert any(
        f"/grafana/loki/releases/download/v{LOKI_VERSION}/" in url
        for url in _fetches(checkout)
    ), _fetches(checkout)
    tool_dir = checkout / ".git" / "alert-tools" / f"loki-{LOKI_VERSION}"
    assert (tool_dir / ".provisioned").read_text().strip() == f"lokitool-linux-{ARCH}"


def test_otelcol_contrib_unpacks_from_a_bare_digest_sums_file_is_clean(checkout):
    result = _run(checkout, "otelcol-contrib", "validate", "--config", "x.yaml")

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "otelcol-contrib validate --config x.yaml"
    tool_dir = (
        checkout / ".git" / "alert-tools" / f"otelcol-contrib-{COLLECTOR_VERSION}"
    )
    assert (tool_dir / ".provisioned").read_text().strip() == COLLECTOR_BASE


def test_otelcol_contrib_with_a_wrong_bare_digest_is_flagged(checkout):
    served = checkout.parent / "releases" / "opentelemetry-collector-releases"
    (served / f"{COLLECTOR_BASE}.tar.gz.sha256").write_text("f" * 64)

    result = _run(checkout, "otelcol-contrib", "--version")

    assert result.returncode != 0
    assert f"{COLLECTOR_BASE}.tar.gz.sha256 lists 'fff" in result.stderr, result.stderr
    tool_dir = (
        checkout / ".git" / "alert-tools" / f"otelcol-contrib-{COLLECTOR_VERSION}"
    )
    assert not (tool_dir / "otelcol-contrib").exists()


def test_every_fetch_retries_a_transient_server_error_is_clean(checkout):
    result = _run(checkout, "promtool", "--version")

    assert result.returncode == 0, result.stderr
    calls = (checkout.parent / "curl.log.args").read_text().splitlines()
    assert len(calls) >= 2, calls
    assert all("--retry 5 --retry-delay 10" in call for call in calls), calls


def test_a_kept_archive_is_reused_with_no_fetch_is_clean(checkout):
    kept = checkout.parent / "kept"
    assert _run(checkout, ALERT_TOOLS_ARCHIVES=str(kept)).returncode == 0
    shutil.rmtree(checkout / ".git" / "alert-tools")
    (checkout.parent / "curl.log").unlink()

    result = _run(checkout, "lokitool", "--version", ALERT_TOOLS_ARCHIVES=str(kept))

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "lokitool --version"
    assert _fetches(checkout) == []
    assert (kept / f"loki-{LOKI_VERSION}" / "SHA256SUMS").is_file()


def test_a_kept_archive_with_a_wrong_digest_is_flagged(checkout):
    kept = checkout.parent / "kept"
    assert _run(checkout, ALERT_TOOLS_ARCHIVES=str(kept)).returncode == 0
    shutil.rmtree(checkout / ".git" / "alert-tools")
    (kept / f"loki-{LOKI_VERSION}" / f"lokitool-linux-{ARCH}.zip").write_bytes(b"x")

    result = _run(checkout, "lokitool", "--version", ALERT_TOOLS_ARCHIVES=str(kept))

    assert result.returncode != 0
    assert "SHA256SUMS lists" in result.stderr, result.stderr


def _stamped(repo: Path, name: str, days_old: float) -> Path:
    """A `prometheus` version directory whose stamp is `days_old` days old."""
    tool_dir = repo / ".git" / "alert-tools" / name
    tool_dir.mkdir(parents=True, exist_ok=True)
    stamp = tool_dir / ".provisioned"
    stamp.touch()
    when = time.time() - days_old * 86400
    os.utime(stamp, (when, when))
    return tool_dir


def test_a_superseded_version_inside_the_grace_is_kept_is_clean(checkout):
    assert _run(checkout).returncode == 0
    old = _stamped(checkout, "prometheus-3.14.0", days_old=40)
    _stamped(checkout, "prometheus-3.15.0", days_old=10)

    result = _run(checkout, "promtool", "--version")

    assert result.returncode == 0, result.stderr
    assert old.is_dir()


def test_a_superseded_version_past_the_grace_is_flagged_and_removed(checkout):
    assert _run(checkout).returncode == 0
    old = _stamped(checkout, "prometheus-3.14.0", days_old=40)
    pinned = _stamped(checkout, "prometheus-3.15.0", days_old=20)
    newer = _stamped(checkout, "prometheus-3.16.0", days_old=1)

    result = _run(checkout, "promtool", "--version")

    assert result.returncode == 0, result.stderr
    assert not old.exists()
    assert (pinned / "promtool").is_file()
    assert newer.is_dir()
    assert _tool_dir(checkout, "alertmanager").is_dir()
