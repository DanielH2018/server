"""The renderer's `bool` filter against ansible-core's `to_bool`.

Run: uv run pytest scripts/renderer/tests/manifests/test_ansible_bool.py
"""

import pytest

from renderer.renderer_lib.environment import strict_env
from renderer.renderer_lib.jinja_filters import ansible_bool


def test_bool_renders_the_string_false_the_way_a_deploy_does():
    """`-e var=false` arrives as the STRING "false", which plain Jinja truthiness reads True.

    Rendering it the Python way is the failure this whole registration exists to prevent, so
    assert the rendered branch rather than the filter's identity.
    """
    env = strict_env()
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
    assert ansible_bool(value) is expected
