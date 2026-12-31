"""The monkeypatch, copied-test and long-note ratchets against the tree.

`tests/_ratchet.py` holds the allowlist parser and the comparison, and
`tests/_ratchet_patches.py` the patch counter, whose docstring is where the heuristic's blind
spots are written down. `tests/_ratchet_rulings.py` measures a `DECIDED:` note.
`tests/_ratchet_census.py` holds the three ratchets and the census of the tree that feeds them,
so the `--tighten` writer imports the same census this module asserts on.

Run: uv run pytest tests/repo/ratchets/test_allowlist_ratchets.py
"""

from functools import cache

import pytest

from _ratchet_census import (
    COPIES,
    PATCHES,
    RULINGS,
    copied_test_counts,
    long_ruling_counts,
    monkeypatch_counts,
)
from _ratchet_rulings import long_rulings
from _ratchet import parse_allowlist

CENSUS_MEMBERS = frozenset(
    {
        ".claude/hooks/tests/bash_guards/test_block_footguns.py",
        "evals/tests/test_eval_cases.py",
        "hosts/tests/pi/test_pi_gz_integrity_sweep.py",
        "k8s/roles/autofix-bridge/tests/test_autofix.py",
        "tests/repo/census_rows/test_census_rows_python.py",
    }
)


# Two tests read each census, each ~3s over the tree, and neither mutates it.
patch_counts = cache(monkeypatch_counts)
copy_counts = cache(copied_test_counts)
ruling_counts = cache(long_ruling_counts)


def test_the_parser_rejects_a_duplicate_path():
    with pytest.raises(ValueError, match="is listed twice"):
        parse_allowlist("scripts/a.py 7\nscripts/a.py 8\n")


@pytest.mark.parametrize(
    ("counts", "listed", "says"),
    [
        pytest.param({"a.py": 1}, {}, "seam", id="unlisted-patch"),
        pytest.param({"a.py": 4}, {"a.py": 3}, "allowlisted max of 3", id="grew"),
        pytest.param({"a.py": 2}, {"a.py": 3}, "lower that line", id="shrank"),
        pytest.param({"a.py": 0}, {"a.py": 3}, "remove it from", id="none-left"),
        pytest.param({}, {"a.py": 3}, "no tracked file", id="path-gone"),
    ],
)
def test_each_disagreement_with_the_list_is_flagged(
    counts: dict[str, int], listed: dict[str, int], says: str
) -> None:
    [flagged] = PATCHES.violations(counts, listed)
    assert says in flagged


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
        "# DECIDED: six.\n#\n# It was measured.\n# Twice.\nx: 6\n",
        "// DECIDED: six.\n// One.\n// Two.\n// Three.\n",
        "{# DECIDED: six.\nOne.\n\nTwo. #}\nx: 6\n",
        'def f():\n    """F.\n\n    DECIDED: a\n    b\n    c\n    d\n    """\n',
    ],
    ids=["bare-comment-line", "slashes", "jinja", "docstring"],
)
def test_a_ruling_of_four_lines_is_flagged(text):
    assert long_rulings(text) == 1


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
