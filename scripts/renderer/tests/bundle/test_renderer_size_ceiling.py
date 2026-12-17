"""The renderer's non-test line count stays at or under the ceilings the operator accepted.

R4 exit 6 bounded the renderer at 2,600 lines and it read 13,549. The operator accepted the
overrun on 2026-11-07 ("accept the cap overrun"), so the renderer may shrink but not grow.
The builder library under scripts/renderer/builders/ grows by design, one role slice at a
time, so each builder file has its own line in BUILDER_CEILINGS. A slice raises only the
files it grows, or adds a line for a file it creates, which puts the growth in front of a
reviewer without a shared constant that two slices both edit. Everything else under
scripts/renderer/ counts against LINE_CEILING, and a PR that shrinks it leaves the constant
alone.

Run: uv run pytest scripts/renderer/tests/bundle/test_renderer_size_ceiling.py
"""

import subprocess

from lib.repo_paths import REPO

LINE_CEILING = 15512
BUILDER_CEILINGS = {
    "crowdsec.py": 234,
    "edge.py": 374,
    "image_context.py": 46,
    "isolation.py": 321,
    "payload.py": 111,
    "role.py": 289,
    "route_copies.py": 145,
    "secret.py": 107,
    "secret_bindings.py": 110,
    "secret_imports.py": 95,
    "secret_kinds.py": 336,
    "secret_patterns.py": 75,
    "secret_state.py": 570,
    "secret_tokens.py": 159,
    "secret_unreadable.py": 161,
    "secret_uses.py": 657,
    "servarr.py": 438,
    "source.py": 189,
    "traefik_writers.py": 73,
    "wireguard.py": 185,
    "workload.py": 338,
}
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


def builder_refusals(names: list[str]) -> list[str]:
    """The refusals for each builder file over its ceiling, or with none."""
    refusals = []
    for name in names:
        if not is_builder(name):
            continue
        base = name.removeprefix(BUILDERS_PREFIX)
        refusal = over_ceiling(
            name, non_test_lines([name]), BUILDER_CEILINGS.get(base, 0)
        )
        if refusal:
            refusals.append(refusal)
    return refusals


def test_the_renderer_stays_at_or_under_its_ceilings() -> None:
    names = tracked()
    assert len(names) > 40, (
        "the pathspec matched too few files for the count to mean anything"
    )
    found = {n.removeprefix(BUILDERS_PREFIX) for n in names if is_builder(n)}
    assert set(BUILDER_CEILINGS) <= found, "a ceiling names a builder file that is gone"
    rest = non_test_lines([n for n in names if not is_builder(n)])
    assert over_ceiling("the renderer outside builders/", rest, LINE_CEILING) is None
    assert builder_refusals(names) == []


def test_one_line_over_the_outside_ceiling_is_refused() -> None:
    rest = non_test_lines([n for n in tracked() if not is_builder(n)])
    assert (
        over_ceiling("the renderer outside builders/", rest, rest - 1)
        == f"the renderer outside builders/ reads {rest} lines against the ceiling of {rest - 1}"
    )
    assert over_ceiling("the renderer outside builders/", rest, rest) is None


def test_a_builder_one_line_over_its_ceiling_is_refused(monkeypatch) -> None:
    names = tracked()
    for base in BUILDER_CEILINGS:
        name = BUILDERS_PREFIX + base
        lines = non_test_lines([name])
        monkeypatch.setitem(BUILDER_CEILINGS, base, lines)
        assert builder_refusals([name]) == []
        monkeypatch.setitem(BUILDER_CEILINGS, base, lines - 1)
        refusals = builder_refusals(names)
        assert [r for r in refusals if r.startswith(name + " ")] != [], base
        monkeypatch.setitem(BUILDER_CEILINGS, base, lines)


def test_a_builder_with_no_ceiling_is_refused(monkeypatch) -> None:
    names = tracked()
    for base in list(BUILDER_CEILINGS):
        name = BUILDERS_PREFIX + base
        monkeypatch.delitem(BUILDER_CEILINGS, base)
        refusals = builder_refusals(names)
        assert [r for r in refusals if r.startswith(name + " ")] != [], base
        monkeypatch.setitem(BUILDER_CEILINGS, base, 10**9)
