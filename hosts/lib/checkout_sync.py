#!/usr/bin/env python3
"""Fast-forward a host's primary checkout to the newest green first-parent commit of master.

On each host whose package lists the `checkout-sync` component, `homelab-checkout-sync.service`
runs this as `sys_user` every 10 minutes, inside `flock` on the
git-tree lock, so it never runs beside another tree job. ADR-0029
records the decision. The run:

  1. refuses an empty `CI_CONTEXTS`, or a walk bound that is not a positive integer
     (reason `ci`), and a missing `github_token` credential (reason `token`), before any request;
  2. refuses a branch other than `master` (reason `branch`) and a dirty tree, untracked files
     included (reason `dirty`);
  3. fetches `origin master`, and refuses a checkout whose HEAD is not an ancestor of the tip
     (reason `ancestry`), because only a fast-forward is allowed;
  4. grades the tip with `ci_verdict`. When it is not green it grades the first-parent commits
     below it, newest first, up to the bound, and stops at the first green one. A walk past
     `WALK_BUDGET_S` stops grading, so a slow GitHub cannot run into the unit's timeout;
  5. merges the chosen commit with `git merge --ff-only`. With no green commit it merges nothing,
     and the next run tries again;
  6. after a merge, removes each folder the merge left with no tracked file when every file still
     in it is a `.pyc`, so a deleted package does not survive as its bytecode. A removal that
     fails is logged and leaves the verdict alone;
  7. syncs the checkout's venv with `uv sync --frozen --compile-bytecode` on every run that
     refused nothing, up to date or not. `pyproject.toml` sets no `compile-bytecode` (its DECIDED
     marker says why), so this sync is what writes the venv's bytecode as `sys_user` before a
     root importer can, including for a package an interactive `uv run` installed since the
     last run. It is exact, so it also drops a package `uv.lock` dropped. A sync that fails, or
     would start past `VENV_SYNC_BUDGET_S`, is logged and leaves the verdict alone; the next
     run tries again.

It writes `checkout_sync.prom` in the node-exporter textfile directory: the
`homelab_checkout_*` series and the four `homelab_check_*` series for check `checkout-sync`,
whose verdict stays fresh for the deadline the installed check list holds for it.
A refusal exits 0 with `homelab_check_success` 0, which CheckFailed pages on for as long
as it lasts. A run that crashes exits 1, and `systemd-units-check` starts the unit again once
(`X-HomelabRerun=yes`). `SystemdUnitsFailed` reports a unit that stays failed.

Run: uv run --no-project --python <host_python_version> checkout_sync.py
`--help` prints this text and exits 0.
"""

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.append("/usr/lib/homelab")
from builder_ci_grade import CiSettings, read_check_pages, token_refused
from ci_verdict import (
    CIVerdict,
    ci_verdict,
    ci_walk_candidates,
    parse_check_runs,
    parse_check_suites,
)
from github_rest import github_get, github_token
from host_lib import ERR, write_check_textfile, write_textfile
from host_lib import log as host_log

TAG = "homelab-checkout-sync"
CHECK = "checkout-sync"
STATE_DIR = "/var/lib/homelab-checkout-sync"
TEXTFILE_DIR = "/var/lib/node-exporter-textfile"
PROM = "checkout_sync.prom"
REASONS = ("dirty", "branch", "ci", "token", "ancestry")
# Seconds of grading before the walk stops, under the unit's TimeoutStartSec=150.
WALK_BUDGET_S = 100
# Seconds into the run after which no venv sync starts, and the most one may run until.
VENV_SYNC_BUDGET_S = 110
VENV_SYNC_END_S = 140


class Refused(Exception):
    """A run that changes nothing for `reason`, one of `REASONS`."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def log(message: str, err: bool = False) -> None:
    if err:
        host_log(message, ERR, tag=TAG, stream=sys.stderr)
    else:
        host_log(message, tag=TAG)


class _NoGh:
    returncode = 1
    stdout = ""


def _no_gh(*_args, **_kwargs) -> _NoGh:
    """A `run` for `github_token` that never asks `gh`, whose login is the operator's own."""
    return _NoGh()


def _raise(error: OSError) -> None:
    """A `Path.walk` error handler, whose default reads an unreadable folder as empty."""
    raise error


@dataclass
class CheckoutSync:
    """One run over `checkout`. Every path and transport is a field, so a test can point it elsewhere."""

    checkout: Path
    env: dict[str, str] = field(default_factory=lambda: dict(os.environ))
    state_dir: Path = Path(STATE_DIR)
    textfile_dir: Path = Path(TEXTFILE_DIR)
    run: Callable[..., Any] = subprocess.run
    opener: Callable[..., Any] | None = None
    now: Callable[[], float] = time.time
    uv: str = "uv"
    rmtree: Callable[[Path], None] = shutil.rmtree
    requests: int = 0
    started: float = 0.0

    def git(self, *args: str) -> str:
        proc = self.run(
            ["git", *args],
            cwd=self.checkout,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {proc.stderr.strip()}")
        # A porcelain status line can start with a space, which is part of its two-column code.
        return proc.stdout.rstrip()

    def main(self) -> int:
        self.started = self.now()
        dirty = None
        try:
            settings, token = self.settings()
            branch = self.git("rev-parse", "--abbrev-ref", "HEAD")
            status = self.git("status", "--porcelain")
            dirty = bool(status)
            if branch != "master":
                raise Refused("branch", f"the checkout is on {branch!r}, not master")
            if dirty:
                paths = ", ".join(line[3:] for line in status.splitlines()[:12])
                raise Refused(
                    "dirty", f"working tree dirty (untracked files count): {paths}"
                )
            self.git("fetch", "--quiet", "origin", "master")
            self.sync(settings, token)
            self.sync_venv()
        except Refused as exc:
            log(f"refused ({exc.reason}): {exc}")
            self.write_prom(exc.reason, dirty)
            return 0
        except RuntimeError as exc:
            # A git error writes no verdict, so a persistent failure ages out the check's deadline
            # instead of paging every run.
            log(f"no verdict: {exc}", err=True)
            return 0
        self.write_prom(None, dirty)
        return 0

    def settings(self) -> tuple[CiSettings, str]:
        try:
            settings = CiSettings.parse(self.env)
        except ValueError as exc:
            raise Refused("ci", str(exc)) from exc
        source = {}
        cred = Path(self.env.get("CREDENTIALS_DIRECTORY", "/-"), "github_token")
        if cred.is_file():
            source["GH_TOKEN"] = cred.read_text()
        token = github_token(source, _no_gh)
        if token is None:
            raise Refused("token", "no github_token credential")
        return settings, token

    def sync(self, settings: CiSettings, token: str) -> None:
        head = self.git("rev-parse", "HEAD")
        tip = self.git("rev-parse", "refs/remotes/origin/master")
        if head == tip:
            log(f"up to date at {tip[:12]}")
            return
        if self.run(
            ["git", "merge-base", "--is-ancestor", head, tip],
            cwd=self.checkout,
            capture_output=True,
            check=False,
        ).returncode:
            raise Refused(
                "ancestry",
                f"HEAD {head[:12]} is not an ancestor of origin/master {tip[:12]}; "
                "only a fast-forward is allowed",
            )
        revs = self.git("rev-list", "--first-parent", f"{head}..{tip}").split()
        candidates = [(0, tip), *ci_walk_candidates(revs, None, settings.walk_max)]
        for distance, sha in candidates:
            if self.now() - self.started > WALK_BUDGET_S:
                log(f"ci: walk stopped after {WALK_BUDGET_S}s, before {sha[:12]}")
                break
            verdict = self.verdict(sha, settings.contexts, token)
            if verdict is CIVerdict.PASS:
                self.git("merge", "--ff-only", "--quiet", sha)
                log(
                    f"fast-forwarded {head[:12]} to {sha[:12]}, {distance} behind the tip {tip[:12]}"
                )
                self.remove_emptied_folders(head, sha)
                return
            log(f"ci: {sha[:12]} is {verdict}, {distance} behind the tip")
        log(
            f"no green commit in the {len(candidates)} graded below {tip[:12]}; staying at {head[:12]}"
        )

    def remove_emptied_folders(self, old: str, new: str) -> None:
        """Remove the folders `old..new` left untracked and holding no file but `.pyc`.

        Only a folder that lost a file in that range, or a parent of one, is looked at. A folder
        with any other file or a symlink stays. A failure is logged and never raised.
        """
        try:
            deleted = self.git(
                "diff", "--no-renames", "--diff-filter=D", "--name-only", "-z", old, new
            )
            tracked = self.git("ls-tree", "-r", "-d", "--name-only", "-z", new)
        except RuntimeError as exc:
            log(f"no folder removed: {exc}", err=True)
            return
        emptied = {p for name in deleted.split("\0") for p in Path(name).parents}
        emptied -= {Path("."), *map(Path, tracked.split("\0"))}
        root = self.checkout.resolve()
        tried: set[Path] = set()
        removed: list[str] = []
        # Sorted, a parent comes before its children.
        for folder in sorted(emptied):
            path = self.checkout / folder
            if tried.intersection(folder.parents):
                continue
            try:
                # A symlink on the way to `folder` would aim the removal somewhere else.
                if not path.is_dir() or path.resolve() != root / folder:
                    continue
                if any(
                    not name.endswith(".pyc") or (where / name).is_symlink()
                    for where, _, names in path.walk(on_error=_raise)
                    for name in names
                ):
                    continue
                self.rmtree(path)
                removed.append(f"{folder}/")
            except OSError as exc:
                log(f"could not remove {folder}/: {exc}", err=True)
            tried.add(folder)
        if removed:
            log(f"removed folders the fast-forward emptied: {', '.join(removed)}")

    def sync_venv(self) -> None:
        """Sync the checkout's venv to `uv.lock` exactly; log a failure and never raise."""
        elapsed = self.now() - self.started
        if elapsed > VENV_SYNC_BUDGET_S:
            log(
                f"venv: sync not started {int(elapsed)}s into the run; the next run syncs it"
            )
            return
        try:
            proc = self.run(
                [self.uv, "sync", "--frozen", "--compile-bytecode", "--quiet"],
                cwd=self.checkout,
                capture_output=True,
                text=True,
                check=False,
                timeout=VENV_SYNC_END_S - elapsed,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            log(f"venv: uv sync did not finish: {exc}", err=True)
            return
        if proc.returncode != 0:
            log(
                f"venv: uv sync exited {proc.returncode}: {proc.stderr.strip()[-300:]}",
                err=True,
            )

    def verdict(self, sha: str, contexts: frozenset[str], token: str) -> CIVerdict:
        repo = self.env.get("GITHUB_REPO", "")

        def read(listing: str, key: str) -> list[dict]:
            def page(query: str) -> object:
                self.requests += 1
                return github_get(
                    f"repos/{repo}/commits/{sha}/{listing}{query}",
                    token,
                    user_agent=TAG,
                    opener=self.opener,
                )

            return read_check_pages(page, key)

        try:
            runs = parse_check_runs(read("check-runs", "check_runs"))
        except urllib.error.HTTPError as exc:
            if token_refused(exc):
                raise Refused(
                    "token", f"GitHub refused the token reading {sha[:12]}: {exc}"
                ) from exc
            log(f"ci: {sha[:12]} unreadable, read as pending: {exc}")
            return CIVerdict.PENDING
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            log(f"ci: {sha[:12]} unreadable, read as pending: {exc}")
            return CIVerdict.PENDING
        return ci_verdict(
            runs,
            contexts,
            lambda: parse_check_suites(read("check-suites", "check_suites")),
        )

    def write_prom(self, reason: str | None, dirty: bool | None) -> None:
        now = self.now()
        try:
            last_ok = float(
                json.loads((self.state_dir / "success.json").read_text())["ts"]
            )
        except OSError, ValueError, KeyError, TypeError:
            last_ok = 0.0
        if reason is None:
            last_ok = now
            try:
                write_textfile(
                    self.state_dir / "success.json", json.dumps({"ts": now}), 0o600
                )
            except OSError as exc:
                log(f"could not write success.json: {exc}", err=True)
        lines = [
            "# HELP homelab_checkout_sync_success_timestamp_seconds End of the last run that refused nothing.",
            "# TYPE homelab_checkout_sync_success_timestamp_seconds gauge",
            f"homelab_checkout_sync_success_timestamp_seconds {last_ok}",
            "# HELP homelab_checkout_sync_refused 1 for the reason the last run refused on.",
            "# TYPE homelab_checkout_sync_refused gauge",
            *(
                f'homelab_checkout_sync_refused{{reason="{r}"}} {int(r == reason)}'
                for r in REASONS
            ),
        ]
        if dirty is not None:
            lines += [
                "# HELP homelab_checkout_dirty 1 when git status --porcelain listed anything.",
                "# TYPE homelab_checkout_dirty gauge",
                f"homelab_checkout_dirty {int(dirty)}",
            ]
        try:
            write_check_textfile(
                self.textfile_dir / PROM,
                CHECK,
                success=reason is None,
                started=self.started,
                now=now,
                causes=[reason] if reason else [],
                detail=lines,
            )
        except OSError as exc:
            log(f"could not write {PROM}: {exc}", err=True)


if __name__ == "__main__":
    if any(arg in ("-h", "--help") for arg in sys.argv[1:]):
        print((__doc__ or "").strip())
        sys.exit(0)
    sys.exit(CheckoutSync(Path.cwd()).main())
