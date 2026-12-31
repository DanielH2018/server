"""The host_packages test image: when build-image.sh pulls, builds, or publishes.

`build-image.sh` runs from a copy of its directory against a stub `docker`, so each test reads the
argv a real run would pass. Only the publisher pushes an image, and only from master.

Run: uv run pytest tests/repo/ci_workflows/test_host_test_image.py
"""

import hashlib
import shutil
import subprocess
from pathlib import Path

from _helpers import REPO
from _workflow_rows import CI, jobs, load, runs, steps
from lib.proc_testing import fake_bin, run

CONTEXT = REPO / "hosts" / "lib" / "tests" / "container"
PUBLISHER = ".github/workflows/host-test-image.yml"
IMAGE = "ghcr.io/danielh2018/homelab-host-test"
DIGEST = "sha256:" + "ab" * 32

_DPKG_STUB = "#!/bin/bash\necho arm64\n"


def _inputs() -> str:
    return hashlib.sha256((CONTEXT / "Dockerfile").read_bytes()).hexdigest()


def _tag() -> str:
    return f"{IMAGE}:26.04-arm64-{_inputs()[:12]}"


def _build(
    tmp_path: Path,
    *args: str,
    pullable: tuple[str, ...] = (),
    inspect: str = "missing",
    label: str | None = None,
) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run build-image.sh 26.04, returning the result and each docker argv.

    A `docker pull` succeeds only for a ref in `pullable`, and a pulled image carries `label` as
    its Dockerfile hash, this Dockerfile's by default.
    """
    context = tmp_path / "context"
    context.mkdir()
    for name in ("build-image.sh", "Dockerfile"):
        shutil.copy2(CONTEXT / name, context / name)
    calls = tmp_path / "calls"
    pull_cases = "".join(f'  "pull {ref}") exit 0 ;;\n' for ref in pullable)
    docker = f"""#!/bin/bash
printf '%s\\n' "$*" >> "{calls}"
case "$1 $2" in
{pull_cases}  "pull "*) exit 1 ;;
  "inspect "*)
    [[ "$*" == *Labels* ]] && {{ echo "{label or _inputs()}"; exit 0; }}
    echo "{IMAGE}@{DIGEST}" ;;
  "buildx imagetools")
    case "{inspect}" in
      exists) exit 0 ;;
      missing) echo "ERROR: ghcr.io/x: not found" >&2; exit 1 ;;
      *) echo "ERROR: unexpected status code 503" >&2; exit 1 ;;
    esac ;;
esac
"""
    result = run(
        [str(context / "build-image.sh"), "26.04", *args],
        stub_bin=fake_bin(tmp_path / "bin", docker=docker, dpkg=_DPKG_STUB),
    )
    return result, calls.read_text().splitlines()


def _docker_verbs(calls: list[str]) -> list[str]:
    """Each call's verb, with the inspect that names a pulled digest left out."""
    return [
        " ".join(call.split()[:2] if call.startswith("buildx") else call.split()[:1])
        for call in calls
        if not call.startswith("inspect ")
    ]


def test_a_published_tag_of_this_dockerfile_is_pulled_and_nothing_is_built(
    tmp_path: Path,
) -> None:
    result, calls = _build(tmp_path, pullable=(_tag(),))
    assert result.returncode == 0, result.stderr
    assert [c for c in calls if not c.startswith("inspect ")] == [
        f"pull {_tag()}",
        f"tag {_tag()} homelab-host-test:26.04",
    ]


def test_a_tag_built_from_another_dockerfile_is_refused_and_built(
    tmp_path: Path,
) -> None:
    result, calls = _build(tmp_path, pullable=(_tag(),), label="0" * 64)
    assert result.returncode == 0, result.stderr
    assert f"tag {_tag()} homelab-host-test:26.04" not in calls
    assert _docker_verbs(calls)[-1] == "buildx build"
    assert "is not used" in result.stdout


def test_a_tag_that_does_not_pull_is_built(tmp_path: Path) -> None:
    result, calls = _build(tmp_path)
    assert result.returncode == 0, result.stderr
    assert _docker_verbs(calls) == ["pull", "buildx build"]


def test_a_build_reads_the_published_cache_tag(tmp_path: Path) -> None:
    result, calls = _build(tmp_path)
    assert result.returncode == 0, result.stderr
    [build] = [call for call in calls if call.startswith("buildx build")]
    assert f"--cache-from type=registry,ref={IMAGE}:26.04-arm64-cache " in build
    assert "--cache-to" not in build


def test_a_publish_writes_the_cache_inline_and_moves_the_cache_tag(
    tmp_path: Path,
) -> None:
    result, calls = _build(tmp_path, "--publish")
    assert result.returncode == 0, result.stderr
    [build] = [call for call in calls if call.startswith("buildx build")]
    assert "--cache-to type=inline " in build
    assert f"push {IMAGE}:26.04-arm64-cache" in calls


def test_a_publish_never_rebuilds_a_tag_that_exists(tmp_path: Path) -> None:
    result, calls = _build(tmp_path, "--publish", inspect="exists")
    assert result.returncode == 0, result.stderr
    assert not any(call.startswith(("buildx build", "push")) for call in calls)


def test_a_publish_that_cannot_tell_whether_the_tag_exists_pushes_nothing(
    tmp_path: Path,
) -> None:
    result, calls = _build(tmp_path, "--publish", inspect="error")
    assert result.returncode == 1
    assert not any(call.startswith(("buildx build", "push")) for call in calls)
    assert "503" in result.stderr


def _build_lines(workflow: str) -> list[tuple[dict, str]]:
    """Each (job, build-image.sh line) in a workflow."""
    return [
        (job, line)
        for job in jobs(load(workflow)).values()
        for step in steps(job)
        for line in runs(step).splitlines()
        if "build-image.sh" in line
    ]


def test_only_the_publisher_publishes_and_only_from_master() -> None:
    assert all("--publish" in line for _, line in _build_lines(PUBLISHER))
    assert not any("--publish" in line for _, line in _build_lines(CI))
    publishers = [job for job, _ in _build_lines(PUBLISHER)]
    assert all(job["if"] == "github.ref == 'refs/heads/master'" for job in publishers)
