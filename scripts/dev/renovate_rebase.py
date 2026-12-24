#!/usr/bin/env python3
"""Tick the rebase checkbox in a Renovate PR's body so Renovate refreshes the branch.

A Renovate branch pins what was current when it was cut — the base commit and the image
digest. When either has moved, the refresh is Renovate's job, not a hand edit: the next run
would rewrite a hand-bumped digest anyway. Renovate watches for its own checkbox in the PR
body, `- [ ] <!-- rebase-check -->`, and rebases within a cycle once it reads `[x]`.

Idempotent: a box already ticked writes nothing and exits 0. A body with no box at all is
an error, not a no-op — Renovate did not author that PR, or the box was edited away, and
either way a `gh pr edit` would change nothing and report success.

A PR still inside its `minimumReleaseAge` is refused (exit 3) rather than ticked. Renovate
skips updating a soaking branch, including a requested rebase: it answers the tick with a
"Rebase not applied" comment and LEAVES THE BOX TICKED, so a script that exits 0 on the
standing tick reads the stall as a broken rebase.

Whether the standing tick is spent is not settled. Renovate's own source
(`lib/workers/repository/update/branch/index.ts`) rereads `rebaseRequested` from the body on
every run, and its pending-rebase comment says it rebases the branch once the soak clears. So
the first run after the soak should honour a box left ticked. Nothing here has observed that
yet. `--retick` is the recovery if that run does not rebase. It writes the box
unticked, then ticked, as two separate edits, because one write of an unchanged body changes
nothing on the PR. It refuses unless `renovate/stability-days` reads SUCCESS. An absent status
is refused too, because a renamed context would read as absent, and that must not reopen a
way to spend a tick during the soak.

The soak status lags the soak itself, so "still PENDING" is not "still soaking". Renovate
writes `renovate/stability-days` when it processes the branch and never between runs, and
`renovate.json`'s `schedule` holds it to one run a day: a status can still read PENDING hours
after the digest cleared its 3-day age, because that day's run fired before the expiry. A
refusal here therefore lasts until Renovate's next run, and a branch that reads conflicted in
that window is waiting for Renovate rather than failing to rebase.

Usage:
    uv run python scripts/dev/renovate_rebase.py <pr-number>
    uv run python scripts/dev/renovate_rebase.py --retick <pr-number>

Exit codes: 0 ticked, already ticked, or reticked; 1 the body carries no rebase checkbox;
2 `gh` failed (its stderr is printed); 3 the PR is still soaking, or under `--retick` its soak
status does not read SUCCESS, so nothing was written; 64 the arguments are not one PR number
and an optional `--retick`.
"""

import argparse
import json
import subprocess
import sys
import tempfile
from collections.abc import Callable
from typing import TextIO
from pathlib import Path as _Path


from lib.cli_help import ArgumentParser, answer_help
from lib.exit_codes import (
    RENOVATE_REBASE_GH_FAILED,
    RENOVATE_REBASE_SOAKING,
)
from lib.gh import gh as _gh
from lib import host_modules

from ci_verdict import CheckRun, RunState, parse_rollup

UNTICKED = "- [ ] <!-- rebase-check -->"
TICKED = "- [x] <!-- rebase-check -->"

# Renovate posts this commit status per branch: PENDING while the update is inside its
# `minimumReleaseAge`, SUCCESS once the soak is over. It is a commit status, not a check-run,
# so it carries `context`/`state` rather than `name`/`conclusion`. The name
# lives GitHub-side rather than in `renovate.json`, so nothing here can pin it: a rename by
# Renovate returns this script to ticking through a soak, and no test would catch it.
SOAK_CONTEXT = "renovate/stability-days"

# The one seam: `gh(*args) -> CompletedProcess`, the signature of `lib.gh.gh`.
Gh = Callable[..., subprocess.CompletedProcess[str]]


def tick_rebase_box(body: str) -> tuple[str | None, str]:
    """(new body or None, what happened): `ticked`, `already-ticked` or `no-box`."""
    if UNTICKED in body:
        return body.replace(UNTICKED, TICKED, 1), "ticked"
    if TICKED in body:
        return None, "already-ticked"
    return None, "no-box"


def soaking(checks: list[CheckRun]) -> bool:
    """Is this PR's `renovate/stability-days` status pending?

    A PR with no such status is not soaking — Renovate posts it only where a
    `minimumReleaseAge` rule matched the dependency.
    """
    return any(c.name == SOAK_CONTEXT and c.state is RunState.PENDING for c in checks)


def soak_cleared(checks: list[CheckRun]) -> bool:
    """Does this PR's `renovate/stability-days` status read SUCCESS?

    Not the negation of `soaking`: an absent status is neither, and `--retick` wants positive
    proof the soak is over.
    """
    return any(c.name == SOAK_CONTEXT and c.state is RunState.PASS for c in checks)


def _edit_body(gh: Gh, number: str, body: str) -> str | None:
    """Write `body` to the PR. None on success, else `gh`'s stderr."""
    # `--body-file`: no shell quoting can mangle markdown with backticks.
    with tempfile.TemporaryDirectory() as tmp:
        body_file = _Path(tmp) / "body.md"
        body_file.write_text(body)
        try:
            gh("pr", "edit", number, "--body-file", str(body_file))
        except subprocess.CalledProcessError as exc:
            return exc.stderr.strip()
    return None


def _pr_number(raw: str) -> str:
    if not raw.isdigit():
        raise argparse.ArgumentTypeError(f"not a PR number: {raw}")
    return raw


def main(
    argv: list[str] | None = None,
    gh: Gh = _gh,
    out: TextIO = sys.stdout,
    stderr: TextIO = sys.stderr,
) -> int:
    argv = sys.argv[1:] if argv is None else argv
    answer_help(__doc__, argv)
    parser = ArgumentParser(
        prog="renovate_rebase.py",
        allow_abbrev=False,
        example="renovate_rebase.py --retick 123",
    )
    parser.add_argument("--retick", action="store_true")
    parser.add_argument("number", type=_pr_number, metavar="pr-number")
    args = parser.parse_args(argv)
    retick, number = args.retick, args.number
    try:
        view = json.loads(gh("pr", "view", number, "--json", "body,headRefOid").stdout)
        # REST, because GitHub documents this read as open to any token on a public repository.
        # The Renovate agent's token holds no commit-status permission.
        commit = f"repos/{{owner}}/{{repo}}/commits/{view.get('headRefOid')}"
        combined = json.loads(gh("api", f"{commit}/status?per_page=100").stdout)
    except subprocess.CalledProcessError as exc:
        print(f"reading PR {number} failed: {exc.stderr.strip()}", file=stderr)
        return RENOVATE_REBASE_GH_FAILED
    body = view.get("body") or ""
    checks = parse_rollup(combined.get("statuses"))
    soak = soaking(checks)
    new_body, outcome = tick_rebase_box(body)
    if outcome == "no-box":
        print(
            f"PR #{number}: body carries no `{UNTICKED}` — not a Renovate PR, or the box was edited away",
            file=stderr,
        )
        return 1
    if soak and outcome == "already-ticked":
        print(
            f"PR #{number}: rebase box already ticked AND `{SOAK_CONTEXT}` is pending — "
            "Renovate answered the tick with 'Rebase not applied' and will not rebase until "
            "the soak ends. Do not tick it again; wait, or force it with the branch's "
            "`unpend-branch` checkbox on the Dependency Dashboard (which bypasses the soak).",
            file=out,
        )
        return RENOVATE_REBASE_SOAKING
    if soak:
        print(
            f"PR #{number}: `{SOAK_CONTEXT}` is pending — the update is still inside its "
            "`minimumReleaseAge`, so a rebase would not apply. Left the box unticked: a tick "
            "Renovate skips stays ticked and cannot be re-used after the soak. Wait, or force "
            "it with the branch's `unpend-branch` checkbox on the Dependency Dashboard.",
            file=out,
        )
        return RENOVATE_REBASE_SOAKING
    if retick and outcome == "already-ticked":
        if not soak_cleared(checks):
            print(
                f"PR #{number}: `{SOAK_CONTEXT}` does not read SUCCESS, so --retick wrote "
                "nothing — it retries a tick only once the soak is shown to be over. The "
                "status updates only when Renovate processes the branch, at most once a day.",
                file=out,
            )
            return RENOVATE_REBASE_SOAKING
        if err := _edit_body(gh, number, body.replace(TICKED, UNTICKED, 1)):
            print(f"gh pr edit {number} failed: {err}", file=stderr)
            return RENOVATE_REBASE_GH_FAILED
        if err := _edit_body(gh, number, body):
            print(
                f"gh pr edit {number} failed: {err} — the rebase box is now UNTICKED; "
                "re-run without --retick to tick it",
                file=stderr,
            )
            return RENOVATE_REBASE_GH_FAILED
        print(
            f"PR #{number}: rebase box unticked and ticked again; Renovate reads the fresh "
            "request on its next run",
            file=out,
        )
        return 0
    if new_body is None:
        print(
            f"PR #{number}: rebase box already ticked; Renovate refreshes it on its next run. "
            "If a run after the soak left it ticked and the branch unrebased, use --retick.",
            file=out,
        )
        return 0
    if err := _edit_body(gh, number, new_body):
        print(f"gh pr edit {number} failed: {err}", file=stderr)
        return RENOVATE_REBASE_GH_FAILED
    print(
        f"PR #{number}: rebase box ticked; Renovate refreshes the branch within a cycle",
        file=out,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
