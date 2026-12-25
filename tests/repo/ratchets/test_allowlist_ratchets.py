"""The monkeypatch, copied-test and long-note ratchets: the census, the git reads, and the tests.

`tests/_ratchet.py` holds the pure half — the allowlist parser and the two comparisons — and
`tests/_ratchet_patches.py` the patch counter, whose docstring is where the heuristic's blind
spots are written down. `tests/_ratchet_rulings.py` measures a `DECIDED:` note.
`tests/_ratchet_census.py` holds the three ratchets and the census of the tree that feeds them, so the `--tighten` writer can import the same census
this module asserts on. What is left here is the reads of the base, and the tests for
all of them.

The base is `git merge-base HEAD origin/master`, never the live `origin/master` tip. CI tests a
PR's merge ref, whose first parent is the master commit the ref was built on, and
`tighten-ratchet-allowlists` lowers entries on master many times an hour. Against the live tip,
every entry master lowered after the ref was built reads as one this PR raised. The
merge base is that first parent on a merge ref, the fork point on a local branch, and HEAD
itself on master, where the PR already ran the comparison.

The comparison skips, naming which reason, when there is no base or when a list is not on the
base yet; a `git show` that fails for a path the base does track is a failure, not a skip.

Run: uv run pytest tests/repo/ratchets/test_allowlist_ratchets.py
"""

from collections.abc import Callable, Iterable
from functools import cache
from subprocess import CompletedProcess

import pytest

from _helpers import REPO
from lib.git_testing import commit, git, init_repo
from _ratchet_census import (
    COPIES,
    PATCHES,
    RULINGS,
    copied_test_counts,
    long_ruling_counts,
    monkeypatch_counts,
    run_git,
)
from _ratchet_rulings import long_rulings, ruling_lengths
from _ratchet import (
    Ratchet,
    function_differs,
    function_source,
    parse_allowlist,
    raised_entries,
)

CENSUS_MEMBERS = frozenset(
    {
        ".claude/hooks/tests/bash_guards/test_block_footguns.py",
        "evals/tests/test_eval_cases.py",
        "hosts/tests/claude_code/test_claude_pipeline_timeline.py",
        "k8s/roles/autofix-bridge/tests/test_autofix.py",
        "tests/repo/census_rows/test_census_rows_python.py",
    }
)

# Changing any of these changes what the lists may contain.
WHOLE_FILE_GUARDS = (
    "tests/_ratchet.py",
    "tests/_ratchet_census.py",
    "tests/_ratchet_patches.py",
    "tests/_ratchet_rulings.py",
    "tests/repo/ratchets/test_allowlist_ratchets.py",
)

# `is_test_file` decides which files the patch census reads, so it is a guard source; the rest
# of `_helpers.py` is not.
HELPERS = "tests/_helpers.py"
CENSUS_DECIDER = "is_test_file"

GUARD_SOURCES = (*WHOLE_FILE_GUARDS, HELPERS)


def base_of(run: Callable[..., CompletedProcess[str]]) -> str | None:
    """The commit the allowlists are compared against, or None when `origin/master` is absent."""
    found = run("merge-base", "HEAD", "origin/master")
    return found.stdout.strip() if found.returncode == 0 else None


@cache
def base() -> str | None:
    return base_of(run_git)


# Two tests read each census, each ~3s over the tree, and neither mutates it.
patch_counts = cache(monkeypatch_counts)
copy_counts = cache(copied_test_counts)
ruling_counts = cache(long_ruling_counts)


def _base_ref() -> str:
    """`base()` for a reader the caller has already skipped when there is none."""
    ref = base()
    if ref is None:
        raise RuntimeError("no merge base with origin/master in this checkout")
    return ref


def tracked_on_base(rel: str) -> bool:
    return run_git("cat-file", "-e", f"{_base_ref()}:{rel}").returncode == 0


def text_on_base(rel: str) -> str:
    """The file's content on the base. Raises when git cannot produce it."""
    shown = run_git("show", f"{_base_ref()}:{rel}")
    if shown.returncode:
        raise RuntimeError(
            f"git show {_base_ref()}:{rel} failed: {shown.stderr.strip()}"
        )
    return shown.stdout


def differs_from_base(rel: str) -> bool:
    return run_git("diff", "--quiet", _base_ref(), "--", rel).returncode != 0


def edited_since(run: Callable[..., CompletedProcess[str]], ref: str) -> frozenset[str]:
    """Every path whose working-tree content differs from `ref`. Raises when git fails.

    An empty answer from a failed read would hand the guard-change exemption back to every
    file the branch edited.
    """
    found = run("diff", "--name-only", "-z", ref)
    if found.returncode:
        raise RuntimeError(f"git diff --name-only {ref} failed: {found.stderr.strip()}")
    return frozenset(rel for rel in found.stdout.split("\0") if rel)


def guard_differs_from_base() -> bool:
    """Whether this branch changes the rules, which is what lets it add a path to a list."""
    if any(differs_from_base(rel) for rel in WHOLE_FILE_GUARDS):
        return True
    if not tracked_on_base(HELPERS):
        return True
    return function_differs(
        text_on_base(HELPERS), (REPO / HELPERS).read_text(), CENSUS_DECIDER
    )


def test_the_parser_accepts_a_clean_allowlist():
    text = "# a comment\n\nscripts/a.py 7\nscripts/b.py 6\n"
    assert parse_allowlist(text) == {"scripts/a.py": 7, "scripts/b.py": 6}


def test_the_parser_rejects_a_duplicate_path():
    with pytest.raises(ValueError, match="is listed twice"):
        parse_allowlist("scripts/a.py 7\nscripts/a.py 8\n")


def test_the_parser_rejects_a_malformed_line():
    with pytest.raises(ValueError, match="expected `<path> <max>`"):
        parse_allowlist("scripts/a.py\n")


def test_a_tree_at_zero_and_at_its_allowlist_is_clean():
    counts = {"scripts/tests/test_a.py": 0, "scripts/tests/test_big.py": 9}
    assert PATCHES.violations(counts, {"scripts/tests/test_big.py": 9}) == []


def test_a_listed_test_module_that_dropped_a_patch_must_lower_the_line():
    """The gap between a file and its entry is regrowth headroom nothing else reports."""
    flagged = PATCHES.violations(
        {"scripts/tests/test_a.py": 2}, {"scripts/tests/test_a.py": 3}
    )
    assert len(flagged) == 1
    assert "lower that line" in flagged[0]


def test_a_test_module_with_an_unlisted_module_patch_is_flagged():
    flagged = PATCHES.violations({"scripts/tests/test_a.py": 1}, {})
    assert len(flagged) == 1
    assert "seam" in flagged[0]


def test_a_listed_test_module_that_grew_past_its_entry_is_flagged():
    flagged = PATCHES.violations(
        {"scripts/tests/test_a.py": 4}, {"scripts/tests/test_a.py": 3}
    )
    assert len(flagged) == 1
    assert "allowlisted max of 3" in flagged[0]


def test_a_listed_test_module_with_no_patches_left_must_leave_the_allowlist():
    flagged = PATCHES.violations(
        {"scripts/tests/test_a.py": 0}, {"scripts/tests/test_a.py": 3}
    )
    assert len(flagged) == 1
    assert "remove it from" in flagged[0]


def test_a_listed_path_that_no_longer_exists_is_flagged():
    flagged = PATCHES.violations({}, {"scripts/tests/test_gone.py": 3})
    assert len(flagged) == 1
    assert "no tracked file" in flagged[0]


def test_an_allowlist_that_only_falls_is_clean():
    old = {"scripts/a.py": 900, "scripts/b.py": 700}
    assert raised_entries(old, {"scripts/a.py": 800}, "list.txt") == []


def test_a_raised_entry_is_flagged():
    flagged = raised_entries({"scripts/a.py": 900}, {"scripts/a.py": 901}, "list.txt")
    assert len(flagged) == 1
    assert "up from 900" in flagged[0]


def test_adding_a_path_master_already_tracks_is_flagged():
    flagged = raised_entries({}, {"scripts/old.py": 900}, "list.txt")
    assert len(flagged) == 1
    assert "added to list.txt" in flagged[0]


def test_adding_a_path_master_does_not_track_is_clean():
    """A renamed or brand-new file has to be able to enter the list."""
    added = {"scripts/new.py": 900}
    assert (
        raised_entries({}, added, "list.txt", untracked_on_master=["scripts/new.py"])
        == []
    )


def test_adding_a_path_is_clean_when_this_commit_changes_the_guard():
    """A widened heuristic finds patches that were always there; they must be listable."""
    added = {"scripts/old.py": 900}
    assert raised_entries({}, added, "list.txt", guard_changed=True) == []


def test_a_raised_entry_is_clean_when_this_commit_changes_the_guard():
    """A widening finds patches that were always there in an already-listed file too.

    The pair is `test_a_raised_entry_is_flagged` above: without a guard change, a rise fails.
    """
    clean = raised_entries(
        {"scripts/a.py": 900}, {"scripts/a.py": 901}, "list.txt", guard_changed=True
    )
    assert clean == []


def test_a_changed_guard_exempts_no_file_the_branch_edited():
    """A comment edit to a guard file must not wave through growth in a module it touched.

    The pairs are the two guard-change tests above, where the path was not edited.
    """
    flagged = raised_entries(
        {"scripts/a.py": 900},
        {"scripts/a.py": 901, "scripts/old.py": 900},
        "list.txt",
        guard_changed=True,
        edited={"scripts/a.py", "scripts/old.py"},
    )
    assert len(flagged) == 2
    assert "up from 900" in flagged[0] and "added to list.txt" in flagged[1]


def test_the_edited_read_sees_an_uncommitted_change_and_nothing_else(tmp_path):
    repo = init_repo(tmp_path)
    base = commit(repo, "base", **{"a.py": "x\n", "b.py": "y\n"})
    (repo / "a.py").write_text("x\nz\n")
    edited = edited_since(lambda *a: git(repo, *a, check=False), base)
    assert edited == {"a.py"}


def test_the_edited_read_raises_rather_than_returning_nothing(tmp_path):
    repo = init_repo(tmp_path)
    commit(repo, "base", **{"a.py": "x\n"})
    with pytest.raises(RuntimeError):
        edited_since(lambda *a: git(repo, *a, check=False), "no-such-ref")


_HELPERS_BEFORE = (
    "X = 1\n\n\ndef is_test_file(p):\n    return p.name.startswith('test_')\n"
)


def test_an_edit_elsewhere_in_the_file_leaves_the_watched_function_unchanged():
    """Many modules import `_helpers`; only `is_test_file` decides what the census reads."""
    other_edit = _HELPERS_BEFORE.replace("X = 1", "X = 2\nY = 3")
    assert not function_differs(_HELPERS_BEFORE, other_edit, CENSUS_DECIDER)


def test_a_changed_function_body_is_a_changed_guard():
    widened = _HELPERS_BEFORE.replace(
        "return p.name.startswith('test_')",
        "return p.name.startswith('test_') or 'tests' in p.parts",
    )
    assert function_differs(_HELPERS_BEFORE, widened, CENSUS_DECIDER)
    assert function_differs(_HELPERS_BEFORE, "X = 1\n", CENSUS_DECIDER)


@pytest.mark.parametrize("census", [patch_counts, copy_counts], ids=["patch", "copy"])
def test_the_census_reaches_every_tree_that_holds_tests(census):
    """Without this, every assertion below passes on a census that has gone quiet."""
    counts = census()
    assert CENSUS_MEMBERS <= set(counts), CENSUS_MEMBERS - set(counts)
    assert len(counts) >= 100


def test_no_test_module_patches_more_modules_than_its_allowlist_entry():
    offenders = PATCHES.violations(patch_counts(), PATCHES.allowlist())
    assert not offenders, "\n".join(offenders)


def test_no_test_module_holds_more_copied_tests_than_its_allowlist_entry():
    offenders = COPIES.violations(copy_counts(), COPIES.allowlist())
    assert not offenders, "\n".join(offenders)


def test_no_file_holds_more_long_rulings_than_its_allowlist_entry():
    offenders = RULINGS.violations(ruling_counts(), RULINGS.allowlist())
    assert not offenders, "\n".join(offenders)


def test_the_ruling_census_reads_every_kind_of_file_that_holds_one():
    counts = ruling_counts()
    kinds = {"py", "yml", "yaml", "j2", "sh", "toml"}
    assert kinds <= {rel.rsplit(".", 1)[-1] for rel in counts}
    assert "k8s/roles/netpol-baseline/builder.py" in counts


@pytest.mark.parametrize(
    "text",
    [
        "# DECIDED: six.\n# One.\n# Two.\nx = 6\n",
        "# DECIDED: a.\n# b.\n# DECIDED: c.\n# d.\nx = 6\n",
        "{# DECIDED: six.\nOne.\nTwo. #}\nx: 6\ny: 7\n",
        'def f():\n    """F.\n\n    DECIDED: a\n    b\n\n    More.\n    """\n',
    ],
    ids=["comment", "two-notes", "jinja", "docstring"],
)
def test_a_ruling_of_three_lines_is_clean(text):
    assert ruling_lengths(text)
    assert long_rulings(text) == 0


@pytest.mark.parametrize(
    "text",
    [
        "# DECIDED: six.\n#\n# It was measured.\n# Twice.\nx: 6\n",
        "// DECIDED: six.\n// One.\n// Two.\n// Three.\n",
        "{# DECIDED: six.\nOne.\n\nTwo. #}\nx: 6\n",
        'def f():\n    """F.\n\n    DECIDED: a\n    b\n    c\n    d\n    """\n',
    ],
    ids=["bare-comment-line", "slashes", "jinja", "docstring"],
)
def test_a_ruling_of_four_lines_is_flagged(text):
    assert long_rulings(text) == 1


def _missing_sources(paths: Iterable[str]) -> list[str]:
    return [rel for rel in paths if not (REPO / rel).is_file()]


def test_every_guard_source_exists_at_the_path_named():
    """`differs_from_base` answers False for a path absent on both sides.

    A renamed guard source would therefore read as unchanged, and the exemption that lets a
    widened rule add entries would be off with nothing saying so.
    """
    assert _missing_sources(GUARD_SOURCES) == []
    assert function_source((REPO / HELPERS).read_text(), CENSUS_DECIDER), (
        f"{HELPERS} no longer defines {CENSUS_DECIDER}, so comparing that function against "
        f"the base compares None with None and the exemption never fires."
    )


def test_a_guard_source_that_does_not_exist_is_flagged():
    assert _missing_sources(("no/such.py",)) == ["no/such.py"]


def test_the_base_read_returns_content_for_a_path_the_base_tracks():
    """The comparison below skips until the lists reach the base; this keeps the read proved."""
    if base() is None:
        pytest.skip("origin/master is not fetched in this checkout")
    assert tracked_on_base("scripts/lib/repo_paths.py")
    assert text_on_base("scripts/lib/repo_paths.py").startswith('"""')
    assert not tracked_on_base("tests/no_such_file.py")


def test_the_base_read_raises_rather_than_returning_empty_for_an_unknown_path():
    """A failed read must fail the comparison, not quietly look like an empty allowlist."""
    if base() is None:
        pytest.skip("origin/master is not fetched in this checkout")
    with pytest.raises(RuntimeError):
        text_on_base("tests/no_such_file.py")


def test_an_entry_master_lowered_after_the_merge_ref_was_built_is_not_flagged(tmp_path):
    """The race: CI's merge ref is built, then master lowers an entry the PR never touched.

    The live tip flags the untouched entry as raised, which is the red half. The base resolves
    to the merge ref's first parent, where the entry still has the PR's number.
    """
    repo = init_repo(tmp_path)
    built_on = commit(repo, "base", **{"list.txt": "scripts/a.py 626\n"})
    git(repo, "checkout", "-q", "-b", "pr")
    commit(repo, "the PR", **{"other.py": "x\n"})
    git(repo, "checkout", "-q", "--detach", built_on)
    git(repo, "merge", "-q", "--no-ff", "--no-gpg-sign", "-m", "merge ref", "pr")
    merge_ref = git(repo, "rev-parse", "HEAD").stdout.strip()
    git(repo, "checkout", "-q", "-b", "later", built_on)
    tip = commit(repo, "tighten", **{"list.txt": "scripts/a.py 613\n"})
    git(repo, "update-ref", "refs/remotes/origin/master", tip)
    git(repo, "checkout", "-q", "--detach", merge_ref)

    def read(ref: str) -> dict[str, int]:
        return parse_allowlist(git(repo, "show", f"{ref}:list.txt").stdout)

    head = read("HEAD")
    assert raised_entries(read("origin/master"), head, "list.txt")
    assert base_of(lambda *a: git(repo, *a, check=False)) == built_on
    assert raised_entries(read(built_on), head, "list.txt") == []


@pytest.mark.parametrize(
    "ratchet", [PATCHES, COPIES, RULINGS], ids=lambda r: r.path.name
)
def test_no_allowlist_entry_rose_against_the_merge_base(ratchet: Ratchet):
    """A commit's own counts cannot see a diff that grows a file and its entry together."""
    rel = ratchet.path.relative_to(REPO).as_posix()
    if base() is None:
        pytest.skip(
            "origin/master is not fetched, so there is no merge base to compare against. "
            "`prek run --all-files` runs this locally, where the ref exists."
        )
    if not tracked_on_base(rel):
        pytest.skip(
            f"{rel} is not on the merge base yet, so there is nothing to compare"
        )
    new = ratchet.allowlist()
    offenders = raised_entries(
        parse_allowlist(text_on_base(rel)),
        new,
        ratchet.path.name,
        untracked_on_master=[p for p in new if not tracked_on_base(p)],
        guard_changed=guard_differs_from_base(),
        edited=edited_since(run_git, _base_ref()),
    )
    assert not offenders, "\n".join(offenders)


def test_every_test_in_a_copied_group_counts_against_its_own_module():
    method = "class TestK:\n    def test_m(self):\n        x = 1\n        assert x\n"
    sources = {
        "a/test_a.py": (
            "def test_one():\n    x = 1\n    assert x\n\n"
            "def test_two():\n    x = 1\n    assert x\n"
        ),
        "b/test_b.py": method,
        "c/test_c.py": method,
        "d/test_d.py": "def test_alone():\n    y = 2\n    assert y == 2\n",
    }
    assert copied_test_counts(sources) == {
        "a/test_a.py": 2,
        "b/test_b.py": 1,
        "c/test_c.py": 1,
        "d/test_d.py": 0,
    }


def test_the_committed_allowlists_are_sorted():
    """Sorted, one line per file, is what makes parallel PRs merge cleanly."""
    for ratchet in (PATCHES, COPIES, RULINGS):
        listed = list(ratchet.allowlist())
        assert listed == sorted(listed), ratchet.path.name
