#!/usr/bin/env python3
"""Every role in `scripts/lib/k8s_roles.py:SKIP_ROLES` must still have no builder.

A role in SKIP_ROLES is never rendered and never parsed as YAML by the manifest validator. A
skipped role that grows a builder would be an unvalidated role that reads as a deliberate
decision.

Run: uv run pytest scripts/validate/tests/renders/test_skip_roles_hold.py
"""

import pytest

# Imported from where they are DEFINED, not the re-export: a guard reading a re-export passes when
# the definition moved.
from lib.k8s_roles import K8S_ROLES, SKIP_ROLES, non_manifest_documents
from lib.repo_paths import has_builder


@pytest.mark.parametrize("role", sorted(SKIP_ROLES))
def test_a_skipped_role_has_no_builder(role: str):
    assert not has_builder(K8S_ROLES / role), (
        f"{role} is in SKIP_ROLES and has a builder, whose manifests the validator never "
        "renders or parses. Drop the role from the set so the validator covers it."
    )


def test_every_skipped_role_exists():
    """A skip for a role that was deleted or renamed is dead weight that hides the next one."""
    missing = sorted(r for r in SKIP_ROLES if not (K8S_ROLES / r).is_dir())
    assert not missing, f"SKIP_ROLES names roles that do not exist: {missing}"


def test_a_render_of_kinded_objects_is_clean():
    docs = [{"kind": "Deployment", "metadata": {}}, None, {"kind": "Service"}]
    assert non_manifest_documents(docs) == []


def test_a_render_with_no_kind_is_flagged():
    # homepage's services.yaml.j2 rendered a list; crowdsec-discord.yaml.j2 a kind-less dict.
    assert non_manifest_documents([[{"Services": []}], {"type": "http"}]) == [
        [{"Services": []}],
        {"type": "http"},
    ]
