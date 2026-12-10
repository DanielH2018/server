#!/usr/bin/env python3
"""Every role in `scripts/lib/k8s_roles.py:SKIP_ROLES` must still have no manifest template.

A role in SKIP_ROLES is never rendered and never parsed as YAML by the manifest validator. A
skipped role that grows its first manifest template would be an unvalidated role that reads as
a deliberate decision.

Run: uv run pytest scripts/validate/tests/renders/test_skip_roles_hold.py
"""

from pathlib import Path

import pytest

# Imported from where they are DEFINED, not the re-export: a guard reading a re-export passes when
# the definition moved.
from lib.k8s_roles import (
    K8S_ROLES,
    misplaced_template_lookups,
    non_manifest_documents,
    SKIP_ROLES,
    is_manifest_template,
)


def manifest_templates(role: str) -> list[Path]:
    """The `.j2` files under a role's templates/ that the validator would parse as manifests.

    Same predicate the validator uses, not a second one: a helper script or a Dockerfile is not
    a manifest, and templates/config/ is one level down and deliberately out of the glob.
    """
    templates = K8S_ROLES / role / "templates"
    if not templates.is_dir():
        return []
    return sorted(p for p in templates.glob("*.j2") if is_manifest_template(p))


@pytest.mark.parametrize("role", sorted(SKIP_ROLES))
def test_a_skipped_role_has_no_manifest_template(role: str):
    found = manifest_templates(role)
    assert not found, (
        f"{role} is in SKIP_ROLES but ships {[p.name for p in found]}. Those templates are "
        f"rendered and parsed by nothing. Drop the role from the set so the validator "
        f"covers it."
    )


def test_every_skipped_role_exists():
    """A skip for a role that was deleted or renamed is dead weight that hides the next one."""
    missing = sorted(r for r in SKIP_ROLES if not (K8S_ROLES / r).is_dir())
    assert not missing, f"SKIP_ROLES names roles that do not exist: {missing}"


def test_the_predicate_can_tell_a_manifest_from_a_helper(tmp_path: Path):
    """Without this, the parametrized test above passes for a predicate that matches nothing."""
    assert is_manifest_template(tmp_path / "deployment.yaml.j2")
    assert not is_manifest_template(tmp_path / "Dockerfile.j2")


# Both rules let app config sit at templates/ top level unnoticed: the validator parses it as a
# manifest, finds no `kind`, and skips it silently.
_EMBED = "{{ lookup('template', role_file('templates/%s')) | indent(4) }}"


def test_a_lookup_into_templates_config_is_clean():
    src = _EMBED % "config/settings.yaml.j2"
    assert misplaced_template_lookups(src) == []


def test_a_lookup_into_templates_top_level_is_flagged():
    # fact: k8s/roles/homepage/CLAUDE.md#Edit the .j2 files, never the live config: the emptyDir is reseeded from the Secret at every pod start
    src = (_EMBED % "services.yaml.j2") + "\n" + (_EMBED % "config/widgets.yaml.j2")
    assert misplaced_template_lookups(src) == ["services.yaml.j2"]


def test_a_shell_script_lookup_at_top_level_is_clean():
    """The accept half: a script is rendered and linted by the shell gate, not parsed here."""
    assert misplaced_template_lookups(_EMBED % "restore-drill.sh.j2") == []
    # The reject half stays: the same name without the script suffix is still flagged.
    assert misplaced_template_lookups(_EMBED % "restore-drill.yaml.j2") == [
        "restore-drill.yaml.j2"
    ]


def test_a_lookup_with_a_variable_target_is_not_judged():
    # A variable names no literal path to place.
    assert misplaced_template_lookups("{{ lookup('template', src) | indent(4) }}") == []


def test_a_commented_out_lookup_is_not_judged():
    src = (
        "# not lookup('template', role_file('templates/old.yaml.j2'))\n"
        "{# "
        + (_EMBED % "also-old.yaml.j2")
        + " #}\n"
        + (_EMBED % "config/live.yaml.j2")
    )
    assert misplaced_template_lookups(src) == []


def test_a_render_of_kinded_objects_is_clean():
    docs = [{"kind": "Deployment", "metadata": {}}, None, {"kind": "Service"}]
    assert non_manifest_documents(docs) == []


def test_a_render_with_no_kind_is_flagged():
    # homepage's services.yaml.j2 rendered a list; crowdsec-discord.yaml.j2 a kind-less dict.
    assert non_manifest_documents([[{"Services": []}], {"type": "http"}]) == [
        [{"Services": []}],
        {"type": "http"},
    ]
