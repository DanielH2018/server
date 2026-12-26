"""`scripts/validate/vale.sh` provisions the Google style package exactly once, under a lock.

prek splits a hook's file list across several CONCURRENT invocations — ten for `--all-files`
in this repo. Before the lock, all ten started in a fresh worktree with `styles/Google`
missing, all ten ran `vale sync` into that one directory, and one died with
`unlinkat .../styles/Google: directory not empty` while a sibling was still unpacking. Every
invocation reported `0 errors`: the hook failed on the sync alone.

WHAT MAKES THIS TEST ABLE TO GO RED. `test_an_unlocked_guard_syncs_concurrently` runs the
pre-fix one-liner against the same harness and asserts it DOES race. A count of one sync
proves nothing on its own — a script that never syncs, or one prek happened to run serially,
scores the same.

`vale` is faked on PATH, and the fake logs every call. It is not in leakguard's
SHIMMED_BINARIES, so nothing else intercepts it.

Run: uv run pytest scripts/validate/tests/repo_checks/test_vale_sync_guard.py
"""

import os
import shutil
import subprocess
import tomllib

import pytest

from pathlib import Path
from lib.proc_testing import DEFAULT_TIMEOUT, fake_bin, path_with, run, write_exec
from lib.repo_paths import REPO

GUARD = REPO / "scripts" / "validate" / "vale.sh"
PREK_TOML = REPO / "prek.toml"

# The pre-fix hook entry, kept verbatim as the rejecting input: the only proof the harness can see
# the race.
UNLOCKED_GUARD = """#!/usr/bin/env bash
set -euo pipefail
repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$repo"
[ -d styles/Google ] || vale sync || exit 1
exec vale "$@"
"""

# Sleeps long enough that ten processes started back to back overlap if nothing serialises them.
FAKE_VALE = """#!/usr/bin/env bash
if [ "${1:-}" = "sync" ]; then
  echo sync >>"$VALE_LOG"
  sleep 0.3
  mkdir -p styles/Google
  printf 'rules\\n' >styles/Google/Google.yml
  exit 0
fi
echo lint >>"$VALE_LOG"
exit 0
"""

# Deliberately not in `releases/download/v<version>/` shape: `renovate_extract.py check`
# reads every tracked file for that pattern and demands a Renovate manager extract from it.
# This is a fixture, not a pin.
PACKAGES_URL = "https://example.invalid/style-packages/Google-v0.7.1.zip"


@pytest.fixture
def fake_repo(tmp_path):
    """A throwaway checkout holding the real guard, a fake `vale`, and a pinned .vale.ini.

    Everything is written under tmp_path: the suite runs with `-n auto`, and a test that
    provisioned the real styles/ would be shared state across workers.
    """
    (tmp_path / "scripts" / "validate").mkdir(parents=True)
    shutil.copy2(GUARD, tmp_path / "scripts" / "validate" / "vale.sh")
    (tmp_path / ".vale.ini").write_text(
        f"StylesPath = styles\nMinAlertLevel = error\nPackages = {PACKAGES_URL}\n"
    )
    (tmp_path / "styles" / "Homelab").mkdir(parents=True)
    (tmp_path / "docs").mkdir()
    for name in ("a.md", "b.md"):
        (tmp_path / "docs" / name).write_text("# heading\n")

    fake_bin(tmp_path / "bin", vale=FAKE_VALE)
    return tmp_path


def env_for(repo: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = path_with(repo / "bin", env=env)
    env["VALE_LOG"] = str(repo / "vale.log")
    return env


def run_guard(repo: Path, *args: str, script: str = "scripts/validate/vale.sh"):
    return run([str(repo / script), *args], cwd=repo, env=env_for(repo))


def run_concurrently(repo: Path, count: int, script: str = "scripts/validate/vale.sh"):
    """Start `count` guards at once and wait for all of them — prek's own shape.

    Every wait carries `DEFAULT_TIMEOUT`, because a guard that wedges on its own lock is
    exactly what this module tests for: unbounded, it parks the CI run instead of failing
    here. `communicate` raising `TimeoutExpired` leaves its child alive and the
    siblings never waited on, and `filterwarnings = ["error"]` turns the `ResourceWarning`
    that follows into a failure on whichever test runs last — so the `finally` reaps both
    halves of every proc whatever the first wait did.

    Both halves, because `kill`/`wait` does not close `stderr`; only `communicate` does. A
    sibling that exited on its own is skipped by the `poll` check and still owns an open pipe,
    which raises its own `ResourceWarning` at GC. `stdout` is `DEVNULL`, so one unconditional
    `stderr.close()` covers it — a close on an already-communicated proc is a no-op.
    """
    env = env_for(repo)
    procs = [
        subprocess.Popen(
            [str(repo / script), f"docs/{n}.md"],
            cwd=repo,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        for n in range(count)
    ]
    results = []
    try:
        for proc in procs:
            _, stderr = proc.communicate(timeout=DEFAULT_TIMEOUT)
            results.append((proc.returncode, stderr))
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=DEFAULT_TIMEOUT)
            assert proc.stderr is not None  # opened with stderr=PIPE above
            proc.stderr.close()
    return results


def events(repo: Path) -> list[str]:
    log = repo / "vale.log"
    return log.read_text().splitlines() if log.exists() else []


def test_ten_concurrent_invocations_sync_once_and_all_lint(fake_repo):
    """The accepting input: prek's ten parallel invocations of a fresh worktree."""
    results = run_concurrently(fake_repo, 10)

    assert all(rc == 0 for rc, _ in results), results
    assert events(fake_repo).count("sync") == 1, events(fake_repo)
    # Sync-count alone would also pass for a guard that never reached Vale.
    assert events(fake_repo).count("lint") == 10, events(fake_repo)
    assert (fake_repo / "styles" / "Google" / ".synced").read_text().strip() == (
        f"Packages = {PACKAGES_URL}"
    )


def test_an_unlocked_guard_syncs_concurrently(fake_repo):
    """The rejecting input: the pre-fix entry.

    Without this the assertions above are unfalsifiable — a harness that serialises the
    processes by accident would score a clean single sync for any script at all. This guard
    syncs only while `styles/Google` is missing, so a second sync means the first still ran.
    """
    write_exec(fake_repo / "scripts" / "validate" / "unlocked.sh", UNLOCKED_GUARD)

    results = run_concurrently(fake_repo, 10, script="scripts/validate/unlocked.sh")

    assert all(rc == 0 for rc, _ in results), results
    assert events(fake_repo).count("sync") > 1, events(fake_repo)


def test_a_half_unpacked_package_is_resynced(fake_repo):
    """A partial tree passes `[ -d styles/Google ]` and lints with a partial rule set.

    That is a green hook checking less than it claims, which is why the stamp — written only
    after a sync exits 0 — is the guard rather than the directory.
    """
    partial = fake_repo / "styles" / "Google"
    partial.mkdir(parents=True)
    (partial / "leftover.yml").write_text("half an unpack\n")

    assert run_guard(fake_repo, "docs/a.md").returncode == 0

    assert events(fake_repo).count("sync") == 1, events(fake_repo)
    assert not (partial / "leftover.yml").exists(), (
        "the partial tree survived the re-sync — `rm -rf` is what keeps `unlinkat` from "
        "tripping over a directory that is not empty"
    )


def test_a_package_url_bump_resyncs(fake_repo):
    """Renovate bumps the pinned release URL; a worktree must not stay on the old package."""
    assert run_guard(fake_repo, "docs/a.md").returncode == 0
    ini = fake_repo / ".vale.ini"
    ini.write_text(ini.read_text().replace("v0.7.1", "v0.8.0"))

    assert run_guard(fake_repo, "docs/a.md").returncode == 0

    assert events(fake_repo).count("sync") == 2, events(fake_repo)


def test_the_prek_hook_runs_this_script():
    """The hook entry and the script have to stay pointed at each other."""
    config = tomllib.loads(PREK_TOML.read_text())
    entries = [
        hook["entry"]
        for repo in config["repos"]
        for hook in repo.get("hooks", [])
        if hook.get("id") == "vale"
    ]
    assert entries == ["scripts/validate/vale.sh"], entries
    assert os.access(GUARD, os.X_OK), (
        f"{GUARD} is not executable — prek would fail the hook with a permission error"
    )
