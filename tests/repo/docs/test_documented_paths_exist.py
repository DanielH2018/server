"""Every citation in the operator docs must point at a file, a test or a heading that exists.

A doc is what an agent reads before it edits, and a stale citation still reads as an instruction.
Five citation shapes are checked, whose grammars `scripts/lib/facts/citations.py` owns:

- A `file:line` path. Only one with a line number counts, because a bare path can name a planned
  file, another repo's file or a runtime directory. That is why there is no allowlist here.
- A bare `tests/...py` path, a directory that exists nowhere but this tree.
- A `file.py::test_name` node id, in docs and in runtime modules, which names the check that
  holds an invariant.
- A bare `test_...` name in a comment of a runtime file, which names the check that holds
  what the comment says.
- A pointer at one part of another doc: the doc's path and the part's name in italics.

Each lookup asks `git ls-files` for only the paths it could match, so the affected-test table
selects this module for a change to a cited path, not for every added file.
"""

import functools
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from _helpers import REPO, discover_docs
from lib.facts.citations import (
    guard_path_citations,
    heading_pointers,
    line_numbered_citations,
    names_a_part,
    node_citations,
    tracked_files,
)
from lib.repo_paths import CRON_STAGED


_MIN_DOCS = 100

# A page the docs-refresh cron writes copies text from the tree, so a citation in it is checked
# where it was written.
DOCS = [
    d
    for d in discover_docs()
    if not d.relative_to(REPO).as_posix().startswith(CRON_STAGED)
]


# Extensions this repo contains. A citation in another extension is another repository's file.
#
# DECIDED: a fixed list, not one derived from `git ls-files`. Deriving it reads the whole
# index, so the affected-test table selected this module for every added file. A language
# adopted later needs an entry here before its citations are checked.
# DECIDED: no `go` -- the only Go here is the source of the traefik role's plugins, while the
# docs cite UPSTREAM Go by basename, which counting the plugins would turn into missing-file
# failures.
_REPO_EXTENSIONS = frozenset(
    {
        "2", "alloy", "asc", "conf", "crt", "css", "ds", "env", "gpg", "hcl", "html",
        "ini", "j2", "jinja", "js", "json", "link", "lock", "logrotate", "md", "path",
        "pins", "png", "prom", "pub", "py", "pyi", "root", "rules", "service", "sh",
        "skip", "source", "sources", "stamp", "svg", "timer", "tmpl", "toml", "tsv",
        "txt", "yaml", "yml", "zip",
    }
)  # fmt: skip


@functools.cache
def tracked_ending_in(cited: str) -> tuple[str, ...]:
    """Every tracked path ending in `/<cited>`, the way a context-relative citation reads.

    DECIDED: tracked paths from `git ls-files`, not an `rglob`. An rglob sees whatever is on
    disk, and this repo grows untracked trees during ordinary work (`.venv`, `__pycache__`,
    `vale sync`'s `styles/`), so the verdict would depend on the checkout.
    """
    tail = "/" + cited
    return tuple(p for p in tracked_files(REPO, [f"*{tail}"]) if p.endswith(tail))


def resolves(cited: str, doc: Path) -> bool:
    """Whether a cited path names a file that exists, the way a reader would resolve it.

    Doc-relative first, then repo-relative, then as a path SUFFIX of some real file -- which
    is what makes a context-relative citation like `k8s/roles/volume-snapshot/defaults/main.yml:12`
    resolve without the `ansible/` prefix nobody writes.

    DECIDED: a suffix, never a bare basename. `scripts/probe.py` is not a suffix of
    `scripts/diagnostics/probe.py`, so the move that prompted this guard still fails it;
    matching on basename alone would have accepted it and made the guard decorative.
    """
    if (doc.parent / cited).exists() or (REPO / cited).exists():
        return True
    return bool(tracked_ending_in(cited))


def cited_paths(line: str) -> list[str]:
    """Every line-numbered repo path cited in one line of prose.

    Split out from the walk so the pattern can be exercised against inputs it must accept AND
    inputs it must reject. A guard that matches everything and one that matches nothing are
    indistinguishable from the passing side alone.
    """
    return line_numbered_citations(line, _REPO_EXTENSIONS)


# Archived plans describe the tree when executed, so a test they name may since have been retired.
# Live docs are read as instructions.
_ARCHIVE = "docs/archive/"
LIVE_DOCS = [
    d for d in DOCS if d.is_file() and not str(d.relative_to(REPO)).startswith(_ARCHIVE)
]


@pytest.mark.parametrize(
    "line",
    [
        # Upstream Longhorn source, in another repository entirely.
        "upstream does it in `deltablock.go:117`",
        "and `s3.go:88` for the store half",
    ],
)
def test_a_citation_of_upstream_go_is_not_extracted(line):
    assert cited_paths(line) == []


def test_a_line_numbered_repo_path_is_extracted():
    """No doc may cite one, so the walk itself holds no proof that the pattern matches."""
    assert cited_paths("see `scripts/diagnostics/probe.py:12`") == [
        "scripts/diagnostics/probe.py"
    ]


def test_resolution_rejects_a_path_that_moved():
    """The proof this guard can go red, using a renamed file.

    `scripts/probe.py` moved to `scripts/diagnostics/probe.py`. Matching on
    basename would accept the old path and make the whole guard decorative, so this pins the
    suffix rule at the one case that distinguishes them.
    """
    doc = REPO / "CLAUDE.md"
    assert (REPO / "scripts" / "diagnostics" / "probe.py").exists(), (
        "the fixture moved; pick another renamed file to pin the suffix rule"
    )
    assert not resolves("scripts/probe.py", doc)
    assert resolves("scripts/diagnostics/probe.py", doc)


def test_the_corpus_covers_the_whole_doc_tree():
    """Coverage is asserted, not assumed -- the macro guard shipped reading two files."""
    assert len(DOCS) >= _MIN_DOCS, (
        f"only found {len(DOCS)} docs, expected at least {_MIN_DOCS} -- the walk shrank. "
        "A floor far below the real count cannot tell 'the walk broke' from 'docs were "
        "deleted'."
    )


def test_every_line_numbered_path_cited_in_the_docs_exists():
    missing = []
    for doc in DOCS:
        if not doc.is_file():
            continue
        for line_no, line in enumerate(doc.read_text().splitlines(), 1):
            for cited in cited_paths(line):
                if resolves(cited, doc):
                    continue
                rel = doc.relative_to(REPO)
                missing.append(f"{rel}:{line_no} cites {cited}")

    assert not missing, (
        "the docs cite a repo path that does not exist; an agent following one of these "
        "opens nothing and then guesses:\n  " + "\n  ".join(missing)
    )


def test_every_test_path_cited_in_the_live_docs_exists():
    citations = [
        (doc.relative_to(REPO), line_no, cited)
        for doc in LIVE_DOCS
        for line_no, line in enumerate(doc.read_text().splitlines(), 1)
        for cited in guard_path_citations(line)
    ]
    tracked = tracked_files(REPO, {cited for _, _, cited in citations})
    missing = [
        f"{rel}:{line_no} cites {cited}"
        for rel, line_no, cited in citations
        if cited not in tracked
    ]

    assert not missing, (
        "the docs cite a test file that does not exist at that path; `pytest <path>` on any "
        "of these collects nothing:\n  " + "\n  ".join(missing)
    )


def _runtime_modules() -> list[Path]:
    """Every tracked first-party runtime .py file.

    Test files are out: a string inside
    a test is an input, not a claim -- this module carries
    `tests/k8s/test_x.py::test_the_thing` as a parametrized fixture.
    """
    return [
        REPO / p
        for p in tracked_files(REPO, ["*.py"])
        if not Path(p).name.startswith("test_") and Path(p).name != "conftest.py"
    ]


NODE_CORPUS = sorted({*DOCS, *_runtime_modules()})


def candidates(cited: str, source: Path) -> list[Path]:
    """The tracked files a cited path could mean, resolved the way `resolves` above does.

    Relative to the citing file, to the repo root, or as a path suffix of a tracked file.
    """
    found = [d for d in (source.parent / cited, REPO / cited) if d.is_file()]
    found.extend(REPO / known for known in tracked_ending_in(cited))
    return found


def defines_test(path: Path, name: str) -> bool:
    return (
        re.search(rf"^\s*(?:async\s+)?def {re.escape(name)}\(", path.read_text(), re.M)
        is not None
    )


def node_resolves(cited: str, name: str, source: Path) -> bool:
    return any(defines_test(p, name) for p in candidates(cited, source))


def missing_tests(corpus: list[Path]) -> list[str]:
    """Every node citation in ``corpus`` that names a test no candidate file defines."""
    missing = []
    for path in corpus:
        if not path.is_file():
            continue
        for line_no, line in enumerate(
            path.read_text(errors="replace").splitlines(), 1
        ):
            for cited, name in node_citations(line):
                if node_resolves(cited, name, path):
                    continue
                missing.append(f"{path.as_posix()}:{line_no} cites {cited}::{name}")
    return missing


def test_a_doc_citing_a_renamed_test_is_flagged(tmp_path):
    """The walk end to end, through the shared parser: a doc naming a test nothing defines."""
    doc = tmp_path / "runbook.md"
    doc.write_text(
        "Pinned by `tests/repo/docs/test_documented_paths_exist.py::test_no_such_test`.\n"
    )
    assert missing_tests([doc]) == [
        f"{doc.as_posix()}:1 cites "
        "tests/repo/docs/test_documented_paths_exist.py::test_no_such_test"
    ]


def test_every_cited_test_exists():
    # fact: .claude/rules/facts.md#Sections and the citation grammar
    # fact: .claude/rules/python-layout.md#A check retires when its subject does
    missing = [
        m.removeprefix(f"{REPO.as_posix()}/") for m in missing_tests(NODE_CORPUS)
    ]
    assert not missing, (
        "a doc or module cites a test that no file defines, so the invariant it says is "
        "pinned may be pinned by nothing:\n  " + "\n  ".join(missing)
    )


_COMMENTED_TEST = re.compile(r"(?<![\w/.:])test_\w*[^\W_]\b(?!\*)")


def unknown_test_names(corpus: list[Path], known: set[str]) -> list[str]:
    """Every test named in a `#` comment of ``corpus`` that is not in ``known``."""
    return [
        f"{path.as_posix()}:{line_no} names {name}"
        for path in corpus
        for line_no, line in enumerate(path.read_text().splitlines(), 1)
        if (comment := re.search(r"(?:^|\s)# (.*)", line))
        for name in _COMMENTED_TEST.findall(comment[1])
        if name not in known
    ]


def test_a_comment_naming_a_deleted_test_is_flagged(tmp_path):
    source = tmp_path / "builder.py"
    source.write_text(
        "# test_a_gone_check keeps it.\n# test_a_kept_check holds this.\ntest_file = 1\n"
    )
    assert unknown_test_names([source], {"test_a_kept_check"}) == [
        f"{source.as_posix()}:1 names test_a_gone_check"
    ]


def test_every_test_a_runtime_comment_names_exists():
    modules = [REPO / p for p in tracked_files(REPO, ["**/test_*.py"])]
    known = {m.stem for m in modules}
    known.update(
        *(re.findall(r"def (test_\w+)", module.read_text()) for module in modules)
    )
    config = [REPO / p for p in tracked_files(REPO, ["*.yml", "*.toml"])]
    corpus = [*_runtime_modules(), *config]
    assert "test_the_walk_ignores_other_worktrees_on_disk" in known
    missing = unknown_test_names(corpus, known)
    assert not missing, (
        "a comment says a test holds something, and no such test exists:\n  "
        + "\n  ".join(missing)
    )


def test_the_walk_ignores_other_worktrees_on_disk():
    """`.claude/worktrees/<name>/` is a full checkout per live session, and the walk skips it.

    An rglob into those judges this commit against other sessions' older docs, so the guard
    fails on paths that moved legitimately. A CI runner has no worktrees on disk, so master CI
    stays green while the docs-refresh cron's commit, which runs the prek hooks, is rejected.
    """
    # Anchored to REPO, not matched as a substring: the suite often RUNS inside
    # `.claude/worktrees/<name>/`, so every legitimate doc path contains that text.
    nested = REPO / ".claude" / "worktrees"
    strays = [d for d in DOCS if nested in d.parents]
    assert not strays, "the doc walk reached into another checkout: " + ", ".join(
        d.as_posix() for d in strays[:3]
    )


# A renamed heading leaves the citing doc right about the file, so no path check sees it.

POINTER_CORPUS = [d for d in DOCS if d.is_file()]


def dangling_pointers(corpus: list[Path]) -> list[str]:
    """Every heading pointer in ``corpus`` whose doc is untracked or holds no such part."""
    pointers = [
        (path, doc, part)
        for path in corpus
        for doc, part in heading_pointers(path.read_text())
    ]
    tracked = tracked_files(REPO, {doc for _, doc, _ in pointers})
    dangling = []
    for path, doc, part in pointers:
        if doc not in tracked:
            dangling.append(f"{path.as_posix()}: {doc} is not a tracked file")
        elif not names_a_part(part, (REPO / doc).read_text()):
            dangling.append(
                f"{path.as_posix()}: {doc} has no heading or bold lead-in "
                f"holding '{' '.join(part.split())}'"
            )
    return dangling


def test_a_pointer_at_a_renamed_heading_or_a_moved_doc_is_flagged(tmp_path):
    doc = tmp_path / "runbook.md"
    doc.write_text(
        "Read `docs/adr/index.md`, *A heading nobody wrote*, then\n"
        "`docs/no-such-page.md`, *Superseding*.\n"
    )
    assert dangling_pointers([doc]) == [
        f"{doc.as_posix()}: docs/adr/index.md has no heading or bold lead-in "
        "holding 'A heading nobody wrote'",
        f"{doc.as_posix()}: docs/no-such-page.md is not a tracked file",
    ]


@pytest.mark.parametrize(
    ("corpus", "find", "floor"),
    [
        pytest.param(LIVE_DOCS, guard_path_citations, 50, id="test-paths"),
        pytest.param(NODE_CORPUS, node_citations, 8, id="test-nodes"),
        pytest.param(POINTER_CORPUS, heading_pointers, 50, id="heading-pointers"),
    ],
)
def test_each_citation_walk_finds_citations_to_check(
    corpus: list[Path], find: Callable[[str], list], floor: int
) -> None:
    """A pattern that stopped matching would pass its existence check over an empty set."""
    hits = sum(len(find(path.read_text(errors="replace"))) for path in corpus)
    assert hits >= floor, f"only {hits} citations across {len(corpus)} files"


def test_every_heading_pointer_in_the_live_docs_resolves():
    dangling = [
        d.removeprefix(f"{REPO.as_posix()}/") for d in dangling_pointers(POINTER_CORPUS)
    ]
    assert not dangling, (
        "a doc sends its reader to a part of another doc that is not there; name the "
        "heading as the target doc spells it:\n  " + "\n  ".join(dangling)
    )
