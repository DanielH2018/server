#!/usr/bin/env python3
"""`role_callers` — which k8s roles `lookup()` another role, read from the live tree.

The repo guards read this map to hold each helper role to the roles that call it. An empty map
would pass them all, so the live-tree test names the callers it must find.

Run: uv run pytest scripts/lib/tests/k8s/test_k8s_role_callers.py
"""

import pytest

from lib.k8s_roles import role_callers
from lib.k8s_role_callers import CannotNarrow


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


def test_a_dangling_template_symlink_refuses_by_name(tmp_path):
    templates = tmp_path / "k8s" / "roles" / "caller" / "templates"
    templates.mkdir(parents=True)
    (templates / "bad.yaml.j2").symlink_to(tmp_path / "gone.yaml.j2")
    with pytest.raises(CannotNarrow, match=r"bad\.yaml\.j2"):
        role_callers(tmp_path)
