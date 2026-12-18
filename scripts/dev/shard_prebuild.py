"""Which render prebuilds a pytest leg runs before its first test, and what they cost it.

A leg builds the shared k8s render when it holds a module that imports `_k8s_render`, the
published tags' render when it holds one that imports `_published_render`, the fleet render
when it holds a `render_share` consumer, and the census pass when it holds a census rows file. `pytest_shard.assign` packs these seconds beside each shard's test seconds,
and `pytest_shard.py`'s module docstring has why.

Split out of `pytest_shard.py` when the pull-request selection took that module past
its length cap.
"""

import functools
import re
import sys as _sys
from pathlib import Path, PurePosixPath

# Reach `render_share`, which decides which test modules read the fleet render.
_sys.path.insert(1, str(Path(__file__).resolve().parents[2] / "tests"))

from lib.git import git
from lib.repo_paths import REPO

# Each value is a render's wall alone, fitted with `SECOND_RENDER_SHARE` to the median
# `prebuilt` minus `collected` that `tests/phase_timing.py` prints over green CI legs, grouped by
# the kinds a leg holds. The fleet render's is read off the fleet, k8s and published legs.
K8S_RENDER_WALL_SECONDS = 12.9
FLEET_RENDER_WALL_SECONDS = 9.0
PUBLISHED_RENDER_WALL_SECONDS = 20.3
# The fraction of the second-longest render's wall a leg waits beyond the longest; a third
# render on the leg's four cores adds its whole wall.
SECOND_RENDER_SHARE = 0.15
# The census rows' pass `scripts/tests/conftest.py` runs, split over a leg's workers. Census-only
# legs wait a median 17.8s (6 legs) and census-plus-k8s legs 31.1s less the k8s render (8 legs),
# so one constant fits both and the pass costs no more beside a render.
CENSUS_PASS_WALL_SECONDS = 18.3
CENSUS_FILE_PREFIX = "scripts/tests/test_census_rows_test_"
# The module whose import makes a leg build each shared render, by prebuild kind.
RENDER_MODULES = {"k8s": "_k8s_render", "published": "_published_render"}
# The xdist workers on each leg's runner, every one of which waits out the prebuilds.
CI_WORKERS = 4


_IMPORT_LINE = re.compile(
    r"^\s*(?:from\s+([\w.]+)\s+import\b|import\s+([\w., ]+))", re.M
)


def _imported_names(text: str) -> set[str]:
    """The first and last dotted component of every module an import line in `text` names."""
    names = set()
    for source, listed in _IMPORT_LINE.findall(text):
        for module in [source] if source else listed.split(","):
            parts = module.split()[0].split(".") if module.split() else []
            names.update(parts[:1] + parts[-1:])
    return names


def _python_files(repo: Path) -> list[Path]:
    listed = git("ls-files", "-z", "*.py", cwd=repo).stdout.split("\0")
    return [repo / rel for rel in listed if rel]


@functools.cache
def _imports_by_module(repo: Path) -> dict[str, set[str]]:
    imports: dict[str, set[str]] = {}
    for path in _python_files(repo):
        try:
            text = path.read_text()
        except OSError, UnicodeDecodeError:
            continue
        if path.stem != "conftest":
            imports.setdefault(path.stem, set()).update(_imported_names(text))
    return imports


@functools.cache
def render_readers(module: str, repo: Path = REPO) -> frozenset[str]:
    """The module names whose import loads `module`, directly or through other modules.

    Modules are matched by basename, as pytest's `pythonpath` imports them, and a basename
    two files share counts when either file reads the render. An import inside a function
    counts too: overcharging a leg one render costs less than a leg the split missed.
    """
    imports = _imports_by_module(repo)
    readers = {module}
    while grown := {
        m for m, names in imports.items() if m not in readers and names & readers
    }:
        readers |= grown
    return frozenset(readers)


def _ancestor_conftests(rel: str, repo: Path) -> list[Path]:
    """The `conftest.py` files pytest loads to collect `rel`: its own directory's and each parent's."""
    parents = PurePosixPath(rel).parents
    return [
        repo / d / "conftest.py"
        for d in parents
        if (repo / d / "conftest.py").is_file()
    ]


@functools.cache
def _conftest_imports(path: Path) -> frozenset[str]:
    return frozenset(_imported_names(path.read_text()))


@functools.cache
def prebuild_kinds(rel: str, repo: Path = REPO) -> frozenset[str]:
    """The prebuilds a leg runs because it holds the test module at `rel`.

    `k8s` or `published` when the module or a `conftest.py` above it imports that kind's
    module in `RENDER_MODULES`, directly or through `render_readers`, `fleet` when it is a
    `render_share` consumer, and `census` for a census rows file. A module that cannot be
    read triggers none.
    """
    import render_share

    try:
        text = (repo / rel).read_text()
    except OSError, UnicodeDecodeError:
        return frozenset()
    kinds = set()
    imported = _imported_names(text).union(
        *(_conftest_imports(c) for c in _ancestor_conftests(rel, repo))
    )
    for kind, module in RENDER_MODULES.items():
        if imported & render_readers(module, repo):
            kinds.add(kind)
    if render_share.CONSUMER_IMPORT in text:
        kinds.add("fleet")
    if rel.startswith(CENSUS_FILE_PREFIX):
        kinds.add("census")
    return frozenset(kinds)


def prebuild_wall(kinds: frozenset[str]) -> float:
    """The seconds a leg holding readers of `kinds` waits before its first test.

    The renders build on separate workers, but compete for the runner's cores: the longest
    costs its wall, the second `SECOND_RENDER_SHARE` of its own, any third all of its own. A
    census file adds the census pass after them.
    """
    walls = sorted(
        (
            wall
            for kind, wall in (
                ("k8s", K8S_RENDER_WALL_SECONDS),
                ("fleet", FLEET_RENDER_WALL_SECONDS),
                ("published", PUBLISHED_RENDER_WALL_SECONDS),
            )
            if kind in kinds
        ),
        reverse=True,
    )
    renders = sum(walls) - (1 - SECOND_RENDER_SHARE) * sum(walls[1:2])
    return renders + (CENSUS_PASS_WALL_SECONDS if "census" in kinds else 0.0)


def prebuild_seconds(members: list[str], repo: Path = REPO) -> float:
    """The runner seconds a shard of `members` spends in prebuilds before its first test.

    Every worker of a leg waits until the prebuilds finish, so they cost their wall time once
    per worker. A shard pays the k8s render when it holds a module that imports `_k8s_render`.
    The published and fleet renders build on other workers meanwhile, and `prebuild_wall`
    says what a shard holding readers of several waits. A census file adds the census pass.
    """
    kinds = frozenset().union(*(prebuild_kinds(f, repo) for f in members))
    return prebuild_wall(kinds) * CI_WORKERS
