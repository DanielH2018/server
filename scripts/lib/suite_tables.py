"""Where the two test-suite tables are kept, and how a checkout gets them.

The affected-tests table says what each test module depends on, and the runner weights table
says how many seconds each takes on a CI runner. Neither is in git. The `tables` job of
`.github/workflows/pytest-sweep.yml` rebuilds both once a day and uploads them as the Actions
artifact `STORE_ARTIFACT`. `fetch` copies the newest one stored from master into the
gitignored directory `TABLES_DIR` of a checkout.

An artifact, not an Actions cache: a CI job reads it with its own `GITHUB_TOKEN`, and
`affected_tests.py select` reads it on a host with `gh`. A cache is readable only inside Actions.

A fetch costs three GitHub REST calls: the listing here, then the two `gh run download`
makes. It never raises, and a checkout with no table runs every test.
"""

import hashlib
import os
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from lib.gh import gh, gh_json
from lib.json_types import as_object, as_object_list
from lib.repo_paths import REPO

TABLES_DIR = "scripts/dev/suite_tables"
AFFECTED_NAME = "affected_tests.json"
WEIGHTS_NAME = "pytest_shard_runner_weights.json"
STORE_ARTIFACT = "pytest-suite-tables"
# Older stored tables than this open an issue (`scheduled_report.py watch`).
MAX_AGE = timedelta(days=3)

_LIST_TIMEOUT_S = 20
_DOWNLOAD_TIMEOUT_S = 60


def affected_path(checkout: Path = REPO) -> Path:
    return checkout / TABLES_DIR / AFFECTED_NAME


def weights_path(checkout: Path = REPO) -> Path:
    return checkout / TABLES_DIR / WEIGHTS_NAME


@dataclass(frozen=True)
class Stored:
    """One stored pair of tables: the run that uploaded it, and when."""

    run_id: int
    created_at: datetime


def newest(
    repo: str = "{owner}/{repo}",
    branch: str = "master",
    read: Callable = gh_json,
) -> Stored | None:
    """The newest unexpired tables a run of `branch` in `repo` itself stored, or None.

    A pull request from a fork can upload an artifact under the same name from a branch also
    called `master`, so the run's head repository has to be the repository itself.

    Raises:
        subprocess.CalledProcessError: the `gh` call failed.
        subprocess.TimeoutExpired: it outlasted its timeout.
    """
    found = read(
        "api",
        f"repos/{repo}/actions/artifacts?name={STORE_ARTIFACT}&per_page=30",
        cwd=REPO,
        timeout=_LIST_TIMEOUT_S,
    )
    stored = []
    for artifact in as_object_list(
        as_object(found, "gh api artifacts")["artifacts"], "artifacts"
    ):
        run = as_object(artifact["workflow_run"], "workflow_run")
        if (
            not artifact["expired"]
            and run["head_branch"] == branch
            and run["head_repository_id"] == run["repository_id"]
        ):
            stored.append(
                Stored(
                    int(str(run["id"])),
                    datetime.fromisoformat(str(artifact["created_at"])),
                )
            )
    return max(stored, key=lambda s: s.created_at, default=None)


def fetch(
    checkout: Path = REPO,
    branch: str = "master",
    *,
    read: Callable = gh_json,
    run: Callable = gh,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> str:
    """Copy the newest tables stored from `branch` into `checkout`; return one line.

    A fetch that stores nothing leaves the checkout's tables as they were.
    """
    target = checkout / TABLES_DIR
    try:
        stored = newest(branch=branch, read=read)
        if stored is None:
            return f"suite tables: none stored by a run of {branch}"
        target.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target) as scratch:
            run(
                "run", "download", str(stored.run_id), "--name", STORE_ARTIFACT,
                "--dir", scratch, cwd=REPO, timeout=_DOWNLOAD_TIMEOUT_S,
            )  # fmt: skip
            if not Path(scratch, AFFECTED_NAME).is_file():
                return f"suite tables: run {stored.run_id} stored no {AFFECTED_NAME}"
            for name in (AFFECTED_NAME, WEIGHTS_NAME):
                if Path(scratch, name).is_file():
                    os.replace(Path(scratch, name), target / name)
                else:
                    (target / name).unlink(missing_ok=True)
    except subprocess.CalledProcessError as exc:
        why = (exc.stderr or "").strip().splitlines()[-1:] or [f"exit {exc.returncode}"]
        return f"suite tables: not fetched, gh failed: {why[0][:200]}"
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError) as exc:
        return f"suite tables: not fetched: {type(exc).__name__}: {str(exc)[:200]}"
    hours = int((now() - stored.created_at).total_seconds() // 3600)
    return f"suite tables: fetched from run {stored.run_id}, stored {hours}h ago"


def digest(checkout: Path = REPO) -> str:
    """A hash of the tables `checkout` holds, or "" when it holds none."""
    seen = hashlib.sha256()
    held = False
    for path in (affected_path(checkout), weights_path(checkout)):
        if path.is_file():
            body = path.read_bytes()
            seen.update(f"{path.name}\0{len(body)}\0".encode() + body)
            held = True
    return seen.hexdigest() if held else ""
