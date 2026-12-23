"""What a session working an issue would otherwise rediscover: the deploy plane and the tests.

WHY. Across 204 fan-out implementer transcripts, half of all tool calls were
exploration. `docs/archive/gitops-pipeline.md` was re-read 22 times, mostly to work out whether and how
a change deploys, and 22 full-suite runs took up to 188s. Both answers follow from the paths an
issue cites, and both have a tool that already gives them.

- The deploy plane comes from `land.sh`'s own path mappers: `role_paths.role_for` and
  `land_tags.plane_note`. Neither needs git or the network. For a k8s path this reads no
  artifact, so it says who applies the change rather than which tags move.
- The tests come from the `tests/` sibling rule in `.claude/rules/test-layout.md`, checked
  against the files that exist.

Both are predictions from the cited paths. A change that touches other paths deploys
according to those too, which the block says.
"""

import re
from collections.abc import Iterable
from pathlib import Path as _Path

from deploy_tools.land_lib import land_tags
from lib.repo_paths import REPO
from lib.role_paths import role_for

# The shared trees every k8s role renders through.
_SHARED_RENDER_INPUTS = ("k8s/templates/", "k8s/vars.yml", "estate/")


def deploy_line(paths: list[str]) -> str:
    """What `land.sh` would make of a PR that touches exactly `paths`."""
    note = land_tags.plane_note(paths)
    parts = []
    if any(role_for(p) or p.startswith(_SHARED_RENDER_INPUTS) for p in paths):
        parts.append(
            "`promote` applies the k8s half and `land.sh` waits on the changed set"
        )
    if note:
        parts.append(note)
    return "; ".join(parts) if parts else "nothing to deploy expected"


def _imports(module: _Path) -> re.Pattern[str]:
    # `import x`, `from x import`, `from pkg.x import`, `import pkg.x`, `from [pkg.]parent import x`.
    # A regex, not `ast`: a test may import the module inside a script string it runs.
    stem, parent = re.escape(module.stem), re.escape(module.parent.name)
    return re.compile(
        rf"^\s*(?:from\s+(?:[\w.]+\.)?{stem}\s+import"
        rf"|import\s+(?:[\w.]+\.)?{stem}\b"
        rf"|from\s+(?:[\w.]+\.)?{parent}\s+import\s+(?:\([^)]*|[^\n(]*)\b{stem}\b)",
        re.M,
    )


def covering_tests(paths: Iterable[str], repo: _Path = REPO) -> list[str]:
    """The existing test files that cover each cited module.

    The candidates are the test files under the `tests/` directories the sibling rule names:
    beside the module, beside its package (`scripts/dev/tests/` for
    `scripts/dev/fanout_lib/x.py`), and a role's own `tests/` for its `files/` module. A
    candidate counts when its name carries the module's stem or it imports the module, because
    names here follow the package (`test_fanout_brief.py` covers `fanout_lib/brief.py`). A cited
    test file is its own answer.
    """
    found = set()
    for path in paths:
        p = _Path(path)
        if p.suffix != ".py":
            continue
        if p.name.startswith("test_"):
            if (repo / p).is_file():
                found.add(path)
            continue
        dirs = {p.parent / "tests", p.parent.parent / "tests"}
        if "files" in p.parts:
            role = _Path(*p.parts[: p.parts.index("files")])
            dirs.add(role / "tests")
        pattern = _imports(p)
        for d in dirs:
            for test in (repo / d).rglob("test_*.py"):
                text = test.read_text(errors="replace")
                if p.stem in test.stem or pattern.search(text):
                    found.add(str(test.relative_to(repo)))
    return sorted(found)


def precomputed(paths: list[str], repo: _Path = REPO) -> str:
    """The block, or "" when the issues cite no repo path."""
    if not paths:
        return ""
    tests = covering_tests(paths, repo)
    run = (
        f"`uv run pytest {' '.join(tests)}`"
        if tests
        else "none found by the `tests/` sibling rule"
    )
    return f"""## Precomputed from the cited paths
Derived from the paths the issues cite, by the tools that decide them; a change that touches
other paths deploys and tests by those too.
- Deploy, as `land.sh` classifies these paths: {deploy_line(paths)}.
- Tests covering the cited modules: {run}.
- Repo-wide guards, which those tests do not reach: run
  `uv run python scripts/dev/repo_guards.py` once before `gh pr create`.
"""
