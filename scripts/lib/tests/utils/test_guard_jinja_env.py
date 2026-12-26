"""Tests for lib.guard_jinja_env — the one environment every render guard builds on.

Run: uv run pytest scripts/lib/tests/utils/test_guard_jinja_env.py
"""

import pytest

from lib import guard_jinja_env as aje
from lib.repo_paths import SHARED_TPL


def test_bool_renders_the_string_false_the_way_a_deploy_does():
    """`-e var=false` arrives as the STRING "false", which plain Jinja truthiness reads True.

    Rendering it the Python way is the failure this whole registration exists to prevent, so
    assert the rendered branch rather than the filter's identity.
    """
    env = aje.register_ansible_filters(aje.make_env([SHARED_TPL]))
    assert (
        env.from_string("{% if 'false' | bool %}yes{% else %}no{% endif %}").render()
        == "no"
    )


# `to_bool`'s result for the inputs its tables name, the inputs `convert_bool.boolean`
# accepts and `to_bool` does not, and the fallback and unhashable shapes outside both, as
# ansible-core 2.22 returned them before H7 removed it.
_TO_BOOL = [
    (True, True),
    (False, False),
    (1, True),
    (0, False),
    ("true", True),
    ("false", False),
    ("TRUE", True),
    ("Off", False),
    ("yes", True),
    ("no", False),
    ("on", True),
    ("off", False),
    ("1", True),
    ("0", False),
    ("", False),
    ("maybe", False),
    ("t", False),
    ("y", False),
    ("f", False),
    ("n", False),
    (2, False),
    (-1, False),
    (" True ", False),
    (1.0, True),
    (2.0, False),
    (0.0, False),
    (None, False),
    ([], False),
    ({}, False),
]


@pytest.mark.parametrize(("value", "expected"), _TO_BOOL, ids=repr)
def test_ansible_bool_returns_what_ansible_core_to_bool_returned(value, expected: bool):
    """Includes the `== 1` fallback, which ansible-core 2.23 drops from its own filter."""
    assert aje.ansible_bool(value) is expected


def test_template_env_reads_a_file_lookup_and_refuses_any_other_plugin(tmp_path):
    """A setup template inlines a file with `lookup('file', ...)`; no other plugin has a stand-in."""
    data = tmp_path / "data.txt"
    data.write_text("line\n\n")
    (tmp_path / "inline.j2").write_text("{{ lookup('file', path) }}|\n")
    (tmp_path / "other.j2").write_text("{{ lookup('pipe', 'date') }}\n")
    env = aje.template_env(tmp_path)
    assert env.get_template("inline.j2").render(path=str(data)) == "line|\n"
    with pytest.raises(ValueError, match="no stand-in"):
        env.get_template("other.j2").render()
