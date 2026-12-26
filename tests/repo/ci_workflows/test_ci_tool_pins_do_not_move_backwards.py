"""The CI tooling pins move forwards, and every copy of one moves together.

Two ways a Renovate bump to a CI tool pin silently no-ops, neither of which any existing check
reads:

- **It writes a version OLDER than the one on master.** A branch carries `prek==0.5.0` into
  a `ci.yml` already on `0.5.2`. CI is green — the pin installs
  whatever it names — so the PR reads as a bump while it is a downgrade. Renovate rebases a
  stale branch rather than recomputing it, so a branch cut before an earlier bump landed keeps
  naming the older version.
- **It rewrites one copy of a version and leaves another.** `pip install prek==` appeared in
  TWO jobs. A partial rewrite leaves one job installing the old tool, which is green and wrong.

The escape hatch is an inline `# downgrade-ok:` comment on the pin's own line. A version ratchet
with no override is a one-way door, and a yanked release makes a deliberate downgrade correct —
the marker goes where the decision is made rather than in a list somewhere else.

The comparison reads master's pins at `git merge-base HEAD origin/master`, never the live
`origin/master` tip. CI tests a PR's merge ref, and Renovate bumps pins on master. Against the
live tip, a pin master raised after the merge ref was built reads as one this PR moved backwards
(the race `test_allowlist_ratchets.py` also guards against). The merge base is the merge
ref's first parent in CI, the fork point on a local branch, and HEAD itself on master.

The comparison needs the `origin/master` ref. It skips, naming the reason, when the ref is not
fetched — the `ci-pytest-job-checks-out-full-history` row of `tests/repo/_ci_job_rows.py`
is what keeps it resolvable on the runner, the
same arrangement `test_allowlist_ratchets.py` relies on. A stale local ref yields an older
base, which can only make the check lenient.

Run: uv run pytest tests/repo/ci_workflows/test_ci_tool_pins_do_not_move_backwards.py
"""

import re
import subprocess
from collections.abc import Callable

import pytest

from _helpers import REPO
from lib.proc_testing import run

PINS: dict[str, tuple[str, tuple[str, ...]]] = {
    "prek": (".github/actions/setup/action.yml", (r"pip install prek==([\d.]+)",)),
    "vale-cli/vale": (
        ".github/workflows/ci.yml",
        (r"VALE_VERSION:\s*v([\d.]+)",),
    ),
}

MUST_FIND = frozenset(PINS)

DOWNGRADE_MARKER = "downgrade-ok:"


def version_tuple(version: str) -> tuple[int, ...] | None:
    """`(0, 5, 2)` for a dotted-integer version, `None` for anything else.

    None means incomparable rather than equal: a pin that stopped being dotted integers must
    fail the census below, not quietly satisfy the ordering.
    """
    parts = version.split(".")
    if not all(part.isdigit() for part in parts) or not parts:
        return None
    return tuple(int(part) for part in parts)


def pin_moved_backwards(old: str, new: str) -> bool:
    """True when `new` names an older version than `old`. Unparseable versions are not backwards."""
    old_parsed, new_parsed = version_tuple(old), version_tuple(new)
    if old_parsed is None or new_parsed is None:
        return False
    return new_parsed < old_parsed


def copies_agree(versions: set[str]) -> bool:
    """True when every copy of one pin's version in the file reads the same.

    An empty set is NOT agreement — a pattern that matched nothing is the vacuity this guard
    exists to avoid, and the census asserts against it separately.
    """
    return len(versions) == 1


def versions_in(text: str, patterns: tuple[str, ...]) -> set[str]:
    return {match for pattern in patterns for match in re.findall(pattern, text)}


def downgrade_is_declared(text: str, patterns: tuple[str, ...]) -> bool:
    """True when the line carrying this pin also carries the `# downgrade-ok:` marker."""
    return any(
        DOWNGRADE_MARKER in line
        for line in text.splitlines()
        for pattern in patterns
        if re.search(pattern, line)
    )


def test_a_backwards_bump_is_flagged():
    """The branch wrote 0.5.0 into a ci.yml already on 0.5.2."""
    assert pin_moved_backwards("0.5.2", "0.5.0")


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return run(["git", *args], cwd=REPO, check=False)


def base_of(run_git: Callable[..., subprocess.CompletedProcess[str]]) -> str | None:
    """The commit master's pins are read at, or None when `origin/master` is absent."""
    found = run_git("merge-base", "HEAD", "origin/master")
    return found.stdout.strip() if found.returncode == 0 else None


def _text(pin: str) -> str:
    return (REPO / PINS[pin][0]).read_text()


def test_every_pin_this_guard_knows_about_is_present():
    """Non-vacuity: a renamed install step would otherwise make every check below pass."""
    found = {
        name
        for name, (_rel, patterns) in PINS.items()
        if versions_in(_text(name), patterns)
    }
    assert found == MUST_FIND, (
        f"a pinned file no longer carries every pin this guard reads; missing "
        f"{sorted(MUST_FIND - found)}. Update PINS together with the workflow, or the checks "
        f"below pass over nothing"
    )


@pytest.mark.parametrize("pin", sorted(PINS))
def test_no_pin_moves_backwards_against_the_merge_base(pin):
    base = base_of(_git)
    if base is None:
        pytest.skip(
            "origin/master is not fetched, so there is no merge base to compare against"
        )
    rel, patterns = PINS[pin]
    here_text = _text(pin)
    # A pin whose file is new on this branch has no master copy to have moved back from.
    if _git("cat-file", "-e", f"{base}:{rel}").returncode != 0:
        pytest.skip(
            f"{rel} does not exist on the merge base yet, so {pin} cannot have moved backwards"
        )
    shown = _git("show", f"{base}:{rel}")
    assert shown.returncode == 0, (
        f"git show {base}:{rel} failed: {shown.stderr.strip()}"
    )
    master_versions = versions_in(shown.stdout, patterns)
    if not master_versions:
        pytest.skip(
            f"{pin} is not pinned on the merge base yet, so it cannot have moved backwards"
        )
    here = versions_in(here_text, patterns)
    if not copies_agree(here) or not copies_agree(master_versions):
        pytest.skip(
            f"{pin}'s copies disagree, which the agreement check above reports; comparing an "
            f"ambiguous version against master would report the same defect twice"
        )
    old, new = next(iter(master_versions)), next(iter(here))
    if not pin_moved_backwards(old, new):
        return
    assert downgrade_is_declared(here_text, patterns), (
        f"{pin} goes from {old} on the merge base to {new} here, which installs an OLDER tool while "
        f"reading as a bump (#1513). If the downgrade is deliberate — a yanked release — say so "
        f"with a `# {DOWNGRADE_MARKER} <reason>` comment on the pin's own line"
    )
