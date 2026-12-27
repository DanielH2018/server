"""The read-only identity row finds a binding by either group that contains the identity.

`_rbac_property_rows.py` holds the row. Its red fixtures test the predicate, so this file runs
the selector.

Run: uv run pytest tests/k8s/rendered_properties/test_readonly_identity_bindings.py
"""

from dataclasses import replace

from _property_table import check
from _rbac_property_rows import (
    RBAC_PROPERTIES,
    READONLY_NS,
    binding_doc,
)

ROW = RBAC_PROPERTIES[0]


def _docs(*bindings):
    return [("rogue-role", "binding.yaml.j2", b) for b in bindings]


def _problems(*bindings):
    return check(replace(ROW, min_matches=1, must_find=frozenset()), _docs(*bindings))


def test_a_group_that_contains_the_identity_is_read_by_either_group_form():
    for group in ("system:serviceaccounts", f"system:serviceaccounts:{READONLY_NS}"):
        problems = _problems(
            binding_doc(
                "ClusterRoleBinding",
                "fake-group",
                "ClusterRole",
                "edit",
                [{"kind": "Group", "name": group}],
            )
        )
        assert any("'edit'" in p for p in problems), (group, problems)
