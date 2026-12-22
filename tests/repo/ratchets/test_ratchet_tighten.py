"""The `--tighten` writer's rules, as clean/flagged pairs over the pure rewrite.

`scripts/dev/tighten_ratchets.py` is the writer and `_ratchet.tighten` is the pure half it
calls; this module covers that half. What the pairs have to prove is that the fixer tightens
and ONLY tightens: a shrunk file's entry falls with no hand edit, and a grown file's entry
survives verbatim so `Ratchet.violations` still fails on it.

Run: uv run pytest tests/repo/ratchets/test_ratchet_tighten.py
"""

from _ratchet import tighten
from _ratchet_census import PATCHES

HEADER = "# Test modules that patch.\n#\n# Format: `<path> <max>`.\n"


def test_a_shrunk_module_has_its_entry_lowered():
    text = f"{HEADER}scripts/big.py 9\n"
    assert tighten(text, {"scripts/big.py": 7}) == f"{HEADER}scripts/big.py 7\n"


def test_a_grown_module_keeps_its_entry_and_still_fails_the_ratchet():
    """A fixer that raised a bar would be the ratchet's opposite."""
    text = f"{HEADER}scripts/big.py 9\n"
    counts = {"scripts/big.py": 10}
    assert tighten(text, counts) == text
    assert PATCHES.violations(counts, {"scripts/big.py": 9})


def test_a_trailing_comment_on_an_untouched_entry_survives_verbatim():
    """An entry explaining itself must not lose that text on an unrelated commit."""
    text = f"{HEADER}scripts/big.py 9  # seam pending, see #1234\n"
    assert tighten(text, {"scripts/big.py": 9}) == text


def test_a_lowered_entry_keeps_its_trailing_comment():
    text = f"{HEADER}scripts/big.py 9  # seam pending, see #1234\n"
    assert tighten(text, {"scripts/big.py": 7}) == (
        f"{HEADER}scripts/big.py 7  # seam pending, see #1234\n"
    )


def test_an_entry_for_a_file_that_is_gone_is_deleted():
    assert tighten(f"{HEADER}scripts/gone.py 9\n", {}) == HEADER


def test_an_entry_for_a_module_at_zero_is_deleted():
    """The list records remaining work only, so finishing the work deletes the line."""
    text = f"{HEADER}scripts/big.py 9\n"
    assert tighten(text, {"scripts/big.py": 0}) == HEADER


def test_comments_blank_lines_and_order_survive_the_rewrite():
    """A regenerated file would lose the header block and the list's sort order."""
    text = f"{HEADER}\nscripts/a.py 9\nscripts/b.py 8\n"
    counts = {"scripts/a.py": 5, "scripts/b.py": 8}
    assert tighten(text, counts) == f"{HEADER}\nscripts/a.py 5\nscripts/b.py 8\n"
