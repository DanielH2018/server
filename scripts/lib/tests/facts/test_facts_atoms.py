"""One hash rule per citation form, each with the edit that must NOT move it and the edit that must."""

import textwrap

import pytest

from lib.facts.atoms import hash_atom
from lib.facts.citations import Citation, parse_citations


def _write(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))
    return p


def test_path_file_content_edit_is_clean(tmp_path):
    """A bare path says where a file lives, so editing it is not a claim moving."""
    _write(tmp_path, "a/b.txt", "one\n")
    c = Citation("path", "a/b.txt", "a/b.txt", "")
    h1 = hash_atom(c, tmp_path)
    _write(tmp_path, "a/b.txt", "two\n")
    assert h1 and h1 == hash_atom(c, tmp_path)


def test_path_file_deleted_is_flagged(tmp_path):
    _write(tmp_path, "a/b.txt", "one\n")
    c = Citation("path", "a/b.txt", "a/b.txt", "")
    assert hash_atom(c, tmp_path) is not None
    (tmp_path / "a" / "b.txt").unlink()
    assert hash_atom(c, tmp_path) is None


def test_directory_removed_is_flagged(tmp_path):
    _write(tmp_path, "d/x.txt", "x\n")
    c = Citation("path", "d/", "d/", "")
    assert hash_atom(c, tmp_path) is not None
    (tmp_path / "d" / "x.txt").unlink()
    (tmp_path / "d").rmdir()
    assert hash_atom(c, tmp_path) is None


def test_directory_without_slash_resolving_to_a_dir_is_none(tmp_path):
    (tmp_path / "d").mkdir()
    assert hash_atom(Citation("path", "d", "d", ""), tmp_path) is None


ENUM_PY = """
    from enum import StrEnum


    class Verdict(StrEnum):
        UNHEALTHY = "unhealthy"
        SETTLED = "settled"


    def run():
        pass
"""


def test_symbol_enum_member_resolves_and_hashes_its_value(tmp_path):
    _write(tmp_path, "m.py", ENUM_PY)
    (parsed,), _ = parse_citations("`a/m.py:Verdict.UNHEALTHY`")
    assert (parsed.form, parsed.path, parsed.selector) == (
        "symbol",
        "a/m.py",
        "Verdict.UNHEALTHY",
    )
    c = Citation("symbol", "m.py:Verdict.UNHEALTHY", "m.py", "Verdict.UNHEALTHY")
    h1 = hash_atom(c, tmp_path)
    assert h1 is not None
    _write(tmp_path, "m.py", ENUM_PY.replace('"unhealthy"', '"sick"'))
    assert h1 != hash_atom(c, tmp_path)


@pytest.mark.parametrize(
    "selector", ["Verdict.BLOCKED", "Nope.UNHEALTHY", "run.UNHEALTHY"]
)
def test_symbol_member_with_a_missing_member_or_class_is_none(tmp_path, selector):
    _write(tmp_path, "m.py", ENUM_PY)
    c = Citation("symbol", f"m.py:{selector}", "m.py", selector)
    assert hash_atom(c, tmp_path) is None


def test_symbol_bound_by_unpacking_still_misses_an_unbound_name(tmp_path):
    _write(tmp_path, "m.py", "LOW, (MID, *REST) = 1, (2, 3)\n")
    assert hash_atom(Citation("symbol", "m.py:REST", "m.py", "REST"), tmp_path)
    assert hash_atom(Citation("symbol", "m.py:TOP", "m.py", "TOP"), tmp_path) is None


def test_yaml_value_change_is_flagged_and_comment_is_clean(tmp_path):
    _write(tmp_path, "d.yml", "a:\n  b: 1  # note\nlist:\n  - name: x\n")
    c = Citation("yaml", "d.yml:a.b", "d.yml", "a.b")
    h1 = hash_atom(c, tmp_path)
    _write(tmp_path, "d.yml", "a:\n  b: 1  # reworded\nlist:\n  - name: x\n")
    assert h1 == hash_atom(c, tmp_path)
    _write(tmp_path, "d.yml", "a:\n  b: 2\nlist:\n  - name: x\n")
    assert h1 != hash_atom(c, tmp_path)


def test_yaml_list_index_and_missing_key(tmp_path):
    _write(tmp_path, "d.yml", "list:\n  - name: x\n")
    assert hash_atom(
        Citation("yaml", "d.yml:list.0.name", "d.yml", "list.0.name"), tmp_path
    )
    assert (
        hash_atom(
            Citation("yaml", "d.yml:list.1.name", "d.yml", "list.1.name"), tmp_path
        )
        is None
    )


def test_yaml_int_keyed_mapping_resolves_and_the_spelled_key_wins(tmp_path):
    _write(tmp_path, "d.yml", "ports:\n  8080: web\n  '1': spelled\n  1: bare\n")
    assert hash_atom(
        Citation("yaml", "d.yml:ports.8080", "d.yml", "ports.8080"), tmp_path
    )
    spelled = hash_atom(Citation("yaml", "d.yml:ports.1", "d.yml", "ports.1"), tmp_path)
    _write(tmp_path, "d.yml", "ports:\n  8080: web\n  '1': spelled\n  1: other\n")
    assert spelled == hash_atom(
        Citation("yaml", "d.yml:ports.1", "d.yml", "ports.1"), tmp_path
    )
    assert (
        hash_atom(Citation("yaml", "d.yml:ports.9", "d.yml", "ports.9"), tmp_path)
        is None
    )


def test_marker_hashes_its_line_and_moves_with_it(tmp_path):
    _write(
        tmp_path,
        "m.py",
        "x = 1\n# DECIDED: a fixed slice while volume names vary\ny = 2\n",
    )
    c = Citation("marker", "m.py:DECIDED: a fixed slice", "m.py", "a fixed slice")
    h1 = hash_atom(c, tmp_path)
    _write(
        tmp_path,
        "m.py",
        "x = 1\nz = 0\n# DECIDED: a fixed slice while volume names vary\n",
    )
    assert h1 == hash_atom(c, tmp_path)  # moving the line does not move the hash
    _write(tmp_path, "m.py", "# DECIDED: a fixed slice while volume names differ\n")
    assert h1 != hash_atom(c, tmp_path)


def test_path_outside_repo_is_none(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "outside.txt").write_text("secret\n")
    c = Citation("path", "../outside.txt", "../outside.txt", "")
    assert hash_atom(c, tmp_path / "repo") is None
