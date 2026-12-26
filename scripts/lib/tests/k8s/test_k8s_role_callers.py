#!/usr/bin/env python3
"""`role_callers` — which k8s roles `lookup()` another role, read from the live tree.

The consumer is `scripts/deploy_tools/land_lib/land_tags.py`: a helper role whose callers were ALL
deployed is already applied, and reporting it as `needs-manual-apply` sends an operator to apply
it by hand for nothing. A census that silently returned an empty map
would suppress no note at all here, but the same map is what decides suppression — so the
non-vacuity half below names the roles it must find rather than counting them.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_role_callers.py
"""

import pytest

from lib.k8s_roles import k8s_entries, role_callers
from lib.k8s_role_callers import CannotNarrow

# The helper roles: every role under k8s/roles/ that another role reaches and that has
# no containers_list entry of its own. Named, not counted -- a rename or a moved template
# leaves a count-based assertion passing over a map that lost the member it was checking.
_HELPERS = frozenset(
    {
        "image-builder",
        "volume-snapshot",
    }
)


@pytest.fixture(scope="module")
def callers():
    return role_callers()


def test_the_defaults_form_resolves(callers):
    assert {"code-server", "n8n"} <= callers["image-builder"]
    assert "freshrss" in callers["volume-snapshot"]


def test_a_defaults_key_is_an_edge_and_a_mention_in_a_comment_is_not(tmp_path):
    roles = tmp_path / "k8s" / "roles"
    for role, text in (
        ("builder", "image_builder_builds: []\n"),
        ("mentions", "# image_builder_builds lives elsewhere\n"),
    ):
        (roles / role / "defaults").mkdir(parents=True)
        (roles / role / "defaults" / "main.yml").write_text(text)
    assert role_callers(tmp_path) == {"image-builder": {"builder"}}


def test_a_payload_lookup_into_another_role_is_an_edge(tmp_path):
    """The accept half on a throwaway tree; a lookup of the reader's own file is no edge."""
    config = tmp_path / "k8s" / "roles" / "reader" / "templates" / "config"
    config.mkdir(parents=True)
    (config / "job.yaml.j2").write_text(
        "data: {{ lookup('file', role_file('files/x.py', role='helper')) }}\n"
        "own: {{ lookup('file', role_file('files/y.py')) }}\n"
    )
    assert role_callers(tmp_path) == {"helper": {"reader"}}


def test_the_helpers_are_still_undeclared():
    """The suppression only applies to roles with no tag of their own."""
    declared = set(k8s_entries())
    assert not (_HELPERS & declared), "a helper grew a containers_list entry"
    assert "sonarr" in declared, "the reject half: an empty lookup would pass"


def test_a_dangling_template_symlink_refuses_by_name(tmp_path):
    templates = tmp_path / "k8s" / "roles" / "caller" / "templates"
    templates.mkdir(parents=True)
    (templates / "bad.yaml.j2").symlink_to(tmp_path / "gone.yaml.j2")
    with pytest.raises(CannotNarrow, match=r"bad\.yaml\.j2"):
        role_callers(tmp_path)
