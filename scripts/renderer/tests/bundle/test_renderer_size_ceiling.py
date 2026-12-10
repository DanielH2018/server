"""The renderer's non-test line count stays at or under the ceilings the operator accepted.

R4 exit 6 bounded the renderer at 2,600 lines and it read 13,549. The operator accepted the
overrun on 2026-11-07 ("accept the cap overrun"), so the renderer may shrink but not grow.
The builder library under scripts/renderer/builders/ grows by design, one role slice at a
time, so it has its own ceiling, BUILDERS_CEILING. A slice that adds builder shapes raises
that constant in its own diff, which puts the growth in front of a reviewer, and leaves
LINE_CEILING alone. Everything else under scripts/renderer/ counts against LINE_CEILING, and a
PR that shrinks it leaves the constant alone.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_size_ceiling.py
"""

import subprocess

from lib.repo_paths import REPO

LINE_CEILING = 15187
BUILDERS_CEILING = 403
BUILDERS_PREFIX = "scripts/renderer/builders/"
# Exit 6's command, `git ls-files 'scripts/renderer/*.py' | grep -v /tests/ | xargs cat | wc -l`.
PATHSPEC = "scripts/renderer/*.py"


def tracked() -> list[str]:
    return subprocess.run(
        ["git", "ls-files", PATHSPEC],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    ).stdout.split()


def is_builder(name: str) -> bool:
    return name.startswith(BUILDERS_PREFIX)


def non_test_lines(names: list[str]) -> int:
    """The lines held by the non-test files among `names`."""
    return sum(
        (REPO / name).read_bytes().count(b"\n")
        for name in names
        if "/tests/" not in name
    )


def over_ceiling(label: str, lines: int, ceiling: int) -> str | None:
    """The refusal when `lines` exceeds `ceiling`."""
    if lines <= ceiling:
        return None
    return f"{label} reads {lines} lines against the ceiling of {ceiling}"


def test_the_renderer_stays_at_or_under_its_ceilings() -> None:
    names = tracked()
    assert len(names) > 40, (
        "the pathspec matched too few files for the count to mean anything"
    )
    assert any(is_builder(name) for name in names), "no builder files matched"
    rest = non_test_lines([n for n in names if not is_builder(n)])
    builders = non_test_lines([n for n in names if is_builder(n)])
    assert over_ceiling("the renderer outside builders/", rest, LINE_CEILING) is None
    assert over_ceiling("the builder library", builders, BUILDERS_CEILING) is None


def test_one_line_over_each_ceiling_is_refused() -> None:
    names = tracked()
    for label, group in (
        ("the renderer outside builders/", [n for n in names if not is_builder(n)]),
        ("the builder library", [n for n in names if is_builder(n)]),
    ):
        lines = non_test_lines(group)
        assert (
            over_ceiling(label, lines, lines - 1)
            == f"{label} reads {lines} lines against the ceiling of {lines - 1}"
        )
        assert over_ceiling(label, lines, lines) is None
