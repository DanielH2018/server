"""A CI tool pin never names an older version than the one on master.

Renovate rebases a stale branch rather than recomputing it, so a branch cut before an earlier
bump landed keeps naming the older version: `prek==0.5.0` into a file already on `0.5.2`. CI is
green, because the pin installs whatever it names, and the PR reads as a bump.

The escape hatch is an inline `# downgrade-ok:` comment on the pin's own line, because a yanked
release makes a deliberate downgrade correct.

The comparison reads master's pins at `git merge-base HEAD origin/master`, never the live
`origin/master` tip. CI tests a PR's merge ref, and against the live tip a pin master raised
after the merge ref was built reads as one this PR moved backwards. A stale local ref yields an
older base, which can only make the check lenient. It skips when the ref is not fetched; the
`ci-pytest-job-checks-out-full-history` row of `tests/repo/_ci_job_rows.py` keeps it resolvable
on the runner.

Run: uv run pytest tests/repo/ci_workflows/test_ci_tool_pins_do_not_move_backwards.py
"""

import re
import subprocess

import pytest

from _helpers import REPO
from lib.proc_testing import run

PINS: dict[str, tuple[str, tuple[str, ...]]] = {
    "prek": (".github/actions/setup/action.yml", (r"pip install prek==([\d.]+)",)),
    "vale-cli/vale": (
        "hosts/packages/homelab-tools/package.yml",
        (r"depName=vale-cli/vale\n\s+version:\s*v([\d.]+)",),
    ),
}

DOWNGRADE_MARKER = "downgrade-ok:"


def version_tuple(version: str) -> tuple[int, ...] | None:
    """`(0, 5, 2)` for a dotted-integer version, `None` for anything else.

    None means incomparable rather than equal.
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


def versions_in(text: str, patterns: tuple[str, ...]) -> set[str]:
    return {match for pattern in patterns for match in re.findall(pattern, text)}


def downgrade_is_declared(text: str, patterns: tuple[str, ...]) -> bool:
    """True when a line naming this version also carries the `# downgrade-ok:` marker."""
    lines = text.split("\n")
    return any(
        DOWNGRADE_MARKER in lines[text.count("\n", 0, match.start(1))]
        for pattern in patterns
        for match in re.finditer(pattern, text)
    )


def test_a_backwards_bump_is_flagged():
    """The branch wrote 0.5.0 into a ci.yml already on 0.5.2."""
    assert pin_moved_backwards("0.5.2", "0.5.0")


@pytest.mark.parametrize(
    ("text", "declared"),
    [
        ("# depName=a/b\n  version: v1.0.0  # downgrade-ok: yanked\n", True),
        ("# depName=a/b  # downgrade-ok: yanked\n  version: v1.0.0\n", False),
    ],
    ids=["marker-on-the-version-line", "marker-on-another-line"],
)
def test_only_a_marker_on_the_version_line_declares_a_downgrade(text, declared):
    pattern = r"depName=a/b.*\n\s+version:\s*v([\d.]+)"
    assert downgrade_is_declared(text, (pattern,)) is declared


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return run(["git", *args], cwd=REPO, check=False)


@pytest.mark.parametrize("pin", sorted(PINS))
def test_no_pin_moves_backwards_against_the_merge_base(pin):
    rel, patterns = PINS[pin]
    here_text = (REPO / rel).read_text()
    here = versions_in(here_text, patterns)
    assert len(here) == 1, (
        f"{rel} names {sorted(here)} for {pin}, not one version. Update PINS together with the "
        f"file, or the comparison below reads nothing"
    )
    found = _git("merge-base", "HEAD", "origin/master")
    if found.returncode != 0:
        pytest.skip(
            "origin/master is not fetched, so there is no merge base to compare against"
        )
    base = found.stdout.strip()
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
    if len(master_versions) != 1:
        pytest.skip(f"the merge base names {sorted(master_versions)} for {pin}")
    old, new = next(iter(master_versions)), next(iter(here))
    if not pin_moved_backwards(old, new):
        return
    assert downgrade_is_declared(here_text, patterns), (
        f"{pin} goes from {old} on the merge base to {new} here, which installs an OLDER tool while "
        f"reading as a bump (#1513). If the downgrade is deliberate — a yanked release — say so "
        f"with a `# {DOWNGRADE_MARKER} <reason>` comment on the pin's own line"
    )
